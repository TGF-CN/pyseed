#!/usr/bin/env python3
"""Compute emoji CI trigger decisions from pyproject.toml permissions + event messages."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

MISC = Path(__file__).resolve().parent
ROOT = MISC.parents[1]
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import ci_messages  # noqa: E402
import meta  # noqa: E402
import path_guard  # noqa: E402

GITMOJI_PATH = MISC / "gitmoji.json"
HEADER_RE = re.compile(r"^(?P<type>\w*)(?:\((?P<scope>[^)]*)\))?!?: (?P<subject>.*)$")
TOKEN_RE = re.compile(r"^:[a-z0-9_+-]+:$")
REQUIRED_LINES = ("build", "tests", "security_scan")


def _load_gitmoji(path: Path = GITMOJI_PATH) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tokens"), dict):
        raise RuntimeError(f"invalid gitmoji mapping: {path}")
    return data


GITMOJI = _load_gitmoji()
EMOJI_TO_LINE: dict[str, str] = {str(key): str(value) for key, value in GITMOJI["tokens"].items()}


def _scope_of(message: str) -> tuple[str | None, str]:
    first = message.splitlines()[0] if message.strip() else ""
    match = HEADER_RE.match(first)
    if not match:
        return None, first
    scope = match.group("scope")
    return (scope or None), first


def _collect_scope_matches(messages: list[str]) -> tuple[dict[str, str], list[str]]:
    matched: dict[str, str] = {}
    invalid: list[str] = []
    for message in messages:
        scope, first = _scope_of(message)
        if scope is None:
            continue
        if ":" not in scope:
            # Automation scopes such as chore(release) / chore(deps) are ignored here.
            continue
        if TOKEN_RE.fullmatch(scope) and scope in EMOJI_TO_LINE:
            matched.setdefault(EMOJI_TO_LINE[scope], first[:120])
        else:
            invalid.append(f"invalid scope {scope!r} in {first[:120]}")
    return matched, invalid


def _event_payload(event_path: str | None = None) -> dict[str, object]:
    raw_path = event_path or os.environ.get("GITHUB_EVENT_PATH", "")
    if not raw_path or any(char in raw_path for char in ("\x00", "\n", "\r")):
        return {}
    try:
        payload_path = path_guard.confine_github_file_path(raw_path)
        if not payload_path.is_file():
            return {}
        loaded = json.loads(payload_path.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _repository_full_name(event: dict[str, object]) -> str:
    repository = event.get("repository")
    if not isinstance(repository, dict):
        return ""
    return str(repository.get("full_name") or "")


def _is_upstream_repo(template_repo: str, full_name: str) -> bool:
    return bool(template_repo and full_name and full_name.lower() == template_repo.lower())


def _bootstrap_dispatch(package_name: str, import_name: str, full_name: str) -> tuple[bool, str, str | None]:
    if package_name or import_name:
        detail = f"{package_name or '-'} / {import_name or '-'}"
        return True, f"explicit workflow_dispatch override ({detail})", full_name
    return False, "skipped: no workflow_dispatch package_name/import_name override", None


def _bootstrap_push(event: dict[str, object], full_name: str) -> tuple[bool, str, str | None]:
    created = bool(event.get("created"))
    before = str(event.get("before") or "")
    zero_before = bool(before) and set(before) == {"0"}
    if created or zero_before:
        return True, f"template initial push (created={created}, zero-before={zero_before})", full_name
    return False, "skipped: event is not a template initial push (created/before guard)", None


def _bootstrap_decision(
    config: dict[str, object],
    *,
    event_name: str,
    event: dict[str, object],
    package_name: str,
    import_name: str,
) -> tuple[bool, str, str | None]:
    if not config.get("is_template", False):
        return False, "skipped: project is already initialized (is_template=false)", None
    full_name = _repository_full_name(event)
    template_repo = str(config.get("template_repository") or "")
    if _is_upstream_repo(template_repo, full_name):
        return False, "skipped: upstream template repository (refusing to rewrite template identity)", full_name
    if event_name == "workflow_dispatch":
        return _bootstrap_dispatch(package_name, import_name, full_name)
    if event_name == "push":
        return _bootstrap_push(event, full_name)
    return False, "skipped: bootstrap requires push or workflow_dispatch", None


def _apply_pr_shift_left(permissions: dict[str, bool], decisions: dict[str, bool], reasons: dict[str, str]) -> None:
    for line in REQUIRED_LINES:
        if permissions.get(line, False):
            decisions[line] = True
            reasons[line] = "PR shift-left (permission enabled)"
        else:
            reasons[line] = "skipped: workflow_triggers switch is false"


def _apply_emoji_lines(
    name: str,
    permissions: dict[str, bool],
    matched_lines: dict[str, str],
    decisions: dict[str, bool],
    reasons: dict[str, str],
    evidence: dict[str, str | None],
) -> None:
    for token, line in EMOJI_TO_LINE.items():
        matched = matched_lines.get(line)
        evidence[line] = matched
        if line == "release" and name == "pull_request":
            decisions[line] = False
            reasons[line] = "skipped: release runs only on main/dispatch, never on PR"
            continue
        if matched and permissions.get(line, False):
            decisions[line] = True
            reasons[line] = f"emoji {token} in: {matched}"
        elif matched:
            reasons[line] = f"skipped: emoji {token} present but workflow_triggers.{line} is false"
        elif not permissions.get(line, False):
            reasons[line] = f"skipped: disabled (workflow_triggers.{line} is false)"
        elif not reasons.get(line):
            reasons[line] = f"skipped: no {token} emoji in commit/PR messages"


def _apply_release_requirements(
    permissions: dict[str, bool], decisions: dict[str, bool], reasons: dict[str, str]
) -> None:
    if not decisions.get("release"):
        return
    missing_required = [line for line in REQUIRED_LINES if not permissions.get(line, False)]
    if missing_required:
        decisions["release"] = False
        reasons["release"] = f"blocked: required workflow_triggers are disabled ({', '.join(missing_required)})"
        return
    for line in REQUIRED_LINES:
        if not decisions.get(line):
            decisions[line] = True
            reasons[line] = "required for release verification"
    if permissions.get("docs", False) and not decisions.get("docs"):
        decisions["docs"] = True
        reasons["docs"] = "required for release verification"


def compute_decisions(
    root: Path = ROOT,
    *,
    messages: list[str] | None = None,
    event_name: str | None = None,
    event_path: str | None = None,
    event: dict[str, object] | None = None,
    package_name: str = "",
    import_name: str = "",
) -> dict[str, object]:
    config = meta.load_config(root)
    permissions: dict[str, bool] = dict(config["workflow_triggers"])
    line_keys = tuple(meta.WORKFLOW_TRIGGERS)
    unknown_lines = sorted(set(EMOJI_TO_LINE.values()) - set(line_keys))
    if unknown_lines:
        raise meta.ConfigError(f"gitmoji mapping references unknown workflow triggers: {', '.join(unknown_lines)}")
    name = event_name or os.environ.get("GITHUB_EVENT_NAME", "push")
    collected = ci_messages.collect_messages(root) if messages is None else messages
    event_payload = _event_payload(event_path) if event is None else event
    matched_lines, invalid_scopes = _collect_scope_matches(collected)
    reasons: dict[str, str] = {}
    decisions: dict[str, bool] = dict.fromkeys(line_keys, False)
    evidence: dict[str, str | None] = {}

    # PR shift-left: build/tests/security always run when the standing switch permits.
    if name == "pull_request":
        _apply_pr_shift_left(permissions, decisions, reasons)
    _apply_emoji_lines(name, permissions, matched_lines, decisions, reasons, evidence)
    # A release intent always runs the required verification lines first.
    _apply_release_requirements(permissions, decisions, reasons)

    bootstrap, bootstrap_reason, bootstrap_evidence = _bootstrap_decision(
        config,
        event_name=name,
        event=event_payload,
        package_name=package_name,
        import_name=import_name,
    )
    decisions["bootstrap"] = bootstrap
    reasons["bootstrap"] = bootstrap_reason
    evidence["bootstrap"] = bootstrap_evidence

    for line, enabled in decisions.items():
        if not enabled and not reasons.get(line):
            reasons[line] = "skipped: no matching emoji intent"
    return {
        "event": name,
        "package": config["project"]["name"],
        "version": config["project"]["version"],
        "permissions": permissions,
        "messages": collected,
        "evidence": evidence,
        "decisions": decisions,
        "reasons": reasons,
        "invalid_scopes": invalid_scopes,
    }


def write_github_outputs(path: str, result: dict[str, object]) -> None:
    decisions = result["decisions"]
    if not isinstance(decisions, dict):
        raise TypeError("decision result has no decisions mapping")
    target = path_guard.confine_github_file_path(path)
    with target.open("a", encoding="utf-8") as handle:
        for key, value in decisions.items():
            handle.write(f"{key}={'true' if value else 'false'}\n")


def render_summary(result: dict[str, object]) -> str:
    decisions = result.get("decisions") or {}
    reasons = result.get("reasons") or {}
    messages = result.get("messages") or []
    lines = [
        "### CI decision board",
        "",
        f"- package: `{result.get('package')}`",
        f"- version: `{result.get('version')}`",
        f"- event: `{result.get('event')}`",
        f"- messages: {len(messages) if isinstance(messages, list) else 0}",
        "",
        "| line | trigger | reason |",
        "|---|---|---|",
    ]
    if isinstance(decisions, dict) and isinstance(reasons, dict):
        for key in decisions:
            status = "RUN" if decisions.get(key) else "SKIP"
            lines.append(f"| {key} | {status} | {str(reasons.get(key, ''))[:160]} |")
    invalid = result.get("invalid_scopes") or []
    if isinstance(invalid, list) and invalid:
        lines += ["", "- invalid scopes ignored by trigger parser:"] + [f"  - {item}" for item in invalid]
    return "\n".join(lines)


def _render_saved(raw_path: str) -> int:
    saved_path = path_guard.confine_repo_path(raw_path)
    result = json.loads(saved_path.read_text(encoding="utf-8"))
    print(render_summary(result))
    return 0


def _write_decisions_file(raw_path: str, result: dict[str, object]) -> None:
    target = path_guard.confine_repo_path(raw_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def _report(args: argparse.Namespace, result: dict[str, object]) -> None:
    if args.output_file:
        _write_decisions_file(args.output_file, result)
    if args.github_output:
        write_github_outputs(args.github_output, result)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_summary(result))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--event-name", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--event-path", default=os.environ.get("GITHUB_EVENT_PATH", ""))
    parser.add_argument("--package-name", default=os.environ.get("INPUT_PACKAGE_NAME", ""))
    parser.add_argument("--import-name", default=os.environ.get("INPUT_IMPORT_NAME", ""))
    parser.add_argument("--github-output", default="")
    parser.add_argument("--output-file", default="")
    parser.add_argument("--render-from", default="", help="render the summary from a saved decision JSON file")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.render_from:
            return _render_saved(args.render_from)
        result = compute_decisions(
            Path(args.root),
            event_name=args.event_name or None,
            event_path=args.event_path or None,
            package_name=args.package_name,
            import_name=args.import_name,
        )
        _report(args, result)
    except meta.ConfigError as exc:
        print(f"[triggers] error: {exc}", file=sys.stderr)
        return 2
    except path_guard.UnsafePathError as exc:
        print(f"[triggers] error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
