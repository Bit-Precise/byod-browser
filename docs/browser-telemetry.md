# BYOD Browser 故障诊断设计

实现基线为 Windows Chromium 160.0.8195.45 和南京自建 Sentry 的 `sentry/byod-browser` 项目。Helm 默认关闭，南京生产配置面向全部用户开启。代码位于控制面的 [diagnostics.go](../byod_server/diagnostics.go)、[考试壳](../byod_server/exam-ui/app.ts) 和 [Chromium 补丁](../patches/chromium-160/1600-byod.patch)。客户端不持有 Sentry DSN。

## 开关与授权

- Helm 默认 `diagnostics.enabled=false`。通过 `diagnostics.existingSecret` 引用含 `dsn` 的 Secret。只接受南京项目 2 的 HTTPS public DSN。Secret 只挂载到控制面。
- **全量模式**同时开启 `diagnostics.enabled` 和 `diagnostics.allUsers`。等价环境变量是 `BYOD_DIAGNOSTICS_ENABLED=true`、`BYOD_DIAGNOSTICS_ALL_USERS=true`、`BYOD_SENTRY_DSN`。覆盖全部已登录账号和下文受限的安装及登录前事件。南京生产栈由 `byod-server:diagnosticsAllUsers` 控制。
- **试点模式**只开启 `diagnostics.enabled`，另外在 Secret 的 `user-ids` 或环境变量 `BYOD_DIAGNOSTIC_USER_IDS` 传入逗号分隔的 24 位 BYOD 用户主键。此模式不接收安装和登录前事件，空名单或通配符都会导致启动配置校验失败。
- 本版普通考试窗口默认支持诊断。可用 `--byod-disable-diagnostics` 在启动时关闭浏览器诊断。无痕窗口、普通浏览网页和没有原生握手的旧客户端不上传考试事件。已登录事件需要可信父窗口和 `/auth/me` 返回的 `capabilities.diagnostics=true`。安装器有独立的上报入口，安装包启动前发生的 SmartScreen 拦截无法观测。
- 两个角色的 `BYOD_DIAGNOSTIC_METRICS=true` 独立控制内部分钟聚合，按固定操作名输出五个耗时桶。关闭 Sentry 不影响原有审计和会话心跳。
- 原生凭证、去重表、限流和发送队列在控制面进程内，当前使用单副本。控制面重启会使已有凭证失效，多副本部署前需共享授权状态或安排会话粘性。关闭服务端开关并重启控制面即可停收，原生凭证不落盘。未部署或客户端未升级时，入口的诊断能力保持关闭。

## 安装及登录前事件

[Windows 安装向导](../build/windows-installer/SetupDiagnostics.cs) 在进程启动、用户确认安装、成功、取消或失败时，按顺序异步 POST 到 `https://exam.cs.ac.cn/v1/browser/diagnostics/startup`。安装过程不等网络，窗口关闭后最多等待 1.5 秒。安装失败按解压、关闭旧进程、替换文件、快捷方式或启动阶段分类。普通结果在 Sentry 中为 info，故障为 error。安装器的隔离测试参数 `--test-install` 禁用上报。

登录前请求限定为 512 字节以内的 JSON，仅接受 schema、组件、阶段、结果、版本和按场景固定的耗时数组。拒绝 Cookie、Authorization、Referer、额外字段和未知组合。服务端分配随机事件编号。登录前安装及故障事件每分钟最多接收 180 条，入口性能追踪另有每分钟 1800 条的限额。无需身份凭证的事件可能被伪造，不用于精确统计安装量、计费或账号识别。升级版本时同步更新控制面版本白名单和 OpenAPI。安装事件不含安装路径、机器名、账号或原始异常。考试壳登录前可发送启动耗时、账号查询失败和桥接超时，使用同源 Origin 校验并禁止附带 Cookie。

### 安装耗时

