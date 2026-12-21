# rustdesk-mini-build

面向 **Punch 单 TCP 端口跨网同屏排障**场景的 RustDesk 轻量自编译构建仓库。

本仓库不 Fork 庞大上游历史，采用 **上游版本锁定 (`upstream.env`) + 双层有序 Git Patch 队列 (`patches/`) + CI 静态零外联门禁 (`scripts/audit-zero-outbound.py`) + GitHub Actions 在线编译** 的构建模式，产出：

- **纯受控端（Headless Host）**：`rustdesk-mini-host.exe`（Windows SYSTEM 服务、原生 Win32 配置窗口和托盘）
- **精简控制端（Viewer Client）**：`rustdesk-mini-client.exe`（外科手术式精简的 Flutter Viewer，支持 `--connect ip:port`）

## 目录结构

```text
rustdesk-mini-build/
├── upstream.env                       # 锁定上游版本、commit 与 Windows 构建工具链版本
├── patches/
│   ├── README.md                      # Patch 队列命名与应用顺序约定
│   ├── hbb_common/                    # 应用于 libs/hbb_common 子模块的有序 *.patch
│   └── rustdesk/                      # 应用于 rustdesk 主仓根目录的有序 *.patch
├── scripts/
│   ├── apply-patches.ps1              # Windows / CI 主脚本：拉取上游、校验 commit 并应用 Patch
│   ├── apply-patches.py               # Linux / macOS 跨平台等价脚本（便于本地验证与测试）
│   ├── audit-zero-outbound.py         # 纯 Python 3 标准库静态源码零外联审计门禁
│   └── audit-allowlist.json           # 显式精确白名单（每条必须带 reason，严禁通配符）
├── tests/
│   └── test_audit_zero_outbound.py    # 审计门禁与 Patch 脚本自动化单元测试（unittest）
└── .github/
    └── workflows/
        └── build.yml                  # 审计、依赖预热、桥接生成、双端编译与发布
```

## 上游基线（`upstream.env`）

| 变量 | 当前锁定值 |
| --- | --- |
| `UPSTREAM_REPO` | `https://github.com/rustdesk/rustdesk.git` |
| `UPSTREAM_TAG` | `1.5.5` |
| `UPSTREAM_COMMIT` | `c8fcee54fa301850cbe22190e0c2dc38ba4f67bf` |
| `HBB_COMMON_COMMIT` | `4aa4ed26519b15ede45ca3fa5b955c687b4cd3ae` |
| `RUST_VERSION` | `1.75` |
| `LLVM_VERSION` | `15.0.6` |
| `FLUTTER_VERSION` | `3.24.5` |
| `VCPKG_COMMIT_ID` | `9e593bb18ea69cc5095e012465dcd675a822ed0d` |

## 本地使用与验证

### 1. 运行单元测试

使用 Python 3.11 或更新版本。补丁重放测试需将 `RUSTDESK_UPSTREAM_CACHE` 指向已初始化 `libs/hbb_common` 的干净上游副本，否则会跳过。

```bash
python3 -m pip install PyYAML
python3 -m unittest discover -s tests -v
```

### 2. 拉取上游并应用 Patch 队列

Windows (PowerShell 7):

```powershell
pwsh -File scripts/apply-patches.ps1 -UpstreamDir upstream-src
# 复用已有本地上游目录且仅校验：
pwsh -File scripts/apply-patches.ps1 -UpstreamDir path\to\rustdesk -SkipClone -CheckOnly
```

Linux / macOS (Python 3):

```bash
python3 scripts/apply-patches.py --upstream-dir upstream-src
# 复用已有本地上游目录且仅校验：
python3 scripts/apply-patches.py --upstream-dir /path/to/rustdesk --skip-clone --check-only
```

### 3. 运行零外联静态源码审计

```bash
python3 scripts/audit-zero-outbound.py \
  --target upstream-src \
  --output zero-outbound-audit.txt \
  --allowlist scripts/audit-allowlist.json \
  --upstream-env upstream.env
```

审计覆盖 `src/`、`libs/`、`flutter/lib/` 等有效构建源码路径，检出三类高危原语：

