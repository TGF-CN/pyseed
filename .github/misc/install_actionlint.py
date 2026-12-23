#!/usr/bin/env python3
"""Download a checksum-pinned actionlint binary for CI (no secrets, stdlib only)."""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import stat
import sys
import tarfile
import urllib.request
from pathlib import Path

import path_guard

VERSION = "1.7.12"
SHA256 = {
    ("linux", "x86_64"): "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8",
}
URLS = {
    (
        "linux",
        "x86_64",
    ): f"https://github.com/rhysd/actionlint/releases/download/v{VERSION}/actionlint_{VERSION}_linux_amd64.tar.gz",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", default="build/tools")
    args = parser.parse_args()
    key = (platform.system().lower(), platform.machine().lower())
    if key not in URLS:
        print(f"[install_actionlint] unsupported platform {key}; install actionlint {VERSION} manually")
        return 2
    expected = SHA256[key]
    url = URLS[key]
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - pinned HTTPS URL
        payload = response.read()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        print(f"[install_actionlint] checksum mismatch: expected {expected}, got {actual}")
        return 1
    try:
        outdir = path_guard.confine_repo_path(args.outdir)
    except path_guard.UnsafePathError as exc:
        print(f"[install_actionlint] error: {exc}", file=sys.stderr)
        return 2
    outdir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        member = archive.getmember("actionlint")
        source = archive.extractfile(member)
        if source is None:
            print("[install_actionlint] archive has no actionlint binary")
            return 1
        target = outdir / "actionlint"
        target.write_bytes(source.read())
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"[install_actionlint] installed {target} ({VERSION})")
    path_env = os.environ.get("GITHUB_PATH")
    if path_env:
        with Path(path_env).open("a", encoding="utf-8") as handle:
            handle.write(str(outdir.resolve()) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
