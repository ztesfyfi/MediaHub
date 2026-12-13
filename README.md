# MediaHub

MediaHub 是面向个人 NAS 的影视资源采集、规范化、管理与发布中心。项目目标不是简单拼接 TVBox JSON，而是把公开影视接口、TVBox 配置和用户提供的网盘分享整理成可管理、可追踪、可分级的统一资源目录，再为兼容客户端生成稳定入口。

> 当前版本：0.7.0 · 来源管理、可用性检测、远程配置预览、本地 ZIP 配置包托管已实现。网盘解析、作品匹配、播放调度、统一影视 API 和完整用户权限仍在后续阶段开发中。

## 当前已实现

- FastAPI、SQLite WAL、健康检查和管理员令牌保护（含认证失败限流）。
- 接口来源新增、列表、详情、修改、软停用 API。\n- **批量来源清单导入**：支持纯 URL、`名称,URL`、`名称|URL`，自动识别重复行、保留原始行号并报告无效内容；导入只进入候选池，不会自动抓取或执行。
- **来源可用性检测**：单源 / 批量检测，分级 L1（连通性+格式）/ L2（含搜索能力），结果写入 `source_checks`，列表返回最近检测状态。
- 中文管理页面和 Docker Compose 部署。
- 本地 JSON/YAML/XML 配置解析与预览（XML 有元素数量/嵌套深度防护）。
- TVBox 配置字段识别：sites、parses、doh、rules、lives、headers、spider、wallpaper、logo、ads。
- 支持识别 `csp_XXX` 自定义爬虫 API，不再误判为普通 URL。
- 远程配置预览 API：模拟 okhttp User-Agent，限制重定向、端口、响应大小和超时；DNS 解析结果必须全部为公网地址。
- Spider/JAR/JS/ext 不会在 NAS 服务端执行。
- 本地 ZIP 配置包上传、目录结构保留、主配置识别、在线发布和版本回滚。
- ZIP 内相对路径会在发布时转换为 MediaHub 在线资源地址；原始文件保留在 NAS 数据目录。
- Alembic 数据库迁移基础设施；生产环境默认关闭 `/docs`。

## 来源可用性检测

检测复用远程预览的安全边界（DNS 固定公网 IP、重定向逐跳校验、端口与大小限制），本身不引入新的出站请求逻辑。检测结果写入 `source_checks`，并更新来源的最近检测时间与状态；可达的隔离来源自动回到候选池，失效的正式来源转为隔离待复核（不会自动启用为正式）。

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

## 本地 ZIP 配置包转在线（Full 模式）

管理页面「本地 ZIP 配置包转在线」默认按 Full 完整包方式处理 ZIP：保留原始目录结构和所有可读取文件，不只抽取某一个 `api.json`。压缩包最大 100 MB，解压后最大 250 MB、最多 2000 个文件、单文件最大 30 MB。

支持两类入口：

- **TVBox 单仓配置**：包含 `sites` 数组的 JSON。
- **多仓入口清单**：包含 `urls` 数组、并引用本地 `clan://localhost/...` 或 `file://localhost/...` 仓库的 JSON/TXT，例如 `xvsc.json`、`zcdvs.txt`。

Full 模式发布多仓清单时，会把包内的本地仓库地址转换为 MediaHub 的版本化 HTTPS 资源地址；清单中的外部 HTTP/HTTPS 仓库地址保持原样。每个仓库的 `api.json`、JAR、JS、ext、图片、直播列表等文件按原目录托管，仓库配置中的相对路径仍按原目录结构解析。

1. 上传 ZIP，等待文件扫描。
2. 优先选择标记为「完整多仓入口」的配置；如果只想发布单仓，再选择对应的 `api.json`。
3. 点击「发布为在线配置」，把生成的 `/tvbox/{配置包ID}/config.json` 地址填入 TVBox。
4. 更新时填写已有配置包 ID。每个版本独立保存，配套资源 URL 固定到对应版本，可回滚历史版本。

如果 ZIP 内个别文件损坏，系统会跳过该文件并在管理页列出路径，不会因此丢弃其他可读取文件。引用缺失文件的仓库资源会返回 404，需要补齐文件或修复配置。Spider/JAR/JS/PHP 等文件只作为静态资源托管，MediaHub 不会执行它们。

建议通过 Cloudflare Tunnel 使用 HTTPS 域名，并在 `.env` 设置 `MEDIAHUB_PUBLIC_BASE_URL=https://你的配置域名`，确保生成的配置和配套资源链接可以从 TVBox 客户端访问。
## 飞牛 NAS Compose 直接部署（无需上传文件）

MediaHub 已配置 GitHub Actions 自动构建并发布 Docker 镜像到 GHCR。飞牛 NAS 直接使用下面的 Compose 配置拉取镜像，不需要下载 ZIP、上传项目文件、解压或在 NAS 本地构建。

