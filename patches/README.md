# Patch 队列目录约定

本仓库采用**双层有序 Git Patch 队列**管理对上游 RustDesk 源码的修改，分别对应上游主仓与独立 Git Submodule `libs/hbb_common`：

```text
patches/
├── rustdesk/      # 应用于上游主仓根目录（rustdesk/rustdesk）
└── hbb_common/    # 应用于 libs/hbb_common 子模块目录
```

## 命名与应用顺序

1. Patch 文件必须以 `.patch` 结尾，采用两位数字前缀按字典序排列，例如：
   - `01-strip-outbound-udp-relay.patch`
   - `02-direct-auth-and-config.patch`
   - `03-trim-features-and-codecs.patch`
   - `04-headless-host-and-tray.patch`
   - `05-flutter-client-trim.patch`
2. 应用顺序由 `scripts/apply-patches.ps1`（及跨平台等价脚本 `scripts/apply-patches.py`）统一控制：
   - 先校验主仓 `HEAD == UPSTREAM_COMMIT` 且 `libs/hbb_common` `HEAD == HBB_COMMON_COMMIT`；
   - 按文件名升序依次对 `patches/hbb_common/*.patch` 执行 `git apply --check` 与 `git apply`（在 `libs/hbb_common` 目录内）；
   - 按文件名升序依次对 `patches/rustdesk/*.patch` 执行 `git apply --check` 与 `git apply`（在主仓根目录内）；
   - 任意一个 patch 校验或应用失败立即以非零退出码终止，并打印失败的 patch 文件名。

## 阶段规划

- **#327（当前阶段）**：建立目录结构约定、上游基线校验、Patch 应用脚手架与零外联静态审计门禁。暂不包含业务 Patch。
- **#328**：在 `patches/hbb_common/` 与 `patches/rustdesk/` 中添加 `01-*`、`02-*` 等核心零外联/纯 TCP/配置与鉴权 Patch，使 `audit-zero-outbound.py` 达到 0 违规 PASS。
- **#329 / #330**：陆续添加 Headless Host + Win32 托盘与精简 Flutter Client Patch。
