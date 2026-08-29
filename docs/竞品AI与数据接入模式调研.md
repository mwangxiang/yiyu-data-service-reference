# 竞品 AI 与数据接入模式调研

调研日期：2026-08-29

## 结论

一羽不应照搬某一个产品。最合适的组合是：

1. **Actual Budget 的 local-first 数据访问架构**：同步服务器只负责同步，程序化 API 在受控的本地副本上运行。
2. **YNAB 的财务数据模型与增量游标**：账户、分类、账单使用稳定 ID，并通过 `server_knowledge` / `last_knowledge_of_server` 只返回变化数据。
3. **flomo 的 MCP 产品体验**：自动授权或 Token 接入，开放少量语义明确的工具，AI 按需读取且操作可确认。
4. **Firefly III 的事件与规则模型**：后续通过 Webhook 和规则引擎触发自动分类、异常检查等后台任务。

## 对比

| 产品 | 数据接入方式 | AI/自动化方式 | 对一羽最有价值的部分 |
|---|---|---|---|
| flomo | 官方 MCP，自动授权或 Token | `memo_create`、`memo_update`、`memo_search`，含语义搜索；AI 按需读取并确认操作 | MCP 工具设计、授权体验、最小能力集 |
| YNAB | HTTPS REST、Bearer/OAuth、OpenAPI | 账户/分类/账单 CRUD；支持增量请求 | 稳定 ID、分页、财务领域模型、增量游标 |
| Actual Budget | 本地优先；官方 Node API/CLI 在同步后的本地预算副本上工作 | 程序化查询和修改；服务器负责同步而非分析 | 最符合一羽“本地会员 + 自建同步”的架构 |
| Firefly III | 自托管 REST API、Personal Access Token | Webhook、规则引擎、CLI 导入 | 后台事件、自动分类与规则处理 |

## 关键证据

### flomo

flomo 已正式提供 MCP，开放创建、更新和搜索笔记，并提供自动授权与 Token 两种连接方式。官方说明 AI 不会主动读取笔记，只有用户明确要求时才访问，并要求操作确认。

- https://help.flomoapp.com/advance/mcp
- https://help.flomoapp.com/ai/agent.html
- https://help.flomoapp.com/ai/insight.html

这说明“只开放少量高层工具”比“把整库交给 AI”更易理解、更安全。

### YNAB

YNAB 的 API 提供账户、分类、账单等财务资源的查询和写入。支持 delta request：返回 `server_knowledge`，客户端下次传入 `last_knowledge_of_server` 后只获取变化数据。

- https://api.ynab.com/
- https://api.ynab.com/v1

这个设计可以直接解决一羽跨 Android/iOS 增量同步和 AI 后台消费数据的问题。

### Actual Budget

Actual 明确说明其同步服务器并不负责完整财务查询；官方 `@actual-app/api` 会下载/同步本地预算副本，再在本地运行完整预算引擎。它同时提供 CLI，并支持自建服务器和端到端加密。

- https://actualbudget.org/docs/api/
- https://actualbudget.org/docs/api/cli/
- https://actualbudget.org/docs/getting-started/sync/

这与一羽本地会员的产品哲学最接近：手机保留本地数据，自建服务器同步，分析在用户控制的环境中完成。

### Firefly III

Firefly III 提供自托管环境、Personal Access Token、CLI 导入、交易事件 Webhook 和自动规则。规则可根据交易特征修改分类、预算、标签和描述。

- https://docs.firefly-iii.org/how-to/data-importer/advanced/cli/
- https://docs.firefly-iii.org/how-to/firefly-iii/features/rules/
- https://docs.firefly-iii.org/how-to/firefly-iii/advanced/notifications/

适合一羽第二阶段的事件驱动处理，但不应在第一版就引入复杂规则引擎。

## 推荐的一羽正式接口

### 先解决“Android 与 iOS 要做两遍”的顾虑

不建议第一步分别实现 Android `ContentProvider` 和 iOS App Group 查询接口。两端当前已经能生成高度一致的跨平台 `.penny` JSON，因此最小改动是把这一层正式化：

```text
Android ─┐
         ├─ 版本化 YiYu Data Snapshot / Changes ─ CLI / MCP / AI
iOS ─────┘
```

两端只需要各自调用现有备份 DTO/序列化代码，输出同一个平台无关契约；CLI、MCP、权限、查询和 AI 逻辑只开发一次，全部放在独立 Bridge 中。这比维护两套移动端查询 API 更符合 Actual Budget 的 local-first 做法。

作者侧第一版最小工作量：

1. 在备份根对象加入 `schema_version`、`app_version`、`generated_at`、`device_id`。
2. 固定并公开 Android/iOS 共同字段名，禁止混淆器改写 SerializedName。
3. 保证每个实体有跨平台稳定 UUID 和 `updated_at`/删除标记。
4. 数据变化后按现有 WebDAV 流程生成快照；Bridge 负责其余功能。
5. 现有 URL Scheme 继续负责写入草稿，不急于开发双端写 API。

### 第一阶段：只读 MCP

```text
ledger_status
book_list
account_list
category_list
transaction_search
cashflow_summary
```

默认不返回账户余额、备注和附件；调用者需要显式申请相应 scope。

### 第二阶段：增量数据接口

```http
GET /v1/changes?cursor=<opaque_cursor>&limit=500
```

响应：

```json
{
  "changes": [],
  "next_cursor": "opaque-value",
  "has_more": false
}
```

每个实体包含稳定 UUID、实体类型、更新时间、删除标记和平台无关数据。游标必须是服务端/应用生成的不透明值，客户端不能依赖内部时间戳实现。

### 第三阶段：草稿式写入

AI 不直接修改正式账本。先生成草稿：

```text
transaction_draft_create
transaction_draft_update
```

用户在一羽 App 中预览确认后再正式保存。现有 URL Scheme 可以作为第一版草稿入口。

### 第四阶段：事件与规则

```text
transaction.created
transaction.updated
transaction.deleted
backup.completed
```

事件只传实体 ID 和版本，不直接携带全部财务数据；消费者再凭 scope 拉取详情。

## 不建议采用

- 不应开放未鉴权的局域网 HTTP 端口。
- 不应让 AI 直接读取完整数据库文件或备份密钥。
- 不应把 WebDAV 密码当作 AI Token。
- 不应允许 AI 默认读取证件、银行卡原图、CVV 或验证码。
- 不应在没有人工确认、版本检查和幂等键时修改或删除账单。
