# MediaHub

MediaHub 是面向个人 NAS 的影视资源采集、规范化、管理与发布中心。项目目标不是简单拼接 TVBox JSON，而是把公开影视接口、TVBox 配置和用户提供的网盘分享整理成可管理、可追踪、可分级的统一资源目录，再为兼容客户端生成稳定入口。

> 当前版本：0.9.0 · 在 0.8.2 的来源管理、可用性检测、远程配置预览、后台任务进度与日志、UC 网盘分享目录、Provider 插件搜索基础上，新增直连片库搜索与直链播放（首页一键搜片、点分集播放、失败换源）。网盘账号接入与网盘直链解析仍在后续阶段。

## Python 依赖管理

依赖声明统一维护在 `pyproject.toml`：
- 运行依赖位于 `[project].dependencies`，使用 PEP 440 兼容版本范围。
- 开发工具和测试依赖位于 `[project.optional-dependencies].dev`。
- 本地开发安装：`pip install -e ".[dev]"`。
- Docker 构建直接执行 `pip install .`，不再维护第二份依赖清单。
- GitHub Dependabot 每周检查 Python 依赖和 GitHub Actions 更新；升级通过 PR 和 CI 验证后再合并。

`requirements.txt` 与 `requirements-dev.txt` 已移除，避免多处版本声明漂移。当前采用受约束的兼容版本范围，不是逐依赖哈希锁定；若后续需要完全可复现的逐版本构建，再引入并提交统一生成的 lock 文件。

## 当前已实现

- FastAPI、SQLite WAL、健康检查和管理员令牌保护（含认证失败限流）。
- 接口来源新增、列表、详情、修改、软停用 API。
- **批量来源清单导入**：支持纯 URL、`名称,URL`、`名称|URL`，自动识别重复行、保留原始行号并报告无效内容；导入只进入候选池，不会自动抓取或执行。
- **来源可用性检测**：单源 / 批量检测，分级 L1（连通性+格式）/ L2（含搜索能力），结果写入 `source_checks`，列表返回最近检测状态。
- 中文管理页面和 Docker Compose 部署。
- 本地 JSON/YAML/XML 配置解析与预览（XML 有元素数量/嵌套深度防护）。
- TVBox 配置字段识别：sites、parses、doh、rules、lives、headers、spider、wallpaper、logo、ads。
- 支持识别 `csp_XXX` 自定义爬虫 API，不再误判为普通 URL。
- 远程配置预览 API：模拟 okhttp User-Agent，限制重定向、端口、响应大小和超时；DNS 解析结果必须全部为公网地址。
- TVBox Spider/JAR/JS/ext 不会作为配置内容直接执行；管理员明确安装的 Provider JAR/Python 只会交给独立 Provider Runner 执行。
- **处理过程展示**：批量检测转为后台任务，管理页实时展示进度条与逐条处理日志；同样日志会输出到容器日志，可用 `docker logs` 查看。
- Alembic 数据库迁移基础设施；生产环境默认关闭 `/docs`。

## 来源可用性检测

检测复用远程预览的安全边界（DNS 固定公网 IP、重定向逐跳校验、端口与大小限制），本身不引入新的出站请求逻辑。检测结果写入 `source_checks`，并更新来源的最近检测时间与状态；可达的隔离来源若隔离前为 `active` 且复检仍达到优选及 80 分门槛则恢复 `active`，否则回到候选池；失效的正式来源转为隔离待复核。

- `level=L1`：连通性 + HTTP 状态 + 响应耗时 + 配置格式识别（默认）。
- `level=L2`：在 L1 基础上追加搜索能力检测（`?wd=` 请求）。

```
# 检测单个来源
curl -X POST "http://127.0.0.1:8000/api/v1/sources/1/probe?level=L1" \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN"

# 批量检测
curl -X POST "http://127.0.0.1:8000/api/v1/sources/probe-all?level=L2" \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN"
```

返回示例：

```json
{
  "status": "ok",
  "level": "L1",
  "http_status": 200,
  "response_ms": 312,
  "message": "可访问且配置格式有效",
  "detected_format": "json",
  "detected_type": "tvbox_config",
  "site_count": 12,
  "recorded": true
}
```

## 远程配置预览

