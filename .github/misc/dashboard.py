#!/usr/bin/env python3
"""Render the unified CI orchestrator decision dashboard into $GITHUB_STEP_SUMMARY."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

MISC = Path(__file__).resolve().parent
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import path_guard  # noqa: E402
import triggers  # noqa: E402


def _parse_results(raw: str) -> dict[str, str]:
    results: dict[str, str] = {}
    for item in raw.split(","):
        if "=" in item:
            key, value = item.split("=", 1)
        elif ":" in item:
            key, value = item.split(":", 1)
        else:
            continue
        if key.strip():
            results[key.strip()] = value.strip()
    return results


def render(decisions: dict[str, object], results: dict[str, str]) -> str:
    lines = [triggers.render_summary(decisions), "", "### Job results", "", "| job | result |", "|---|---|"]
    for name, status in results.items():
        if status == "success":
            marker = "OK"
        elif status == "skipped":
            marker = "SKIP"
        elif status == "cancelled":
            marker = "CANCELLED"
        else:
            marker = "RED"
        lines.append(f"| {name} | {marker} ({status}) |")
    failures = [name for name, status in results.items() if status not in {"success", "skipped", "cancelled"}]
    cancelled = [name for name, status in results.items() if status == "cancelled"]
    if failures:
        lines += [
            "",
            f"**Failed jobs:** {', '.join(failures)}. See the job logs for the failing gate; "
            "setup/tool errors use exit 2, gate failures exit 1.",
        ]
        if cancelled:
            lines.append(f"**Cancelled jobs (not failures):** {', '.join(cancelled)}.")
    elif cancelled:
        lines += ["", f"**Cancelled jobs (not failures):** {', '.join(cancelled)}."]
    else:
        lines += ["", "All selected lines and preflight gates passed."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decisions", required=True)
    parser.add_argument("--results", required=True, help="comma-separated name=result pairs")
    parser.add_argument("--summary-path", default=os.environ.get("GITHUB_STEP_SUMMARY", ""))
    args = parser.parse_args(argv)
    try:
        path = path_guard.confine_repo_path(args.decisions)
        summary_path = path_guard.confine_github_file_path(args.summary_path) if args.summary_path else None
    except path_guard.UnsafePathError as exc:
        print(f"[dashboard] error: {exc}", file=sys.stderr)
        return 2
    if path.is_file():
        decisions = json.loads(path.read_text(encoding="utf-8"))
    else:
        decisions = {
            "package": "?",
            "version": "?",
            "event": "?",
            "messages": [],
            "decisions": {},
            "reasons": {"dashboard": "decision artifact missing; metadata-controller failed"},
        }
    results = _parse_results(args.results)
    text = render(decisions, results)
    print(text)
    if summary_path is not None:
        with summary_path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    failures = [name for name, status in results.items() if status not in {"success", "skipped", "cancelled"}]
    if failures:
        print(f"::error::CI dashboard: failing jobs: {', '.join(failures)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
