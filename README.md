# BYOD Exam Browser

基于 Fork Chromium 的 BYOD 考试浏览器（Windows + macOS）。

当前源码基于 Windows Stable **Chromium 160.0.8195.45**。
从官方版本构建请使用 [160 补丁和验证记录](patches/chromium-160/README.md)。
公开 fork [`Bit-Precise/byod-browser`](https://github.com/Bit-Precise/byod-browser)
的 `byod/tools` 保存补丁及构建工具。
[`byod/155`](https://github.com/Bit-Precise/byod-browser/tree/byod/155)
保留上一次完成签名测试的 Chromium 155.0.8059.40 源码。
源码获取、依赖同步及快照校验见 [Chromium 源码说明](docs/chromium-source.md)。

## 目录

- [`docs/superpowers/specs/`](docs/superpowers/specs/) — 架构设计与 spec
- [`docs/superpowers/plans/`](docs/superpowers/plans/) — 实施计划（roadmap + P0..P11）
- [`docs/development/`](docs/development/) — 开发者环境搭建、patch 流程、rebase 手册
- [`patches/`](patches/) — Chromium 补丁集（P1 交付）
- [`build/`](build/) — 构建脚本与 gn args
- [`ci/`](ci/) — CI 配置
- [`Bit-Precise/byod-server`](https://github.com/Bit-Precise/byod-server) — 独立维护的 BYOD 中台
- [中台 Helm chart](https://github.com/Bit-Precise/byod-server/tree/main/helm/byod-server) — Go 中台 Helm chart
- [`docs/byod-server-contract.md`](docs/byod-server-contract.md) — 中台与 grips://exam 接口契约

## 快速开始

见 [Chromium 源码说明](docs/chromium-source.md)、
[Windows 构建流程](docs/chromium-build-workflow.md) 和
[macOS 构建与 DMG 打包流程](docs/chromium-macos-build-workflow.md)。

### Connect 登录

BYOD Browser 不会把 Connect 账号伪装成 Chromium 的 GAIA/Google 账号，也不
会把 Connect cookie 复制到考试站点。打开 `grips://login` 后，浏览器会在当前
profile 的当前标签页顶层打开 `https://connect.cs.ac.cn/`；登录 cookie 因此由
Chromium 正常保存。头像菜单、设置页以及浏览器命令中的 Chromium 登录/重新
认证入口在 BYOD 构建中也会导航到同一个 `grips://login` 页面，不再启动
Google 登录流程。之后打开 `grips://exam.cs.ac.cn` 时，Chromium 只提供一个极小的
native shell，实际考试壳 UI 从 `https://exam.cs.ac.cn` 动态加载；中台会按 OIDC 身份列出该用户
关联的考试；选择考试后，`connect.cs.ac.cn` 作为 OIDC issuer，Connect 的现有会话会自动完成 SSO，
考试回调仍由 `exam.cs.ac.cn/oidc/callback` 服务端验证。

这条路径保留 Chromium 原生 Google Sign-in/DICE/Sync 协议实现，避免把 Google
专有 token、scope 和 profile identity 模型替换成不兼容的自定义协议；只有
面向用户的登录入口改为 Connect，BYOD 考试身份与浏览器 profile 的 Connect
Web 会话仍通过标准 OIDC SSO 解耦协作。

BYOD 构建无需 Google API key。Chromium 160 的完整补丁已包含启动提示移除、
Google 服务开关和网络请求限制。可在 [160 服务清单](patches/chromium-160/google-services-manifest.json)
中查看受限的网络注解。Connect/OIDC 登录仍使用浏览器的正常 HTTPS 请求。

### 生成 Windows 安装包

先完成 [Chromium 160 构建和验证](patches/chromium-160/README.md)。
在 Windows 的 `src` 同级目录运行以下命令，每一步成功后再继续。示例假定工具仓库目录为 `byod-tools`。

```cmd
python3 byod-tools\build\verify-chromium-source.py --root src
python3 byod-tools\grips_build_manifest.py verify --root src --out src\out\Grips
cd src
gn desc out\Grips //chrome:chrome runtime_deps > out\Grips\chrome-runtime-deps.txt
cd ..
python3 byod-tools\make-byod-installer.py ^
  --root src --out src\out\Grips ^
  --runtime-deps src\out\Grips\chrome-runtime-deps.txt ^
  --output dist\BYOD-Browser-Setup-160.0.8195.45.exe ^
  --version 160.0.8195.45
```

脚本会先校验 `byod-build-manifest.json` 中的 SHA-256，避免把不同构建的
`chrome.exe`、`chrome.dll`、`chrome_renderer.dll` 或 pak 文件混装进安装包。
以上命令生成单文件中文安装向导和同名 .sha256 校验文件，默认不签名。
打包机需要 Windows 自带的 .NET Framework 4.8、WPF 和 C# 编译器。
请保留 `build/windows-installer/` 目录、`grips_build_manifest.py` 和项目许可文件。
只更新向导时可复用已验证的 Chromium 输出。

新版向导从启动时起发送固定的安装阶段、耗时、版本和结果，不含机器名、文件路径和原始异常。普通考试窗口默认支持故障诊断，无痕窗口关闭。生产采集范围、版本白名单、关闭开关和测试方式见[诊断说明](docs/browser-telemetry.md)。

1. 欢迎页显示版本，并自动识别已安装的版本。
2. 安装选项页显示所需空间和 `%ProgramFiles%\BYOD Browser`（通常为 `C:\Program Files\BYOD Browser`）。
   向导为所有用户创建开始菜单入口，可选创建公共桌面快捷方式。请先保存工作，
   点击安装后按 Windows 提示授权。取消授权会返回安装选项。
3. 安装页按实际写入字节显示进度，在临时目录解压、逐项校验 SHA-256，
   此阶段可取消。校验成功后只关闭目标路径中的 BYOD Browser 进程，
   替换程序文件并创建快捷方式。替换失败时，向导会尝试恢复旧文件。
4. 系统安装成功后，普通权限的向导清理当前用户旧版的快捷方式、已识别的程序文件和卸载记录，
   保留个人数据和不在清单中的文件。其他 Windows 账户的旧版仍需由各自处理。
5. 完成页可选择以当前用户身份打开 `grips://exam.cs.ac.cn/`。快捷方式直接指向
   `chrome.exe`，沿用原来的 Chromium 用户配置。请直接双击安装包，手动以管理员身份
   启动时会跳过单用户清理和自动启动。通过 Windows 设置的“应用 → 已安装的应用”
   卸载时需要管理员权限，移除系统程序及公共快捷方式，每位用户的浏览器数据都会保留。

打包时 `--no-launch` 隐藏完成页启动选项，`--keep-work` 保留临时目录。
如果要复用打包命令并保留旧文件，请通过 `--work-dir` 指定一个新目录。

拿到安装包后也可以直接双击 [`test-byod-installer.bat`](test-byod-installer.bat)
做冒烟测试。它会自动寻找当前目录或 `dist\\` 下的安装器，校验同名 `.sha256`
文件（如果存在），使用向导的 `--test-install` 参数在临时 `%LOCALAPPDATA%` 下安装，并验证核心运行时文件和
manifest；测试目录默认保留以便排查，传入 `/cleanup /nopause` 可在命令行测试后
自动清理且不暂停窗口。

安装并实际启动浏览器则双击 [`run-byod-browser.bat`](run-byod-browser.bat)。
它会从 `%ProgramFiles%\BYOD Browser` 启动程序，继续使用 BAT 专用的
`%LOCALAPPDATA%\BYOD Browser\User Data`，然后打开 `grips://exam.cs.ac.cn/`。也可以把 URL 作为
第一个参数传入，例如 `run-byod-browser.bat grips://login/`。这个脚本会真实
启动浏览器，适合做 Connect 登录和考试壳联调。

### 生成 macOS 安装镜像（Apple Silicon arm64）

先按 [macOS 构建与 DMG 打包流程](docs/chromium-macos-build-workflow.md) 应用
`1600-byod.patch` + `1601-macos-port.patch`，并使用
[`build/build-chromium-160-macos.sh`](build/build-chromium-160-macos.sh) 完成 `Chromium.app` 构建和校验。
随后在 `src` 同级目录生成 `.dmg`：

```bash
python3 byod-tools/build/verify-chromium-source.py --root src --platform macos
python3 byod-tools/grips_build_manifest.py verify --root src --out src/out/Grips
python3 byod-tools/make-byod-macos-dmg.py \
  --root src --out src/out/Grips \
  --output dist/BYOD-Browser-160.0.8195.45-macos-arm64.dmg \
  --version 160.0.8195.45
```

`make-byod-macos-dmg.py` 会先校验 `out/Grips/byod-build-manifest.json`，在独立暂存区生成
`BYOD Browser.app`（`CFBundleIdentifier = cn.ac.cs.byod-browser`、`CrProductDirName = BYOD Browser`、
注册 `grips://` 协议、内置 BYOD 图标与开源许可证），由内向外执行 `codesign`（默认 ad-hoc 签名，
传入 `--codesign-identity "Developer ID Application: ..."` 可做正式签名），并生成压缩 `.dmg` 及 `.dmg.sha256`。
使用 [`run-byod-browser.sh`](run-byod-browser.sh) 可自动挂载 `.dmg` 安装到 `/Applications/BYOD Browser.app` 并打开考试入口。

### Azure Artifact Signing

签名是已有构建产物的后处理，不运行 GN/Ninja，也不修改 `out\Grips`。
安装 [微软签名客户端工具](https://learn.microsoft.com/azure/artifact-signing/how-to-signing-integrations)
和 Azure CLI 后，执行签名的身份需要有对应证书配置上的
`Artifact Signing Certificate Profile Signer` 权限。Windows SSH 会话应使用禁用
WAM 的设备码登录（在 CMD 中执行）：

```cmd
set AZURE_CORE_ENABLE_BROKER_ON_WINDOWS=false
az login --tenant <tenant-id> --use-device-code --scope https://codesigning.azure.net/.default
```

将前述打包工具和相对路径 `build\sign-windows-artifacts.ps1` 一起复制到 Windows。
`build\azure-signing.metadata.json` 记录本项目的 West US 2 账号和 Public Trust
证书配置，不包含密钥。打包时在原有命令后添加以下参数（工具路径按实际安装位置填写）：

```cmd
  --signing-metadata "C:\path\build\azure-signing.metadata.json" ^
  --signtool "C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\signtool.exe" ^
  --signing-dlib "%LOCALAPPDATA%\Microsoft\MicrosoftArtifactSigningClientTools\Azure.CodeSigning.Dlib.dll" ^
  --signing-publisher "Bit Precise, LLC"
```

流程为：校验构建 → 复制运行时 → 签名副本中的 EXE/DLL → 更新包内 manifest →
打包 → 签名安装器 → 生成 `.exe.sha256`。已有有效的第三方签名保持不变；遇到无效
签名会停止。每个新签名都包含 RFC3161 时间戳并验证发布者。包内 manifest 的
`build_files` 保留原始构建哈希，`files` 记录最终打包文件哈希。
Azure CLI 的禁用 WAM 设置在签名子进程中生效，不改变全局 Azure 配置。

`build/verify-signed-installer.ps1` 可验证当前 WPF 安装向导的签名、时间戳、
内嵌 ZIP 和 manifest，同时确认原构建及第三方签名文件未改变，不执行安装或改写
快捷方式。启动冒烟测试应在交互式 Windows 会话中运行；这台构建机通过 SSH 的
Session 0 启动有签名和无签名版本时，均可能遇到 `USER32.dll` 初始化失败。

## 中台镜像与 Helm 发布

独立的 [`Bit-Precise/byod-server`](https://github.com/Bit-Precise/byod-server) 仓库中的
GitHub Actions 会在 middleware 变更或版本 tag 时运行 Go 测试、构建并推送：

- `ghcr.io/<GitHub owner>/byod-server:<tag>`
- `oci://ghcr.io/<GitHub owner>/charts/byod-server:<chart version>`

工作流使用 GitHub Actions 内置的 `GITHUB_TOKEN`，仓库需要开启 Actions 的
`packages: write` 权限。`/root/k8s` 的 `nj-prod` Pulumi stack 已接入该 OCI chart；
部署前请按 [nj-prod 配置说明](/root/k8s/stacks/byod-server.md) 设置 OIDC、回源和策略签名密钥。

## 原生考试网络

指定 `tunnel_hosts` 的 HTTPS 请求通过 VLESS v0（`encryption=none`）over
XHTTP `packet-up` 传输到 `https://exam.cs.ac.cn/v1/xhttp/`。浏览器保留源站
TLS 校验；外层 HTTPS 复用现有 Istio listener，无 CONNECT、WSS 或本地代理端口。
服务端以随机临时 VLESS UUID 绑定考试会话并校验目标白名单。
同一服务端镜像分别以 control/data 角色运行：控制面处理登录与考试，数据面仅处理
XHTTP，共享 PostgreSQL。内部是两个 Deployment/Service，外部共用 HTTPS；数据面
当前单副本、Recreate，控制面重启不会打断数据流，数据面更新仍会中断已有连接。

详见 [接口契约](docs/byod-server-contract.md) 和
[浏览器原生补丁](patches/1302-vless-xhttp-tunnel.patch)。发布时必须配套更新
浏览器、服务端镜像/Helm 和 `/root/k8s` 路由；源码修改不代表已经部署。
构建、互通与 Windows 原生回归结果见 [验证记录](docs/vless-xhttp-validation.md)。

## 项目状态

v1 开发中，参见 [`docs/superpowers/plans/2026-07-11-byod-roadmap.md`](docs/superpowers/plans/2026-07-11-byod-roadmap.md)。