管理 API：`POST /api/v1/imports/remote-preview`

~~~bash
curl -X POST http://127.0.0.1:8000/api/v1/imports/remote-preview \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url":"http://example.com/tvbox.json"}'
~~~

请求头模拟 TVBox 常见客户端：
- User-Agent: `okhttp/3.12.1`
- Accept: `*/*`
- Connection: `keep-alive`

安全限制：
- 仅 HTTP/HTTPS，且仅允许 80/443 端口。
- 最多跟随 5 次重定向，每一跳重新校验 URL 和 DNS。
- 拒绝 DNS 解析中出现任何非公网 IP 的主机。
- 使用自定义 DNS resolver 将连接固定到已验证的公网 IP，避免连接阶段再次解析到内网。
- 连接超时 5 秒，总超时 15 秒，响应最多 1 MB。
- 不使用环境代理，不携带用户 Cookie 或认证信息。
- 远程预览只返回解析结果，不会自动创建来源或资源记录。

## 处理进度与日志

来源以 URL 清单方式管理，不再提供本地上传 ZIP 托管。批量检测等耗时操作改为后台任务执行，管理页可实时观察处理过程。

- 提交批量检测：`POST /api/v1/sources/probe-all` 立即返回 `{"task_id": "...", "status": "pending"}`（HTTP 202），不再阻塞等待全部完成。
- 查询进度：`GET /api/v1/tasks/{task_id}`，返回 `total / processed / success / failed / progress` 以及逐条处理日志 `logs`。
- 任务列表：`GET /api/v1/tasks`。
- 近期日志：`GET /api/v1/logs?limit=200`，返回服务端环形缓冲中的最近处理日志。

管理页「接口来源池」中的「检测全部来源」会显示进度条和逐条日志，「处理日志」面板可查看最近的完整处理日志。后端同时通过标准日志输出，同样的内容可在 `docker logs mediahub` 中查看，例如：

```
2026-12-14 10:30:01 INFO [mediahub.task] [probe-all 3f2a1b] 开始批量检测：等级 L1，待检 2 条（上限 50）
2026-12-14 10:30:02 INFO [mediahub.task] [probe-all 3f2a1b] 1/2 示例源 → ok (312ms) 可访问且配置格式有效
2026-12-14 10:30:03 INFO [mediahub.task] [probe-all 3f2a1b] 完成：成功 2 / 失败 0
```

> 说明：0.8.0 起移除了本地 ZIP 配置包上传与在线托管；来源统一通过 URL 或批量清单导入。任务状态与最近 300 条任务日志保存在 SQLite（最多保留 50 个任务）；重启后可查看历史结果，重启时仍在运行的任务会标记为中断失败。自动 L1 检测默认每 12 小时运行一次，可通过环境变量关闭或调整间隔。

## 自动检测与任务持久化（0.8.2）

- 默认每 12 小时执行一次 L1 轻量连通性检测；通过 `MEDIAHUB_AUTO_PROBE_ENABLED`、`MEDIAHUB_AUTO_PROBE_INTERVAL_HOURS`、`MEDIAHUB_AUTO_PROBE_LIMIT` 配置。
- L1 失败会进入隔离状态但保留复检资格；复检恢复后，原本为 `active` 且仍满足优选及 80 分门槛的来源恢复 `active`，其他普通来源回到候选池；淘汰或重复来源保持禁用。Source 状态不直接决定 HTTP 节点发布，发布仍以 SiteEndpoint 的 L2 健康状态为准。
- 任务进度与日志写入 SQLite，最多保留 50 个任务、每个任务最多 300 条日志；重启时将未完成任务标记为中断。
- `GET /api/v1/scheduler` 查看当前自动检测设置。
- 来源列表支持 `status`、`quality_tier`、`min_score` / `max_score`、`last_check_status`、`checked_after` / `checked_before` 筛选。
- `POST /api/v1/sources/bulk-action` 支持 `enable`、`quarantine`、`delete`，单次最多 500 个 ID。
- 远程配置预览成功后可直接将配置 URL 加入候选来源池；不会自动启用或发布。

## TVBox 稳定发布（0.8.2）

管理员生成快照：
`POST /api/v1/publish/snapshot`（需 `X-Admin-Token`）。