新版向导使用 `X-BYOD-Setup: 2`。服务端在响应头 `X-BYOD-Setup-Trace` 下发一次性向导进程的随机 Trace ID，后续请求按顺序回传。向导没有持久化标识符。服务端只接受自己在过去一小时内发出的有效编号。进程重启、过期、响应丢失或首次上报失败可能拆分 Trace。旧版请求仍可上报原有事件。

每次点击安装启动单调计时器。完成、取消或失败时通过 `timings_ms` 发送已执行的阶段，依次是管理员授权及工作进程启动、解压及校验、关闭旧进程、替换程序、快捷方式及系统注册、旧版清理。每阶段按毫秒计，最小为 1 毫秒，合计超过一小时只上报事件。总时长不含打开向导后选择选项的时间。服务端以接收结果时刻为终点倒推各阶段时间，网络延迟可能导致时间轴整体偏移。

在 Sentry 的 Explore → Traces 搜索 `span.op:installer.install`，查看 `BYOD Browser install` 的阶段耗时。旧版和先前事件没有阶段数据，无法补算。

## 性能追踪

在 [考试管理后台 → 性能追踪](https://exam.cs.ac.cn/admin/traces) 由平台管理员保存七项全局开关。单控制面将设置保存在 PostgreSQL，立即应用到待转发数据。重新打开考试入口的浏览器获取新的设置。已打开的窗口和已有安装器可能继续传送耗时到控制面，关闭的场景不会继续生成 Sentry Trace。故障事件、原有安装记录和页面审计各自独立。全量模式首次启用时七项均开，部署的诊断总开关仍然优先。多控制副本需增加配置更新同步。

南京自托管 Sentry 26.11.0 的 Span 入站过滤支持版本、环境和 IP。单项采集策略由 BYOD 管理。用 [Explore → Traces](https://sentry.nj.cs.ac.cn:10062/organizations/sentry/explore/traces/?project=2) 按下表的 `span.op` 检索。选择 `production` 查看实际运行记录，选择 `synthetic` 查看验证样本。

| 场景 | 根操作 | 计时范围 |
| --- | --- | --- |
| 安装向导 | `installer.install` | 安装确认到成功、取消或失败，下文保留各阶段说明 |
| 浏览器启动 | `browser.startup`、`browser.entry` | 新进程两分钟内首次进入普通考试窗口，测量进程创建到原生桥，再到考试壳握手。后续打开或旧版只有入口页面加载时间。直接打开普通网页无上报 |
| Connect 登录 | `browser.login` | 可信考试壳启用诊断后发起的授权等待（含用户操作）、换取身份和建立会话。仅在有效登录状态回调到达后生成，关闭授权页不会补报 |
| 考试列表 | `exam.list` | 账户查询和列表加载，包含空列表 |
| 开始考试 | `exam.session_create`、`exam.start` | 选择考试与确认开始分别计时，后者分为开始请求和票据获取及策略下发。学生等候时间独立于这两段操作 |
| XHTTP | `xhttp.connect` | 每次安装考试隧道策略后首个成功握手。下载通道和首个上传并行，之后测量到完整 VLESS 响应头。失败按出错阶段记录 |
| 崩溃 | `renderer.crash`、`browser.crash` | 渲染进程按本次考试策略生效到崩溃计时。浏览器进程按本地授权标记到转储时间计时，精度为秒，下次同一登录和构建获授权时补报。无法识别的转储跳过 |

[控制面](../byod_server/browser_trace.go) 给每个场景单独生成随机 Trace ID，使用固定的 Span 名称和有限范围的数值。没有跨账号、跨场考试或从安装到登录的稳定追踪标识。时间轴按控制面接收时刻倒推，补报崩溃会扣除报告延迟。故障和对应 Trace 共用根 Span，成功请求不产生新的 Issue。队列拥塞时优先保留故障。启动与主流程相互独立，关闭窗口、断网和限流均可能导致缺失。心跳、一般浏览和页面子资源不生成逐请求 Trace。

## 考试排障

先解决三个排障问题。

1. 学生看到“暂无可用考试”时，能否区分没有分配考试、登录失效、列表请求失败和返回格式异常？
2. 学生点击开始后没有进入试卷时，能否确定最后一个成功步骤、失败位置，以及需要查浏览器、控制面还是数据面？
3. 考试页面异常消失时，能否区分策略拦截、正常关页、渲染进程崩溃和会话到期？

## 数据流和职责

```mermaid
flowchart LR
    UI["HTTPS 考试壳"] -->|受控错误字段| D["BYOD 控制面诊断入口"]
    Native["浏览器进程"] -->|受控错误字段| D
    Net["Network Service"] -->|仅阶段和错误码| Native
    D -->|校验、去重、异步构造事件| S["内网 Sentry"]
    Native -->|已有页面审计| A["考试后台时间线"]
    X["XHTTP 数据面"] -->|分阶段失败计数| M["内部监控"]
```

- 控制面访问 Sentry 使用内网地址 `https://sentry.nj.cs.ac.cn`。管理员从 `https://sentry.nj.cs.ac.cn:10062` 访问。浏览器只使用已有的 `https://exam.cs.ac.cn` 入口，控制面通过内网 HTTPS 把错误送往固定项目。部署前需从实际控制面 Pod 验证 DNS、证书与 Relay 接收。无需给学生开放 Sentry 管理台，也无需新增监听端口。
- 沿用[页面审计](page-audit.md)记录导航和考试进出。Sentry 保留故障、受控的最近步骤、构建信息和上述固定场景的性能耗时。禁止复制审计 JSON、上报访问清单或把诊断信息用于判卷、违规判定、在线统计。
- 故障排查的最近步骤留在内存里，发生错误时作为 breadcrumbs 附带。成功率、延迟分布用控制面和数据面现有请求边界上的聚合计数与直方图计算。单靠失败事件无法推算成功率。南京 Sentry 已开启 Traces 和 Session Replay。性能开关控制各场景的耗时 Span。考试期间不录制屏幕、页面内容或操作回放。

例如，学生反馈“点开始后没反应”，支持人员可根据诊断码看到下列记录。第一种情况先查控制面，第二种先查浏览器与考试壳的版本适配。

| 最近步骤 | 故障分组 | 下一步 |
| --- | --- | --- |
| 开考成功 → 申请票据返回 503 | `exam_ui / ticket / http_5xx` | 按服务端关联记录检查票据签发。已成功开考的会话按既有恢复逻辑处理 |
| 开考成功 → 票据有效 → 原生拒绝 tunnelHosts | `browser / policy / invalid_tunnel_hosts` | 核对策略生成和原生解析规则。此时还没有建立 XHTTP 连接 |
| 配置已转交 → XHTTP 下载 200 → 收到 VLESS 响应前断开 | `network / vless_response / early_close` | 查同一时段数据面凭据拒绝、目标拒绝和拨号失败计数 |

## 分阶段落点

### P0-A 先覆盖当前安装包

线上考试壳由 [exam-ui/app.ts](../byod_server/exam-ui/app.ts) 动态提供。壳使用独立发布版本，自动上报需要带原生开关的 Chromium 构建。每一步使用固定的错误分类，保留现有学生端文案和状态机。

| 位置 | 何时形成 Issue | 仅作上下文或正常结果 |
| --- | --- | --- |
| `loadAvailableExams` | 分开记录 `account_lookup`、`exam_list` 两阶段的网络失败、5xx、无效 JSON 和数据结构不符 | 401 引导登录，有效空数组为 `empty`。当前空数组和 catch 分支都可能显示“暂无可用考试” |
| `selectExam`、`bootstrap` | 创建会话、读取考试配置、恢复会话的异常失败 | 无权限、已交卷、已结束、需要重新认证按接口含义分类 |
| `startExam` | 请求失败、异常响应、响应不符合契约 | 409 + active 可恢复，未开考继续等待，410 已结束。另记服务端已启动后本地初始化失败 |
| `activateTunnel` | 获取票据失败、协议或端点校验失败、原生桥不可用 | 票据签发成功、配置消息排队、配置消息发出分别记录 |
| `showReady` | 考试壳仍存活时连续 3 次心跳网络失败或 5xx，每段故障仅一次 | 单次抖动、恢复、401、410、暂停均不逐条告警 |
| `completeCurrent` | 交卷请求超时、网络错误或 5xx，标为 `outcome_unknown` | 服务端确认后才标为已提交。诊断代码不得重发交卷请求 |
| 考试壳自身错误边界 | 自有脚本未处理的异常或 Promise 拒绝，仅提取白名单异常类型、构建号、静态文件编号和行列 | 禁止序列化异常对象、原始消息、页面地址、堆栈文本及任意脚本参数 |

只在已知的控制操作上记录结果。禁止全局劫持 fetch、XHR、console 或向试题页和第三方登录页注入脚本。OIDC 回调校验失败由控制面按固定原因计数。登录前只有全量模式的固定启动事件可以上报。

动态页面无法可靠判断无痕模式，原生桥须确认当前为允许诊断的普通考试窗口。未经确认时保留考试原有错误提示。首次 `/auth/me` 失败时缺少 CSRF 令牌，全量模式走受限启动入口。

### P0-B 浏览器原生诊断

以下路径相对于 [Chromium 160 补丁](../patches/chromium-160/1600-byod.patch) 展开的源码。优先使用现有回调，避免修改公共接口和全局 GN 参数。

| 位置 | 要记录的事实 | 保护条件 |
| --- | --- | --- |
| `chrome/browser/resources/grips/bridge.ts` | 考试 iframe 启动、可信页面发来的就绪回执、握手超时 | 保留来源窗口和 origin 双校验。iframe 的 load 回调本身无法证明业务脚本就绪，新增回执要做能力协商 |
| `GripsExamNetworkMessageHandler::HandleSet` | 参数校验拒绝原因、配置接受、已转交 Network Service | 当前 `sendNativeMessage` 排队也返回 true，`HandleSet` 有静默返回分支。没有原生确认时状态保留为 `unknown` |
| `HandleFullscreen` 与窗口状态回调 | 要求全屏却未进入、锁定状态未生效 | 以实际窗口状态为准，忽略主动结束和窗口销毁。切出行为继续由原有审计处理 |
| `GripsExamCallbackObserver::DidFinishNavigation` | 首次试卷主文档失败、HTTP 5xx、Chromium 网络错误、实际路由、耗时区间 | 从“Open exam”触发的主导航开始计时，剔除学生等待和主动取消。页面提交、校外认证跳转、试卷业务就绪分别看待 |
| 同一 observer 的策略恢复分支 | 同一尝试 30 秒内发生 3 次策略回退时报告一次 `navigation.restore_loop` | 单次策略拒绝继续走审计。只记录目标类别、匹配结果和次数，不传域名 |
| `PrimaryMainFrameRenderProcessGone` | 仅在考试页存活期间记录 Chromium 明确标为 crash 或 OOM 的终止 | 不从 `exam_left` 反推崩溃。区分正常关页、进程被终止、失去响应和崩溃，在清理状态前保留原因 |
| `GripsAuditReporter::OnComplete` | 批次重试耗尽时按失败种类汇总一次 | 不带原始批次，不依赖审计队列发送诊断，诊断上报失败不递归上报 |

源站导航会替换考试壳，JavaScript 心跳随文档销毁。活跃隧道的凭据复查可更新服务端 `last_seen_at`。以服务端 `session_expired` 及其实际超时配置为准，不能从心跳停止推断学生已离开。诊断请求不得调用续期逻辑。

### P1 细分 VLESS over XHTTP 故障

在 `services/network/network_service_proxy_delegate.cc` 的 `ByodXHTTPStreamSocket` 中维护阶段枚举。每条连接只保留首个有意义的失败。Network Service 只提供枚举、状态码及耗时，浏览器进程负责范围检查和上报。新增进程间通道的编译影响单独预演。

| 证据 | 可以得出的结论 |
| --- | --- |
| `OnResponseStarted` 收到下载 GET 的 200 | XHTTP 下载通道建立。服务端此时已发响应头，VLESS 校验仍可能失败 |
| `FinishUpload` 确认首包，`MaybeConnected` 回调成功 | 浏览器可以开始 TLS 握手。不能据此确认源站已接通 |
| `FinishRead` 校验完 VLESS 响应头 | 按当前 [serveVLESS](../byod_server/tunnel_vless.go) 实现，数据面已完成凭据校验、目标检查和 TCP 拨号 |
| 主文档返回或导航失败 | 单独归类源站 TLS、HTTP 或网络错误。响应缺失时按 [页面审计](page-audit.md) 保留 `unknown`，另记策略期望路由 |

在 `Fail` 清空请求前区分下载失败、首包失败、后续上传超时、响应头非法及首字节前断开。正常撤销、策略切换、关页、空闲连接回收不报错。不记录单个数据包，不采集子资源访问明细。无法确认和主导航有关时只做隧道健康聚合，禁止按时间接近把不同连接强行关联。

数据面在 [serveXHTTP](../byod_server/tunnel_xhttp.go) 和 `serveVLESS` 增加低基数失败计数，区分容量、上传顺序、凭据、目标策略、拨号和连接中断。客户端只能看到提前断开时，原因保持未知。服务端聚合计数用于排查同一时段的故障，不能证明单条连接的原因。

### P2 浏览器进程崩溃与启动失败

现有 Windows 补丁保留本地 Crashpad 并禁用上传。保持 Google 上传关闭，避免重复注册崩溃处理器。浏览器进程退出后无法保证即时上报。普通用户启动时不会扫描崩溃记录。仅在下次获准的考试配置到达时，后台线程读取构建清单的短指纹并检查同一配置文件夹内的 `BYOD Diagnostic Window`。该文件只包含进程号、进程创建时间、有效时间窗、版本与短构建号、随机尝试值和只能在当前登录内比较的单向摘要。结束诊断时清除相应标记，若异常中断则在下一次获准检查时覆盖。有效期最长 30 分钟，过期文件不作为崩溃证据。

仅在同一登录、同一构建并且进程创建时间、PID、异常类型和转储时间均匹配时形成 `browser.startup.previous_crash`。最多检查当前用户数据目录下 64 个本地报告的固定宽度元数据。浏览器启动过早、后台线程还没来得及写入标记时崩溃会漏报。缺少构建号、无转储、正常退出、单纯关机标记、未识别异常均跳过。上报不含匹配字段、堆栈或转储内容。

[当前 GN 参数](../build/chromium-160-args.gn) 中 `symbol_level`、`blink_symbol_level`、`v8_symbol_level` 均为 0。本次 Windows 构建校验了 `chrome.dll` 和 `chrome_renderer.dll` 各自的 PE/PDB 调试标识。两组 GUID 和 age 均匹配。隔离浏览器的异常地址可在本地解析到函数名，未解析到源码行号。调整符号级别需另排构建，保留现有增量构建目录。

首版禁止自动上传 minidump、内存、截图和附件。若将来需要转储文件，单独设计知情授权、访问权限、清理期限和符号文件上传流程。

## 上报协议

控制面提供 `POST /v1/browser/diagnostics`，服务端仅接收固定结构，再生成 Sentry error event。客户端不能指定项目、DSN、目的 URL、任意文本或标签。以下为模拟数据。

```json
{
  "schema": 1,
  "event_id": "6ac6f3760da14762821a06c87e0c95f2",
  "component": "exam_ui",
  "stage": "exam_list",
  "reason": "http_5xx",
  "http_status": 503,
  "duration_bucket": "1s_3s",
  "browser_version": "160.0.8195.45",
  "steps": [
    {"stage": "account_lookup", "result": "ok", "elapsed_ms": 0},
    {"stage": "exam_list", "result": "failed", "elapsed_ms": 1340}
  ]
}
```

- **鉴权**　考试壳使用同源登录态和 `/auth/me` 返回的 `csrf_token`，复用 [validCSRF](../byod_server/user_auth.go) 校验 Origin 和 `X-CSRF-Token`，只接受 JSON。壳用同样的认证向 `POST /v1/browser/diagnostics/grant` 提交 `{}`，取回 30 分钟有效的随机 nonce 和本地匹配摘要。原生请求用 `Authorization: Diagnostic <nonce>`，服务端逐次复核关联登录仍然有效。该凭证不授权考试 API，壳存活时可提前刷新。配置下发时若凭证尚未到达，本次原生诊断跳过，考试照常开始。原生请求固定目的地、跳过考试隧道、禁 Cookie、禁缓存和重定向。凭证失效后直接丢弃。
- **隐私**　客户端和服务端双重白名单，未知字段拒收。禁用 Sentry 自动请求上下文和用户信息。禁止上报姓名、邮箱、OIDC 标识、考试和会话 ID、设备指纹、完整 UA、学生 IP、URL、Referer、题目、答案、Cookie、票据和原始错误内容。转发时重新构造请求，不透传客户端请求头。网关日志另行检查，诊断接口不记录请求正文。
- **关联**　每次故障用随机 128 位事件 ID，重试复用。学生可主动复制前 12 位诊断码交给支持人员，通过受限内部日志查找完整 ID。界面区分本地记录和服务端已接收。现有 `X-Request-ID` 允许调用方传值。对有 HTTP 响应的失败操作，控制面另生成一次性随机 `diagnostic_ref`，写入该请求的受限日志并返回考试壳。诊断入口仅在内部记录其与事件 ID 的映射，不向 Sentry 转发原始请求 ID 或关联字段。无响应时保留未知。
- **聚合**　Sentry fingerprint 使用 `byod-v1 / component / stage / reason / error_class`。错误类别按固定表从 HTTP 状态、网络码或终止原因映射。版本、环境、实际路由作为筛选项。诊断码、时间和耗时不进 fingerprint。考试壳按自身发布版本标记 release。原生端使用 Chromium 版本与发布时从 [构建清单](../grips_build_manifest.py) 提取的 `source_fingerprint` 短值区分补丁，禁止发送完整清单。缺少标识时保留未知。
- **可靠性**　每条最多 8 KiB，最近 12 步，单次尝试同一错误 60 秒内合并。客户端内存队列最多 16 条，存活上限 5 分钟，退考、切换账号或关闭诊断时清空。网络错误和 5xx 最多重试两次，指数退避带抖动，壳收到 429 按 Retry-After 等待或丢弃，原生端收到 429 停止本次诊断。登录后每分钟每个会话最多 20 次，试点项目上限为 240 次，全量模式为 1800 次，按事件 ID 去重 5 分钟，经 128 条内存队列异步发送到 Relay。Relay 返回 429 触发项目冷却。202 仅表示已接收。队列满、断网或 Sentry 故障时允许丢失，任何阶段都不阻塞考试。
- **启停**　服务端与浏览器各有关闭开关。独立部署默认关闭，生产通过 Pulumi 显式开启。Sentry 当前事件保留配置为 30 天。无法访问控制面、未登录或启动过早时，上报可能缺失，使用本地诊断补充。

## 本地验证

在 `byod_server` 下执行以下命令。通过 `BYOD_TEST_DATABASE_URL` 指向隔离 PostgreSQL 运行数据库集成测试。未显式设置 `BYOD_TEST_SENTRY_DSN` 时，测试使用本机假 Relay。

```sh
node --test exam-ui/diagnostics.test.mjs
go test -race -count=1 ./...
go vet ./...
helm lint helm/byod-server
```

修改壳后使用 `admin-ui/node_modules/.bin/tsc exam-ui/app.ts --target ES2022 --module ES2022 --lib DOM,ES2022 --skipLibCheck --outDir exam-ui/dist`，同步 `index.html`。测试实际嵌入的 JS。需要验证南京 Relay 时只在隔离库上运行 `TestDiagnosticPostgres`，用临时环境传入项目 public DSN，通过事件 ID 核对 Sentry 事件，检查无 request 上下文、用户 IP 和敏感字段。禁止把 DSN 和凭据写进命令历史或源码。

Windows 验证按 [原生隔离环境](vless-xhttp-validation.md) 配置临时用户目录、回环端口、CDP、临时证书 SPKI。额外设置 `BYOD_NATIVE_DIAGNOSTICS=1`，为测试进程增加 `--ip-address-space-overrides=127.0.0.1:<测试转发端口>=public`。下列命令从项目根目录执行。

```sh
node build/smoke-native-audit.mjs "$fixture" "$cdp" "$outer" --diagnostics
node build/smoke-native-audit.mjs "$fixture" "$cdp" "$outer" --no-diagnostics
```

第一条使用默认普通窗口，第二条分别用 `--byod-disable-diagnostics` 的普通窗口和默认无痕窗口，验证零请求。每次用新测试进程。另可在同一个一次性配置文件夹上依次用 `--crash-browser`、`--recover-browser`、`--clean-browser`，每步启动新的隔离进程。第一步会故意终止整个测试浏览器，绝不可使用日常浏览器或个人配置文件。离线运行 `python3 build/verify-windows-symbols.py --root src --out src\out\Grips` 比对两组 DLL/PDB 的 GUID 和 age。可提供模块相对测试地址 `--browser-rva` 或 `--renderer-rva` 检查函数和行号。全程不上传符号。

## 合成验证记录

2026-12-19，Windows 160.0.8195.45 增量构建通过补丁重放与 253 个文件的哈希校验。隔离浏览器与本机控制面、假 Relay 实测了考试列表 503、策略拒绝、策略恢复循环、VLESS 响应前断开、直连和隧道主文档错误、渲染进程崩溃、关页与过期。另用一次性配置文件夹验证浏览器崩溃后在下一次获准考试报告一次，再正常退出和启动未重复。显式关闭的普通窗口和无痕窗口合计零次诊断请求。

隔离 PostgreSQL 的控制面用一个合成事件验证了南京 Sentry 入库。回读 `BYOD network.vless_response.early_close`，未发现用户 IP 和 HTTP 请求上下文，已清理测试 Issue。该轮验证未经过生产控制面 Pod。

## 验收与发布

1. 用假的 Relay 检查出站请求体和请求头。输入带凭证的 URL、邮箱、令牌、考试名称及伪造的 request ID，验证均未出现。普通浏览、无痕窗口、登录页内容和非考试标签页都不采集。
2. 控制面与动态考试壳先行。覆盖空列表、401、403、409 可恢复、410、无效 JSON、5xx、超时和交卷结果未知。验证每个异常只产生预期的 Issue，业务结果和请求次数保持不变。
3. 原生阶段扩展 [审计测试](../build/smoke-native-audit.mjs) 与 [XHTTP 测试](../build/smoke-native-xhttp.mjs)。覆盖正常关页、故意触发渲染进程崩溃、策略回退、XHTTP 200 后提前断开和直连失败。核对审计事件不受影响。
4. 模拟 Relay 不可达、429、重复事件、控制面重启和用户切换。验证不续期、不自动交卷、不阻塞导航、不跨账号发送、不产生上报错误循环。
5. 灰度先检查事件内容、重复率和分组质量。告警以交卷异常、首次进入失败、渲染崩溃和隧道建立失败为优先，结合操作量设置最小样本量，避免单台机器反复重试触发群体告警。

## 南京生产发布记录

2026-12-19 发布 [服务端 0634b13](https://github.com/Bit-Precise/byod-server/commit/0634b1330e34ae9c8712042a3de8dd162bd06854)，Helm revision 43，镜像和 Chart 均为 `0.0.0-ci.83`。生产对全部用户启用。Windows 安装器 `BYOD-Browser-Setup-160.0.8195.45-signed-20261219.exe` 由 Bit Precise, LLC 签名，SHA-256 为 `bf3eb542de6222a039da6ca2a0847808a8157256a4f62760ea02c2b695f28deb`。临时用户目录安装成功，26 个文件哈希与两份快捷方式通过验证。签名版普通考试窗口、关闭开关和无痕模式均通过原生回归。

使用安装器的同一份 C# 源代码从隔离环境调用生产入口，已在 [Sentry](https://sentry.nj.cs.ac.cn/organizations/sentry/issues/31/) 回读一条 `BYOD installer.setup.started`，事件级别为 info，环境为 production，不含用户 IP 或请求上下文。诊断码 `7f545e03b858` 为合成验证，统计真实安装时应排除。未操作真实学生账号。

同日生成了全机安装版 `BYOD-Browser-Setup-160.0.8195.45-machine-signed-20261219.exe`，SHA-256 为 `ff6e2577eebbd012554ad93ecd48bcf5d472b04612e09eaf4dd2d876b9379c8d`。该包沿用已验证的浏览器二进制，重新签名安装向导和卸载程序。普通权限向导负责上报，用户点击安装时才请求管理员授权，取消授权记为 `installer.install.cancelled`。提权进程不重复发送安装事件。安装器版本字段仍为 `160.0.8195.45`，仅凭版本无法区分这两个安装包。


### 安装耗时版

2026-12-19，控制面 [6c22e25](https://github.com/Bit-Precise/byod-server/commit/6c22e25f3ba2b875ffe2d67768639159e399d7af) 发布为 `0.0.0-ci.84`，BYOD Helm revision 44，Sentry revision 9。全机安装版 `BYOD-Browser-Setup-160.0.8195.45-machine-traces-signed-20261219.exe` 的 SHA-256 为 `fbc53318f1672838ce02875dfd00eb8ed741ffe88fd39d494e7ac16c4d7e20b9`。

[Windows 隔离验证](https://sentry.nj.cs.ac.cn:10062/organizations/sentry/explore/traces/trace/73e38ec4daea1ec52dce0e15f73eefe4/?project=2&timestamp=1797691534.979) 通过签名包中的诊断和安装组件向生产入口上报。三个事件关联到同一条 Trace，根 Span 耗时 10122 ms，六个子阶段分别为 5、9561、2、246、307、1 ms。测试使用临时目录，未进入交互式 UAC 或清理真实旧版本。排查真实安装时排除这条验证记录。常规 `--test-install` 仍不发送诊断。


### 浏览器性能追踪版

2026-12-20，控制面 [0d4fa1e](https://github.com/Bit-Precise/byod-server/commit/0d4fa1e) 随 Helm 版本 `0.0.0-ci.87` 部署在南京，revision 47。Windows 全机安装包为 `BYOD-Browser-Setup-160.0.8195.45-machine-browser-spans-signed-20261219.exe`，构建指纹前缀 `f024ae6f467c`，SHA-256 为 `f4785dcd576614b109c0b4219f397649f849c640def921819259e0377b331ce5`。旧版与新版的 Chromium 版本号相同，核对时使用文件名和哈希。

[签名包的普通窗口启动](https://sentry.nj.cs.ac.cn:10062/organizations/sentry/explore/traces/trace/334f5eec5264415d9a4f0125ff8d5490/?project=2&timestamp=1797696226.219) 连接生产入口。进程启动到桥接 768 ms，桥接到考试入口 352 ms，合计 1120 ms。该次验证没有登录学生账号。另有 8 条验证用 Trace 和 23 个 Span 写入 `synthetic` 环境，其中包括 [XHTTP 重叠阶段](https://sentry.nj.cs.ac.cn:10062/organizations/sentry/explore/traces/trace/7d3bc99ce87044d6a3f3e8140fdfe758/?project=2&timestamp=1797696046)。真实浏览器对隔离控制面和测试 Relay 完成了 XHTTP 成功和失败、渲染器崩溃、进程崩溃及下次启动补报验证。禁用诊断和无痕窗口没有发送诊断请求。
