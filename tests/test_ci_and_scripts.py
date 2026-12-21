"""校验 Windows 构建、交付和服务部署契约。"""

import json
from pathlib import Path
import re
import tomllib
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(read(".github/workflows/build.yml"), Loader=yaml.BaseLoader)
        cls.jobs = cls.workflow["jobs"]
        cls.setup = yaml.safe_load(read(".github/actions/windows-build/action.yml"))["runs"]["steps"]

    def test_parallel_build_gate(self):
        prepare = self.jobs["prepare-and-audit"]
        commands = "\n".join(step.get("run", "") for step in prepare["steps"])
        self.assertIn("unittest discover", commands)
        self.assertLess(commands.index("apply-patches.ps1"), commands.index("audit-zero-outbound.py"))
        self.assertNotIn("continue-on-error", str(prepare))
        for role in ("host", "client"):
            job = self.jobs[f"build-{role}-win64"]
            expected_runner = "windows-2022" if role == "client" else "windows-latest"
            self.assertEqual(job["runs-on"], expected_runner)
            expected = {"prepare-and-audit", "warm-vcpkg-cache"}
            if role == "client":
                expected.add("generate-bridge")
            self.assertEqual(set(job["needs"]), expected)
            self.assertIn("!inputs.warm_cache_only", job["if"])
            self.assertIn("./.github/actions/windows-build", str(job))
        for job in self.jobs.values():
            self.assertLess(int(job["timeout-minutes"]), 360)

    def test_build_commands(self):
        host = str(self.jobs["build-host-win64"])
        self.assertNotIn("flutter-action", (host + str(self.setup)).lower())
        self.assertNotIn("flutter build", host.lower())
        self.assertIn("--bin rustdesk-mini-host --no-default-features --features hwcodec,vram", host)
        self.assertIn("dumpbin /dependents", host)
        self.assertIn("flutter_rust_bridge_codegen --version 1.80.1", str(self.jobs["generate-bridge"]))
        self.assertIn("libclang-dev", str(self.jobs["generate-bridge"]))
        client = str(self.jobs["build-client-win64"])
        self.assertIn("--lib --no-default-features --features flutter,hwcodec,vram", client)
        self.assertIn("flutter build windows --release", client)
        for name in ("rustdesk-mini-client.exe", "librustdesk.dll", "flutter_windows.dll", "data/flutter_assets"):
            self.assertIn(name, client)

    def test_release_contract(self):
        triggers = self.workflow["on"]
        self.assertEqual(triggers["push"]["tags"], ["v*"])
        self.assertEqual(triggers["workflow_dispatch"]["inputs"]["dry_run"]["default"], "true")
        package = self.jobs["package-and-release"]
        self.assertEqual(set(package["needs"]), {"prepare-and-audit", "build-host-win64", "build-client-win64"})
        release = next(step for step in package["steps"] if "action-gh-release" in step.get("uses", ""))
        for condition in ("refs/tags/v", "workflow_dispatch", "!inputs.dry_run", "inputs.release_tag != ''"):
            self.assertIn(condition, release["if"])
        self.assertEqual(set(release["with"]["files"].splitlines()), {
            "dist/rustdesk-mini-host-win-x64.zip", "dist/rustdesk-mini-client-win-x64.zip",
            "dist/SHA256SUMS.txt", "dist/zero-outbound-audit.txt",
        })
        self.assertIn("Get-FileHash", str(package))

    def test_video_cache_and_baseline(self):
        manifest = json.loads(read("vcpkg-manifest.json"))
        baseline = manifest["vcpkg-configuration"]["default-registry"]["baseline"]
        self.assertIn(f"VCPKG_COMMIT_ID={baseline}\n", read("upstream.env"))
        packages = {item if isinstance(item, str) else item["name"]: item for item in manifest["dependencies"]}
        self.assertNotIn("opus", packages)
        self.assertTrue({"aom", "libjpeg-turbo", "libvpx", "libyuv", "mfx-dispatch"} <= packages.keys())
        self.assertEqual(set(packages["ffmpeg"]["features"]), {"amf", "nvcodec", "qsv"})
        warm = self.jobs["warm-vcpkg-cache"]
        self.assertEqual(warm["needs"], "prepare-and-audit")
        save = next(step["with"] for step in warm["steps"] if step.get("uses") == "actions/cache@v4")
        restore = next(step["with"] for step in self.setup if step.get("uses") == "actions/cache/restore@v4")
        for field in ("key", "path"):
            self.assertEqual(save[field], restore[field])
        self.assertIn("hashFiles('upstream.env', 'vcpkg-manifest.json')", save["key"])
        msvc_idx = next(i for i, s in enumerate(self.setup) if "msvc-dev-cmd" in s.get("uses", ""))
        vcpkg_idx = next(i for i, s in enumerate(self.setup) if "VCPKG_ROOT=" in s.get("run", ""))
        self.assertGreater(vcpkg_idx, msvc_idx)


class DeploymentTests(unittest.TestCase):
    def test_config_matches_rust_structs(self):
        config = tomllib.loads(read("config.example.toml"))
        patch = read("patches/rustdesk/02-direct-auth-and-config.patch")
        source = patch.split("+++ b/src/mini_config.rs\n", 1)[1].split("diff --git", 1)[0]
        structs = dict(re.findall(r"\+pub struct (\w+) \{(.*?)\n\+\}", source, re.S))
        sections = dict(re.findall(r"\+    pub (\w+): (\w+),", structs["MiniConfig"]))
        self.assertEqual(config.keys(), sections.keys())
        for section, struct in sections.items():
            fields = re.findall(r"\+    pub (\w+):", structs[struct])
            self.assertEqual(set(config[section]), set(fields))
        self.assertEqual(config["network"]["listen_addr"], "127.0.0.1")
        self.assertEqual(config["network"]["port"], 21118)
        self.assertEqual(config["auth"]["permanent_password_hash"], "")
        self.assertFalse(config["auth"]["allow_one_time_password"])
        self.assertFalse(config["auth"]["allow_click_to_accept"])

    def test_service_and_acl(self):
        install = read("scripts/install-host-service.ps1")
        uninstall = read("scripts/uninstall-host-service.ps1")
        for script in (install, uninstall):
            self.assertIn("#Requires -Version 5.1", script)
            self.assertIn("#Requires -RunAsAdministrator", script)
            self.assertIn("RustDeskMiniSvc", script)
            self.assertIn("$LASTEXITCODE", script)
        self.assertIn("Set-PrivateConfigAcl $configDir", install)
        self.assertIn("Set-PrivateConfigAcl $config\n", install)
        self.assertIn("RemoveAccessRuleSpecific", install)
        grants = next(line for line in install.splitlines() if "icacls.exe" in line)
        self.assertIn("/inheritance:r", grants)
        self.assertEqual(grants.split("/grant:r ")[1], '"*S-1-5-18:$rights" "*S-1-5-32-544:$rights"')
        self.assertIn("(OI)(CI)F", install)
        for command in ("--set-password", "--check-config", "start= auto", "failure $service", "ForceConfig"):
            self.assertIn(command, install)
        for command in ("Stop-Service", "sc.exe delete", "--tray", "if ($PurgeConfig)", "if ($RemoveInstallDir)"):
            self.assertIn(command, uninstall)
