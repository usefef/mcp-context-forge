# ContextForge 核心源码入门

从一次 `fast-time-echo` 调用开始。跟着测试读源码，找出网关怎样从**工具名和参数**确定**后端地址和后端工具名**。读完后，你可以用同样的方法追踪仓库里的其他工具。

本文基于本地提交 `336b7f350`。示例使用 Python 的 Streamable HTTP 入口，以及从后端导入目录的常规模式。第一遍可以只阅读源码和测试。

## 先认识 3 个对象

ContextForge 在一条请求里承担两个角色。面对调用方，它是 MCP 服务端。连接后端时，它是 MCP 客户端。工具真正的执行发生在后端。

| 对象 | 在源码中的职责 | 跟读时记录 |
| --- | --- | --- |
| `Gateway` | 记录一个后端 MCP 服务的连接配置。 | 后端 `url`、`transport` |
| `Tool` | 记录从后端导入的工具定义。一个 `Gateway` 可以有多个 `Tool`。 | `name`、`original_name`、`gateway_id`、`input_schema` |
| `Server` | 表示 ContextForge 对外提供的虚拟 MCP 服务。它可以关联来自不同 `Gateway` 的工具。 | 请求路径里的 `server_id`，以及 `server_tool_association` 中的工具关联 |

可以把关系读成 `Server → Tool → Gateway`。第一个关系决定虚拟服务发布哪些工具。第二个关系决定工具对应哪个后端。入口在 [Tool.name](../mcpgateway/db.py#L3449)、[Server.tools](../mcpgateway/db.py#L4495) 和 [Gateway](../mcpgateway/db.py#L4750)。

## 第一遍：跟一次工具调用

打开 [端到端测试的 client fixture](../tests/live_gateway/e2e/test_e2e.py#L149)。它建立 MCP 会话并执行 `session.initialize()`。再看 [test_echo](../tests/live_gateway/e2e/test_e2e.py#L887)，它调用 `fast-time-echo`，并断言响应包含传入的消息。

在测试里，`session.call_tool()` 会发送 `tools/call`。下面是一个同形的 JSON-RPC 请求示例。

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "fast-time-echo",
    "arguments": {"message": "hello"}
  }
}
```

```text
MCP 客户端
  → /mcp/ 或 /servers/{server_id}/mcp/
  → MCPPathRewriteMiddleware → MCP SDK
  → _adapt_call_tool() → call_tool()
  → ToolService.invoke_tool() → _resolve_tool_for_invocation()
  → 建立或复用后端会话 → _call_upstream_tool()
  → 后端执行工具，结果沿调用链返回
