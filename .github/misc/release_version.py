#!/usr/bin/env python3
"""Update the static [project].version in pyproject.toml (semantic-release exec hook)."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import path_guard

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[2]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def update_version(root: Path, version: str) -> None:
    if not SEMVER_RE.match(version):
        raise SystemExit(f"release_version: invalid semantic version {version!r}")
    try:
        path = path_guard.confine_path(Path(root) / "pyproject.toml", Path(root))
    except path_guard.UnsafePathError as exc:
        raise SystemExit(f"release_version: {exc}") from exc
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    section = ""
    replaced = 0
    out: list[str] = []
    for line in lines:
        header = re.match(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$", line)
        if header:
            section = header.group(1).strip()
            out.append(line)
            continue
        if section == "project" and re.match(r"^\s*version\s*=", line):
            newline = "\r\n" if line.endswith("\r\n") else "\n"
            out.append(f'version = "{version}"{newline}')
            replaced += 1
            continue
        out.append(line)
    if replaced != 1:
        raise SystemExit(f"release_version: expected exactly one version line under [project], found {replaced}")
    text = "".join(out)
    parsed = tomllib.loads(text)
    project = parsed.get("project") if isinstance(parsed, dict) else None
    if not isinstance(project, dict) or project.get("version") != version:
        raise SystemExit("release_version: update did not produce the requested [project].version")
    path.write_text(text, encoding="utf-8")
    print(f"[release_version] [project].version = {version}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    update_version(Path(args.root), args.version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
