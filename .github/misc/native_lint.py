#!/usr/bin/env python3
"""Run clang-tidy/cppcheck only when pyproject declares C/C++ foreign sources."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

MISC = Path(__file__).resolve().parent
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import meta  # noqa: E402
import path_guard  # noqa: E402


def _collect_c_sources(config: dict[str, Any]) -> list[str]:
    sources: list[str] = []
    for ext in config["foreign"]["extensions"]:
        if ext["language"] in {"c", "cpp"}:
            sources.extend(ext["sources"])
    return sources


def _run_clang_tidy(clang_tidy: str, root: Path, sources: list[str]) -> bool:
    failed = False
    for source in sources:
        done = subprocess.run(
            [
                clang_tidy,
                "--quiet",
                str(root / source),
                "--",
                "-std=c11" if source.endswith(".c") else "-std=c++17",
            ],
            check=False,
        )
        failed = failed or done.returncode != 0
    return failed


def _run_cppcheck(cppcheck: str, root: Path, sources: list[str]) -> bool:
    done = subprocess.run(
        [
            cppcheck,
            "--enable=warning,performance,portability",
            "--error-exitcode=1",
            "--quiet",
            *[str(root / source) for source in sources],
        ],
        check=False,
    )
    return done.returncode != 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(meta.ROOT))
    args = parser.parse_args(argv)
    try:
        root = path_guard.confine_repo_path(args.root)
    except path_guard.UnsafePathError as exc:
        print(f"[native-lint] error: {exc}", file=sys.stderr)
        return 2
    try:
        config = meta.load_config(root)
    except meta.ConfigError as exc:
        print(f"[native-lint] error: {exc}", file=sys.stderr)
        return 2
    sources = _collect_c_sources(config)
    if not sources:
        print("[native-lint] OK (no C/C++ foreign sources configured; nothing to scan)")
        return 0
    clang_tidy = shutil.which("clang-tidy")
    cppcheck = shutil.which("cppcheck")
    if clang_tidy is None and cppcheck is None:
        print(
            "[native-lint] FAIL: C/C++ sources are configured but neither clang-tidy nor cppcheck is installed",
            file=sys.stderr,
        )
        return 2
    failed = False
    if clang_tidy:
        failed = _run_clang_tidy(clang_tidy, root, sources) or failed
    if cppcheck:
        failed = _run_cppcheck(cppcheck, root, sources) or failed
    if failed:
        print("[native-lint] FAIL", file=sys.stderr)
        return 1
    print(f"[native-lint] OK ({len(sources)} source(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