发布规则以独立站点节点池为准：仅发布 `SiteEndpoint` 中状态为 `healthy`、类型为 HTTP URL（`api_kind=url`）、已通过 L2 搜索验证（`searchable=true`）且 TVBox 类型为 0 或 1 的节点。来源的 `active` 状态、质量层级和评分用于来源管理与排序，不直接决定 HTTP 节点是否进入发布快照。生成的快照为不可变版本，后续节点状态变化不会修改已发布版本。

- `GET /p/{MEDIAHUB_PUBLISH_TOKEN}.json`：TVBox 订阅固定地址，公开读取最新快照。
- `GET /api/v1/publish/snapshots`：查看历史快照（管理员）。
- `POST /api/v1/publish/rollback/{snapshot_id}`：从历史快照创建一个新的回滚版本（管理员）。

首次使用需设置 `MEDIAHUB_PUBLISH_TOKEN`，并在后台生成第一版快照。未设置 token 或尚无快照时，订阅地址返回 404。响应包含 ETag 和发布版本头。回滚不会改写历史快照，而是新增版本。

## UC 网盘分享资源库（0.8.1）

管理后台“UC 网盘分享资源库”支持批量登记分享链接，支持每行一个 URL、名称,URL 或 名称|URL。系统会规范化分享链接、去除 query/fragment（避免把分享口令和跟踪参数存入数据库），并识别重复记录。

- 支持按名称、文件名、分享 ID 搜索；按清晰度、证据等级筛选。
- 可人工维护文件名、文件大小、清晰度、证据等级、资源状态和备注。
- 4K 证据分为未验证、文件名线索、元数据确认、播放验证。导入时即使标题包含“4K”，仍保持未验证。
- 删除操作只删除 MediaHub 中的分享记录，不会删除 UC 网盘文件。
- 当前只管理分享目录，不会自动登录 UC 账号、读取个人网盘目录或解析私有播放接口。分享链接本身不等于 TVBox 可播放地址；真实播放需官方或明确授权的 API 能力。

核心 API（均需 X-Admin-Token）：
- POST /api/v1/uc/shares/import-text：批量导入，最多 500 行。
- GET /api/v1/uc/shares：列表、搜索和筛选（q、quality、evidence、status）。
- GET /api/v1/uc/shares/summary：资源数量与已验证 4K 统计。
- PATCH /api/v1/uc/shares/{id}：更新元数据。
- DELETE /api/v1/uc/shares/{id}：删除资源库记录。

## 数据库迁移

- 数据库结构升级统一由 Alembic 执行，应用启动时运行 `alembic upgrade head`；运行时不再调用 `Base.metadata.create_all()` 或手写 `ALTER TABLE`。
- 新数据库由完整迁移链创建，包括来源质量、发布快照、任务、Provider、管理员身份和独立站点节点池。
- 旧版 MediaHub 曾使用 `create_all` 启动建表。首次升级时，程序会检查旧表、字段和索引；确认旧结构完整后才接管迁移版本，并由最新 Alembic 迁移补齐新增表/索引。
- 如果检测到无法安全接管的旧结构，程序会停止启动并报告缺失项，不会自动删除、重建或覆盖业务数据。升级前仍建议备份 `mediahub.db`。详细备份方式、破坏性降级说明及结构校验边界见 [数据库迁移与回滚注意事项](docs/database-migrations.md)。
- 当前认证失败限流保存在单进程内存中；重启会清零，不跨 worker 共享。因此生产 Compose 保持单 Uvicorn worker、单实例，不要直接增加 worker 数量。

## 飞牛 NAS Compose 直接部署

请直接使用仓库根目录最新的 compose.yaml，不要沿用旧版只有一个 mediahub 服务的 Compose 文件。新版会同时启动 API 和隔离的 Provider Runner，并自动创建持久化卷 mediahub_data、providers_data，以及内部控制网络与 Runner 专用出站网络。

在 Compose 项目目录创建 .env，至少设置：

```dotenv
MEDIAHUB_ADMIN_TOKEN=替换为openssl-rand-hex-32生成的强随机令牌
MEDIAHUB_PROVIDER_RUNNER_TOKEN=替换为另一条独立的openssl-rand-hex-32随机令牌
MEDIAHUB_PUBLISH_TOKEN=另行生成的随机订阅令牌
MEDIAHUB_BIND_ADDRESS=127.0.0.1
```

