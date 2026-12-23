#!/usr/bin/env python3
"""Confine CLI-provided filesystem paths to explicit allowed base directories."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER_TEMP_ROOT = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()).resolve()


class UnsafePathError(ValueError):
    """Raised when a CLI-provided path escapes its allowed directory."""


def confine_path(raw: str | Path, base: Path) -> Path:
    """Resolve *raw* and require the result to stay inside *base*."""
    root = Path(base).resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise UnsafePathError(f"path {raw!r} escapes allowed directory {root}")
    return resolved


def confine_repo_path(raw: str | Path) -> Path:
    """Confine a repository-relative or repository-contained path."""
    return confine_path(raw, REPO_ROOT)


def confine_github_file_path(raw: str | Path) -> Path:
    """Confine GitHub runner file-command paths (event payload, output files)."""
    candidate = Path(raw)
    if candidate.is_absolute():
        return confine_path(candidate, RUNNER_TEMP_ROOT)
    return confine_path(candidate, REPO_ROOT)
