# MediaHub

MediaHub 是面向个人 NAS 的影视资源采集、规范化、管理与发布中心。项目目标不是简单拼接 TVBox JSON，而是把公开影视接口、TVBox 配置和用户提供的网盘分享整理成可管理、可追踪、可分级的统一资源目录，再为兼容客户端生成稳定入口。

> 当前版本：Phase 2 · 来源管理、远程配置预览、本地 ZIP 配置包托管开发中。网盘解析、自动发现、播放调度、统一影视 API 和完整用户权限仍在后续阶段开发中。

## 当前已实现

- FastAPI、SQLite WAL、健康检查和管理员令牌保护。
- 接口来源新增、列表、详情、修改、软停用 API。
- 中文管理页面和 Docker Compose 部署。
- 本地 JSON/YAML/XML 配置解析与预览。
- TVBox 配置字段识别：sites、parses、doh、rules、lives、headers、spider、wallpaper、logo、ads。
- 支持识别 `csp_XXX` 自定义爬虫 API，不再误判为普通 URL。
- 远程配置预览 API：模拟 okhttp User-Agent，限制重定向、端口、响应大小和超时；DNS 解析结果必须全部为公网地址。
- Spider/JAR/JS/ext 不会在 NAS 服务端执行。\n- 本地 ZIP 配置包上传、目录结构保留、主配置识别、在线发布和版本回滚。\n- ZIP 内相对路径会在发布时转换为 MediaHub 在线资源地址；原始文件保留在 NAS 数据目录。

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

## 本地 ZIP 配置包转在线\n\n管理页面「本地 ZIP 配置包转在线」支持上传 ZIP（压缩包最大 100 MB，解压后最大 250 MB、最多 2000 个文件、单文件最大 30 MB）。系统会检查路径穿越、符号链接、加密 ZIP 和异常压缩率，然后扫描包含 `sites` 数组的 JSON/TXT 配置。\n\n1. 上传 ZIP，等待扫描完成。\n2. 如果包里有多个 TVBox 配置，选择要发布的主配置。\n3. 点击「发布为在线配置」，复制生成的 `/tvbox/{配置包ID}/config.json` 链接到 TVBox。\n4. 更新同一配置包时，把已有的 32 位配置包 ID 填入「已有配置包 ID」；新版本不会覆盖旧版本，可以回滚到历史发布版本。\n\n配套 JAR、JS、图片等文件会作为静态文件托管，不会在 MediaHub 服务端运行。JSON 中指向 ZIP 内文件的相对路径会转换成在线资源地址；外部 URL、插件标识和未知字段尽量原样保留。若配置引用 ZIP 中不存在的文件，转换无法凭空修复该依赖。\n\n建议通过 Cloudflare Tunnel 使用 HTTPS 域名，并在 `.env` 设置 `MEDIAHUB_PUBLIC_BASE_URL=https://你的配置域名`，确保配置中的配套资源地址是外网可访问的绝对 HTTPS URL。\n\n## 快速开始：Docker

~~~bash
git clone https://github.com/ztesfyfi/MediaHub.git
cd MediaHub
cp .env.example .env
openssl rand -hex 32
# 将随机值填入 .env 的 MEDIAHUB_ADMIN_TOKEN
docker compose up -d --build
~~~

打开 `http://NAS-IP:8000/admin`。默认 Compose 只绑定 NAS 回环地址 `127.0.0.1:8000`。公网管理建议使用 Cloudflare Access。

## 管理 API

所有管理接口需要请求头 `X-Admin-Token`。

- `GET /api/v1/sources`：来源列表
- `POST /api/v1/sources`：新增来源
- `POST /api/v1/imports/preview`：本地配置内容预览
- `POST /api/v1/imports/remote-preview`：远程配置读取与预览\n- `POST /api/v1/packages/upload`：上传 ZIP 配置包（multipart/form-data）\n- `GET /api/v1/packages`：管理端配置包与版本列表\n- `POST /api/v1/packages/{id}/publish`：发布指定版本和主配置\n- `POST /api/v1/packages/{id}/rollback/{version}`：回滚历史版本\n- `GET /tvbox/{id}/config.json`：TVBox 在线配置（公开只读）\n- `GET /tvbox/{id}/v/{version}/files/{path}`：配置包配套文件（公开只读，按版本固定）
- `GET /health/live`：进程存活检查
- `GET /health/ready`：数据库就绪检查

## 重要边界

- 只处理公开、可访问且允许使用的来源，不承诺全网穷尽。
- 不绕过付费、登录、访问控制、DRM 或平台限制。
- 第三方 Spider/JAR/JS 不会默认下载或执行。
- 远程配置内容属于不可信输入；预览不等于接口可用性验证。
- 媒体播放优先使用来源平台授权提供的直连能力，不把媒体流转发到 NAS 或 Cloudflare。
