"""在锁定的上游副本上重放双层补丁，验证零外联门禁。"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get(
    "RUSTDESK_UPSTREAM_CACHE", ROOT.parent / ".cache/rustdesk-upstream-1.5.5"
))


class DirectPatchTests(unittest.TestCase):
    @unittest.skipUnless(CACHE.is_dir(), "需要设置 RUSTDESK_UPSTREAM_CACHE 指向干净上游")
    def test_apply_and_audit(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "upstream"
            shutil.copytree(CACHE, target, symlinks=True, ignore=shutil.ignore_patterns("target"))
            report = Path(temp) / "audit.txt"
            for args in (
                ["scripts/apply-patches.py", "--skip-clone", "--upstream-dir", target],
                ["scripts/audit-zero-outbound.py", "--target", target,
                 "--allowlist", "scripts/audit-allowlist.json",
                 "--upstream-env", "upstream.env", "--output", report],
            ):
                result = subprocess.run(
                    [sys.executable, *args], cwd=ROOT, capture_output=True, text=True
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(report.read_text(), r"Violations\s*:\s*0\b")
            self.assertTrue((target / "src/mini_config.rs").is_file())
            self.assertFalse((target / "libs/hbb_common/src/udp.rs").exists())
