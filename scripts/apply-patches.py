#!/usr/bin/env python3
"""跨平台 Patch 队列校验与应用脚本（与 scripts/apply-patches.ps1 语义一致）。

用于 Linux/macOS 本地开发及单元测试；Windows / GitHub Actions 优先使用 apply-patches.ps1。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


REQUIRED_ENV_KEYS = (
    "UPSTREAM_REPO",
    "UPSTREAM_TAG",
    "UPSTREAM_COMMIT",
    "HBB_COMMON_COMMIT",
)


def parse_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise FileNotFoundError(f"未找到上游基线配置文件: {path}")
    data: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        data[key] = val
    return data


def run_git(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if cwd is not None:
        cmd.extend(["-C", str(cwd)])
    cmd.extend(args)
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def apply_patch_queue(
    queue_name: str,
    patch_folder: Path,
    target_repo_dir: Path,
    check_only: bool,
) -> int:
    if not patch_folder.is_dir():
        print(f"[INFO] Patch 目录不存在，跳过 [{queue_name}]: {patch_folder}")
        return 0

    patch_files = sorted(
        (p for p in patch_folder.iterdir() if p.is_file() and p.suffix == ".patch"),
        key=lambda p: p.name,
    )
    if not patch_files:
        print(f"[INFO] [{queue_name}] 暂无 .patch 文件，跳过: {patch_folder}")
        return 0

    applied = 0
    for patch in patch_files:
        print(f"[PATCH] [{queue_name}] 校验: {patch.name}")
        res = run_git(["apply", "--check", "--verbose", str(patch)], cwd=target_repo_dir)
        if res.returncode != 0:
            err = (res.stderr or res.stdout).strip()
            print(
                f"[FAIL] [{queue_name}] Patch 校验失败: {patch.name}\n"
                f"路径: {patch}\n错误详情:\n{err}",
                file=sys.stderr,
            )
            sys.exit(1)

        if not check_only:
            print(f"[PATCH] [{queue_name}] 应用: {patch.name}")
            res = run_git(["apply", "--verbose", str(patch)], cwd=target_repo_dir)
            if res.returncode != 0:
                err = (res.stderr or res.stdout).strip()
                print(
                    f"[FAIL] [{queue_name}] Patch 应用失败: {patch.name}\n"
                    f"路径: {patch}\n错误详情:\n{err}",
                    file=sys.stderr,
                )
                sys.exit(1)
        applied += 1
    return applied


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="拉取锁定上游 RustDesk 源码，校验 commit 并按序应用 Git Patch 队列。"
    )
    parser.add_argument(
        "--upstream-dir",
        type=Path,
        default=Path("upstream-src"),
        help="上游源码目录（已存在时跳过克隆）",
    )
    parser.add_argument(
        "--upstream-env",
        type=Path,
        default=repo_root / "upstream.env",
        help="upstream.env 文件路径",
    )
    parser.add_argument(
        "--patches-dir",
        type=Path,
        default=repo_root / "patches",
        help="patches 根目录（包含 rustdesk/ 与 hbb_common/）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="仅执行 git apply --check，不修改工作区",
    )
    parser.add_argument(
        "--skip-clone",
        action="store_true",
        help="禁止自动克隆，要求 --upstream-dir 已存在",
    )
    args = parser.parse_args(argv)

    env_map = parse_env_file(args.upstream_env)
    for key in REQUIRED_ENV_KEYS:
        if not env_map.get(key):
            print(f"[FAIL] upstream.env 缺少必要字段: {key}", file=sys.stderr)
            return 1

    upstream_repo = env_map["UPSTREAM_REPO"]
    upstream_tag = env_map["UPSTREAM_TAG"]
    upstream_commit = env_map["UPSTREAM_COMMIT"]
    hbb_common_commit = env_map["HBB_COMMON_COMMIT"]

    upstream_dir: Path = args.upstream_dir
    if not upstream_dir.exists():
        if args.skip_clone:
            print(f"[FAIL] 指定了 --skip-clone，但目录不存在: {upstream_dir}", file=sys.stderr)
            return 1
        print(f"[INFO] 正在拉取上游仓库 tag={upstream_tag} ...")
        res = run_git(["clone", "--depth", "1", "--branch", upstream_tag, upstream_repo, str(upstream_dir)])
        if res.returncode != 0:
            print(f"[FAIL] 克隆上游仓库失败:\n{res.stderr}", file=sys.stderr)
            return 1
        print("[INFO] 正在初始化子模块 libs/hbb_common ...")
        res = run_git(["submodule", "update", "--init", "--depth", "1", "libs/hbb_common"], cwd=upstream_dir)
        if res.returncode != 0:
            res = run_git(["submodule", "update", "--init", "libs/hbb_common"], cwd=upstream_dir)
            if res.returncode != 0:
                print(f"[FAIL] 初始化子模块 libs/hbb_common 失败:\n{res.stderr}", file=sys.stderr)
                return 1
    else:
        print(f"[INFO] 检测到已有上游目录，跳过克隆: {upstream_dir}")

    upstream_dir = upstream_dir.resolve()
    hbb_common_dir = upstream_dir / "libs" / "hbb_common"
    if not hbb_common_dir.is_dir():
        print(f"[FAIL] 未找到子模块目录: {hbb_common_dir}", file=sys.stderr)
        return 1

    head_res = run_git(["rev-parse", "HEAD"], cwd=upstream_dir)
    if head_res.returncode != 0:
        print(f"[FAIL] 无法读取主仓 HEAD: {head_res.stderr}", file=sys.stderr)
        return 1
    actual_upstream = head_res.stdout.strip()
    if actual_upstream != upstream_commit:
        print(
            f"[FAIL] 上游主仓 commit 不匹配！\n期望: {upstream_commit}\n实际: {actual_upstream}",
            file=sys.stderr,
        )
        return 1
    print(f"[PASS] 上游主仓 commit 校验通过: {actual_upstream}")

    hbb_res = run_git(["rev-parse", "HEAD"], cwd=hbb_common_dir)
    if hbb_res.returncode != 0:
        print(f"[FAIL] 无法读取 libs/hbb_common HEAD: {hbb_res.stderr}", file=sys.stderr)
        return 1
    actual_hbb = hbb_res.stdout.strip()
    if actual_hbb != hbb_common_commit:
        print(
            f"[FAIL] 子模块 libs/hbb_common commit 不匹配！\n期望: {hbb_common_commit}\n实际: {actual_hbb}",
            file=sys.stderr,
        )
        return 1
    print(f"[PASS] 子模块 libs/hbb_common commit 校验通过: {actual_hbb}")

    hbb_count = apply_patch_queue(
        "hbb_common",
        args.patches_dir / "hbb_common",
        hbb_common_dir,
        args.check_only,
    )
    main_count = apply_patch_queue(
        "rustdesk",
        args.patches_dir / "rustdesk",
        upstream_dir,
        args.check_only,
    )

    mode_text = "仅校验 (--check)" if args.check_only else "校验并应用"
    print(f"[DONE] Patch 队列处理完成（模式: {mode_text}）：hbb_common={hbb_count}，rustdesk={main_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
