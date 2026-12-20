# BYOD Browser · Chromium 160.0.8195.45

2026-12-19 核对了 [Chromium Dash 的 Windows Stable 发布记录](https://chromiumdash.appspot.com/fetch_releases?channel=Stable&platform=Windows&num=10)
和 [Chrome Version History](https://versionhistory.googleapis.com/v1/chrome/platforms/win/channels/stable/versions)。
按已发布的最高稳定版本选取 160.0.8195.45。分批推送期间 159 也有更新。

| 项目 | 值 |
| --- | --- |
| 官方提交 | [`c939902b6dafdbe4085a31c5703569f2efd56588`](https://chromium.googlesource.com/chromium/src/+/c939902b6dafdbe4085a31c5703569f2efd56588) |
| 本地源码分支 | `byod/160`（Windows）/ `byod/160-macos`（macOS） |
| 校验记录 | [Windows 源码快照](../../build/chromium-160-source-snapshot.json) / [macOS 源码快照](../../build/chromium-160-macos-source-snapshot.json) |
| 构建参数 | [chromium-160-args.gn](../../build/chromium-160-args.gn) / [chromium-160-macos-args.gn](../../build/chromium-160-macos-args.gn) |

## 重建源码

在 Windows 的新目录中准备 depot_tools、Visual Studio 和 Windows SDK。
下面以 `byod-tools` 为此工具仓库的路径。Git 应使用 LF 检出 Chromium。

```cmd
git -c core.autocrlf=false clone --depth=1 --single-branch --branch 160.0.8195.45 https://chromium.googlesource.com/chromium/src.git src
git -C src config core.autocrlf false
git -C src rev-parse HEAD
git -C src switch -c byod/160
git -C src apply --check --index --whitespace=error-all "..\byod-tools\patches\chromium-160\1600-byod.patch"
git -C src apply --index --whitespace=error-all "..\byod-tools\patches\chromium-160\1600-byod.patch"
python3 byod-tools\build\verify-chromium-source.py --root src --replay
```

确认 `rev-parse` 输出与上表一致。每步成功后再执行下一步。
补丁包含 BYOD 功能、页面审计、关闭标签页处理、Google 服务移除和[默认关闭的故障诊断](../../docs/browser-telemetry.md)。
在干净上游上仅应用这一个补丁。已有 `byod/160` 工作树可直接校验。
校验器在临时索引里重放补丁并比对整个 Git tree、改动文件列表和 SHA-256。
主仓库的 tree 包含 DEPS 引用的 gitlink，依赖内容仍须单独同步。

## Windows 构建

在 `src` 的同级目录保存以下 `.gclient`，从该目录执行后续命令。
构建脚本使用本机 Windows 工具链。160 指定的 SDK 目录为 `10.0.28000.0`。

```python
solutions = [{
    "name": "src",
    "managed": False,
    "url": "https://chromium.googlesource.com/chromium/src.git",
    "custom_deps": {},
    "custom_vars": {},
}]
```

```cmd
set DEPOT_TOOLS_WIN_TOOLCHAIN=0
gclient sync --nohooks --jobs=8 --no-history
gclient runhooks
byod-tools\build\build-chromium-160.cmd src prepare
byod-tools\build\build-chromium-160.cmd src build
```

`prepare` 校验源码、备份已有 Ninja 日志、生成 GN 文件并预演 `chrome` 目标。
检查预演日志后使用 `build` 编译，它会再次检查输入，成功后写入并复核产物清单，
用临时用户目录测试导航、fetch 和 JavaScript 暴露的 UA。请保留旧版输出目录，
160 使用自己的 `src\out\Grips`。签名及安装包测试独立进行。
脚本直接调用 Chromium 随附的 Ninja，默认并行 8 个任务。
可用正整数环境变量 `BYOD_NINJA_JOBS` 调整并发度，无需改变 GN 参数或清理输出。

## 迁移和验证范围

- 菜单使用 BrowserActions 进入 Connect，全屏策略移到 BrowserViewExclusiveAccessContext。
  保留 Chromium 的 WebUI 绑定检查、启动 URL 限制和文件写入后的隔离流程。
- 保留 `BYODBrowser/<完整版本>`、受信任的 `grips://` 页面、指定 `tunnel_hosts`
  的 VLESS over XHTTP 和页面级审计。新增的浏览器测试覆盖受信任入口、同标签页
  Connect 跳转和未知考试域名拒绝。
- 用干净的 160 源码重新提取了 561 条网络注解。
  [服务清单](google-services-manifest.json) 可通过
  [生成工具](../../build/generate-google-service-guard.py) 的 `--from-manifest`
  模式重建相同的网络检查头文件。打包保留
  [ungoogled-chromium 许可](../google-services/LICENSE.ungoogled-chromium)。
- Windows 已完成依赖同步和 hooks。GN 使用 `--fail-on-unused-args` 生成
  37,678 个目标，首次 `ninja -n chrome` 预演包含 58,939 步。Grips 和
  Grips 浏览器测试目标都通过了 GN 头文件依赖检查。
- 第一版 Windows 构建 `44200b0e8182` 的原生 XHTTP 测试失败，请勿用于考试。
  160 默认启用 `kRestrictProxyPorts`，
  会拒绝旧版内部代理标记的端口 1。当前补丁让网络服务和审计共用
  `byod-xhttp.invalid:443` 标记，保留 Chromium 端口检查，实际服务地址仍由
  考试会话下发。新增 `NetUtilTest.ByodTunnelMarkerUsesAllowedProxyPort` 回归测试。
  修复后从官方提交重放补丁并校验了全部 253 个改动文件。
- Windows 修复版 `381f9cb76852` 增量编译完成。Ninja 只需执行 7 步，涉及
  2 个 C++ 文件。导航、fetch、JavaScript 都返回 `BYODBrowser/160.0.8195.45`。
  设置页、Connect 跳转、Grips 消息桥、新标签页和模拟网站访问通过。
  本次 NetLog 中没有命中受限服务的请求，无法据此证明已拦截所有服务。
- 原生 XHTTP 在 HTTP/1.1 和 HTTP/2 下各完成 12 个并发请求、2,949,120 字节回显。
  清除策略后活跃流归零，内层 TLS 拒绝不受信任的源站证书。全屏进入、锁定和退出通过。
  页面审计验证了 22 条事件，包括隧道和直连区分、重定向、缓存、URL 脱敏和离开原因。
- 使用临时用户目录和回环测试服务。测试脚本通过 CDP 注入合成的考试配置，
  仅在测试进程中信任指定的临时证书。线上 OIDC 登录和真实考试流程未验证。
  运行三项冒烟测试时请把 `build/wait-for-grips.mjs` 放在脚本同一目录，
  确保考试页面已经提交且消息桥已就绪，再通过 WebUI 发送配置。
- 最终源码 `72334974ff2d` 将网络单元测试调整为通过测试委托读取请求状态。
  `chrome` 目标无需重编，六个核心文件的哈希与修复版一致。构建和打包清单已包含
  独立的 `chrome_renderer.dll`。Windows 和 Linux 各通过 50 项工具测试。
- Windows 上运行了 6 项 `net_unittests`，全部通过。它们验证内部路由标记的端口、
  Chromium 受限端口规则、Google 服务请求在触网前被拒绝，以及普通网站请求仍然可用。
  在 Chromium 的 `src` 目录可按以下步骤复验。

```cmd
third_party\ninja\ninja.exe -C out\Grips -n net_unittests
third_party\ninja\ninja.exe -C out\Grips -j16 net_unittests
out\Grips\net_unittests.exe --gtest_filter=NetUtilTest.ByodTunnelMarkerUsesAllowedProxyPort:NetUtilTest.RestrictedAbusePorts*:URLRequestTest.ByodGoogleService*
```

## Windows 测试包

2026-12-19 生成了未签名的 `BYOD-Browser-Setup-160.0.8195.45-test-unsigned-20261219.exe`，
大小为 425,486,848 字节。SHA-256 为
`1edf0229317d89f5bc8407c6da099af053d05d4e778c7d4d267c93f671ad30a8`。
本机 IExpress 返回 1 后，打包脚本使用 .NET 自解压程序。
已从安装包提取内嵌 ZIP，逐一比对 GN 清单中的 264 个运行文件，并用临时用户目录
启动提取的浏览器验证 UA。此验证未运行安装脚本、创建快捷方式或更改已安装的浏览器。

### 中文安装向导

同一 Chromium 构建已重新打包为 `BYOD-Browser-Setup-160.0.8195.45-Wizard-unsigned-20261219.exe`，
大小为 425,724,928 字节，SHA-256 为
`807ab18ba635e00ac166aa8a1c574ff88c852b669a23fa419d7c548925ed05d3`。
双击后先显示欢迎页，点击安装后才解压。此包未签名。
Windows 临时目录测试覆盖首次安装、按路径关闭测试进程、取消、文件占用回滚、
同版本重装、快捷方式和卸载文件清单。已校验 268 个安装文件并启动浏览器验证 UA。
测试跳过了真实桌面快捷方式和 Windows 卸载注册表写入。

## Windows 正式签名安装包（自定义图标 + 窗口/全屏审计版）

2026-12-20 基于 Git tree `000f4da1e7e315ba4a01c6cb650457fdb7fc95d6`（258 个改动文件 SHA-256 全部校验通过）增量编译并完成 Azure Artifact Signing 代码签名与时间戳验证：

- **Windows 自定义图标与磁贴**：替换 `chrome/app/theme/chromium/win/chromium.ico`、`app_list.ico`（9 档 32-bit DIB+PNG 帧）、开始菜单磁贴 `tiles/Logo.png`、`SmallLogo.png`，自增 `kCurrentProfileIconVersion = 12`，并在安装/卸载时刷新 Explorer 图标缓存。
- **签名安装包与校验和**：`BYOD-Browser-Setup-160.0.8195.45-windows-x64.exe`（`Bit Precise, LLC` 签名 + RFC3161 时间戳），SHA-256 为 `b249d0782a27d6d0d002d5c6b45c76dc7df4aa42a2791ed18baa22ba8ddb30db`。

## macOS Apple Silicon (`arm64`) 构建与 DMG 安装包

2026-12-20 基于同一官方提交 `c939902b6dafdbe4085a31c5703569f2efd56588` 完成 macOS `arm64` 移植、编译、原生回归验证与 `.dmg` 打包（详见 [macOS 构建与打包流程](../../docs/chromium-macos-build-workflow.md)）：

- **源码树与补丁**：重放 `1600-byod.patch` + `1601-macos-port.patch` 得到 Git tree `2272c2e3598b6a19a33981c3b65ae74cd4ba3ba6`（共校验 263 个改动文件 SHA-256，包含 macOS IOKit 设备上下文采集、`"BYOD Browser Safe Storage"` 钥匙串隔离以及双端非打断式窗口焦点/可见性/全屏进出审计采集）；在未安装独立 `MetalToolchain` 的 Xcode 27 环境下对 `third_party/angle` 叠加 `1602-angle-metal-runtime-shaders.patch` 启用运行时 Metal 着色器编译。
- **签名公证产物与校验和**：`dist/BYOD-Browser-160.0.8195.45-macos-arm64.dmg`（由 `Developer ID Application: Bit Precise, LLC (G8Z6AQG2D6)` 签名并通过 Apple Notary 公证及 Stapling），SHA-256 为 `21d382c12e534acc53f9ec21b46a71d9d0ebd7ad365b35e950e1f26742d6b2b9`。
- **验证覆盖**：6 项 `net_unittests`、UA 冒烟测试、Google-free 本地 UI 与 NetLog 拦截审计、原生 VLESS over XHTTP（HTTP/1.1 与 HTTP/2.0 各 12 并发 2,949,120 字节回显及内层不受信任证书拒绝）、34 条页面级导航及非打断式窗口/可见性/全屏审计与诊断隐私校验、`--byod-disable-diagnostics` 与无痕模式零诊断请求、以及 macOS 本地 Crashpad minidump 捕获与重启后单次 `previous_crash` 恢复上报全部通过。