生成随机令牌：

```bash
openssl rand -hex 32
```

部署步骤：
1. 飞牛「Docker」→「项目」→「新增项目」。
2. 使用仓库最新的 compose.yaml，并在同目录创建 .env。
3. Cloudflare Tunnel / 反向代理运行在 NAS 主机时，默认回源 http://127.0.0.1:9090；若代理运行在独立容器网络中，将 MEDIAHUB_BIND_ADDRESS 设置为 NAS 固定内网 IP，并通过防火墙限制来源。
4. 启动后通过配置入口打开 /admin。Provider Runner 不发布宿主机端口，只能通过 Compose 内部网络访问。

数据库和业务数据保存在 mediahub_data；插件文件保存在独立 providers_data。两个卷都必须备份，升级时不要删除。旧版 /data/providers 会在首次启动时复制到新卷，旧副本暂时保留。

## SQLite 单机运行边界

当前推荐单个 MediaHub 容器、单个 Uvicorn worker、单个 SQLite 数据库文件。SQLite WAL 允许读写并行，但仍只有一个写入者；连接级 busy_timeout=5000 用于缓和短暂写锁竞争，批量检测结束后会尝试执行 WAL checkpoint。它们不能把 SQLite 变成多写入者数据库。

- 批量来源检测按来源串行执行，单次上限由 MEDIAHUB_AUTO_PROBE_LIMIT 控制（默认 200）。
- Provider 搜索并发上限为 5；不要通过增加 Uvicorn worker 或启动多个副本来扩展 SQLite 写入能力。
- 若持续出现 database is locked、管理操作写入超时，或单次写事务等待明显超过 5 秒，应先降低后台任务频率/批次，再评估迁移 PostgreSQL；不要在多个容器间共享 SQLite 文件。

## Provider Runner 隔离执行（0.9.1）

仓库的 `compose.yaml` 现在会同时启动 MediaHub API 和独立的 `provider-runner`：

- 主应用 UID 10001；Runner UID 10002。Runner 不挂载 `mediahub_data`，只以只读方式挂载独立的 `providers_data`。
- Runner 没有宿主机端口映射，只在 Compose 私有控制网络提供内部执行 API；API 使用独立的 `MEDIAHUB_PROVIDER_RUNNER_TOKEN` 认证。
- Runner 的只读根文件系统、临时 `/tmp`、默认 Docker seccomp、cap-drop ALL、no-new-privileges、768 MiB 内存、1 CPU、64 PID 上限，与子进程 CPU/文件大小/文件描述符限制共同生效。
- 单次插件运行最多 60 秒；stdout 2 MiB、stderr 64 KiB；超时或超限会杀死整个进程组。Runner 同时最多执行 2 个 Provider。
- Provider Runner 不再直接接入公网 bridge：它只连接内部 `provider-egress` 网络和内部控制网络；独立的 `provider-egress-gateway` 同时连接内部网络与公网 uplink，作为唯一出站通道。主应用不接入 Provider 出站网络。
- Runner 子进程的 HTTP/HTTPS 代理环境变量和 Java 代理参数均指向网关；即使 Provider 忽略代理设置，也没有直连公网的网络路由。网关只允许白名单域名的 HTTP/80 与 HTTPS CONNECT/443，不转发 UDP。
- 在 `.env` 中配置 `PROVIDER_EGRESS_ALLOWED_DOMAINS`，使用逗号分隔的精确域名或 `*.example.com` 子域名规则。**留空时默认拒绝所有 Provider 外网请求**。建议只添加已审查 Provider 实际需要访问的域名，不要使用过宽的通配符。
- 网关自行解析目标域名，若 DNS 返回结果中包含任何非公网 IP（包括私网、回环、链路本地或保留地址）即拒绝整个请求；连接时使用已校验的 IP 地址，避免 DNS rebinding。IP 字面量、非 80/443 端口和未列入白名单的域名均被拒绝。
- 网关自身仍有公网 uplink，因此它是一个受域名规则约束的出站边界，而不是对宿主机/容器内核漏洞的绝对沙箱。继续只启用可信 Provider，并建议在 NAS/路由器防火墙上限制网关的出站范围。
- Runner 容器仍能读取 `providers_data` 卷中的所有 Provider 文件（只读），并非每个插件一个独立容器/UID；它是明显强于主进程内执行的容器隔离边界，但不应视为抵御宿主机内核漏洞的绝对沙箱。

