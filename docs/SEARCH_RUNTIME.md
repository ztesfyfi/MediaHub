# 影视资源站搜索与 JAR / Python 双运行时规范

## 目标

MediaHub 采用“片名搜索 -> 多站点聚合 -> 资源详情 -> 授权检查 -> 播放能力解析”的用户流程。资源站插件可以由 Java JAR 或 Python 程序实现，但业务层只认识统一 Provider 协议，不按运行时分叉业务代码。

## 分层

1. **站点目录**：保存站点名称、来源 URL、运行时、入口文件、启用状态、能力声明和超时配置。
2. **运行时适配器**：根据 runtime=jar 或 runtime=python 启动对应程序；隔离进程、传递 JSON 请求、收集 JSON 响应。
3. **统一 Provider 协议**：search、detail、resolve 三类操作使用相同的请求/响应结构。
4. **搜索聚合器**：并发调用启用站点，统一字段、去重、排序、超时降级。
5. **资源与作品层**：将不同站点返回的同一作品归并到 MediaItem；保留每条资源的来源证据。
6. **网盘 Provider**：独立处理网盘账号授权状态、分享资源信息和官方允许的播放地址。资源站搜索成功不代表网盘已授权或可播放。

## 运行时选择

每个插件声明一个 manifest：

```json
{
  "id": "example.site",
  "name": "示例资源站",
  "runtime": "python",
  "entry": "provider.py",
  "protocol": "mediahub-provider-v1",
  "capabilities": ["search", "detail"],
  "timeout_seconds": 12,
  "enabled": true
}
```

- `runtime=jar`：由 Java Runtime Adapter 使用参数数组启动 `java -jar <entry>`。
- `runtime=python`：由 Python Runtime Adapter 使用当前 Python 解释器启动 `python <entry>`。
- 运行时由 manifest 显式声明；不得根据扩展名猜测，不得在失败时静默切换到另一种运行时。
- 插件目录应只允许管理员安装/启用；不执行未经审核的远程代码或任意用户上传脚本。
- NAS 镜像应提供 Python 运行环境；Java 采用可选运行时层，只有启用 JAR 插件时才安装/启用 JRE，避免无意义增加基础镜像体积。若采用独立 worker 容器，则通过内部受限 RPC 调用。

## 进程协议：JSON Lines

每次调用启动一个短生命周期进程。stdin 输入一行 JSON 请求，stdout 返回一行 JSON 响应；诊断日志只能写 stderr。禁止把调试文本混入 stdout。

请求：

```json
{
  "protocol": "mediahub-provider-v1",
  "request_id": "req-uuid",
  "action": "search",
  "params": {
    "keyword": "流浪地球2",
    "page": 1,
    "media_type": "movie"
  }
}
```

响应：

```json
{
  "protocol": "mediahub-provider-v1",
  "request_id": "req-uuid",
  "ok": true,
  "data": {
    "items": [
      {
        "title": "流浪地球2",
        "year": 2023,
        "media_type": "movie",
        "detail_id": "site-native-id",
        "poster": null,
        "remarks": "4K",
        "resource": {
          "provider": "uc",
          "share_url": "https://drive.uc.cn/s/example",
          "access_code": null
        }
      }
    ],
    "has_more": false
  }
}
```

错误响应必须包含 `ok=false` 和可读的 `error.code/message`。响应需校验 schema、大小、协议版本和 request_id。单次响应建议限制 2 MiB。

## 统一动作

- `search`: 输入关键词、页码、媒体类型；输出标准化结果数组。
- `detail`: 输入站点 detail_id；输出影片信息、剧集列表和资源条目。
- `resolve`: 输入资源定位符和授权上下文引用；仅在 Provider 明确声明且平台规则允许时输出可播放 URL。不得返回或记录账号密码、Cookie、长期 Token 明文。

不是所有站点都必须实现所有动作。能力以 manifest 声明为准，调用未声明能力时返回 `unsupported_action`。

## 标准结果字段

