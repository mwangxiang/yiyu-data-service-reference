# 给一羽作者的交付快报

这份附件不是单纯的功能建议，而是一套经过验证的公开参考实现，目标是让一羽具备类似 aTimeLogger 的正式数据能力：Android、iOS、CLI、MCP 和自动化共用同一个可自托管/可官方托管的数据服务。

已交付：

- 42 个 OpenAPI operation；
- 5 份 JSON Schema；
- 12 个全虚假 golden fixture；
- FastAPI/SQLite Data Service alpha；
- PAT/scope、完整交易 CRUD、幂等、revision、软删除/恢复、change feed、审计；
- typed Python client；
- 稳定 JSON/JSONL CLI；
- MCP 草稿、预览、确认与提交；
- Android Kotlin / iOS Swift outbox-inbox 同步适配参考；
- Docker、MIT 许可、测试与 SHA-256 清单。

验证：

- Contract：11 项测试通过；
- Server：16 项测试通过；
- Client/CLI/MCP：19 项测试通过；
- Android/iOS 协议对齐：6 项测试通过；
- 连同临时只读 Bridge，共 60 项测试通过；
- 真实本地 HTTP 联调：创建 → 修改 → 删除 → 恢复，revision 1 → 4；
- 真实参考服务联调：MCP 创建草稿 → 预览 → 服务端确认令牌 → 提交 → 读取正式交易；
- 相同幂等键重放没有生成重复账单；
- 公开附件敏感扫描和逐文件哈希核验通过。

我们愿意继续承担协议、服务端、CLI/MCP 以及 Android/iOS 适配开发。希望作者帮助确认领域语义、开放可贡献的私有仓库/协作分支，并负责最终审核、签名和发布。

当前附件不含任何真实账本、用户凭据、APK、私有源码或备份安全实现细节。

当前成果仍是 reference alpha：它已经完整读写参考 Data Service，但尚未进入正式 Android/iOS repository，因此不会宣称已经能修改用户手机中现有的一羽账本。真实完成标准见 `REAL_APP_READ_WRITE_ACCEPTANCE_ZH.md`。
