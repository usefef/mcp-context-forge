r"""通过一次 echo 调用了解 mcp_app 和 ContextForgeMCPServer。

在仓库根目录用 PowerShell 运行。
& .\.venv\Scripts\python.exe -B '.\总结\2-mcp_app的使用.py'

这里的 ContextForgeMCPServer 是独立教学版。它声明一个示例扩展。
生产类在 mcpgateway/transports/streamablehttp_transport.py。
生产类根据协议版本调整日志能力，并按配置与用户上下文声明 MCP Apps 能力。

请求顺序如下。
Client → StreamableHTTPSessionManager → mcp_app → handler
"""

import asyncio
from typing import Any

import httpx2
from mcp import types
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

"""
Server 的示意实现

class Server:
    def __init__(self, name, version=None, instructions=None, lifespan=None):
        self.name, self.version = name, version
        self.lifespan = lifespan or _default_lifespan
        self.request_handlers = {}          # ← 空的分发表

    def add_request_handler(self, method, params_cls, handler):
        self.request_handlers[method] = (params_cls, handler)

    async def dispatch(self, method, raw_params, ctx):
        params_cls, handler = self.request_handlers[method]   # 查不到 → Method not found
        params = params_cls.model_validate(raw_params)        # 失败 → -32602
        return await handler(ctx, params)                     # ← 你的 list_tools / call_tool

    def get_capabilities(self, ..., protocol_version=None):
        caps = types.ServerCapabilities()
        if any(m.startswith("tools/") for m in self.request_handlers):
            caps.tools = types.ToolsCapability(listChanged=False)   # 由已注册的 handler 推断
        return caps
"""

class ContextForgeMCPServer(Server[Any]):
    """保留 SDK 根据 handler 生成的能力，再添加 demo 扩展。"""

    def get_capabilities(
        self,
        notification_options: NotificationOptions | None = None,
        experimental_capabilities: dict[str, dict[str, Any]] | None = None,
        extensions: dict[str, dict[str, Any]] | None = None,
        *,
        protocol_version: str | None = None,
    ) -> types.ServerCapabilities:
        """返回 SDK 能力和示例扩展。"""
        capabilities = super().get_capabilities(
            notification_options,
            experimental_capabilities,
            extensions,
            protocol_version=protocol_version,
        )
        capabilities.extensions = {**(capabilities.extensions or {}), "example.com/echo": {"tool": "echo"}}
        return capabilities


async def list_tools(_ctx: Any, _params: types.PaginatedRequestParams) -> types.ListToolsResult:
    """返回 echo 的名称和输入 schema。"""
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name="echo",
                description="Return the message.",
                input_schema={"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]},
            )
        ],
    )


async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    """接收 SDK 解析后的参数，并返回 echo 的结果。"""
    message = (params.arguments or {}).get("message")
    if params.name != "echo" or not isinstance(message, str):
        return types.CallToolResult(content=[types.TextContent(type="text", text="Pass a string as the message argument to echo.")], is_error=True)
    return types.CallToolResult(content=[types.TextContent(type="text", text=message)])


mcp_app: Server[Any] = ContextForgeMCPServer("mcp-app-demo", version="1.0.0")
mcp_app.add_request_handler("tools/list", types.PaginatedRequestParams, list_tools)
mcp_app.add_request_handler("tools/call", types.CallToolRequestParams, call_tool)

"""
【客户端】
Client（数据层）: list_tools()
  │  ① 生成 JSON-RPC 帧，id=1
  ▼
write_stream（内存流，数据层 → 传输层的接缝）
  │  ② 由 post_writer 协程从 write_reader 取出
  ▼
streamable_http_client（MCP 传输·客户端）
  │  ③ 变成 POST http://demo/mcp + 头（Content-Type / Accept / MCP-Protocol-Version）
  ▼
httpx2.AsyncClient（HTTP 客户端门面）
  │
  ▼
ASGITransport（网络层传输：不开 socket，造 scope）
  │  ④ await manager.handle_request(scope, receive, send)
  ▼
StreamableHTTPSessionManager + StreamableHTTPServerTransport（MCP 传输·服务端）
  │  ⑤ 读 body → 解析 JSON-RPC → 写进服务端 read_stream
  ▼
read_stream（内存流）
  │  ⑥ mcp_app 的接收循环 async for 取出
  ▼
mcp_app（数据层）: request_handlers["tools/list"] → 校验 params → list_tools(ctx, params)

────────── 返回路径完全对称地倒着走 ──────────
list_tools 返回 ListToolsResult
  → write_stream（服务端）→ 传输层序列化 → send({"type":"http.response.body", ...})
  → ASGITransport 收消息拼 Response → httpx 收到 Response
  → streamable_http_client 解析 → read_stream（客户端）
  → Client 按 id=1 找到 future → 兑现 → catalog


[客户端]  Client ──2条内存流── streamable_http_client
                                        │
                                  HTTP（ASGITransport，无 socket）
                                        │
[服务端]  http_transport ──2条内存流── mcp_app

MCP 传输 2 个（一客户端一服务端）、网络传输 1 个、内存流 2 对（4 条）、socket 0 个
"""

async def main() -> None:
    """在进程内发出 MCP 请求，无需启动 Web 服务器。"""
    manager = StreamableHTTPSessionManager(app=mcp_app, stateless=True, json_response=True)
    async with manager.run():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=manager.handle_request), base_url="http://demo") as http:

            # 传输层
            transport = streamable_http_client("http://demo/mcp", http_client=http)
            # 会话层
            async with Client(transport, mode="2026-07-28", cache=None) as client:
                discovered = await client.session.send_discover("2026-07-28")
                print("discover", discovered["capabilities"])

                catalog = await client.list_tools()
                print("tools/list", [tool for tool in catalog.tools])

                result = await client.call_tool("echo", {"message": "hello"})
                print("tools/call", result.model_dump(by_alias=True, exclude_none=True))


if __name__ == "__main__":
    asyncio.run(main())