首次升级时，主应用会把旧 `/data/providers` 内容复制到独立 `providers_data` 卷，并保留旧文件作为回滚副本。不要手动删除旧目录，直到确认新 Runner 正常验证并运行原有 Provider。

在 `.env` 中新增独立随机密钥：

```bash
openssl rand -hex 32
```

将生成值写入 `MEDIAHUB_PROVIDER_RUNNER_TOKEN`。它必须与管理员令牌不同。**请使用仓库最新的 `compose.yaml`，不要继续使用旧的单容器 Compose 示例。**

### 反向代理与认证限流

- 默认只使用 TCP 连接对端地址作为认证失败限流键，不信任客户端自行提交的 `X-Forwarded-For`。
- 只有在明确配置 `MEDIAHUB_TRUSTED_PROXIES`（逗号分隔的 IP/CIDR）后，才会从可信代理转发链中识别真实客户端地址。
- 配置时只填写实际连接到 MediaHub 的代理地址/网段；不要把整个局域网或公网网段无差别设为可信代理。
- 若不配置，所有经同一个反向代理进入的请求会共享代理端 IP 限流键。这是安全默认值，不应通过信任任意 XFF 来规避。

### 发布令牌的使用边界

- `MEDIAHUB_PUBLISH_TOKEN` 必须与 `MEDIAHUB_ADMIN_TOKEN` 使用不同的随机值；发布令牌只用于公开订阅和已启用 Provider 产物下载，不具备管理 API 权限。
- 当前订阅 URL 将发布令牌放在路径中（`/p/{token}.json`），因此可能出现在反向代理/隧道访问日志、浏览器历史和客户端配置中。不要把订阅地址公开贴到不可信位置。MediaHub 容器默认关闭 Uvicorn 原始访问日志，避免本地应用日志直接记录完整订阅路径；Cloudflare、反向代理和客户端仍可能记录 URL，相关日志应单独配置脱敏。
- Provider profile 的产物下载也使用同一发布令牌；持有发布令牌即可下载当前已启用且已验证的产物。
- 当前发布令牌通过环境变量配置，不提供在线宽限轮换。需要轮换时，更新 `MEDIAHUB_PUBLISH_TOKEN` 并重启服务；旧订阅地址立即失效。若要面向不可信用户公开分发，应先增加短时签名下载地址和访问日志脱敏。

## 安全边界与后续加固

- 管理员令牌首次由 `MEDIAHUB_ADMIN_TOKEN` 引导；首次在线轮换后，数据库只保存 SHA-256 哈希，当前令牌优先于环境变量。轮换 API 可设置 0–300 秒旧令牌宽限期（默认 60 秒），新令牌只在响应中显示一次。请安全保存新令牌；丢失后需通过数据库恢复流程处理。
- 管理操作审计日志记录管理 API 路径、方法、HTTP 状态、客户端 IP、User-Agent 和认证结果，不记录令牌、请求头、请求体或 URL 查询参数。日志通过管理员 API 读取；当前不提供 Web UI 删除/修改审计记录。
- **Provider 执行边界：** JAR/Python Provider 已移入独立 Runner 容器，具体边界和仍存在的出站网络限制见上方「Provider Runner 隔离执行」。只启用自己审查并信任的产物。

## 参考项目与演进方向

MediaHub 借鉴成熟项目的能力边界，而不是直接复制其运行代码或把不可信扩展搬进 NAS：