1. **硬编码公网域名 (`public-domain`)**：`rustdesk.com/org/net/io`、`api.github.com`、`github.com/rustdesk/rustdesk/releases`、公网 `stun.*` 域名。
2. **UDP / 局域网广播原语 (`udp-lan`)**：`UdpSocket`、`RawDatagramSocket`、`bind_udp`/`framed_udp`/`new_udp`、`mdns`/多播原语、`224.0.0.251`/`239.255.255.250`/`255.255.255.255`。
3. **外部 HTTP 客户端与自动更新 (`http-update`)**：`reqwest::`、`http_request`/`ureq::`/`hyper::Client`、`check_software_update`/`download_new_version`、`package:http/http.dart`/`HttpClient`/`Dio`。

检出任意未豁免违规时，脚本输出完整报告 `zero-outbound-audit.txt` 并以退出码 `1` 阻断 CI。

## 白名单规范（`scripts/audit-allowlist.json`）

- 仅允许**精确相对路径**（如 `libs/hbb_common/src/lib.rs`）与**精确 `rule_id`** 豁免；
- 严禁使用 `*`、`?`、`[`、`]` 通配符或 `..` 路径穿越；
- 每条豁免必须填写明确的 `reason`（至少 4 个字符），可选 `match_substring` 进一步收窄范围；
- 配置违规时脚本直接以退出码 `2` 失败。

## Windows x64 构建和发布

在 Actions 的 **RustDesk Mini Build** 中选择分支后运行。首次可勾选 `warm_cache_only`，只做单测、补丁校验、审计和静态视频库预热。常规运行也会自动补齐冷缓存。建议在默认分支预热，其他分支的缓存受 GitHub 引用范围限制。

1. `prepare-and-audit` 在 Linux 上用 PowerShell 应用完整队列。审计通过才打包源码，保留 `.cargo` 和 `.github`，排除 Git 元数据。
2. `warm-vcpkg-cache` 在 Windows 上用 `vcpkg-manifest.json` 替换上游清单，复用上游 overlay。主机与目标 triplet 均为 `x64-windows-static`。缓存键取决于 `upstream.env` 和清单内容，缓存目录为 `C:\mini-vcpkg\installed`。编译后清理中间文件。两个编译任务只恢复精确匹配的缓存，若被驱逐或保存失败，请检查缓存配额后重新预热。
3. `generate-bridge` 并行使用 Linux、Flutter 3.22.3、cargo-expand 1.0.95 和 flutter_rust_bridge_codegen 1.80.1。仅把生成的 Rust 和 Dart 文件交给控制端，生成时修改的依赖锁不进入 Windows 构建。
4. 两端各自在 Windows x64 MSVC 环境还原源码和依赖，使用 `upstream.env` 指定的 Rust 和 LLVM，设置 `LIBCLANG_PATH`、`VCPKG_ROOT`。控制端另装 Flutter 3.24.5，校验并替换上游 Windows 引擎、应用下拉菜单补丁和解析锁定的 Dart 依赖。精确命令见 `.github/workflows/build.yml` 和 `.github/actions/windows-build/action.yml`。

准备好对应环境后，在打过补丁的上游根目录分别执行以下命令。Host 无需 Flutter SDK。

```powershell
cargo build --release --bin rustdesk-mini-host --no-default-features --features hwcodec,vram
```

```powershell
cargo build --release --lib --no-default-features --features flutter,hwcodec,vram
cargo build --release -p dylib_virtual_display
Set-Location flutter
flutter build windows --release
```

Host 取 `target/release/rustdesk-mini-host.exe`。Client 由 CMake 自动安装 `target/release/librustdesk.dll`，再将 `target/release/dylib_virtual_display.dll` 复制到 `flutter/build/windows/x64/runner/Release/`，旧版布局省略 `x64/`。保留整个运行目录。

分支推送和默认手动构建只上传 Actions 产物。推送 `v*` 标签自动发布。手动发布需填写 `release_tag`、关闭 `dry_run` 和 `warm_cache_only`。`release` 产物和正式 Release 都包含四个文件。

