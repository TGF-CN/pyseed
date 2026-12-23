#!/usr/bin/env python3
"""Verify a semantic-release commit and tag stay within the release contract."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import path_guard

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

PYPROJECT_FILE = "pyproject.toml"
ROOT = Path(__file__).resolve().parents[2]
RELEASE_SUBJECT = re.compile(
    r"^chore\(release\): (\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?) \[skip ci\]$"
)


def _git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    safe_root = path_guard.confine_repo_path(root)
    return subprocess.run(["git", "-C", str(safe_root), *args], capture_output=True, text=True, check=False)


def verify_head(root: Path) -> int:
    root = path_guard.confine_repo_path(root)
    subject = _git(root, ["log", "-1", "--format=%s"]).stdout.strip()
    match = RELEASE_SUBJECT.match(subject)
    if not match:
        print(f"[release_check] HEAD is not a release commit: {subject!r} (nothing to verify)")
        return 0
    version = match.group(1)
    pyproject = tomllib.loads((root / PYPROJECT_FILE).read_text(encoding="utf-8"))
    project = pyproject.get("project") if isinstance(pyproject, dict) else {}
    current = str(project.get("version", "")) if isinstance(project, dict) else ""
    if current != version:
        print(f"[release_check] FAIL: release subject says {version}, pyproject says {current}", file=sys.stderr)
        return 1
    changed = [
        line for line in _git(root, ["diff", "--name-only", "HEAD~1", "HEAD"]).stdout.splitlines() if line.strip()
    ]
    extra = sorted(set(changed) - {PYPROJECT_FILE, "CHANGELOG.md"})
    if extra:
        print(f"[release_check] FAIL: release commit changed unexpected files: {extra}", file=sys.stderr)
        return 1
    diff = _git(root, ["diff", "HEAD~1", "HEAD", "--", PYPROJECT_FILE]).stdout.splitlines()
    changed_lines = [line for line in diff if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
    if any(not re.match(r'^[+-]version = "', line) for line in changed_lines):
        print(
            f"[release_check] FAIL: release commit changed more than [project].version: {changed_lines}",
            file=sys.stderr,
        )
        return 1
    tag = _git(root, ["describe", "--tags", "--exact-match", "HEAD"]).stdout.strip()
    if tag != f"v{version}":
        print(f"[release_check] FAIL: expected tag v{version} on HEAD, found {tag!r}", file=sys.stderr)
        return 1
    print(f"[release_check] OK: release {version} changed only version + CHANGELOG and tag v{version} is on HEAD")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-head", action="store_true", required=True)
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    try:
        return verify_head(Path(args.root))
    except path_guard.UnsafePathError as exc:
        print(f"[release_check] error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
