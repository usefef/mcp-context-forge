import time
import uuid
from unittest.mock import AsyncMock

from starlette.types import ASGIApp, Scope, Receive, Send
from fastapi import FastAPI, Request


class RequestLogMiddleware:
    """纯 ASGI 中间件：记录请求信息 + 注入请求ID + 统计耗时"""

    def __init__(self, app: ASGIApp):
        self.app = app  # 下一个 ASGI 应用（路由或其他中间件）

    """
    scope: 请求的元信息（头部信息）  method、path、headers、query_string
    receive: 请求的正文数据（body） POST/PUT 提交的 JSON、表单、文件
    """
    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        # 1. 只处理 HTTP，其他协议（websocket/lifespan）直接透传
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 2. 从 scope 中读取请求信息
        method = scope["method"]            # 如 "GET"
        path = scope["path"]                # 如 "/api/hello"
        query = scope["query_string"]       # 如 b"name=abc"
        client = scope.get("client")        # 如 ("127.0.0.1", 54321)
        client_ip = client[0] if client else "unknown"

        # 3. 生成请求ID，挂到 scope 上，路由里可通过 request.scope["request_id"] 拿到
        request_id = uuid.uuid4().hex
        scope["request_id"] = request_id

        print(f"[请求] {method} {path} | 来源IP: {client_ip} | request_id: {request_id}")

        start_time = time.time()

        # 4. 包装 send，在响应头里注入 request_id 和耗时
        async def send_with_meta(message):
            """
            message 是响应消息
            # 第一种：响应头消息
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")]
            }

            # 第二种：响应体消息
            {
                "type": "http.response.body",
                "body": b'{"message": "Hello!"}',
                "more_body": False
            }
            """
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                process_time = time.time() - start_time
                headers.append((b"x-process-time", f"{process_time:.4f}".encode()))
                message["headers"] = headers
            await send(message)

        # 5. 调用下游应用
        await self.app(scope, receive, send_with_meta)


class MCPOriginHostGate:
    """包装子应用的 ASGI 门卫：只拦截 /mcp 下的请求"""
    def __init__(self, app: ASGIApp):
        self.app = app
    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        _client = scope.get("client")
        print(_client)
        # 示例：在此做 Origin / Host 校验，不通过可直接短路返回
        # headers = dict(scope.get("headers", []))
        # host = headers.get(b"host", b"").decode()
        # if host not in {"127.0.0.1:8000", "localhost:8000"}:
        #     await send({
        #         "type": "http.response.start",
        #         "status": 403,
        #         "headers": ,
        #     })
        #     await send({"type": "http.response.body", "body": b"forbidden host"})
        #     return
        await self.app(scope, receive, send)


mcp_app = FastAPI()
@mcp_app.get("/tools")
async def mcp_tools():
    return {"tools": ["tool-a", "tool-b"]}

@mcp_app.post("/rpc")
async def mcp_rpc():
    return {"ok": True}


app = FastAPI()
app.add_middleware(RequestLogMiddleware)
app.mount("/mcp", app=MCPOriginHostGate(mcp_app))


@app.get("/api/hello")
async def hello(request: Request):
    # 可以从 scope 中拿到中间件注入的 request_id
    return {
        "message": "Hello!",
        "request_id": request.scope.get("request_id"),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