- `rustdesk-mini-host-win-x64.zip` 包含 Host、安装和卸载脚本、示例配置。
- `rustdesk-mini-client-win-x64.zip` 包含 Viewer、运行时和插件 DLL、`data/`。
- `SHA256SUMS.txt` 给出两份 ZIP 和解压后两个主程序的 SHA-256，可用 `Get-FileHash` 核验。
- `zero-outbound-audit.txt` 记录静态源码审计结果。运行时网络行为仍需在目标机验证。

## Windows 绿色部署

1. 解压 Host 包，双击 `rustdesk-mini-host.exe`。首次安装时接受 UAC 提权，窗口会预选第一个活跃的内网 IPv4，找不到时使用 `127.0.0.1`。确认监听地址与端口（默认 `21118`）。
2. 用逗号或换行填写允许接入的源 IP 或 CIDR，例如 `10.0.6.1/32`。留空会允许任意来源尝试认证。输入永久密码，或点击「随机生成」后复制保存。
3. 点击「安装并启动」。点击「复制防火墙命令」可按当前表单生成入站放行和出站阻断规则，审核后在管理员 PowerShell 中手动执行。
4. 再次双击程序、双击托盘图标或选择「查看状态 / 配置…」即可查看服务、连接与网络配置。普通用户点击「以管理员身份修改配置」并通过 UAC 后可编辑。密码留空沿用原密码，点击「保存并重启服务」使修改生效。

「卸载服务」默认保留配置。勾选删除选项会清除配置与密钥。退出程序后可手动删除 `%ProgramFiles%\rustdesk-mini`。Mini 的用户数据位于 `%AppData%\RustDeskMini\`，与原版 RustDesk 分目录共存。

### 运维自动化

在管理员权限下使用 `rustdesk-mini-host.exe --install --listen 10.0.6.2 --port 21118 --allowed-ips 10.0.6.1/32 --password-stdin --start` 静默安装并启动，从标准输入传入一行密码。升级时可省略 `--password-stdin` 沿用密码。使用 `rustdesk-mini-host.exe --uninstall` 静默卸载服务，按需追加 `--purge-config` 清除配置。自动化调用需等待进程退出并检查退出码。

将 Host 包解压到独立目录，在该目录打开管理员 PowerShell（兼容 Windows PowerShell 5.1 与 PowerShell 7+），执行 `.\install-host-service.ps1`。首次安装按提示设置永久密码，空哈希无法通过 `--check-config`。程序安装到 `%ProgramFiles%\rustdesk-mini`，配置在 `%ProgramData%\rustdesk-mini\config.toml`，仅 SYSTEM 与 Administrators 可访问。升级会停止服务并保留配置，`-ForceConfig` 会覆盖配置并要求重设密码。

脚本将服务设为自动启动，安装结束时保持停止。默认只监听回环地址。远程使用前，将 `listen_addr` 改为实际内网 IP，将 `allowed_ips` 限制为桥接机地址。按实际地址调整安装脚本输出的防火墙命令，首次部署示例如下。确认网络配置文件适用，并检查是否已有更宽泛的入站规则。

```powershell
$exe = "$env:ProgramFiles\rustdesk-mini\rustdesk-mini-host.exe"
New-NetFirewallRule -DisplayName 'RustDesk Mini Block Out' -Direction Outbound -Action Block -Program $exe -Profile Any
New-NetFirewallRule -DisplayName 'RustDesk Mini TCP' -Direction Inbound -Action Allow -Program $exe -Protocol TCP -LocalPort 21118 -LocalAddress 10.0.6.2 -RemoteAddress 10.0.6.1/32 -Profile Private,Domain
& $exe --check-config
if ($LASTEXITCODE -eq 0) { Start-Service RustDeskMiniSvc }
& $exe --show-status
```

需要修改密码时，先停止服务，再执行 `& $exe --set-password` 并重新校验启动。控制端完整解压后运行 `.\rustdesk-mini-client.exe --connect 10.0.6.2:21118`。

在 Host 解压目录执行 `.\uninstall-host-service.ps1` 停止并删除服务，默认保留程序和配置。`-PurgeConfig` 和 `-RemoveInstallDir` 分别递归删除配置目录和安装目录。手动添加的防火墙规则需按实际名称另行清理。
