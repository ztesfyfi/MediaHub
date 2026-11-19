# MediaHub

MediaHub 是面向个人 NAS 的影视资源采集、规范化、管理与发布中心。项目目标不是简单拼接 TVBox JSON，而是把公开影视接口、TVBox 配置和用户提供的网盘分享整理成可管理、可追踪、可分级的统一资源目录，再为兼容客户端生成稳定入口。

> 当前版本：Phase 1 · 项目骨架与接口来源管理。网盘解析、自动发现、播放调度、统一影视 API 和完整用户权限仍在后续阶段开发中，请勿将当前版本当作完整影视服务。

## 当前已实现

- FastAPI 应用与健康检查接口。
- SQLite 数据库初始化与基础数据模型。
- 接口来源新增、列表、查看、修改、软停用 API。
- 来源类型、候选/正式/隔离/停用状态管理。
- 管理 API 使用独立管理员令牌保护。
- 初步 URL 输入校验：仅允许 HTTP/HTTPS，拒绝本地/私有 IP、localhost、URL 用户信息等明显危险输入。
- 简单中文管理页面。
- Docker Compose、环境变量模板、GitHub Actions 基础检查。
- 中文架构和安全说明。

## 技术栈

- Python 3.12
- FastAPI + Pydantic Settings
- SQLAlchemy 2
- SQLite（WAL）
- Docker Compose
- Cloudflare Tunnel（可选）

## 快速开始：Docker

1. 在 NAS 上克隆仓库：

   ~~~bash
   git clone https://github.com/ztesfyfi/MediaHub.git
   cd MediaHub
   ~~~

2. 创建环境文件并生成管理员令牌：

   ~~~bash
   cp .env.example .env
   openssl rand -hex 32
   ~~~

   将生成的随机值填入 .env 的 MEDIAHUB_ADMIN_TOKEN。不要把 .env 提交到 Git。

3. 启动：

   ~~~bash
   docker compose up -d --build
   docker compose logs -f mediahub
   ~~~

4. 打开本机管理页面：http://NAS-IP:8000/admin

   页面首次打开会要求输入管理员令牌。API 文档位于 /docs，健康检查位于 /health/ready。

默认 Compose 只绑定 NAS 的回环地址 127.0.0.1:8000。局域网访问时，可按自己的网络环境调整 compose.yaml 的 ports；不要在未完成访问控制和 HTTPS 配置前直接暴露到公网。

## Cloudflare Tunnel（可选）

在 Cloudflare Zero Trust 中创建 Tunnel，并为服务配置指向 http://mediahub:8000 的 Public Hostname。然后设置环境变量 MEDIAHUB_CLOUDFLARE_TUNNEL_TOKEN，并启动可选服务：

~~~bash
docker compose --profile tunnel up -d
~~~

建议管理域名使用 Cloudflare Access；电视配置入口后续使用独立随机订阅令牌，不使用需要交互登录的 Access 页面。当前版本尚未实现 TVBox 订阅端点，暂时不要把该服务作为电视配置源。

## 管理 API

所有 /api/v1 管理接口都需要请求头 X-Admin-Token。

- GET /api/v1/sources：来源列表
- POST /api/v1/sources：新增来源
- GET /api/v1/sources/{id}：来源详情
- PATCH /api/v1/sources/{id}：修改来源
- DELETE /api/v1/sources/{id}：软停用来源
- GET /health/live：进程存活检查
- GET /health/ready：数据库就绪检查

新增来源示例：

~~~bash
curl -X POST http://127.0.0.1:8000/api/v1/sources \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"示例 CMS","source_type":"cms_json","url":"https://example.com/api.php/provide/vod/"}'
~~~

## 开发与测试

~~~bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
MEDIAHUB_ADMIN_TOKEN=dev-token uvicorn app.main:app --reload
pytest -q
~~~

本地运行前请设置 MEDIAHUB_ADMIN_TOKEN。默认数据库路径为 ./data/mediahub.db。

## 开发路线

1. Phase 1：项目骨架、数据库、接口来源管理与部署基础。
2. Phase 2：接口格式识别、配置仓库导入、来源安全探测与健康检测。
3. Phase 3：阿里云盘、夸克、百度网盘、UC、115、123 云盘分享接入。
4. Phase 4：影视作品识别、季集归一化、跨来源去重和多版本管理。
5. Phase 5：内容/来源/画质/用户四级分类、统一影视 API 和 TVBox 配置生成。
6. Phase 6：自动采集调度、权限完善、备份恢复、监控和发布优化。

## 重要边界

- “自动发现”仅针对公开、可访问且允许使用的来源，不承诺发现互联网上全部接口。
- 不绕过付费、登录、访问控制、DRM 或平台限制。
- 第三方 JAR/JS 不会默认执行。
- 分享链接、提取码、Token 等敏感数据后续必须加密存储并脱敏展示。
- URL 入库校验不是完整 SSRF 防护。任何未来的自动探测器都必须在连接前解析并校验 DNS 结果、固定目标 IP、验证每次重定向，并拒绝回环/私网/链路本地/保留地址。
- 播放优先使用来源平台授权提供的直连能力；不把未授权媒体内容重新分发到 NAS 或 Cloudflare。

## 项目状态

这是一个持续开发中的个人项目。当前阶段优先保证数据模型、采集安全和后续扩展能力，不以“功能数量”代替真实可用性。