```yaml
services:
  mediahub:
    image: ghcr.io/ztesfyfi/mediahub:latest
    container_name: mediahub
    restart: unless-stopped
    environment:
      MEDIAHUB_APP_NAME: MediaHub
      MEDIAHUB_ENVIRONMENT: production
      MEDIAHUB_DATABASE_URL: sqlite:////data/mediahub.db
      MEDIAHUB_ADMIN_TOKEN: ${MEDIAHUB_ADMIN_TOKEN:-please-change-this-admin-token}
      MEDIAHUB_PACKAGE_STORAGE_DIR: /data/packages
      MEDIAHUB_PUBLIC_BASE_URL: ${MEDIAHUB_PUBLIC_BASE_URL:-}
      MEDIAHUB_LOG_LEVEL: INFO
    ports:
      - "9090:8000"
    volumes:
      - mediahub_data:/data
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)"
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
    security_opt:
      - no-new-privileges:true

volumes:
  mediahub_data:
```

部署步骤：
1. 飞牛「Docker」→「项目」→「新增项目」。
2. 项目名称填写 `mediahub`，直接粘贴上面的 Compose 配置。
3. 建议将 `MEDIAHUB_ADMIN_TOKEN` 改成至少 32 位随机密码；如已配置 HTTPS 访问域名，将 `MEDIAHUB_PUBLIC_BASE_URL` 设置为完整的 `https://域名`。
4. 创建并启动，等待镜像自动拉取完成。
5. 管理页面：`http://飞牛NAS的IP:9090/admin`。

数据保存在 Docker 命名卷 `mediahub_data` 中，重建或升级容器时不要删除该卷。

**首次公开拉取说明：** GitHub 仓库目前为私有仓库，GHCR 镜像需要在首次发布后将 package `mediahub` 的可见性设为 Public，飞牛才能免登录拉取。镜像发布完成并公开后，后续部署只需粘贴 Compose。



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
- 远程内容视为不可信数据；Spider/JAR/JS/ext 默认静态托管，不在 NAS 后端执行。
- 网盘令牌、提取码等敏感信息加密保存；输出链接支持独立访问令牌和撤销。
- 先完善 SQLite 单机架构和迁移，再考虑 PostgreSQL/任务队列；不为了追求“微服务”增加飞牛 NAS 部署复杂度。

## 管理 API

所有管理接口需要请求头 `X-Admin-Token`。

- `GET /api/v1/sources`：来源列表（含 `last_check_status` 最近检测状态）
- `POST /api/v1/sources`：新增来源\n- `POST /api/v1/sources/import-text`：批量导入来源清单（最多 500 条，512 KB）
- `POST /api/v1/sources/{id}/probe?level=L1|L2`：检测单个来源的可用性并记录
- `POST /api/v1/sources/probe-all?level=L1|L2`：批量检测已启用来源
- `POST /api/v1/imports/preview`：本地配置内容预览
- `POST /api/v1/imports/remote-preview`：远程配置读取与预览
- `POST /api/v1/packages/upload`：上传 ZIP 配置包（multipart/form-data）
- `GET /api/v1/packages`：管理端配置包与版本列表
- `POST /api/v1/packages/{id}/publish`：发布指定版本和主配置
- `POST /api/v1/packages/{id}/rollback/{version}`：回滚历史版本
- `GET /tvbox/{id}/config.json`：TVBox 在线配置（公开只读）
- `GET /tvbox/{id}/v/{version}/files/{path}`：配置包配套文件（公开只读，按版本固定）
- `GET /health/live`：进程存活检查
- `GET /health/ready`：数据库就绪检查

## 重要边界

- 只处理公开、可访问且允许使用的来源，不承诺全网穷尽。
- 不绕过付费、登录、访问控制、DRM 或平台限制。
- 第三方 Spider/JAR/JS 不会默认下载或执行。
- 远程配置内容属于不可信输入；预览不等于接口可用性验证。
- 媒体播放优先使用来源平台授权提供的直连能力，不把媒体流转发到 NAS 或 Cloudflare。


## 站点质量分层（0.6.0）

来源不会因为被发现或导入就进入电视端输出。每条来源先进入候选池，完成检测后根据可观测数据评分：

- 可用性 25 分、格式识别 15 分、站点数量 25 分、响应速度 15 分、L2 搜索能力 20 分。
- 80 分及以上且 L2 搜索成功、站点数不少于 5：优选池。
- 60–79 分：观察；35–59 分：待复检；低于 35 分或检测失败：淘汰/隔离。
- 未执行 L2 的来源不会进入优选池；质量评分不会自动把来源发布为正式来源。
- 正式输出仍由管理员审核后手动设为 active。重复源字段预留，后续按内容指纹识别镜像和同源站点。
- 分数是当前探测数据的阶段性评价，不代表实际播放成功率；正式输出前仍需人工抽测播放。


### 配置内容指纹去重（0.7.0）

- TVBox 配置按站点 API、类型和 ext 依赖生成稳定指纹，忽略站点显示名称和列表顺序。
- 指纹相同的配置标记为“重复”，保留最早登记的来源作为主记录，重复项隔离且不进入正式输出。
- 不使用单纯域名相同作为重复依据，避免误伤同一主机上不同路径的独立 API。
