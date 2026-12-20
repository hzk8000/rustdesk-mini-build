#!/usr/bin/env python3
"""零外联静态审计门禁与 Patch 应用脚手架单元测试（unittest）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
AUDIT_SCRIPT = REPO_ROOT / "scripts" / "audit-zero-outbound.py"
APPLY_SCRIPT = REPO_ROOT / "scripts" / "apply-patches.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


audit_mod = _load_module("audit_zero_outbound", AUDIT_SCRIPT)


class TestAuditZeroOutbound(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir(parents=True)
        (self.root / "libs" / "hbb_common" / "src").mkdir(parents=True)
        (self.root / "flutter" / "lib").mkdir(parents=True)

        # 写入一个干净的最小源码树基线
        (self.root / "src" / "main.rs").write_text(
            'fn main() {\n    let addr = "127.0.0.1:21118";\n    println!("listen {}", addr);\n}\n',
            encoding="utf-8",
        )
        (self.root / "libs" / "hbb_common" / "src" / "config.rs").write_text(
            "pub const DEFAULT_PORT: u16 = 21118;\n",
            encoding="utf-8",
        )
        (self.root / "flutter" / "lib" / "main.dart").write_text(
            'void main() {\n  const target = "127.0.0.1:12118";\n}\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, *extra_args: str) -> tuple[int, str, str, Path]:
        report_path = self.root / "zero-outbound-audit.txt"
        cmd = [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--target",
            str(self.root),
            "--output",
            str(report_path),
            "--upstream-env",
            str(REPO_ROOT / "upstream.env"),
            *extra_args,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout, proc.stderr, report_path

    def test_clean_tree_passes_and_generates_report(self) -> None:
        rc, stdout, stderr, report_path = self._run_cli()
        self.assertEqual(rc, 0, f"干净源码树应 PASS，stderr={stderr}")
        self.assertIn("[AUDIT] PASS", stdout)
        self.assertTrue(report_path.is_file())

        report = report_path.read_text(encoding="utf-8")
        self.assertIn("Result             : PASS", report)
        self.assertIn("Upstream Tag       : 1.5.5", report)
        self.assertIn("Scanned Files      : 3", report)
        self.assertIn("Violations         : 0", report)
        self.assertIn("FINAL VERDICT: PASS", report)

    def test_public_domain_injection_fails_including_https_url(self) -> None:
        # 含 https:// 的字符串字面量，确保 `//` 不会被注释剥离器误截断
        (self.root / "libs" / "hbb_common" / "src" / "config.rs").write_text(
            'pub const RS: &str = "https://rs-ny.rustdesk.com";\n'
            'pub const API: &str = "https://api.github.com/repos/rustdesk/rustdesk";\n',
            encoding="utf-8",
        )
        rc, _, _, report_path = self._run_cli()
        self.assertEqual(rc, 1)
        report = report_path.read_text(encoding="utf-8")
        self.assertIn("FINAL VERDICT: FAIL", report)
        self.assertIn("domain.rustdesk", report)
        self.assertIn("domain.github-api", report)
        self.assertIn("rs-ny.rustdesk.com", report)
        self.assertIn("api.github.com", report)

    def test_udp_and_mdns_injection_fails(self) -> None:
        (self.root / "src" / "lan.rs").write_text(
            "use tokio::net::UdpSocket;\n"
            "fn discover() {\n"
            '    let _ = bind_udp("0.0.0.0:0");\n'
            '    let _mcast = "224.0.0.251";\n'
            "    let _ = mdns_sd::ServiceDaemon::new();\n"
            "}\n",
            encoding="utf-8",
        )
        rc, _, _, report_path = self._run_cli()
        self.assertEqual(rc, 1)
        report = report_path.read_text(encoding="utf-8")
        self.assertIn("udp.socket", report)
        self.assertIn("udp.helpers", report)
        self.assertIn("udp.mdns", report)
        self.assertIn("udp.multicast-addr", report)

    def test_http_and_update_injection_fails(self) -> None:
        (self.root / "src" / "updater.rs").write_text(
            "fn run() {\n"
            "    let _client = reqwest::Client::new();\n"
            "    check_software_update();\n"
            "    download_new_version();\n"
            "}\n",
            encoding="utf-8",
        )
        (self.root / "flutter" / "lib" / "net.dart").write_text(
            "import 'package:http/http.dart' as http;\n",
            encoding="utf-8",
        )
        rc, _, _, report_path = self._run_cli()
        self.assertEqual(rc, 1)
        report = report_path.read_text(encoding="utf-8")
        self.assertIn("http.reqwest", report)
        self.assertIn("http.update", report)
        self.assertIn("http.dart-client", report)

    def test_comments_ignored_but_code_with_trailing_comment_detected(self) -> None:
        (self.root / "src" / "license_only.rs").write_text(
            "// Copyright https://rustdesk.com - UdpSocket / reqwest::Client\n"
            "/// Doc comment mentioning api.github.com and check_software_update\n"
            "/*\n"
            " * Multi-line block comment:\n"
            " * rs-ny.rustdesk.com, mdns, 224.0.0.251\n"
            " */\n"
            "pub fn clean_tcp_only() -> u16 { 21118 }\n",
            encoding="utf-8",
        )
        rc, _, _, _ = self._run_cli()
        self.assertEqual(rc, 0, "纯注释中的敏感词应被忽略")

        # 同一行前半是代码、后半是注释：绝不能放过代码部分
        (self.root / "src" / "license_only.rs").write_text(
            "pub fn bad() { let _ = UdpSocket::bind(\"0.0.0.0:0\"); } // safe comment\n",
            encoding="utf-8",
        )
        rc2, _, _, report_path = self._run_cli()
        self.assertEqual(rc2, 1)
        self.assertIn("udp.socket", report_path.read_text(encoding="utf-8"))

    def test_allowlist_exact_exemption_and_strict_validation(self) -> None:
        (self.root / "src" / "about.rs").write_text(
            'pub const LICENSE_URL: &str = "https://rustdesk.com/license";\n',
            encoding="utf-8",
        )
        allowlist_path = self.root / "allowlist.json"
        allowlist_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "path": "src/about.rs",
                            "rule_id": "domain.rustdesk",
                            "match_substring": "rustdesk.com/license",
                            "reason": "仅展示静态许可证文本常量，无任何网络请求",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc, _, stderr, report_path = self._run_cli("--allowlist", str(allowlist_path))
        self.assertEqual(rc, 0, f"精确白名单豁免应 PASS，stderr={stderr}")
        report = report_path.read_text(encoding="utf-8")
        self.assertIn("Allowlist Hits     : 1", report)
        self.assertIn("[ALLOWED] src/about.rs:1 (domain.rustdesk)", report)
        self.assertIn("仅展示静态许可证文本常量", report)

        # 禁止通配符路径绕过
        bad_wildcard = self.root / "bad_wildcard.json"
        bad_wildcard.write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "path": "src/*.rs",
                            "rule_id": "domain.rustdesk",
                            "reason": "试图通配整个目录",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_wild, _, stderr_wild, _ = self._run_cli("--allowlist", str(bad_wildcard))
        self.assertEqual(rc_wild, 2)
        self.assertIn("通配符", stderr_wild)

        # 禁止缺少 reason
        bad_reason = self.root / "bad_reason.json"
        bad_reason.write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "path": "src/about.rs",
                            "rule_id": "domain.rustdesk",
                            "reason": "",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_reason, _, stderr_reason, _ = self._run_cli("--allowlist", str(bad_reason))
        self.assertEqual(rc_reason, 2)
        self.assertIn("reason", stderr_reason)

    def test_skip_dirs_are_excluded(self) -> None:
        # target/ 与 tests/ 下的代码不应触发误报
        (self.root / "src" / "target").mkdir(parents=True)
        (self.root / "src" / "target" / "generated.rs").write_text(
            'const X: &str = "rs-ny.rustdesk.com";\n',
            encoding="utf-8",
        )
        rc, _, _, _ = self._run_cli()
        self.assertEqual(rc, 0)

    def test_flutter_windows_winhttp_and_ps1_outbound_fail(self) -> None:
        win_dir = self.root / "flutter" / "windows" / "runner"
        win_dir.mkdir(parents=True)
        (win_dir / "probe.cpp").write_text(
            'void probe() { HINTERNET h = WinHttpOpen(L"ua", 0, 0, 0, 0); }\n',
            encoding="utf-8",
        )
        rc, _, _, report = self._run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("http.win-native", report.read_text(encoding="utf-8"))

        (win_dir / "probe.cpp").unlink()
        (win_dir / "deploy.ps1").write_text(
            'Invoke-WebRequest -Uri "https://example.invalid/update"\n',
            encoding="utf-8",
        )
        rc2, _, _, report2 = self._run_cli()
        self.assertEqual(rc2, 1)
        self.assertIn("http.powershell", report2.read_text(encoding="utf-8"))


class TestApplyPatchesScript(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.upstream_dir = self.tmp / "upstream"
        self.hbb_dir = self.upstream_dir / "libs" / "hbb_common"
        self.patches_dir = self.tmp / "patches"
        (self.patches_dir / "rustdesk").mkdir(parents=True)
        (self.patches_dir / "hbb_common").mkdir(parents=True)

        # 初始化模拟主仓与 hbb_common 子仓
        self.hbb_dir.mkdir(parents=True)
        self._git(self.hbb_dir, "init")
        self._git(self.hbb_dir, "config", "user.email", "test@example.local")
        self._git(self.hbb_dir, "config", "user.name", "Test")
        (self.hbb_dir / "config.rs").write_text("pub const HOST: &str = \"rustdesk.com\";\n", encoding="utf-8")
        self._git(self.hbb_dir, "add", ".")
        self._git(self.hbb_dir, "commit", "-m", "init hbb")
        self.hbb_commit = self._git(self.hbb_dir, "rev-parse", "HEAD").stdout.strip()

        self._git(self.upstream_dir, "init")
        self._git(self.upstream_dir, "config", "user.email", "test@example.local")
        self._git(self.upstream_dir, "config", "user.name", "Test")
        (self.upstream_dir / "main.rs").write_text("fn main() { /* old */ }\n", encoding="utf-8")
        self._git(self.upstream_dir, "add", "main.rs")
        self._git(self.upstream_dir, "commit", "-m", "init main")
        self.main_commit = self._git(self.upstream_dir, "rev-parse", "HEAD").stdout.strip()

        self.env_file = self.tmp / "upstream.env"
        self.env_file.write_text(
            f"UPSTREAM_REPO=https://example.invalid/rustdesk.git\n"
            f"UPSTREAM_TAG=1.5.5\n"
            f"UPSTREAM_COMMIT={self.main_commit}\n"
            f"HBB_COMMON_COMMIT={self.hbb_commit}\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise AssertionError(f"git {args} failed: {res.stderr}")
        return res

    def _run_apply(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(APPLY_SCRIPT),
                "--upstream-dir",
                str(self.upstream_dir),
                "--upstream-env",
                str(self.env_file),
                "--patches-dir",
                str(self.patches_dir),
                "--skip-clone",
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_verify_commits_and_apply_valid_patches(self) -> None:
        (self.patches_dir / "hbb_common" / "01-clear-host.patch").write_text(
            "diff --git a/config.rs b/config.rs\n"
            "--- a/config.rs\n"
            "+++ b/config.rs\n"
            "@@ -1 +1 @@\n"
            '-pub const HOST: &str = "rustdesk.com";\n'
            '+pub const HOST: &str = "";\n',
            encoding="utf-8",
        )
        (self.patches_dir / "rustdesk" / "01-update-main.patch").write_text(
            "diff --git a/main.rs b/main.rs\n"
            "--- a/main.rs\n"
            "+++ b/main.rs\n"
            "@@ -1 +1 @@\n"
            "-fn main() { /* old */ }\n"
            "+fn main() { /* tcp-only */ }\n",
            encoding="utf-8",
        )

        res = self._run_apply()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('pub const HOST: &str = "";', (self.hbb_dir / "config.rs").read_text(encoding="utf-8"))
        self.assertIn("tcp-only", (self.upstream_dir / "main.rs").read_text(encoding="utf-8"))

    def test_broken_patch_exits_nonzero_with_patch_name(self) -> None:
        (self.patches_dir / "rustdesk" / "01-broken.patch").write_text(
            "diff --git a/main.rs b/main.rs\n"
            "--- a/main.rs\n"
            "+++ b/main.rs\n"
            "@@ -1 +1 @@\n"
            "-nonexistent line\n"
            "+replacement\n",
            encoding="utf-8",
        )
        res = self._run_apply()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("01-broken.patch", res.stderr)

    def test_commit_mismatch_fails_fast(self) -> None:
        self.env_file.write_text(
            f"UPSTREAM_REPO=https://example.invalid/rustdesk.git\n"
            f"UPSTREAM_TAG=1.5.5\n"
            f"UPSTREAM_COMMIT=0000000000000000000000000000000000000000\n"
            f"HBB_COMMON_COMMIT={self.hbb_commit}\n",
            encoding="utf-8",
        )
        res = self._run_apply()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("不匹配", res.stderr)


if __name__ == "__main__":
    unittest.main()
