# 数据库迁移与回滚注意事项

MediaHub 使用 Alembic 管理数据库结构。生产环境升级前，请先停止写入并备份数据库文件及相关持久化卷。

## 升级前备份

SQLite 默认使用 WAL 模式。优先在应用停止后复制数据库文件；如果必须在线备份，使用 SQLite Online Backup API 或 `sqlite3 .backup`，不要只复制正在使用的主数据库文件而忽略 WAL。

示例（停止应用后）：

```bash
cp -a mediahub.db mediahub.db.backup
```

同时备份 Compose 中的 `mediahub_data` 和 `providers_data` 卷。数据库备份不能替代 Provider 文件备份。

## 旧数据库自动接管

首次从旧版升级时，应用会检查 ORM 表结构与现有数据库，包括字段存在性、类型语义、NULL 属性、主键、唯一约束、外键及索引。无法确认安全时会停止启动，不会自动删除或重建业务表。

类型比较基于 SQLAlchemy 类型语义，而不是直接比较方言生成的 SQL 字符串，以避免将等价的方言类型（例如部分数据库中的 VARCHAR/NVARCHAR）误判为结构漂移。字符串长度、Text 类型、数值精度/小数位，以及整数/浮点具体类型仍会参与比较。SQLite 不保存 DateTime 的时区元数据，因此在 SQLite 上不比较反射得到的 timezone 标志；其他数据库仍会比较该属性。

## 降级是破坏性操作

当前迁移链中：

- `d1e5f7a9b203` 的 downgrade 会删除 `admin_users` 表及其用户身份数据。
- `e2f6a8c0d412` 的 downgrade 会删除 `site_endpoint_checks`、`source_site_links` 和 `site_endpoints` 三张表及其检测历史、来源关联和节点数据。

因此，**不要把 Alembic downgrade 当作无损回滚**。执行降级前必须确认业务允许丢失上述数据，并验证备份可恢复。需要回退应用版本时，优先使用兼容旧版本的备份恢复方案；不要在生产库上直接尝试降级。

## 当前结构校验边界

启动接管校验覆盖字段类型与 NULL 属性、主键、唯一约束、外键及索引。它不是完整的数据库 schema diff 工具；数据库默认值、CHECK 约束、触发器、排序规则和所有方言特性尚未被逐项比较。生产环境的结构变更仍应通过迁移脚本、备份和 CI 回归测试管理。
