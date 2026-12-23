#!/usr/bin/env python3
"""Collect commit/PR messages from the native GitHub event payload and local git.

Used by the metadata controller (emoji trigger decisions) and by the commit-lint job.
The payload is read from ``$GITHUB_EVENT_PATH``; no API call or token is needed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import path_guard

ROOT = Path(__file__).resolve().parents[2]


REV_RANGE_RE = re.compile(r"^[0-9A-Za-z_][0-9A-Za-z_.^~/-]*$")


def _safe_rev_range(value: str) -> str | None:
    if not value or value.startswith("-") or not REV_RANGE_RE.fullmatch(value):
        return None
    return value


def _git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    safe_root = path_guard.confine_repo_path(root)
    return subprocess.run(["git", "-C", str(safe_root), *args], capture_output=True, text=True, check=False)


def _commits(root: Path, rev_range: str) -> list[str]:
    safe_range = _safe_rev_range(rev_range)
    if safe_range is None:
        return []
    done = _git(root, ["log", "--format=%B%x00", safe_range])
    if done.returncode != 0:
        return []
    return [item.strip() for item in done.stdout.split("\0") if item.strip()]


def _load_event(event_path: str | None) -> dict:
    event: dict = {}
    path = event_path or os.environ.get("GITHUB_EVENT_PATH", "")
    if path and Path(path).is_file():
        try:
            loaded = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                event = loaded
        except (OSError, ValueError):
            event = {}
    return event


def _event_name(event: dict) -> str:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    if event_name:
        return event_name
    if "inputs" in event:
        return "workflow_dispatch"
    if "pull_request" in event:
        return "pull_request"
    return "push"


def _dispatch_messages() -> list[str]:
    simulated = os.environ.get("SIMULATE_MESSAGES", "")
    if not simulated.strip():
        return []
    return [line.strip() for line in simulated.splitlines() if line.strip()]


def _pr_messages(root: Path, event: dict) -> list[str]:
    messages: list[str] = []
    pr = event.get("pull_request") if isinstance(event.get("pull_request"), dict) else {}
    title = str(pr.get("title") or "").strip()
    if title:
        messages.append(title)
    base_ref = str(pr.get("base", {}).get("ref", "")) if isinstance(pr.get("base"), dict) else ""
    ranges = [f"origin/{base_ref}..HEAD"] if base_ref else []
    ranges += ["HEAD^1..HEAD", "HEAD~1..HEAD"]
    commits: list[str] = []
    for rev_range in ranges:
        commits = _commits(root, rev_range)
        if commits:
            break
    # De-duplicate while preserving order (PR title may equal a commit subject).
    for message in commits:
        if message not in messages:
            messages.append(message)
    return messages


def _push_messages(root: Path, event: dict) -> list[str]:
    messages: list[str] = []
    before = str(event.get("before", ""))
    after = str(event.get("after", "HEAD"))
    if before and set(before) != {"0"}:
        commits = _commits(root, f"{before}..{after}")
        if commits:
            messages.extend(commits)
    head = event.get("head_commit") if isinstance(event.get("head_commit"), dict) else {}
    head_message = str(head.get("message") or "").strip()
    if head_message and head_message not in messages:
        messages.append(head_message)
    if not messages:
        messages.extend(_commits(root, "HEAD~1..HEAD"))
    if not messages:
        latest = _git(root, ["log", "-1", "--format=%B"]).stdout.strip()
        if latest:
            messages.append(latest)
    return messages


def collect_messages(root: Path = ROOT, *, event_path: str | None = None) -> list[str]:
    event = _load_event(event_path)
    event_name = _event_name(event)
    if event_name == "workflow_dispatch":
        return _dispatch_messages()
    if event_name == "pull_request":
        return _pr_messages(root, event)
    return _push_messages(root, event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--null", action="store_true", dest="as_null")
    args = parser.parse_args(argv)
    try:
        root = path_guard.confine_repo_path(args.root)
    except path_guard.UnsafePathError as exc:
        print(f"[ci_messages] error: {exc}", file=sys.stderr)
        return 2
    messages = collect_messages(root)
    if args.as_json:
        print(json.dumps(messages, ensure_ascii=False))
    elif args.as_null:
        for message in messages:
            sys.stdout.write(message + "\0")
    else:
        print("\n---\n".join(messages))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
