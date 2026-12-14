# TVBox 双运行时后台处理与单栈分发规则

## 目标语义（唯一准则）
“双栈”只存在于 MediaHub 后台的采集、标准化、校验、索引和发布构建阶段。它不是 TVBox 发起一次搜索时同时执行 JAR 和 Python。

MediaHub 维护一份 canonical source registry（逻辑资源站记录、站点配置、能力、版本、质量、启停状态）。后台为同一份逻辑资源分别维护 Java/JAR 与 Python 两种可发布实现/产物。TVBox 请求时必须按客户端运行时选择一个 profile，响应中绝不混入另一运行时的接口。

## 数据模型
- logical_source_id：逻辑站点唯一 ID，不含运行时后缀。
- runtime_artifacts：按 `jar`、`python` 分别保存入口、版本、文件摘要、能力、兼容协议版本、校验状态。
- 两种实现可以来自不同适配器，但必须映射到同一套标准能力和标准化元数据。
- 单站可以只具备一种运行时实现；不能伪造另一种产物。若目标 profile 没有已验证实现，该站不进入该 profile 的输出，并在后台标记缺失。
- 站点配置、启停、优先级、质量分和资源元数据只维护一份，不得因双栈复制出两份互相漂移的数据。

## 后台处理流水线
1. 采集/导入站点定义和适配器。
2. 解析 manifest，识别运行时实现，校验入口、能力和依赖。
3. 对 JAR、Python 实现分别执行隔离的契约测试；这是后台验证，不是用户搜索时双执行。
4. 将结果映射为统一的 source/capability schema，做站点去重、规则校验、质量评估。
5. 并行构建两个发布 profile：`java` profile 只收录已验证 JAR；`python` profile 只收录已验证 Python。
6. 原子发布版本化快照；构建失败不得覆盖上一份有效快照。

## TVBox 请求与响应
- Java TVBox 使用显式 Java profile API（例如 `/api/v1/tvbox/java/config`、`/api/v1/tvbox/java/search`），只返回 JAR 接口。
- Python TVBox 使用显式 Python profile API（例如 `/api/v1/tvbox/python/config`、`/api/v1/tvbox/python/search`），只返回 Python 接口。
- 客户端版本识别优先使用明确的 profile 路径或受控参数；不能仅凭不可靠 User-Agent 猜测。
- 不能把 JAR 地址放入 Python profile，也不能把 PY 地址放入 Java profile。
- TVBox 客户端只拿到一个 profile；不需要知道后台还存在另一个 profile。
- 缺少兼容产物时，返回明确的兼容性错误/跳过该站，不返回另一栈作为 fallback。

## 兼容性和安全
- JAR/Python 产物使用统一逻辑 ID、能力名称、字段语义和协议版本。
- 发布时对产物记录 SHA-256、版本、来源、校验时间和测试结果。
- 不把网盘账号 Token、Cookie、Admin Token 注入资源站插件或 TVBox 配置。账号授权与资源 Provider 独立。
- 发布快照不可直接执行用户提交的任意代码；插件必须管理员审核启用并隔离运行。
- 旧版本 TVBox 客户端如无法明确声明 profile，应通过独立订阅 URL 区分 Java/Python，而不是混合返回。

## 验收标准
- 同一 canonical registry 可生成 Java 与 Python 两份 profile。
- Java profile 只包含已验证的 JAR 产物；Python profile 只包含已验证的 Python 产物。
- 请求任一 profile 不会触发另一个运行时的搜索/执行。
- 单个 profile 构建失败不影响另一个 profile 的有效快照；失败 profile 保留旧快照。
- 同一逻辑站点的配置、启停、排序、质量信息在两个 profile 一致。
- 自动化测试覆盖过滤、缺少产物、空 profile、原子发布/回滚、profile 不串栈。