每条结果至少包含 title、media_type、detail_id；year、poster、remarks、episode、resource 等为可选字段。必须额外记录 source_site_id、runtime、fetched_at 和原始条目指纹，便于去重与追踪。资源清晰度分成提示、文件元数据确认、实际播放验证三个等级；标题写“4K”不能直接标记为真实 4K。

## 搜索聚合规则

- 对启用且支持 search 的站点并发请求，设置全局并发上限和每站超时。
- 单站失败不影响其他站点结果；记录失败原因、耗时和最后成功时间。
- 标题归一化后结合年份、媒体类型、外部 ID 去重；不确定的匹配保留为不同候选，不强行合并。
- 同一影片保留多来源、多网盘、多画质资源，按可用性、画质证据、来源质量排序。
- 搜索 API 返回统一结构，不向前端暴露 JAR/Python 的差异。

## 安全与资源限制

- 启动进程必须使用参数数组，禁止 shell=True；设置超时、最大输出、并发数和进程终止策略。
- 插件运行目录只读；不向子进程注入管理员令牌、数据库连接串或其他站点凭证。
- 对外部 URL 执行 SSRF 防护；重定向重新校验 DNS/IP。
- 不允许插件绕过网盘登录、会员权益、DRM 或其他访问控制。UC 等网盘账号授权必须走官方或明确授权的方式。
- 播放地址应尽量由客户端直连；MediaHub 不做代理转发大体积视频流。只有必要的元数据和授权流程经过 NAS API。

## 分阶段落地

1. 建立 manifest、协议 schema、JAR/Python Runtime Adapter 和单元测试。
2. 将现有来源配置解析为站点目录，先接入 Python 示例 Provider 验证搜索链路。
3. 加入 JAR Adapter 和兼容性测试，验证同一个请求在两种运行时返回相同 schema。
4. 实现多站点搜索 API、聚合去重与首页搜索界面。
5. 接入 detail/剧集资源；再逐个接入网盘授权与合规播放 Provider。


## 当前代码落地（MediaHub 0.9.0）

### 管理与安装
- `POST /api/v1/providers/sources/{source_id}/artifacts/upload`：管理员上传单文件 JAR/Python 产物，限制 50 MiB，版本号不可重复。
- `POST /api/v1/providers/{artifact_id}/verify`：检查文件 SHA-256、运行时可用性、JSONL request_id 和 search.items 响应结构。
- `PATCH /api/v1/providers/{artifact_id}`：只有 verified=true 才允许启用。
- `GET /api/v1/providers`：列出所有运行时产物。
- Provider 管理页：`/providers`。搜索页：`/search`。

### 搜索 API
`GET /api/v1/search?keyword=片名&runtime=python|jar&page=1&media_type=all|movie|tv`

- runtime 为必填参数；每次请求只调度该运行时，绝不把 Python 产物作为 JAR fallback，反之亦然。
- 只调用已启用、已验证的产物，且逻辑来源本身必须 enabled 且 status=active。
- 最多 32 个资源站，单站最多 200 条，单站超时/异常独立隔离，单请求并发上限 5。
- 结果以标准化标题、年份、媒体类型去重，合并时保留各站 detail_id、网盘类型、分享 URL 和分享码。
- 结果暂不持久化；本阶段只完成搜索链路与前端展示，不宣称完成 detail/episode/resolve 或网盘账号授权播放。

### 详情与剧集
- `GET /api/v1/detail?source_id=...&detail_id=...&runtime=python|jar`：只调用该来源、该运行时当前已启用且已验证、声明 `detail` 能力的产物。
- 响应统一为影片元数据和 `episodes[]`；每集包含名称、detail_id 和可选网盘分享资源信息。无 detail 能力时返回 409，不跨运行时 fallback。

### 运行时与 NAS
- Docker 镜像安装 OpenJDK 21 headless，以支持 JAR Provider；Python Provider 使用容器 Python 3.12。
- Java 子进程设置 `-Xms16m -Xmx128m -XX:+UseSerialGC`，降低 NAS 内存占用。
- 上传的 Provider 是管理员主动安装的可执行代码；JSONL 协议校验不等于 OS 沙箱，仍应只安装可信插件。
