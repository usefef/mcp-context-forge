r"""观察一次 MCP 工具调用的 ASGI 数据流。

在仓库根目录用 PowerShell 运行。
& .\.venv\Scripts\python.exe -B '.\总结\4-ASGI数据传递.py'

本文件在内存中构造一个 HTTP POST 请求。MCP SDK 负责解析、分发和生成响应。
使用无状态会话和 JSON 响应，便于观察一次完整调用。
在项目中，HTTP 服务端负责提供本例手写的 scope、receive 和 send。

运行后按顺序读日志。
1. scope 提供请求方法、路径和请求头。
2. SDK 两次调用 receive()，读取两段请求体。more_body=False 表示请求体读完。
3. SDK 解析 JSON-RPC，按 method 找到 mcp_app 注册的 echo()，再把解析好的参数传给它。
4. echo() 返回工具结果。SDK 将结果编码为 JSON-RPC，并调用 send() 发送状态码和响应体。
5. OK 表示响应 ID 对应本次请求，回显文本等于传入的 message。
"""

import asyncio
import json
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.types import Message, Receive, Scope, Send


async def echo(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    """打印 SDK 解析好的工具参数并回显消息。

    Args:
        _ctx: SDK 提供的 MCP 请求上下文。
        params: SDK 从 JSON-RPC 请求体中解析出的工具参数。

    Returns:
        包含原消息的工具结果。
    """
    arguments = params.arguments or {}
    print(f"[handler] name={params.name!r}, arguments={arguments!r}")
    message = arguments.get("message")
    if params.name != "echo" or not isinstance(message, str):
        return types.CallToolResult(
            content=[types.TextContent(type="text", text="请调用 echo 并提供字符串 message。")],
            is_error=True,
        )
    return types.CallToolResult(content=[types.TextContent(type="text", text=message)])


class SessionManagerWrapper:
    """保存 MCP 应用，并用同一个会话管理器处理请求。"""

    def __init__(self) -> None:
        """注册工具调用处理函数，并创建 SDK 的会话管理器。"""
        mcp_app: Server[Any] = Server("asgi-data-demo")
        mcp_app.add_request_handler("tools/call", types.CallToolRequestParams, echo)

        event_store = None
        stateless = True
        self.session_manager = StreamableHTTPSessionManager(
            app=mcp_app,
            event_store=event_store,
            json_response=True,
            stateless=stateless,
        )

    async def handle_streamable_http(self, scope: Scope, receive: Receive, send: Send) -> None:
        """把当前请求的三个 ASGI 参数交给 SDK。

        Args:
            scope: 请求方法、路径和请求头等元数据。
            receive: SDK 用来读取请求事件的异步函数。
            send: SDK 用来送出响应事件的异步函数。
        """
        print(f"[scope] {scope['method']} {scope['path']}")
        await self.session_manager.handle_request(scope, receive, send)


async def main() -> None:
    """模拟 HTTP 服务端，并验证收到的 JSON-RPC 回显。"""
    test_message = "hello from ASGI"
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "echo", "arguments": {"message": test_message}},
    }
    request_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp/",
        "raw_path": b"/mcp/",
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"demo"),
            (b"content-type", b"application/json"),
            (b"accept", b"application/json, text/event-stream"),
        ],
    }

    request_events: asyncio.Queue[Message] = asyncio.Queue()
    split_at = request_body.index(b'"params"')
    request_events.put_nowait({"type": "http.request", "body": request_body[:split_at], "more_body": True})
    request_events.put_nowait({"type": "http.request", "body": request_body[split_at:], "more_body": False})
    response_events: list[Message] = []

    async def receive() -> Message:
        """每次调用交给 SDK 一个请求事件。"""
        event = await request_events.get()
        print(f"[receive] {event['type']}  more_body={event['more_body']}  body={event['body']!r}")
        return event

    async def send(event: Message) -> None:
        """记录 SDK 发出的状态码和响应体。

        Args:
            event: SDK 发出的 ASGI 响应事件。
        """
        response_events.append(event)
        if event["type"] == "http.response.start":
            print(f"[send] {event['type']}  status={event['status']}")
        elif event["type"] == "http.response.body":
            print(f"[send] {event['type']}  body={event.get('body', b'')!r}")

    wrapper = SessionManagerWrapper()
    async with asyncio.timeout(5), wrapper.session_manager.run():
        await wrapper.handle_streamable_http(scope, receive, send)

    assert response_events[0]["status"] == 200
    response_body = b"".join(event.get("body", b"") for event in response_events if event["type"] == "http.response.body")
    response = json.loads(response_body)
    assert response["id"] == payload["id"]
    assert response["result"]["content"][0]["text"] == test_message
    print("[OK] Response ID and echoed message match the request.")


if __name__ == "__main__":
    asyncio.run(main())