- [tvbox-agg](https://github.com/thevip001/tvbox-agg)：学习 TVBox 配置拆解、分类聚合、内容指纹去重、分层体检和剔除报告。
- [tvbox-api-backup](https://github.com/lubin776/tvbox-api-backup)：学习多上游清单、定时采集、结果摘要和可重复的自动化流水线。
- [myTV / IPTV-API](https://github.com/LuckyLearning/myTV)：学习直播源测速、IPv4/IPv6 过滤、分辨率/响应质量评价与 M3U/TXT 输出。
- [AList-TvBox](https://github.com/power721/alist-tvbox)：学习多网盘分享资源管理、订阅白名单/黑名单、配置组合和资源有效性维护。
- [masqueradarr](https://github.com/TheBinaryNinja/masqueradarr)：只借鉴多来源适配器、统一目录、可观测性和导出模型；MediaHub 当前不引入其登录会话捕获、视频代理或大规模 MongoDB/Rust 运行栈。

### 分阶段路线

1. **来源采集**：手动清单批量导入 → 可信上游清单订阅 → 多仓配置递归发现；每条记录保留发现来源和采集时间。
2. **标准化与质量**：按站点类型提取字段、规范化 URL、内容指纹去重；区分“可连接”“格式有效”“实际可搜索/可播放”，不把一次超时当作永久失效。
3. **直播资源**：单独建立直播源与频道模型，支持 M3U/TXT 解析、协议/频道去重、抽样检测、IPv4/IPv6 能力标记和测速历史。
4. **网盘资源**：先建立分享链接、平台、提取码加密存储、有效性状态和来源追踪；具体平台解析器采用可插拔适配器，遵守平台授权与访问限制。
5. **配置组合与发布**：按白名单/黑名单、分类、优先级组合用户自己的配置，输出稳定 URL，保留发布快照和回滚能力。

### 设计原则

- 不承诺“全网自动发现”；采集范围由用户提供的上游清单和可访问的公开配置决定。
- 探活采用分层结果：网络可达不等于站点内容有效，更不等于媒体能播放。
- 失败分级并保留历史；网络环境不支持 IPv6、临时限流、远端 5xx 等不确定结果不直接永久删除。
- 远程内容视为不可信数据；TVBox 配置中的 Spider/JAR/JS/ext 不会自动执行，只有管理员明确安装并启用的 Provider 才进入独立 Runner。
- 网盘令牌、提取码等敏感信息加密保存；输出链接支持独立访问令牌和撤销。
- 先完善 SQLite 单机架构和迁移，再考虑 PostgreSQL/任务队列；不为了追求“微服务”增加飞牛 NAS 部署复杂度。

## 管理 API

所有管理接口需要请求头 `X-Admin-Token`。旧版 `MEDIAHUB_ADMIN_TOKEN` 继续作为完整管理员凭据；也可由管理员创建独立用户令牌，实现按角色授权。

- `GET /api/v1/sources`：来源列表（含 `last_check_status` 最近检测状态）
- `POST /api/v1/sources`：新增来源
- `POST /api/v1/sources/import-text`：批量导入来源清单（最多 500 条，512 KB）
- `POST /api/v1/sources/{id}/probe?level=L1|L2`：检测单个来源的可用性并记录
- `POST /api/v1/sources/probe-all?level=L1|L2`：提交批量检测后台任务（返回 `task_id`）
- `POST /api/v1/imports/preview`：本地配置内容预览
- `POST /api/v1/imports/remote-preview`：远程配置读取与预览
- `POST /api/v1/uc/shares/import-text`：批量导入 UC 分享（最多 500 行）
- `GET /api/v1/uc/shares`：UC 分享列表/搜索/筛选
- `GET /api/v1/uc/shares/summary`：UC 分享资源统计
- `PATCH /api/v1/uc/shares/{id}`：更新 UC 分享元数据
- `DELETE /api/v1/uc/shares/{id}`：删除 UC 分享目录记录
- `GET /api/v1/tasks`：处理任务列表
- `GET /api/v1/tasks/{task_id}`：任务进度与逐条处理日志
- `GET /api/v1/logs?limit=200`：近期服务端处理日志
- `POST /api/v1/admin/security/token/rotate`：在线轮换管理员令牌（可传 `grace_seconds`，0–300）
- `GET /api/v1/admin/security/audit?limit=100`：查询管理员操作审计日志（最多 500 条）
- `GET /api/v1/admin/users`：管理员查看独立 API 用户
- `POST /api/v1/admin/users`：创建用户（`username`、`role`），创建响应中的 `api_token` 只显示一次
- `PATCH /api/v1/admin/users/{id}/role`：调整用户角色
- `POST /api/v1/admin/users/{id}/token/rotate`：立即轮换用户令牌，旧令牌失效
- `POST /api/v1/admin/users/{id}/revoke`：立即停用用户
- `POST /api/v1/admin/users/{id}/activate`：恢复已停用用户
- 系统不允许降级或停用最后一个启用的独立管理员账号
- 角色：`admin`（全部权限）、`operator`（来源/站点/导入/任务/UC 资源运维）、`publisher`（只读 + 发布/回滚）、`viewer`（只读）
- 用户令牌只以 SHA-256 哈希形式存储；至少保留一个启用的管理员账号。
- `GET /health/live`：进程存活检查
- `GET /health/ready`：数据库就绪检查

## 重要边界

- 只处理公开、可访问且允许使用的来源，不承诺全网穷尽。
- 不绕过付费、登录、访问控制、DRM 或平台限制。
- 第三方 Spider/JAR/JS 不会默认下载或执行。
- 远程配置内容属于不可信输入；预览不等于接口可用性验证。
- 媒体播放优先使用来源平台授权提供的直连能力，不把媒体流转发到 NAS 或 Cloudflare。


## Source 生命周期与质量分层

Source 的业务状态、启用开关和质量层级是三个独立维度，不应互相替代：

| 维度 | 值 | 含义 |
|---|---|---|
| `status` | `candidate` | 新导入或复检恢复后的候选来源，尚未人工提升 |
| `status` | `active` | 人工确认的正式来源；提升必须先达到“优选”且评分不少于 80 |
| `status` | `quarantined` | 检测失败、重复或淘汰后的隔离状态；普通暂时故障仍可保留启用开关以便复检 |
| `status` | `disabled` | 人工停用，`enabled=false` |
| `enabled` | `true/false` | 是否参与来源采集/调度；与状态字段分开保存 |
| `quality_tier` | 优选/观察/待复检/淘汰/重复 | 检测评分分类，不等同于正式发布状态 |

状态转换原则：导入进入 `candidate`；L1 暂时失败进入 `quarantined` 并保留复检资格；后续检测恢复时：若隔离前为 `active` 且复检后仍为“优选”并且评分不少于 80，则自动恢复 `active`；其他普通来源恢复为 `candidate`，仍需人工提升；淘汰/重复来源隔离并停用。人工设置为 `disabled` 的来源不会因探测失败而被自动重新启用。人工从候选状态提升必须满足优选且评分不少于 80。HTTP 订阅发布另以 SiteEndpoint 的健康状态和 L2 结果为准，不由 Source 评分直接决定。

## 站点质量分层（0.6.0）

来源不会因为被发现或导入就进入电视端输出。每条来源先进入候选池，完成检测后根据可观测数据评分：

- 可用性 25 分、格式识别 15 分、站点数量 25 分、响应速度 15 分、L2 搜索能力 20 分。
- 80 分及以上且 L2 搜索成功、站点数不少于 5：优选池。
- 60–79 分：观察；35–59 分：待复检；低于 35 分或检测失败：淘汰/隔离。
- 未执行 L2 的来源不会进入优选池；质量评分不会自动把来源发布为正式来源。
- Source 的 `active` 状态仍需管理员审核；但 HTTP TVBox 快照独立按 SiteEndpoint 的健康状态、L2 搜索结果和节点类型筛选。重复来源按内容指纹识别并隔离。
- 分数是当前探测数据的阶段性评价，不代表实际播放成功率；正式输出前仍需人工抽测播放。


### 配置内容指纹去重（0.7.0）

- TVBox 配置按站点 API、类型和 ext 依赖生成稳定指纹，忽略站点显示名称和列表顺序。
- 指纹相同的配置标记为“重复”，保留最早登记的来源作为主记录，重复项隔离且不进入正式输出。
- 不使用单纯域名相同作为重复依据，避免误伤同一主机上不同路径的独立 API。


## 直连片库搜索与播放（日常自用主入口）

- 首页默认「直连片库搜索」，对已采集的直连 CMS/XML 源聚合搜索，结果直接带可播放地址，点分集即可播放、失败自动换源；「资源站插件搜索」作为第二个页签保留。
- 直连源包括 `cms_xml` / `cms_json` 单站来源，以及 `tvbox_config` 清单内的直连站点（`type` 0/1、`api` 为 URL）。Spider/JAR 站点因需执行第三方代码，不参与直连搜索。
- 搜索 API：`GET /api/v1/catalog/search?keyword=片名&page=1&media_type=all|movie|tv`；可搜站点清单：`GET /api/v1/catalog/sites`。
- 搜索结果解析 JSON（`vod_play_url`）与 XML（`dl/dd`），把 `集名$地址#集名$地址` 解析为分集直链；同名同类型结果合并（缺失年份自动归并到有年份的条目），多源命中列在同一影片下便于换源。
- 所有外发请求走统一的 SSRF 边界（DNS 固定、逐跳重定向校验、端口白名单、大小与超时限制），单站失败隔离不影响其它站点。
- 播放地址直链不经过 NAS 转发，前端直接播放；m3u8 使用 hls.js，mp4 使用原生播放器，失效自动尝试备用源。

## 影视片名搜索与 Provider 插件

- 首页即片名搜索：`/`（`/search` 为同一页面别名）；Provider 管理页面：`/providers`；系统信息：`/api/v1/system`。
- 管理员先在“接口来源”登记逻辑资源站，将来源状态设为 `active`，再上传对应的 JAR 或 Python 产物。
- 上传产物默认未验证、未启用；必须通过 JSONL 协议验证后，管理员才能启用。同一逻辑资源站、同一运行时只允许一个版本处于启用状态。
- 搜索 API：`GET /api/v1/search?keyword=片名&runtime=python|jar&page=1&media_type=all|movie|tv`；详情/剧集 API：`GET /api/v1/detail?source_id=来源ID&detail_id=站点条目ID&runtime=python|jar`。
- 每次搜索只调用请求指定的运行时，不跨栈 fallback；最多 32 个站点、每站最多 200 条、单站超时隔离、并发上限 5。
- 同名、同年份、同媒体类型的结果合并为一条影片记录，同时保留各资源站 detail_id 和网盘资源定位信息。
- Provider 文件保存在独立持久化目录 `/providers/{source_id}/{runtime}/{version}/`，上传限制 50 MiB；JAR 使用 Java 21，进程堆内存限制 128 MiB。
- 当前已实现搜索、资源结果展示和 Provider 详情/剧集查询。Provider 插件返回的是网盘分享链接，网盘官方授权与真实播放地址解析仍是后续阶段；直连源的直链播放见上文「直连片库搜索与播放」。


### Java / Python 独立发布配置（节点池升级）

TVBox 的 HTTP CMS 节点订阅与 Provider 插件运行时配置分开发布，避免把 JAR/Python 插件误当成普通 CMS API：

- TVBox HTTP CMS 节点：`GET /p/{MEDIAHUB_PUBLISH_TOKEN}.json`，只包含 `SiteEndpoint` 节点池中 L2 验证为 `healthy`、`searchable=true` 的 JSON/XML HTTP 节点（类型 0/1）。
- Java Provider profile：`GET /p/{MEDIAHUB_PUBLISH_TOKEN}/jar.json`。
- Python Provider profile：`GET /p/{MEDIAHUB_PUBLISH_TOKEN}/python.json`。
- Profile 只列出指定 runtime 中已验证、已启用、来源 active 的产物；不会从另一种 runtime 补位。
- Profile 中的 `artifact_url` 指向受同一发布 token 保护的产物下载接口。服务端下载前再次校验来源状态、产物启用/验证状态、协议版本、文件路径和 SHA-256。
- 搜索调用仍使用显式 runtime：`GET /api/v1/search?keyword=片名&runtime=jar` 或 `runtime=python`；详情接口同样必须指定 runtime。
- 上传产物不会自动启用。必须先通过 Provider 协议验证，再由管理员主动启用。

安全提示：JAR/Python 是可执行代码。它们由独立 `provider-runner` 容器执行，不与主应用共享数据库卷；Runner 使用 UID 10002、只读 Provider 卷、只读根文件系统、默认 seccomp、丢弃全部 capabilities、no-new-privileges、CPU/内存/PID 限额、进程级资源限制、超时和输出上限。Runner 没有 Docker Socket、宿主机目录或主数据库挂载。