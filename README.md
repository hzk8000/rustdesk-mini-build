# rustdesk-mini-build

面向 **Punch 单 TCP 端口跨网同屏排障**场景的 RustDesk 轻量自编译构建仓库。

本仓库不 Fork 庞大上游历史，采用 **上游版本锁定 (`upstream.env`) + 双层有序 Git Patch 队列 (`patches/`) + CI 静态零外联门禁 (`scripts/audit-zero-outbound.py`) + GitHub Actions 在线编译** 的构建模式，产出：

- **纯受控端（Headless Host）**：`rustdesk-mini-host.exe`（Windows SYSTEM 服务 + 极简 Win32 只读托盘，无 Flutter）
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
        └── build.yml                  # GitHub Actions 流水线（当前含 prepare-and-audit 门禁）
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

### 1. 运行审计与 Patch 脚本单元测试

```bash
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
