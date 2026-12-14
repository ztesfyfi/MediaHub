# UC 网盘优先接入与原画播放研究

> 状态：技术方案与合规边界；尚未接入 UC 私有接口，也不代表已实现 UC 登录或播放。

## 目标

MediaHub 网盘能力按 UC 优先推进。用户希望利用自己已有的 UC 网盘容量，管理大体积影视文件，并在 TVBox/影视仓中播放合法可访问的高码率文件。首要验证目标是：文件元数据可读、可取得平台授权的播放/下载能力、支持 HTTP Range、可拖动续播，以及真实 4K 元数据识别。

## 当前调研结论

1. OpenList 的 UC/TV 驱动文档明确说明该驱动基于历史产品的逆向接口，项目方不主动维护；UC TV 模式仅描述访问和下载能力，不能据此认定它提供稳定的原画在线播放 API。
2. UC 网盘服务协议对未经授权的第三方使用账号凭证、代理身份验证以及逆向工程有明确限制。
3. 目前没有找到面向普通第三方开发者、公开且可用于个人网盘文件播放的 UC 官方 API 文档或公开 OAuth 授权规范。
4. 因此不能把 OpenList/AList 的 Cookie 接口、摸鱼儿 JAR 的私有调用或抓包得到的内部接口直接复制到 MediaHub。也不能通过伪造会员标志、借用账号、共享 Cookie 或规避播放限制实现大文件播放。
5. 以上不否定 UC 账号自身已有的容量价值；需要将“资源整理/文件目录能力”和“第三方播放授权能力”分开验证。

## UC 优先的实现路线

### Phase 1：UC 资源目录（可独立先做）

- 新增 UC 分享链接识别与批量导入。
- 保存规范化分享链接、提取码密文、来源、标题、导入时间和分享状态。
- 若平台允许公开访问，读取分享页可公开提供的文件名、文件大小和目录信息；不使用账号 Cookie，不绕过访问控制。
- 支持人工补录文件名、大小、作品、季集、分辨率和 HDR 信息。
- 4K 证据分级：verified_4k 仅在可信媒体元数据证明宽高至少 3840×2160 时使用；仅文件名标注 4K 时为 suspected_4k。
- UC 文件与其他网盘相同作品的资源并列保留，不跨平台误删。

### Phase 2：授权能力验证（上线播放前置条件）

只有取得 UC 官方或明确授权的第三方接入方式后，才实现账号绑定。需要确认：

- 授权类型、授权范围、回调/刷新/撤销机制；
- 是否允许第三方应用读取个人文件列表与文件元数据；
- 是否允许取得原始文件下载/播放 URL；
- 是否允许第三方播放器消费该 URL；
- 临时 URL 有效期、请求头要求、Range/206 支持、并发和带宽限制；
- 会员权益对原画、转码、文件大小和播放的实际影响。

不得让用户把 UC 密码、短信验证码、Cookie 或长期会话令牌粘贴到 MediaHub 管理页面。若官方提供 OAuth/设备授权，凭证应加密保存、最小权限、可撤销，日志脱敏。

### Phase 3：通用播放能力（仅对获准 URL 启用）

- 播放地址采用短期签名 URL；优先让 TVBox/播放器直连 UC，避免 NAS 和 Cloudflare 承载大流量。
- 只有平台授权允许代理时，才提供 NAS Range 代理；支持 HEAD、Range、206 Partial Content、Content-Range、Accept-Ranges、Content-Length、上游重定向和连接中断处理。
- 不缓存或记录完整播放 URL 中的签名参数；不将账号凭证注入 TVBox 配置、Spider/JAR/JS 或公开订阅。
- 播放能力探测必须区分“可列目录”“可下载”“可在线播放”“支持 Range”“支持原画”，不得用单一 is_vip 字段代替平台真实权益。
- 不将媒体流经 Cloudflare Tunnel；Tunnel 仅用于管理/API，媒体播放优先使用平台提供的授权直链。

## Provider 接口边界

建议统一抽象以下能力，UC 首期只实现已获授权且已验证的部分：

- parse_share(url)：识别分享链接和分享 ID。
- inspect_share(share)：公开或授权范围内的分享元信息。
- list_files(account, folder)：授权范围内列目录。
- get_file_metadata(account, file_id)：文件大小、名称和平台提供的媒体属性。
- get_playback_source(account, file_id, profile)：仅在官方/授权接口明确允许时返回临时播放源。
- capabilities()：返回 share_inspection、file_listing、download_url、streaming、range、original_quality 等能力状态和证据来源。

每个能力单独标记 supported / unsupported / unknown，不因某个接口可用就推断其他能力可用。

## 需要的验收测试

使用用户自己有权访问的测试视频，并且仅在 UC 官方/授权方式允许时执行：

1. 读取 20GB 级文件的名称和大小，不下载整个文件。
2. 获取获准的播放源并确认有效期。
3. HEAD 或小范围 Range: bytes=0-1048575 请求是否返回正确的 206 和 Content-Range。
4. 随机位置 Range 读取、拖动进度和续播。
5. 4K 视频的真实宽高、编码、HDR 元数据核验。
6. 账号解绑/撤销后，旧授权立即不可用；日志和公开输出中无凭证泄漏。

不能通过仅有文件名、HTTP 200、可下载或客户端显示 4K 就判定“原画播放成功”。

## 风险与决策门槛

- 若 UC 没有可供第三方使用的官方/授权播放接口，MediaHub 仍可完成 UC 分享资源库、目录索引（在允许范围内）、容量统计和 TVBox 资源入口，但不能承诺在 MediaHub 内部实现账号直连原画播放。
- 若 UC 官方提供合作/API 授权，优先走正式授权接入；Provider 采用独立模块，避免影响其他网盘。
- 不采用未维护的逆向接口作为生产依赖；不实现会员绕过、账号共享、Cookie 代理或规避限流。

## 参考资料

- UC 网盘服务协议：https://terms.alicdn.com/legal-agreement/terms/suit_bu1_uc/suit_bu1_uc202002251037_26015.html
- UC 网盘会员服务协议：https://terms.alicdn.com/legal-agreement/terms/suit_bu1_uc/suit_bu1_uc202002251047_31316.html
- OpenList UC/TV 驱动说明（明确标注为历史逆向接口）：https://doc.oplist.org/guide/drivers/uc