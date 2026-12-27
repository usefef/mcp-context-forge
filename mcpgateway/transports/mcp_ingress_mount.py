# -*- coding: utf-8 -*-
"""Location: ./mcpgateway/transports/mcp_ingress_mount.py
Copyright contributors to the MCP-CONTEXT-FORGE project
SPDX-License-Identifier: Apache-2.0

为公开的 ``/mcp`` 路径提供可替换的传输入口。

挂载点保存已命名的 ASGI 应用及一个选择函数。
选择函数返回负责处理本次请求的入口名称。
用 ``register()`` 注册入口，由选择函数决定每次请求交给哪个入口。

此挂载点接替原有的 ``MCPStreamableHTTPModeDispatcher``。
原分发器在 ``handle_streamable_http`` 内部从固定的 Python 和 Rust 传输层中选择。
设计和迁移说明见 ``docs/docs/architecture/adr/051-swappable-mcp-ingress-mount.md``。
"""

# Future
from __future__ import annotations

# Standard
import logging
from typing import Awaitable, Callable, Dict, List, Optional, Protocol

logger = logging.getLogger(__name__)


class ASGIApp(Protocol):
    """注册到挂载点的入口必须符合这个 ASGI 3.0 调用协议。"""

    async def __call__(self, scope: dict, receive: Callable[[], Awaitable[dict]], send: Callable[[dict], Awaitable[None]]) -> None:
        """ASGI 3.0 入口通过 ``receive`` 接收事件，通过 ``send`` 发送事件。"""


# 选择器返回处理本次请求的已注册入口名称。
# 它从 ASGI 上下文读取方法、路径、请求头和查询参数。
# 例如，可以给 GET /mcp（SSE）和 POST 选择不同入口。
IngressSelector = Callable[[dict], str]


class MCPIngressMount:
    """把 /mcp 请求交给可替换的 ASGI 入口。

    1. 创建实例时，传入入口选择函数和可选的备用入口。
    2. 注册当前构建支持的入口。
    3. 用 ``app.mount("/mcp", mount.dispatch)`` 挂载一次。
    4. 运行时可以增换入口或替换选择函数。新请求会使用更新后的设置。

    每次查找入口只读一次字典，无需加锁。注册操作自身没有并发同步机制。
    入口在启动时注册，运行时由已有协调机制的管理员操作修改。
    需要原子地切换选择策略时，调用 :meth:`set_selector`。

    即使取消注册或切换入口，原入口仍负责已建立的 SSE 或分块 POST 连接。
    后续请求使用新入口，已有连接自然结束。
    """

    def __init__(
        self,
        *,
        selector: IngressSelector,
        fallback: Optional[ASGIApp] = None,
    ) -> None:
        """使用入口选择函数和可选的备用应用初始化挂载点。

        Args:
            selector: 根据 ASGI 上下文返回已注册入口名称的函数。
            fallback: 选择结果未注册时使用的 ASGI 应用。
                值为 ``None`` 时，返回 503 并指出缺失的入口。
                生产环境通常用 Python 传输层作为备用入口。
        """
        self._ingresses: Dict[str, ASGIApp] = {}
        self._selector = selector
        self._fallback = fallback

    # ── 入口注册 -----------------------------------------------------------

    def register(self, name: str, app: ASGIApp) -> None:
        """用 ``name`` 注册入口。

        同名注册会替换原入口。

        Args:
            name: 选择函数用于选中此应用的名称。
            app: ASGI 3.0 应用。
        """
        self._ingresses[name] = app

    def unregister(self, name: str) -> Optional[ASGIApp]:
        """移除一个入口，并返回原应用供调用方关闭。

        Args:
            name: 入口名称。

        Returns:
            原来注册的 ASGI 应用。名称未注册时返回 ``None``。
            调用方负责等待已有连接结束并清理返回的应用。
        """
        return self._ingresses.pop(name, None)

    def names(self) -> List[str]:
        """按名称排序并返回当前注册的入口。

        Returns:
            排序后的入口名称列表。诊断、/health 和入口缺失时的 503 响应可使用该列表。
        """
        return sorted(self._ingresses)

    # ── 选择策略 ------------------------------------------------------------

    def set_selector(self, selector: IngressSelector) -> None:
        """原子地替换入口选择策略。

        Args:
            selector: 新选择函数，从下一次请求起生效。
                已交给入口的请求继续由原入口处理。
        """
        self._selector = selector

    def set_fallback(self, app: Optional[ASGIApp]) -> None:
        """更新入口选择失败时使用的备用应用。

        Args:
            app: 新的备用 ASGI 应用。设为 ``None`` 时，选择失败返回 503。
        """
        self._fallback = app

    # ── ASGI 入口 ---------------------------------------------------------

    async def dispatch(self, scope: dict, receive: Callable, send: Callable) -> None:
        """为当前请求选择入口，并将请求交给该入口处理。

        Args:
            scope: ASGI 上下文。
            receive: 接收 ASGI 事件的函数。
            send: 发送 ASGI 事件的函数。
        """
        name = self._selector(scope)
        app = self._ingresses.get(name)
        if app is None:
            # 选择结果未注册，说明注册表和选择策略不一致。
            # 使用备用入口或返回 503 时都记录警告，便于发现请求分发配置错误。
            if self._fallback is None:
                logger.warning(
                    "MCPIngressMount: selector returned %r but no ingress is registered under that name; available=%s. Returning 503.",
                    name,
                    self.names(),
                )
                await self._send_503(send, name)
                return
            logger.warning(
                "MCPIngressMount: selector returned %r which is not registered; available=%s. Falling back to the configured fallback app.",
                name,
                self.names(),
            )
            app = self._fallback
        await app(scope, receive, send)

    async def _send_503(self, send: Callable, missing_name: str) -> None:
        """返回 503 响应，并指出缺失的入口。

        Args:
            send: 发送 ASGI 事件的函数。
            missing_name: 选择函数返回的未注册入口名称。
        """
        body = (f"MCP ingress {missing_name!r} is not registered for this build; available: {self.names() or '[]'}").encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})
