"""验证控制端精简补丁 05-flutter-client-trim.patch 的干净应用、零外联门禁、
Dart 语法/括号完整性以及核心控制端契约静态断言。"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


THIS_ROOT = Path(__file__).resolve().parents[1]
MINI_REPO = Path(
    os.environ.get(
        "RUSTDESK_MINI_REPO",
        THIS_ROOT
        if (THIS_ROOT / "scripts/apply-patches.py").is_file()
        else Path("/home/dz/git2/rustdesk-mini-build"),
    )
)
PATCH_05 = THIS_ROOT / "patches/rustdesk/05-flutter-client-trim.patch"
CACHE = Path(
    os.environ.get(
        "RUSTDESK_UPSTREAM_CACHE",
        MINI_REPO.parent / ".cache/rustdesk-upstream-1.5.5",
    )
)

MODIFIED_DART_FILES = (
    "flutter/lib/utils/mini_direct.dart",
    "flutter/lib/main.dart",
    "flutter/lib/common.dart",
    "flutter/lib/models/server_model.dart",
    "flutter/lib/models/peer_tab_model.dart",
    "flutter/lib/desktop/pages/desktop_home_page.dart",
    "flutter/lib/desktop/pages/connection_page.dart",
    "flutter/lib/common/widgets/connection_page_title.dart",
    "flutter/lib/common/widgets/peer_card.dart",
    "flutter/lib/desktop/pages/desktop_setting_page.dart",
    "flutter/lib/common/widgets/setting_widgets.dart",
    "flutter/lib/desktop/widgets/remote_toolbar.dart",
    "flutter/lib/common/widgets/toolbar.dart",
)


def check_dart_brackets(path: Path) -> str | None:
    """对 Dart 源码做字符串/注释感知的括号配对与未闭合检查。"""
    src = path.read_text(encoding="utf-8")
    stack: list[tuple[str, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    i, n, line = 0, len(src), 1
    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if src[i] == "\n":
                    line += 1
                elif src[i] == "/" and i + 1 < n and src[i + 1] == "*":
                    depth += 1
                    i += 1
                elif src[i] == "*" and i + 1 < n and src[i + 1] == "/":
                    depth -= 1
                    i += 1
                i += 1
            if depth != 0:
                return f"Unclosed block comment in {path}"
            continue
        is_raw = False
        if ch == "r" and i + 1 < n and src[i + 1] in ("'", '"'):
            if i == 0 or not (src[i - 1].isalnum() or src[i - 1] in ("_", "$")):
                is_raw = True
                i += 1
                ch = src[i]
        if ch in ("'", '"'):
            quote = ch
            triple = i + 2 < n and src[i + 1] == quote and src[i + 2] == quote
            delim = quote * 3 if triple else quote
            start_line = line
            i += len(delim)
            while i < n:
                if src[i] == "\n":
                    line += 1
                if not is_raw and src[i] == "\\":
                    i += 2
                    continue
                if src.startswith(delim, i):
                    i += len(delim)
                    break
                if not is_raw and src[i] == "$" and i + 1 < n and src[i + 1] == "{":
                    i += 2
                    interp_depth = 1
                    while i < n and interp_depth > 0:
                        if src[i] == "\n":
                            line += 1
                        elif src[i] == "{":
                            interp_depth += 1
                        elif src[i] == "}":
                            interp_depth -= 1
                        elif src[i] in ("'", '"'):
                            q2 = src[i]
                            i += 1
                            while i < n and src[i] != q2:
                                if src[i] == "\\":
                                    i += 1
                                i += 1
                        i += 1
                    continue
                i += 1
            else:
                return f"Unclosed string starting at line {start_line} in {path}"
            continue
        if ch in "([{":
            stack.append((ch, line))
        elif ch in ")]}":
            if not stack or stack[-1][0] != pairs[ch]:
                return (
                    f"Mismatched {ch} at line {line} in {path} "
                    f"(stack top: {stack[-1] if stack else None})"
                )
            stack.pop()
        i += 1
    if stack:
        return f"Unclosed {stack[-1]} in {path}"
    return None


class ClientPatchTests(unittest.TestCase):
    def test_patch_boundary(self):
        """确保 05 补丁不触碰受控端专有路径，避免与 #329 冲突。"""
        self.assertTrue(PATCH_05.is_file(), f"缺少补丁文件: {PATCH_05}")
        touched = re.findall(r"^diff --git a/(\S+) b/\S+", PATCH_05.read_text(), re.M)
        self.assertGreater(len(touched), 0)
        for path in touched:
            self.assertFalse(
                path.startswith(("src/server/", "libs/hbb_common/"))
                or path in ("src/mini_config.rs", "Cargo.toml"),
                f"05 补丁越界修改禁止路径: {path}",
            )

    @unittest.skipUnless(CACHE.is_dir(), "需要设置 RUSTDESK_UPSTREAM_CACHE 指向干净上游")
    def test_apply_audit_and_contracts(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "upstream"
            shutil.copytree(
                CACHE, target, symlinks=True, ignore=shutil.ignore_patterns("target")
            )
            report = Path(temp) / "audit.txt"

            # 1. 应用已有队列（在独立目录测试时为 01+02；合入主仓后含 05）
            apply_res = subprocess.run(
                [
                    sys.executable,
                    "scripts/apply-patches.py",
                    "--skip-clone",
                    "--upstream-dir",
                    str(target),
                ],
                cwd=MINI_REPO,
                capture_output=True,
                text=True,
            )
            self.assertEqual(apply_res.returncode, 0, apply_res.stdout + apply_res.stderr)

            # 若 05 尚未合入 MINI_REPO，则从 THIS_ROOT 显式校验并应用 05
            if not (target / "flutter/lib/utils/mini_direct.dart").is_file():
                for git_cmd in (
                    ["git", "apply", "--check", str(PATCH_05)],
                    ["git", "apply", str(PATCH_05)],
                ):
                    res = subprocess.run(
                        git_cmd, cwd=target, capture_output=True, text=True
                    )
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            # Windows 配置、历史与日志共用应用名，监听和连接共用管道生成器。
            config = (target / "libs/hbb_common/src/config.rs").read_text()
            common = (target / "src/common.rs").read_text()
            ipc = (target / "src/ipc.rs").read_text()
            self.assertIn('#[cfg(windows)]\nconst DEFAULT_APP_NAME: &str = "RustDeskMini";', config)
            self.assertIn("RwLock::new(DEFAULT_APP_NAME.to_owned())", config)
            self.assertIn('ProjectDirs::from("", &org, &APP_NAME.read().unwrap())', config)
            self.assertIn("Config::path(PEERS)", config)
            self.assertIn('Self::path("").parent()', config)
            self.assertIn('#[cfg(not(windows))]\n    if let Some(app_name)', common)
            self.assertIn(r'format!(r"\\.\pipe\{}{}", DEFAULT_APP_NAME, postfix)', config)
            self.assertIn("let path = Config::ipc_path(postfix);", ipc)
            self.assertIn("ipc_windows::connect(&Config::ipc_path(postfix)", ipc)
            self.assertIn(
                r"\\.\pipe\rustdesk-mini-ipc", (target / "src/mini_ipc.rs").read_text()
            )
            self.assertIn(
                'root.join("rustdesk-mini").join("config.toml")',
                (target / "src/mini_config.rs").read_text(),
            )

            # 2. 零外联静态审计必须 0 违规
            audit_res = subprocess.run(
                [
                    sys.executable,
                    "scripts/audit-zero-outbound.py",
                    "--target",
                    str(target),
                    "--allowlist",
                    "scripts/audit-allowlist.json",
                    "--upstream-env",
                    "upstream.env",
                    "--output",
                    str(report),
                ],
                cwd=MINI_REPO,
                capture_output=True,
                text=True,
            )
            self.assertEqual(audit_res.returncode, 0, audit_res.stdout + audit_res.stderr)
            self.assertRegex(report.read_text(), r"Violations\s*:\s*0\b")

            # 3. Dart 语法/括号完整性检查
            for rel in MODIFIED_DART_FILES:
                dart_file = target / rel
                self.assertTrue(dart_file.is_file(), f"缺少文件: {rel}")
                err = check_dart_brackets(dart_file)
                self.assertIsNone(err, err or "")

            # 4. 关键契约静态断言
            mini_direct = (target / "flutter/lib/utils/mini_direct.dart").read_text()
            self.assertIn("kMiniDefaultDirectPort = 21118", mini_direct)
            self.assertIn("normalizeDirectTarget", mini_direct)
            self.assertIn("RustDesk Mini Client", mini_direct)

            flutter_rs = (target / "src/flutter.rs").read_text()
            self.assertIn("fn flutter_client_core_main()", flutter_rs)
            self.assertIn("--connect=", flutter_rs)
            self.assertNotIn("crate::core_main::core_main()", flutter_rs)
            self.assertNotIn("start_server(", flutter_rs)

            main_dart = (target / "flutter/lib/main.dart").read_text()
            self.assertIn("runMainApp(false)", main_dart)
            self.assertNotIn("gFFI.serverModel.startService()", main_dart)
            self.assertNotIn("bind.mainCheckConnectStatus()", main_dart)

            server_model = (target / "flutter/lib/models/server_model.dart").read_text()
            self.assertRegex(
                server_model,
                r"Future<void>\s+startService\(\)\s+async\s*\{\s*if\s*\(isDesktop\)",
            )

            win_main = (target / "flutter/windows/runner/main.cpp").read_text()
            self.assertNotIn("service_control::HandleCommand", win_main)
            self.assertIn('L"RustDesk Mini Client"', win_main)

            win_cmake = (target / "flutter/windows/CMakeLists.txt").read_text()
            self.assertIn('set(BINARY_NAME "rustdesk-mini-client")', win_cmake)

            common_dart = (target / "flutter/lib/common.dart").read_text()
            self.assertIn("normalizeDirectTarget", common_dart)
            self.assertIn("'--connect='", common_dart)
            self.assertIn("bool isViewCameraMenuHidden() => true;", common_dart)
            self.assertIn("bool isTerminalMenuHidden() => true;", common_dart)
            self.assertIn("bool isTcpTunnelingMenuHidden() => true;", common_dart)

            home_dart = (target / "flutter/lib/desktop/pages/desktop_home_page.dart").read_text()
            home_build = home_dart.split("Widget build(BuildContext context)")[1].split("Widget _buildBlock")[0]
            self.assertNotIn("buildLeftPane(", home_build)
            self.assertIn("buildRightPane(context)", home_build)

            conn_dart = (target / "flutter/lib/desktop/pages/connection_page.dart").read_text()
            conn_build = conn_dart.split("class _ConnectionPageState")[1].split("void onConnect(")[0]
            self.assertNotIn("OnlineStatusWidget()", conn_build)
            self.assertIn("normalizeDirectTarget(", conn_dart)

            peer_tab = (target / "flutter/lib/models/peer_tab_model.dart").read_text()
            self.assertRegex(
                peer_tab,
                r"isEnabled\s*=\s*List\.from\(\[\s*true,\s*true,\s*false,\s*false,\s*false,\s*\]\)",
            )

            setting_dart = (target / "flutter/lib/desktop/pages/desktop_setting_page.dart").read_text()
            tab_keys_block = setting_dart.split("static final List<SettingsTabKey> tabKeys = [")[1].split("];")[0]
            for forbidden_tab in ("safety", "network", "account", "printer"):
                self.assertNotIn(f"SettingsTabKey.{forbidden_tab}", tab_keys_block)
            for kept_tab in ("general", "display", "about"):
                self.assertIn(f"SettingsTabKey.{kept_tab}", tab_keys_block)

            toolbar_dart = (target / "flutter/lib/desktop/widgets/remote_toolbar.dart").read_text()
            build_tb = toolbar_dart.split("Widget _buildToolbar(")[1].split("final toolbarBorderRadius")[0]
            for removed_widget in ("_ChatMenu", "_VoiceCallMenu", "_RecordMenu"):
                self.assertNotIn(removed_widget, build_tb)
            for kept_widget in ("_MonitorMenu", "_ControlMenu", "_DisplayMenu"):
                self.assertIn(kept_widget, build_tb)

            common_tb = (target / "flutter/lib/common/widgets/toolbar.dart").read_text()
            controls_block = common_tb.split("List<TTextMenu> toolbarControls(")[1].split("Future<List<TRadioMenu<String>>> toolbarViewStyle(")[0]
            self.assertIn("Transfer file", controls_block)
            self.assertIn("Insert Ctrl + Alt + Del", controls_block)
            for removed_item in ("View camera", "TCP tunneling", "Switch Sides", "showAuditDialog"):
                self.assertNotIn(removed_item, controls_block)
            display_toggle = common_tb.split("Future<List<TToggleMenu>> toolbarDisplayToggle(")[1].split("var togglePrivacyModeTime")[0]
            self.assertNotIn("disable-audio", display_toggle)


if __name__ == "__main__":
    unittest.main()
