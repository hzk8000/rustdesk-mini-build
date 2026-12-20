#!/usr/bin/env python3
"""RustDesk Mini Build 零外联静态源码审计门禁脚本（纯 Python 3 标准库）。

扫描应用 Patch 后的源码树，检出三类高危外联/非纯 TCP 原语：
1. public-domain: 硬编码公网域名（rustdesk.com/org、api.github.com、公网 STUN 等）
2. udp-lan:       UDP / 局域网广播 / mDNS 原语
3. http-update:   外部 HTTP 客户端与自动更新/遥测调用

退出码：
  0 - 审计通过（0 违规）
  1 - 检出违规项（门禁阻断）
  2 - 参数错误或白名单配置不合规
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Iterable


DEFAULT_INCLUDE_PATHS: tuple[str, ...] = ("src", "libs", "flutter/lib", "flutter/windows")

DEFAULT_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".github",
        ".dart_tool",
        "target",
        "build",
        "dist",
        "node_modules",
        "__pycache__",
        "docs",
        "examples",
        "tests",
        "test",
        "benches",
        "fastlane",
        "flatpak",
        "appimage",
    }
)

DEFAULT_SOURCE_EXTS: frozenset[str] = frozenset(
    {
        ".rs",
        ".dart",
        ".c",
        ".cc",
        ".cpp",
        ".h",
        ".hpp",
        ".m",
        ".mm",
        ".kt",
        ".java",
        ".swift",
        ".js",
        ".ts",
        ".ps1",
    }
)

HASH_COMMENT_EXTS: frozenset[str] = frozenset({".toml", ".yaml", ".yml", ".py", ".sh", ".ps1"})


@dataclass(frozen=True)
class AuditRule:
    rule_id: str
    category: str
    pattern: re.Pattern[str]
    description: str


RULES: tuple[AuditRule, ...] = (
    # 1. 硬编码公网域名
    AuditRule(
        rule_id="domain.rustdesk",
        category="public-domain",
        pattern=re.compile(r"\b(?:[a-zA-Z0-9-]+\.)*rustdesk\.(?:com|org|net|io)\b", re.IGNORECASE),
        description="硬编码 RustDesk 公网域名（如 rustdesk.com / rustdesk.org / rs-ny.rustdesk.com）",
    ),
    AuditRule(
        rule_id="domain.github-api",
        category="public-domain",
        pattern=re.compile(r"\bapi\.github\.com\b", re.IGNORECASE),
        description="硬编码 GitHub API 公网域名（用于更新/发布查询）",
    ),
    AuditRule(
        rule_id="domain.github-releases",
        category="public-domain",
        pattern=re.compile(r"https?://github\.com/rustdesk/rustdesk/releases\b", re.IGNORECASE),
        description="硬编码 RustDesk GitHub Releases 下载/更新地址",
    ),
    AuditRule(
        rule_id="domain.public-stun",
        category="public-domain",
        pattern=re.compile(r"\bstun\.[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b", re.IGNORECASE),
        description="硬编码公网 STUN 服务器域名",
    ),
    # 2. UDP / 局域网广播原语
    AuditRule(
        rule_id="udp.socket",
        category="udp-lan",
        pattern=re.compile(r"\b(?:UdpSocket|RawDatagramSocket)\b"),
        description="UDP 套接字原语（Rust UdpSocket / Dart RawDatagramSocket）",
    ),
    AuditRule(
        rule_id="udp.helpers",
        category="udp-lan",
        pattern=re.compile(r"\b(?:bind_udp|framed_udp|new_udp|udp_punch|send_udp|FramedUdp)\b"),
        description="RustDesk UDP 封装与打洞辅助调用",
    ),
    AuditRule(
        rule_id="udp.mdns",
        category="udp-lan",
        pattern=re.compile(
            r"\b(?:mdns|mDNS|mdns_sd|join_multicast_v4|join_multicast_v6|set_broadcast|multicast_loop_v4)\b"
        ),
        description="mDNS / 多播 / 局域网广播原语",
    ),
    AuditRule(
        rule_id="udp.multicast-addr",
        category="udp-lan",
        pattern=re.compile(r"\b(?:224\.0\.0\.251|239\.255\.255\.250|255\.255\.255\.255)\b"),
        description="mDNS / SSDP / 全网广播 IPv4 地址常量",
    ),
    # 3. 外部 HTTP 客户端与自动更新/遥测
    AuditRule(
        rule_id="http.reqwest",
        category="http-update",
        pattern=re.compile(r"\breqwest::"),
        description="reqwest HTTP 客户端直接调用",
    ),
    AuditRule(
        rule_id="http.client-call",
        category="http-update",
        pattern=re.compile(r"\b(?:http_request|http_get|http_post|ureq::|hyper::Client)\b"),
        description="通用外部 HTTP 请求调用",
    ),
    AuditRule(
        rule_id="http.update",
        category="http-update",
        pattern=re.compile(
            r"\b(?:check_software_update|download_new_version|get_version_from_url|check_update)\b"
        ),
        description="自动更新检查与下载调用",
    ),
    AuditRule(
        rule_id="http.dart-client",
        category="http-update",
        pattern=re.compile(r"\b(?:package:http/http\.dart|HttpClient\s*\(|Dio\s*\()"),
        description="Flutter/Dart 外部 HTTP 客户端调用",
    ),
    AuditRule(
        rule_id="http.win-native",
        category="http-update",
        pattern=re.compile(
            r"\b(?:WinHttpOpen|WinHttpConnect|WinHttpOpenRequest|InternetOpen[AW]?|InternetOpenUrl[AW]?|HttpOpenRequest[AW]?|URLDownloadToFile[AW]?)\b"
        ),
        description="Windows 原生 WinHTTP / WinINet / URLMon 外部网络调用",
    ),
    AuditRule(
        rule_id="http.powershell",
        category="http-update",
        pattern=re.compile(
            r"\b(?:Invoke-WebRequest|Invoke-RestMethod|System\.Net\.WebClient|Net\.Http\.HttpClient|DownloadString|DownloadFile)\b",
            re.IGNORECASE,
        ),
        description="PowerShell 外部 HTTP 下载或请求调用",
    ),
)

RULE_MAP: dict[str, AuditRule] = {rule.rule_id: rule for rule in RULES}


@dataclass(frozen=True)
class AllowlistEntry:
    path: str
    rule_id: str
    reason: str
    match_substring: str | None = None

    def matches(self, rel_path: str, rule_id: str, matched_text: str, raw_line: str) -> bool:
        if self.path != rel_path or self.rule_id != rule_id:
            return False
        if self.match_substring is not None:
            return self.match_substring in raw_line or self.match_substring in matched_text
        return True


@dataclass(frozen=True)
class Finding:
    rel_path: str
    line_no: int
    rule_id: str
    category: str
    matched_text: str
    raw_line: str
    allowlist_reason: str | None = None


@dataclass
class AuditResult:
    target_dir: Path
    scanned_roots: list[str]
    scanned_files: int
    scanned_code_lines: int
    violations: list[Finding]
    allowlist_hits: list[Finding]
    allowlist_path: Path | None
    upstream_meta: dict[str, str]
    timestamp_utc: str

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0


class ConfigError(ValueError):
    """白名单或审计配置错误。"""


def parse_env_file(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    result: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        result[key] = val
    return result


def load_allowlist(path: Path | None) -> list[AllowlistEntry]:
    if path is None:
        return []
    if not path.is_file():
        raise ConfigError(f"白名单文件不存在: {path}")

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"白名单 JSON 解析失败 ({path}): {exc}") from exc

    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ConfigError(f"白名单配置缺少有效 version=1: {path}")

    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        raise ConfigError(f"白名单 entries 必须为数组: {path}")

    entries: list[AllowlistEntry] = []
    forbidden_glob_chars = ("*", "?", "[", "]")
    for idx, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise ConfigError(f"白名单第 {idx} 条必须为对象")

        rel_path = item.get("path")
        rule_id = item.get("rule_id")
        reason = item.get("reason")
        match_sub = item.get("match_substring")

        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ConfigError(f"白名单第 {idx} 条缺少有效的 path")
        norm_path = rel_path.strip().replace("\\", "/")
        if norm_path.startswith("/") or norm_path.endswith("/"):
            raise ConfigError(f"白名单第 {idx} 条 path 必须为精确相对文件路径，禁止绝对路径或目录前缀: {rel_path}")
        if ".." in norm_path.split("/"):
            raise ConfigError(f"白名单第 {idx} 条 path 禁止路径穿越 (..): {rel_path}")
        if any(ch in norm_path for ch in forbidden_glob_chars):
            raise ConfigError(f"白名单第 {idx} 条 path 禁止使用通配符绕过: {rel_path}")

        if not isinstance(rule_id, str) or rule_id not in RULE_MAP:
            raise ConfigError(
                f"白名单第 {idx} 条 rule_id 无效或禁止通配: {rule_id!r}（有效值: {', '.join(RULE_MAP)}）"
            )

        if not isinstance(reason, str) or len(reason.strip()) < 4:
            raise ConfigError(f"白名单第 {idx} 条必须提供至少 4 个字符的 reason 说明")

        if match_sub is not None and (not isinstance(match_sub, str) or not match_sub):
            raise ConfigError(f"白名单第 {idx} 条 match_substring 若提供则必须为非空字符串")

        entries.append(
            AllowlistEntry(
                path=norm_path,
                rule_id=rule_id,
                reason=reason.strip(),
                match_substring=match_sub,
            )
        )
    return entries


def strip_c_style_comments_line(line: str, in_block_comment: bool) -> tuple[str, bool]:
    """剥离单行中的 C/Rust/Dart 注释，同时保留双引号字符串字面量内的 `//` 与 `/*`。"""
    out: list[str] = []
    i = 0
    n = len(line)
    in_double_quote = False
    escape = False

    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_double_quote:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_double_quote = False
            i += 1
            continue

        if ch == '"':
            in_double_quote = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and nxt == "/":
            break

        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue

        out.append(ch)
        i += 1

    return "".join(out), in_block_comment


def strip_hash_comment_line(line: str) -> str:
    """剥离 TOML/YAML/Python/Shell 风格行尾 `#` 注释，保留引号字符串内容。"""
    out: list[str] = []
    in_quote: str | None = None
    escape = False
    for ch in line:
        if in_quote is not None:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\" and in_quote == '"':
                escape = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
            continue
        if ch == "#":
            break
        out.append(ch)
    return "".join(out)


def iter_target_files(
    target_dir: Path,
    include_paths: Iterable[str] | None,
    skip_dirs: frozenset[str],
    source_exts: frozenset[str],
) -> tuple[list[str], list[Path]]:
    roots: list[Path] = []
    root_labels: list[str] = []

    if include_paths:
        for rel in include_paths:
            candidate = target_dir / rel
            if candidate.exists():
                roots.append(candidate)
                root_labels.append(rel.replace("\\", "/"))
    else:
        for rel in DEFAULT_INCLUDE_PATHS:
            candidate = target_dir / rel
            if candidate.exists():
                roots.append(candidate)
                root_labels.append(rel)

    if not roots:
        raise ConfigError(
            f"在目标目录 {target_dir} 中未找到任何有效扫描路径"
            f"（期望至少存在其一: {', '.join(include_paths or DEFAULT_INCLUDE_PATHS)}）"
        )

    files: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if root.is_file():
            if root.suffix.lower() in source_exts and root not in seen:
                seen.add(root)
                files.append(root)
            continue

        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(target_dir).parts[:-1]
            if any(part in skip_dirs for part in rel_parts):
                continue
            if path.suffix.lower() not in source_exts:
                continue
            if path not in seen:
                seen.add(path)
                files.append(path)

    files.sort(key=lambda p: p.relative_to(target_dir).as_posix())
    return root_labels, files


def scan_source_tree(
    target_dir: Path,
    allowlist_path: Path | None = None,
    upstream_env_path: Path | None = None,
    include_paths: Iterable[str] | None = None,
    skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
    source_exts: frozenset[str] = DEFAULT_SOURCE_EXTS,
) -> AuditResult:
    target_dir = target_dir.resolve()
    if not target_dir.is_dir():
        raise ConfigError(f"目标源码目录不存在: {target_dir}")

    allowlist = load_allowlist(allowlist_path)
    upstream_meta = parse_env_file(upstream_env_path)
    root_labels, files = iter_target_files(target_dir, include_paths, skip_dirs, source_exts)

    violations: list[Finding] = []
    allowlist_hits: list[Finding] = []
    scanned_code_lines = 0

    for file_path in files:
        rel_path = file_path.relative_to(target_dir).as_posix()
        ext = file_path.suffix.lower()
        is_hash_comment = ext in HASH_COMMENT_EXTS
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ConfigError(f"无法读取文件 {file_path}: {exc}") from exc

        in_block_comment = False
        for line_no, raw_line in enumerate(text.splitlines(), start=1):
            if is_hash_comment:
                code_line = strip_hash_comment_line(raw_line)
            else:
                code_line, in_block_comment = strip_c_style_comments_line(raw_line, in_block_comment)

            if not code_line.strip():
                continue
            scanned_code_lines += 1

            for rule in RULES:
                match = rule.pattern.search(code_line)
                if match is None:
                    continue
                matched_text = match.group(0)
                exempt_reason: str | None = None
                for entry in allowlist:
                    if entry.matches(rel_path, rule.rule_id, matched_text, raw_line):
                        exempt_reason = entry.reason
                        break

                finding = Finding(
                    rel_path=rel_path,
                    line_no=line_no,
                    rule_id=rule.rule_id,
                    category=rule.category,
                    matched_text=matched_text,
                    raw_line=raw_line.strip(),
                    allowlist_reason=exempt_reason,
                )
                if exempt_reason is not None:
                    allowlist_hits.append(finding)
                else:
                    violations.append(finding)

    return AuditResult(
        target_dir=target_dir,
        scanned_roots=root_labels,
        scanned_files=len(files),
        scanned_code_lines=scanned_code_lines,
        violations=violations,
        allowlist_hits=allowlist_hits,
        allowlist_path=allowlist_path,
        upstream_meta=upstream_meta,
        timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def format_report(result: AuditResult) -> str:
    lines: list[str] = []
    status_str = "PASS" if result.passed else "FAIL"
    lines.append("=" * 78)
    lines.append("RustDesk Mini Build - Zero-Outbound Static Source Audit Report")
    lines.append("=" * 78)
    lines.append(f"Timestamp (UTC)    : {result.timestamp_utc}")
    lines.append(f"Result             : {status_str}")
    lines.append(f"Target Directory   : {result.target_dir}")
    lines.append(f"Scanned Roots      : {', '.join(result.scanned_roots)}")
    lines.append(
        f"Allowlist File     : {result.allowlist_path if result.allowlist_path else '(none)'}"
    )

    if result.upstream_meta:
        tag = result.upstream_meta.get("UPSTREAM_TAG", "unknown")
        commit = result.upstream_meta.get("UPSTREAM_COMMIT", "unknown")
        hbb = result.upstream_meta.get("HBB_COMMON_COMMIT", "unknown")
        lines.append(f"Upstream Tag       : {tag}")
        lines.append(f"Upstream Commit    : {commit}")
        lines.append(f"hbb_common Commit  : {hbb}")

    lines.append(f"Scanned Files      : {result.scanned_files}")
    lines.append(f"Scanned Code Lines : {result.scanned_code_lines}")
    lines.append(f"Violations         : {len(result.violations)}")
    lines.append(f"Allowlist Hits     : {len(result.allowlist_hits)}")
    lines.append("")

    # 规则明细统计
    viol_by_rule = Counter(f.rule_id for f in result.violations)
    allow_by_rule = Counter(f.rule_id for f in result.allowlist_hits)
    viol_by_cat = Counter(f.category for f in result.violations)

    lines.append("-" * 78)
    lines.append("Category Summary")
    lines.append("-" * 78)
    for cat in ("public-domain", "udp-lan", "http-update"):
        lines.append(f"  {cat:<16} violations={viol_by_cat.get(cat, 0)}")
    lines.append("")

    lines.append("-" * 78)
    lines.append("Rule Breakdown")
    lines.append("-" * 78)
    for rule in RULES:
        v_cnt = viol_by_rule.get(rule.rule_id, 0)
        a_cnt = allow_by_rule.get(rule.rule_id, 0)
        lines.append(
            f"  {rule.rule_id:<24} [{rule.category:<13}] violations={v_cnt:<5} allowed={a_cnt:<5} | {rule.description}"
        )
    lines.append("")

    lines.append("-" * 78)
    lines.append(f"Allowlist Hits ({len(result.allowlist_hits)})")
    lines.append("-" * 78)
    if not result.allowlist_hits:
        lines.append("  (none)")
    else:
        for hit in result.allowlist_hits:
            snippet = hit.raw_line[:120]
            lines.append(
                f"  [ALLOWED] {hit.rel_path}:{hit.line_no} ({hit.rule_id}) "
                f"match={hit.matched_text!r} reason={hit.allowlist_reason!r}"
            )
            lines.append(f"            {snippet}")
    lines.append("")

    lines.append("-" * 78)
    lines.append(f"Violations ({len(result.violations)})")
    lines.append("-" * 78)
    if not result.violations:
        lines.append("  (none) Zero outbound / UDP / external HTTP primitives detected.")
    else:
        for item in result.violations:
            snippet = item.raw_line[:140]
            lines.append(
                f"  [VIOLATION] {item.rel_path}:{item.line_no} "
                f"[{item.category}/{item.rule_id}] match={item.matched_text!r}"
            )
            lines.append(f"              {snippet}")
    lines.append("")
    lines.append("=" * 78)
    lines.append(f"FINAL VERDICT: {status_str}")
    lines.append("=" * 78)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="RustDesk Mini Build 零外联静态源码审计门禁脚本。"
    )
    parser.add_argument(
        "--target",
        type=Path,
        required=True,
        help="待扫描的源码根目录路径（应用 Patch 后的上游源码树）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("zero-outbound-audit.txt"),
        help="审计报告输出路径（默认: zero-outbound-audit.txt）",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=None,
        help="显式白名单 JSON 文件路径（可选）",
    )
    parser.add_argument(
        "--upstream-env",
        type=Path,
        default=repo_root / "upstream.env",
        help="upstream.env 路径，用于报告记录上游基线版本（可选）",
    )
    parser.add_argument(
        "--include-paths",
        nargs="+",
        default=None,
        help="自定义扫描子路径列表（默认: src libs flutter/lib）",
    )
    args = parser.parse_args(argv)

    try:
        result = scan_source_tree(
            target_dir=args.target,
            allowlist_path=args.allowlist,
            upstream_env_path=args.upstream_env if args.upstream_env.is_file() else None,
            include_paths=args.include_paths,
        )
    except ConfigError as exc:
        print(f"[ERROR] 审计配置错误: {exc}", file=sys.stderr)
        return 2

    report = format_report(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")

    verdict = "PASS" if result.passed else "FAIL"
    print(
        f"[AUDIT] {verdict} | files={result.scanned_files} "
        f"code_lines={result.scanned_code_lines} "
        f"violations={len(result.violations)} "
        f"allowed={len(result.allowlist_hits)} "
        f"| report={args.output}"
    )
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
