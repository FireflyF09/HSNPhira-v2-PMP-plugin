#!/usr/bin/env python3
"""Minimal documentation checks for the HSNPhira v2 PMP plugin.

The plugin docs are few but easy to drift from PMP 2.x (service names, plugin
paths, database/table names, release asset boundaries).  This gate is
deliberately small and deterministic — no network, no Rust/cargo, stdlib only:

  * required documents exist and are non-empty
  * relative Markdown links resolve
  * stale facts do not reappear (old service name, old plugin path, old DB
    name, stale minimum PMP version, old playtime table)
  * key facts stay present (pmpd / pmp exec / plugins path; playtime + mp_users
    + mp_user_visits + phira_mp_plus in the migration guide)
  * manifest v2 name/version stay in sync with plugin/Cargo.toml

It also emits a non-fatal warning when the README's "当前最新 Release" line
lags behind plugin/Cargo.toml (Bump Version updates Cargo.toml/manifest but not
README prose, so the release boundary note needs a manual touch after a bump).

Usage:
  python3 scripts/check-docs.py
  python3 scripts/check-docs.py --self-test   # also runs guard/link probes
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_DOCS = [
    "README.md",
    "docs/hsnphira-v2-to-pmp-plugin.md",
    "docs/hsnphira-v2-migration.md",
]

# Facts that must stay documented (fail closed if someone deletes a section).
REQUIRED_FACTS = {
    "README.md": [
        'pmp exec "plugin list"',
        "pmpd",
        "/var/lib/pmpd/plugins",
    ],
    "docs/hsnphira-v2-migration.md": [
        "INSERT INTO playtime",
        "INSERT INTO mp_users",
        "mp_user_visits",
        "phira_mp_plus",
    ],
    "docs/hsnphira-v2-to-pmp-plugin.md": [
        "pmpd",
        "capabilities.json",
    ],
}

# Known stale statements from the pre-2.x / pre-release-boundary docs.
FORBIDDEN = [
    ("old systemd service name", re.compile(r"systemctl\s+(?:restart|start|stop|status)\s+phira-mp-plus\b")),
    ("old plugin path", re.compile(r"phira-mp-plus/plugins")),
    ("old database name", re.compile(r"psql\s+-d\s+phira_mp\b(?!_plus)")),
    ("stale minimum PMP version", re.compile(r"\b0\.5\.1650\b")),
    ("old playtime table insert", re.compile(r"INSERT\s+INTO\s+user_playtime\b", re.I)),
]

FENCE_RE = re.compile(r"(?m)^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[ \t]*$", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
CARGO_NAME_RE = re.compile(r'(?m)^name\s*=\s*"([^"]+)"')
CARGO_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"')
README_RELEASE_RE = re.compile(r"当前最新 Release 为\s*\*\*`?v?([0-9]+\.[0-9]+\.[0-9]+)`?\*\*")


def read_docs(root: Path) -> dict[str, str]:
    docs: dict[str, str] = {}
    for rel in REQUIRED_DOCS:
        path = root / rel
        if not path.is_file():
            continue
        docs[rel] = path.read_text(encoding="utf-8")
    return docs


def check_links(root: Path, docs: dict[str, str]) -> list[str]:
    errors: list[str] = []
    root_resolved = root.resolve()
    for rel, text in docs.items():
        path = root / rel
        # Ignore fenced blocks and inline code so examples are not treated as links.
        prose = FENCE_RE.sub("", text)
        prose = INLINE_CODE_RE.sub("", prose)
        for match in MD_LINK_RE.finditer(prose):
            target = match.group(1).strip()
            if not target or target.startswith(("#", "mailto:", "tel:")):
                continue
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
            clean = target.split("#", 1)[0].split("?", 1)[0].strip("<>")
            if not clean:
                continue
            resolved = (path.parent / clean).resolve()
            if not resolved.is_relative_to(root_resolved):
                errors.append(f"{rel}: link escapes the repository: {target}")
            elif not resolved.exists():
                errors.append(f"{rel}: broken relative link: {target}")
    return errors


def check_facts(root: Path, docs: dict[str, str]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for rel in REQUIRED_DOCS:
        if rel not in docs:
            errors.append(f"{rel}: required document is missing")
        elif not docs[rel].strip():
            errors.append(f"{rel}: required document is empty")

    for rel, text in docs.items():
        for label, rx in FORBIDDEN:
            for lineno, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    errors.append(f"{rel}:{lineno}: stale {label}: {line.strip()[:120]}")
        for fact in REQUIRED_FACTS.get(rel, []):
            if fact not in text:
                errors.append(f"{rel}: required fact missing: {fact!r}")

    manifest_path = root / "deploy" / "hsnphira-v2-pmp-plugin.manifest.json"
    cargo_path = root / "plugin" / "Cargo.toml"
    if not manifest_path.is_file():
        errors.append("deploy/hsnphira-v2-pmp-plugin.manifest.json is missing")
    if not cargo_path.is_file():
        errors.append("plugin/Cargo.toml is missing")
    if manifest_path.is_file() and cargo_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        cargo = cargo_path.read_text(encoding="utf-8")
        cargo_name = CARGO_NAME_RE.search(cargo)
        cargo_version = CARGO_VERSION_RE.search(cargo)
        if not cargo_name or not cargo_version:
            errors.append("plugin/Cargo.toml: cannot parse package name/version")
        else:
            if manifest.get("name") != cargo_name.group(1):
                errors.append(
                    f"manifest name {manifest.get('name')!r} != Cargo.toml name {cargo_name.group(1)!r}"
                )
            if manifest.get("version") != cargo_version.group(1):
                errors.append(
                    f"manifest version {manifest.get('version')!r} != Cargo.toml version {cargo_version.group(1)!r}"
                )
            if manifest.get("schema_version") != 2 or manifest.get("api_version") != 3:
                errors.append("manifest must declare schema_version=2 and api_version=3")
            if "README.md" in docs:
                m = README_RELEASE_RE.search(docs["README.md"])
                if m and m.group(1) != cargo_version.group(1):
                    warnings.append(
                        f"README.md: 当前最新 Release 为 v{m.group(1)}，但 plugin/Cargo.toml 为 "
                        f"{cargo_version.group(1)}；Bump Version 后请同步 README 的 Release 边界说明"
                    )
    return errors, warnings


def self_test() -> list[str]:
    """Probe the guards and link resolver with synthetic good/bad inputs."""
    problems: list[str] = []
    bad_samples = [
        "sudo systemctl restart phira-mp-plus",
        "mkdir -p /path/to/phira-mp-plus/plugins",
        "psql -d phira_mp -c 'select 1'",
        "2. 服务器 PMP 版本 ≥ 0.5.1650",
        "INSERT INTO user_playtime VALUES (1, 60);",
    ]
    for sample in bad_samples:
        if not any(rx.search(sample) for _, rx in FORBIDDEN):
            problems.append(f"self-test: forbidden guard missed sample: {sample!r}")
    clean = (
        "sudo systemctl restart pmpd; psql -d phira_mp_plus; "
        "INSERT INTO playtime (user_id, total_secs) VALUES (1, 60);"
    )
    for label, rx in FORBIDDEN:
        if rx.search(clean):
            problems.append(f"self-test: forbidden guard false-positive ({label})")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "docs").mkdir()
        good = root / "docs" / "ok.md"
        good.write_text("# ok\n", encoding="utf-8")
        bad_doc = root / "README.md"
        bad_doc.write_text("[missing](docs/missing.md)\n", encoding="utf-8")
        errors = check_links(root, {"README.md": bad_doc.read_text(encoding="utf-8")})
        if not errors:
            problems.append("self-test: link resolver missed a broken relative link")
        bad_doc.write_text("[ok](docs/ok.md)\n", encoding="utf-8")
        errors = check_links(root, {"README.md": bad_doc.read_text(encoding="utf-8")})
        if errors:
            problems.append(f"self-test: link resolver rejected a valid link: {errors}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--self-test", action="store_true", help="also probe guards/link resolver")
    args = parser.parse_args()
    root = Path(args.root).resolve()

    docs = read_docs(root)
    errors = check_links(root, docs)
    fact_errors, warnings = check_facts(root, docs)
    errors.extend(fact_errors)
    if args.self_test:
        errors.extend(self_test())

    for warning in warnings:
        print(f"WARN: {warning}", file=sys.stderr)
    if errors:
        print(f"docs check failed ({len(errors)} issue(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(
        f"docs check passed: {len(docs)} documents, relative links resolve, "
        "stale-fact guards clean, manifest/Cargo versions match"
        + (" (self-test included)" if args.self_test else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
