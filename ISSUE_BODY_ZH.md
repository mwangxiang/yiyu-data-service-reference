# [RFC] 跨平台完整数据服务：CRUD API、JSON CLI、MCP 与自动记账

你好，感谢长期维护一羽记账。

我们是一羽本地会员用户，同时使用 Android 和 iOS，并希望把个人账务数据接入自己的 CLI、MCP 和后台自动化。经过实际验证，只读导出或解析备份只能解决“AI 看数据”，不能安全解决修改真实账本、自动记账和双端同步。

我们希望贡献一套由一羽正式定义的完整数据服务：

```text
Android 本地数据库 ←→ YiYu Data Service ←→ iOS 本地数据库
                              ↑
                    typed SDK / CLI / MCP
```

手机继续离线优先；Data Service 负责完整 CRUD、增量同步、幂等、冲突、权限和审计。CLI/MCP 不直接读取手机数据库，也不修改备份文件。

同一套协议可以对应现有两个会员档位：

- 本地会员连接自己部署的 Data Service；
- 云同步会员连接一羽官方托管的同一服务。

这样 Android/iOS 只需各实现一个同步适配器，OpenAPI、服务端、SDK、CLI、MCP 和自动记账逻辑只开发一次。

## 第一阶段建议能力

- 读取账本、账户、分类、标签和交易；
- 交易查询、新增、字段级修改、软删除和恢复；
- `Idempotency-Key` 防止自动记账重复；
- `revision` / `expected_revision` 防止旧修改覆盖手机新数据；
- tombstone 与单调 change cursor 支持离线双端增量同步；
- 每个设备、CLI、AI 使用独立可撤销 PAT 和细粒度 scope；
- CLI 稳定 JSON/JSONL 输出；
- MCP 默认读取和创建草稿，用户可单独授权可信来源自动入账；
- WebDAV 继续用于完整备份和灾难恢复。

自动记账建议先进入候选/草稿：

```text
通知、短信、截图或自然语言
        ↓ external_event_id + 内容哈希
结构化候选 → 判重、账户和分类校验
        ↓
草稿确认 或 命中用户策略后自动入账
        ↓
revision + change cursor → Android / iOS 同步
```

自动化 Token 默认只能创建交易，不能删除、改余额或批量改历史。低置信度、超限、未知账户和疑似重复必须转入草稿。

## 我们已经完成的公开参考附件

附件不是只有方案文字，包含：

- OpenAPI 3.1、JSON Schema、scope 和错误码注册表；
- 全虚假 golden fixtures 与契约验证；
- 可自托管 FastAPI/SQLite Data Service alpha；
- PAT、交易 CRUD、幂等、revision、tombstone、change feed 和审计；
- typed Python client、JSON CLI 和 MCP；
- Android Kotlin 与 iOS Swift outbox/inbox 同步适配参考；
- Docker、测试、MIT 许可和 SHA-256 文件清单。

参考服务上的 CLI 交易 CRUD，以及 MCP 草稿 → 预览 → 服务端确认令牌 → 提交 → 正式交易回读均已做跨层端到端测试。当前实现尚未进入正式 Android/iOS repository，因此不会把“写入参考 SQLite”表述成“已经写入一羽 App”；附件同时给出了真实 App 读写的硬验收标准。

所有示例均为虚假数据；附件不含真实账本、凭据、服务器信息、APK、私有源码或备份安全实现细节。

我们愿意承担后续主要开发，而不是把需求交给你的排期。希望你帮助确认领域语义、开放可贡献的 Android/iOS 私有仓库或协作分支，并负责最终审核、签名和发布。

建议按小 PR 进行：

1. OpenAPI、Schema、错误码和 Android/iOS golden tests；
2. Data Service 核心 CRUD、幂等、revision、审计和 change feed；
3. typed SDK + JSON CLI + MCP；
4. Android feature-flag 同步适配器；
5. iOS feature-flag 同步适配器；
6. 草稿、确认和自动入账策略；
7. 迁移、shadow 对账和正式发布。

## 希望先确认

1. 是否认同长期目标应是完整 CRUD 数据服务，而不只是只读导出？
2. 本地会员自建服务和官方云同步是否可以复用同一 API/同步协议？
3. Android/iOS 是否有可供我们贡献的私有仓库、临时分支或代码包？
4. 是否接受先提交“协议 + golden tests”，再并行做服务端和两个移动端适配器？
5. 是否愿意由我们完成代码，你负责最终审核、签名和发布？

公开 Issue 只讨论公开协议与协作方式；现有备份实现、安全细节和任何真实用户数据不会放进公开讨论。
