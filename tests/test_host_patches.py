"""验证 03/04 受控端裁剪与 Headless Host 补丁结构、叠加应用及零外联审计门禁。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


THIS_FILE = Path(__file__).resolve()
REPO_ROOT = THIS_FILE.parents[1]
BUILD_REPO = Path(
    os.environ.get("RUSTDESK_MINI_BUILD_REPO", "/home/dz/git2/rustdesk-mini-build")
)
if (REPO_ROOT / "scripts" / "apply-patches.py").is_file():
    BUILD_REPO = REPO_ROOT

CACHE = Path(
    os.environ.get(
        "RUSTDESK_UPSTREAM_CACHE",
        BUILD_REPO.parent / ".cache/rustdesk-upstream-1.5.5",
    )
)


def _resolve_patch_file(subpath: str) -> Path:
    for base in (REPO_ROOT / "patches", BUILD_REPO / "patches"):
        candidate = base / subpath
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未找到补丁文件: {subpath}")


class HostPatchQueueTests(unittest.TestCase):
    def test_setup_gui_boundaries(self) -> None:
        patch = _resolve_patch_file("rustdesk/08-host-setup-gui.patch").read_text(encoding="utf-8")
        self.assertNotIn("diff --git a/src/mini_ipc.rs", patch)
        added = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+"))
        for marker in ('Some("--gui")', 'pub mod mini_gui', 'ShellExecuteW', '"runas"',
                       'CreateWindowExW', 'CBS_DROPDOWN', 'Microsoft YaHei UI', 'GetDpiForWindow',
                       'TaskDialogIndirect', 'SystemRandom', 'generate_firewall_commands',
                       'uninstall(purge, false)', '以管理员身份修改配置', 'WM_LBUTTONDBLCLK',
                       '查看状态 / 配置…', 'mini_ipc::query_status()'):
            self.assertIn(marker, added)
        self.assertNotRegex(added, r'permanent_password_hash|powershell\.exe|New-NetFirewallRule')
        tray = added.split("++ b/src/mini_tray.rs", 1)[-1]
        self.assertIn("ShellExecuteW", tray)
        self.assertNotIn("mini_ipc::", tray)

    def test_patch_03_and_04_do_not_touch_flutter_or_ffi_boundaries(self) -> None:
        for name in (
            "rustdesk/03-trim-features-and-codecs.patch",
            "rustdesk/04-headless-host-and-tray.patch",
        ):
            patch_path = _resolve_patch_file(name)
            text = patch_path.read_text(encoding="utf-8")
            touched = re.findall(r"^diff --git a/(.+?) b/(.+?)$", text, re.MULTILINE)
            self.assertTrue(touched, f"{name} 不应为空补丁")
            for src_path, dst_path in touched:
                for p in (src_path, dst_path):
                    self.assertFalse(
                        p.startswith("flutter/"),
                        f"{name} 禁止修改 flutter/ 目录: {p}",
                    )
                    self.assertNotEqual(
                        p,
                        "src/flutter_ffi.rs",
                        f"{name} 禁止修改 src/flutter_ffi.rs",
                    )
                    self.assertNotEqual(
                        p,
                        "src/flutter.rs",
                        f"{name} 禁止修改 src/flutter.rs",
                    )

    @unittest.skipUnless(CACHE.is_dir(), "需要设置 RUSTDESK_UPSTREAM_CACHE 指向干净上游")
    def test_replay_01_to_04_audit_zero_outbound_and_verify_structure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            tmp_path = Path(temp)
            target = tmp_path / "upstream"
            shutil.copytree(
                CACHE,
                target,
                symlinks=True,
                ignore=shutil.ignore_patterns("target"),
            )

            # 合并 01..02（来自 BUILD_REPO）与 03..04（来自当前仓库或输出目录）到临时 patches 目录
            merged_patches = tmp_path / "patches"
            (merged_patches / "hbb_common").mkdir(parents=True)
            (merged_patches / "rustdesk").mkdir(parents=True)

            for hbb_patch in sorted((BUILD_REPO / "patches" / "hbb_common").glob("*.patch")):
                shutil.copy2(hbb_patch, merged_patches / "hbb_common" / hbb_patch.name)
            for rd_patch in sorted((BUILD_REPO / "patches" / "rustdesk").glob("*.patch")):
                shutil.copy2(rd_patch, merged_patches / "rustdesk" / rd_patch.name)
            for name in (
                "rustdesk/03-trim-features-and-codecs.patch",
                "rustdesk/04-headless-host-and-tray.patch",
            ):
                p = _resolve_patch_file(name)
                shutil.copy2(p, merged_patches / name)

            report = tmp_path / "zero-outbound-audit.txt"
            for cmd in (
                [
                    sys.executable,
                    str(BUILD_REPO / "scripts" / "apply-patches.py"),
                    "--skip-clone",
                    "--upstream-dir",
                    str(target),
                    "--upstream-env",
                    str(BUILD_REPO / "upstream.env"),
                    "--patches-dir",
                    str(merged_patches),
                ],
                [
                    sys.executable,
                    str(BUILD_REPO / "scripts" / "audit-zero-outbound.py"),
                    "--target",
                    str(target),
                    "--allowlist",
                    str(BUILD_REPO / "scripts" / "audit-allowlist.json"),
                    "--upstream-env",
                    str(BUILD_REPO / "upstream.env"),
                    "--output",
                    str(report),
                ],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            # 1. 零外联审计门禁必须 0 违规
            report_text = report.read_text(encoding="utf-8")
            self.assertRegex(report_text, r"Violations\s*:\s*0\b")
            self.assertIn("FINAL VERDICT: PASS", report_text)

            # 2. 验证 Patch 03：依赖裁剪 + 全量视频硬编硬解保留
            cargo_toml = (target / "Cargo.toml").read_text(encoding="utf-8")
            for removed_dep in (
                "magnum-opus",
                "cpal =",
                "portable-pty",
                "tiny-skia",
                "softbuffer",
                "winit =",
                "rust-pulsectl",
                "libpulse-simple-binding",
            ):
                self.assertNotIn(removed_dep, cargo_toml, f"未移除非核心依赖: {removed_dep}")
            self.assertIn('hwcodec = ["scrap/hwcodec"]', cargo_toml)
            self.assertIn('vram = ["scrap/vram"]', cargo_toml)
            self.assertIn('sciter = ["dep:sciter-rs"]', cargo_toml)
            self.assertIn('name = "rustdesk-mini-host"', cargo_toml)
            self.assertIn('path = "src/bin/rustdesk_mini_host.rs"', cargo_toml)

            # Windows CI 必需 winapi features 静态防漏查
            for feat in (
                '"winsvc"',
                '"namedpipeapi"',
                '"securitybaseapi"',
                '"sddl"',
                '"shellapi"',
                '"winuser"',
                '"fileapi"',
                '"handleapi"',
                '"wingdi"',
                '"consoleapi"',
                '"wincon"',
            ):
                self.assertIn(feat, cargo_toml, f"Cargo.toml 缺少 Windows winapi feature: {feat}")

            scrap_toml = (target / "libs/scrap/Cargo.toml").read_text(encoding="utf-8")
            self.assertNotIn("nokhwa", scrap_toml)
            self.assertNotIn("rust-webm", scrap_toml)
            for codec_file in (
                "libs/scrap/src/common/aom.rs",
                "libs/scrap/src/common/vpxcodec.rs",
                "libs/scrap/src/common/hwcodec.rs",
                "libs/scrap/src/common/vram.rs",
            ):
                self.assertTrue((target / codec_file).is_file(), f"核心视频编解码文件缺失: {codec_file}")

            # 3. 验证服务端协议拒绝门禁
            conn_rs = (target / "src/server/connection.rs").read_text(encoding="utf-8")
            self.assertIn("pub fn trimmed_server_request_reason(", conn_rs)
            for marker in (
                'Some("camera")',
                'Some("terminal")',
                'Some("port_forward")',
                'Some("audio")',
                'Some("voice_call")',
                'Some("chat")',
                'Some("recording")',
                'Some("printer")',
                'Some("whiteboard")',
            ):
                self.assertIn(marker, conn_rs)

            # 4. 验证 Patch 04：Headless Host / IPC / Tray / Windows SCM 关键边界
            for rel in (
                "src/mini_ipc.rs",
                "src/mini_tray.rs",
                "src/mini_host.rs",
                "src/bin/rustdesk_mini_host.rs",
            ):
                self.assertTrue((target / rel).is_file(), f"缺失 Patch 04 模块: {rel}")

            mini_ipc = (target / "src/mini_ipc.rs").read_text(encoding="utf-8")
            self.assertIn(r'\\.\pipe\rustdesk-mini-ipc', mini_ipc)
            self.assertIn("PIPE_REJECT_REMOTE_CLIENTS", mini_ipc)
            self.assertIn('"GetStatus"', mini_ipc)
            self.assertIn('"DisconnectActiveSession"', mini_ipc)
            self.assertIn('"PermissionDenied"', mini_ipc)
            self.assertIn('"UnsupportedCommand"', mini_ipc)

            mini_tray = (target / "src/mini_tray.rs").read_text(encoding="utf-8")
            mini_tray_code = "\n".join(
                line for line in mini_tray.splitlines() if not line.lstrip().startswith("//")
            )
            self.assertIn("Shell_NotifyIconW", mini_tray_code)
            self.assertIn("IDM_DISCONNECT", mini_tray_code)
            self.assertNotIn("flutter", mini_tray_code.lower())
            self.assertNotIn("sciter", mini_tray_code.lower())
            self.assertNotIn("tray_icon::", mini_tray_code)
            self.assertNotIn("tao::", mini_tray_code)

            mini_host = (target / "src/mini_host.rs").read_text(encoding="utf-8")
            self.assertIn('MINI_HOST_SERVICE_NAME: &str = "RustDeskMiniSvc"', mini_host)
            for flag in (
                '"--service"',
                '"--tray"',
                '"--set-password"',
                '"--password-stdin"',
                '"--show-status"',
                '"--check-config"',
            ):
                self.assertIn(flag, mini_host)

            win_rs = (target / "src/platform/windows.rs").read_text(encoding="utf-8")
            self.assertIn("pub fn start_mini_os_service()", win_rs)
            self.assertIn("send_sas()", win_rs)

            rm_rs = (target / "src/rendezvous_mediator.rs").read_text(encoding="utf-8")
            self.assertIn("mini_ipc::global_tracker()", rm_rs)
            self.assertIn("guard.cancelled()", rm_rs)


if __name__ == "__main__":
    unittest.main()