```

### 1. HTTP 请求怎样进入 handler

1. 在 [MCPPathRewriteMiddleware](../mcpgateway/main.py#L3189) 找到 `streamable_http_auth()`。中间件在放行之前检查请求身份。
2. 找到 `modified_path`。对于虚拟服务路径，中间件保留它供传输层提取 `server_id`，并将请求送到 `/mcp/` 挂载点。
3. 跳到 [MCP handler 注册](../mcpgateway/transports/streamablehttp_transport.py#L4431)。跟进 `_adapt_call_tool()`，看它如何从 `params` 取出 `name` 和 `arguments`。

第一步认识了调用者，第三步确定了调用者请求的 MCP 操作。`server_id` 来自 URL，工具名来自请求体。这两个值在业务层相遇。

### 2. 工具名怎样变成一个可执行的目标

1. 在 [call_tool() 的权限检查](../mcpgateway/transports/streamablehttp_transport.py#L2340) 看调用方的可见范围和 `tools.execute` 检查。
2. 找到 [invoke_tool() 的调用点](../mcpgateway/transports/streamablehttp_transport.py#L2532)。记录传入的 `name`、`arguments`、`user_email`、`token_teams` 和 `server_id`。
3. 进入 [`_resolve_tool_for_invocation()`](../mcpgateway/services/tool_service.py#L5700)。看工具解析如何使用调用方的可见范围。对于虚拟服务路径，再看 [工具归属检查](../mcpgateway/services/tool_service.py#L5916)。
4. 在同一函数末尾找 `schema_validation_error`。打开 [无效参数单元测试](../tests/unit/mcpgateway/services/test_tool_service.py#L2298)，对照它传入的参数和返回的错误。

**可见范围决定调用方能访问哪些工具。基于角色的访问控制（RBAC）决定调用方能否执行操作。** 当请求指定虚拟服务时，工具还要属于该虚拟服务。

### 3. 网关怎样调用后端并返回结果

1. 从 [invoke_tool() 解析后的字段](../mcpgateway/services/tool_service.py#L6088) 找 `tool_name_original`。本例的对外名称是 `fast-time-echo`，后端工具名是 `echo`。
2. 跟到 [Streamable HTTP 分支](../mcpgateway/services/tool_service.py#L7484)。确认它把 `gateway_url` 传给后端连接函数。回到字段赋值处，确认 URL 来自 `gateway_payload`。
3. 打开 [后端会话调用点](../mcpgateway/services/tool_service.py#L7148)。看 `_call_upstream_tool()` 怎样把后端工具名与参数传给 `session.call_tool()`。
4. 回到后端连接函数的调用处，查看服务怎样读取 `content`、`structuredContent` 和错误标记。最后打开 [`_adapt_call_tool()`](../mcpgateway/transports/streamablehttp_transport.py#L4147)，看它怎样构造客户端收到的 `CallToolResult`。

`fast-time-echo` 的名称前缀让客户端区分不同后端的同名工具。你可以在 [`Tool.name` 的生成规则](../mcpgateway/db.py#L3449) 和 [Fast Time 的注册配置](../docker-compose.yml#L1722) 里核对前缀来源。

## 第二遍：追工具从哪里来

**导入目录。** 从 [`register_gateway()`](../mcpgateway/services/gateway_service.py#L2653) 跟到 [后端连接和目录读取](../mcpgateway/services/gateway_service.py#L9368)。ContextForge 建立后端 MCP 会话，分页读取工具，再创建 [`DbTool` 记录](../mcpgateway/services/gateway_service.py#L2827)。在 `tools=db_tools` 处看工具怎样关联到 `Gateway`。此处导入的是工具定义，`tools/call` 才请求后端执行工具。

**发布目录。** 在 [`ServerService.register_server()`](../mcpgateway/services/server_service.py#L832) 找 `associated_tools`。对照 `Server.tools` 的 ORM 关系，理解虚拟服务怎样从本地目录选取工具。

**读取目录。** 从 [`_adapt_list_tools()`](../mcpgateway/transports/streamablehttp_transport.py#L4135) 跟到 [目录查询](../mcpgateway/services/mcp_catalog_service.py#L290)。常规模式下，查询先选启用的条目。有 `server_id` 时，查询关联表。然后，`_apply_access_control()` 按调用方范围过滤结果。目录过长时，网关返回 `nextCursor`。

把这 3 步和第一遍连起来。注册产生 `Tool` 记录，虚拟服务选择要发布的工具，客户端用 `tools/list` 发现工具，再用 `tools/call` 执行工具。

## 动手跟读

在仓库根目录运行 PowerShell 命令。先定位 handler，再定位服务中的数据转换点。

```powershell
rg -n 'add_request_handler\("tools/(list|call)"' mcpgateway/transports/streamablehttp_transport.py
rg -n '_resolve_tool_for_invocation|tool_name_original|gateway_url =|_call_upstream_tool\(' mcpgateway/services/tool_service.py
```

打开 [入站 handler 单元测试](../tests/unit/mcpgateway/transports/test_streamablehttp_transport.py#L455)。圈出测试用替身替换的两个边界。这两个边界是数据库会话和 `ToolService.invoke_tool()`。再找断言的位置，确认测试检查的是返回的文本内容。

在 Windows PowerShell 中用项目的 `.venv` 运行这条单元测试。它使用替身提供数据库会话和工具结果。

```powershell
& .\.venv\Scripts\python.exe -m pytest -q 'tests/unit/mcpgateway/transports/test_streamablehttp_transport.py::test_call_tool_success'
```

在笔记里回答下面的问题。先写自己的解释，再展开参考答案。

1. 客户端只传了工具名和参数。哪一步决定后端地址，哪一步传入后端工具名？
2. 同一个工具在 `/mcp/` 的列表里出现，却在某个虚拟服务的列表里消失。应当先检查哪个关联？
3. 单元测试 `test_call_tool_success` 和端到端测试 `test_echo` 各自能验证什么？

<details>
<summary>参考答案</summary>

1. `_resolve_tool_for_invocation()` 解析出 `Tool` 和后端配置。`invoke_tool()` 从后端配置读出 `gateway_url`。出站调用把 `tool_name_original` 传给后端会话。
2. 先检查 `server_tool_association` 中是否存在对应 `server_id` 和工具 ID 的记录。再按 `list_catalog_page()` 的查询条件检查工具状态和调用方可见范围。
3. 单元测试检查 handler 从模拟的工具结果构造文本内容。端到端测试通过运行中的网关调用后端工具，并检查回显内容。

</details>
