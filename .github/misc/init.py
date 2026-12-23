#!/usr/bin/env python3
"""Initialize a project instance created from the GitHub template.

The script is deliberately structured rather than a repository-wide search/replace:

* only project-owned files (``pyproject.toml``, ``src/``, ``tests/``, ``README.md``,
  ``docs/``) are rewritten; the template surface under ``.github/misc`` and
  ``.github/workflows`` is never touched, so the scaffold contract stays green;
* ``LICENSE``/``NOTICE`` and the scaffold pin are preserved byte-for-byte;
* repository metadata comes from the native ``push``/``workflow_dispatch`` event
  payload (``$GITHUB_EVENT_PATH``) - no API call or secret is required;
* an invalid repository name never gets silently mangled: a notice plus the exact
  manual command is printed and nothing is modified.

Exit codes: 0 success/no-op, 2 invalid input or setup error, 1 validation failure.
"""

from __future__ import annotations

import argparse
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

MISC = Path(__file__).resolve().parent
ROOT = MISC.parents[1]
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import meta  # noqa: E402
import path_guard  # noqa: E402
import scaffold_gate  # noqa: E402

DIST_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*$")
IMPORT_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
TEXT_SUFFIXES = {
    ".py",
    ".pyi",
    ".pyx",
    ".c",
    ".h",
    ".i",
    ".md",
    ".rst",
    ".txt",
    ".toml",
    ".json",
    ".cfg",
    ".ini",
    ".yaml",
    ".yml",
    ".sh",
}
README_FILE = "README.md"
PYPROJECT_FILE = "pyproject.toml"
REPO_NAME_KEY = "repository.name"
REPO_FULL_NAME = "repository.full_name"
PROJECT_ROOT_FILES = (README_FILE,)
PROJECT_DIRS = ("src", "tests", "docs")
TEMPLATE_COMMIT_MESSAGE = "chore(:wrench:): initialize project identity"


class InitError(RuntimeError):
    """Invalid input or local setup problem."""


def _run_git(root: Path, args: list[str], *, capture: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=capture,
        text=True,
        check=False,
    )


def read_event(path: str | None) -> dict[str, Any]:
    """Read the GitHub event payload without any network/API dependency."""
    if not path:
        return {}
    try:
        payload_path = path_guard.confine_github_file_path(path)
    except path_guard.UnsafePathError as exc:
        raise InitError(f"refusing event payload path: {exc}") from exc
    if not payload_path.is_file():
        return {}
    try:
        data = json.loads(payload_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"cannot parse event payload {payload_path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def event_summary(event: dict[str, Any]) -> dict[str, str]:
    repo = event.get("repository") if isinstance(event.get("repository"), dict) else {}
    owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
    head = event.get("head_commit") if isinstance(event.get("head_commit"), dict) else {}
    return {
        REPO_NAME_KEY: str(repo.get("name", "")),
        REPO_FULL_NAME: str(repo.get("full_name", "")),
        "repository.owner.login": str(owner.get("login", "")),
        "repository.html_url": str(repo.get("html_url", "")),
        "repository.default_branch": str(repo.get("default_branch", "")),
        "repository.description": str(repo.get("description") or ""),
        "created": str(event.get("created", "")).lower(),
        "before": str(event.get("before", "")),
        "ref": str(event.get("ref", "")),
        "head_commit.message": str(head.get("message", "")).splitlines()[0] if head.get("message") else "",
    }


def is_template_initial_push(event: dict[str, Any]) -> bool:
    if event.get("created") is True:
        return True
    before = str(event.get("before", ""))
    return bool(before) and set(before) == {"0"}


def _target_with_override(override: str | None, derived: str) -> str:
    return override.strip() if override and override.strip() else derived.strip()


def _derive_import_name(raw_package: str, import_override: str | None) -> str:
    if import_override and import_override.strip():
        import_name = import_override.strip()
        if not IMPORT_NAME_RE.match(import_name) or keyword.iskeyword(import_name):
            raise InitError(f"--import-name {import_name!r} must be a lowercase, non-keyword Python identifier")
        return import_name
    candidate = re.sub(r"\W+", "_", raw_package, flags=re.ASCII).lower().strip("_")
    if not candidate or candidate[0].isdigit() or keyword.iskeyword(candidate):
        raise InitError(
            f"cannot derive a safe Python identifier from {raw_package!r}; provide --name/--import-name explicitly"
        )
    import_name = meta.normalize_import_name(raw_package)
    if keyword.iskeyword(import_name) or import_name[0].isdigit():
        raise InitError(f"cannot derive a safe import name from {raw_package!r}")
    return import_name


def resolve_target(
    *,
    package_override: str | None,
    import_override: str | None,
    repo_name: str,
    old_dist: str,
    old_import: str,
    is_upstream: bool,
) -> tuple[str, str]:
    """Validate a repo name/override pair and return (normalized dist, import name).

    A repository name is accepted when it is a valid PEP 508-style name, starts with a
    letter, and yields a non-keyword Python identifier.  Hyphens/dots are normalised
    through the standard PEP 503/import rules (``demo-pkg`` -> ``demo_pkg``), while
    keywords and numeric starts are rejected so the caller can print the manual recipe.
    """
    raw_package = _target_with_override(package_override, repo_name)
    if not raw_package:
        raise InitError("no repository name or --name provided")
    if not DIST_NAME_RE.match(raw_package):
        raise InitError(
            f"repository/project name {raw_package!r} is not a valid distribution name "
            "(must start with a letter and use letters, digits, '.', '_' or '-')"
        )
    normalized = meta.normalize_dist_name(raw_package)
    if not normalized:
        raise InitError(f"cannot normalize project name {raw_package!r}")
    import_name = _derive_import_name(raw_package, import_override)
    if not is_upstream and (normalized == meta.normalize_dist_name(old_dist) or import_name == old_import):
        raise InitError(
            f"target identity {normalized!r}/{import_name!r} collides with the template identity; "
            "choose a distinct package name"
        )
    return normalized, import_name


def _url_hostname(value: str) -> str:
    """Return the lower-case hostname of a TOML-quoted or bare URL value."""
    candidate = value.strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in {'"', "'"}:
        candidate = candidate[1:-1]
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return ""
    return (parsed.hostname or "").lower()


def _replace_module_tokens(text: str, old_import: str, new_import: str) -> str:
    text = text.replace(f"src/{old_import}", f"src/{new_import}")
    text = text.replace(f'"{old_import}/', f'"{new_import}/')
    text = re.sub(rf"(%module\s+){re.escape(old_import)}(?=_)", rf"\1{new_import}", text)
    text = re.sub(rf"(\b(?:from|import)\s+){re.escape(old_import)}\b", rf"\1{new_import}", text)
    text = re.sub(rf"(?<![\w/]){re.escape(old_import)}\.", f"{new_import}.", text)
    text = re.sub(rf"(-m\s+){re.escape(old_import)}\b", rf"\1{new_import}", text)
    text = re.sub(
        rf"""(["']-m["']\s*,\s*["']){re.escape(old_import)}(["'])""",
        rf"\1{new_import}\2",
        text,
    )
    return text


class _KeyLine(NamedTuple):
    indent: str
    raw_key: str
    eq: str
    value: str
    newline: str


@dataclass
class _RenameContext:
    old_dist: str
    old_import: str
    new_dist: str
    new_import: str
    summary: dict[str, str]
    old_url: str
    new_url: str


_TABLE_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_TEMPLATE_REPOSITORY_RE = re.compile(r"^\s*template_repository\s*=")


def _match_key_line(body: str) -> tuple[str, str, str, str] | None:
    """Split a TOML ``key = value`` line the same way the legacy regex did."""
    stripped = body.lstrip()
    indent = body[: len(body) - len(stripped)]
    if "=" not in stripped:
        return None
    key_part, _, value = stripped.partition("=")
    raw_key = key_part.rstrip()
    if not raw_key:
        return None
    inner = raw_key.strip('"')
    if not _BARE_KEY_RE.fullmatch(inner):
        return None
    value_body = value.lstrip()
    if not value_body:
        return None
    eq = key_part[len(raw_key) :] + "=" + value[: len(value) - len(value_body)]
    return indent, raw_key, eq, value_body


def _source_repo(original: str, old_dist: str) -> tuple[str, str]:
    old_owner = "zc0718"
    old_repo = old_dist
    match = re.search(r"https://github\.com/([^/\s\"']+)/([^/\s\"']+)", original)
    if match:
        old_owner, old_repo = match.group(1), match.group(2)
    return old_owner, old_repo


def _target_repo_url(summary: dict[str, str], old_owner: str, old_repo: str, old_dist: str, new_dist: str) -> str:
    new_owner, _, new_repo = summary[REPO_FULL_NAME].partition("/")
    if not new_repo:
        new_owner = old_owner
        new_repo = old_repo if old_repo != old_dist else new_dist
    return summary["repository.html_url"] or f"https://github.com/{new_owner}/{new_repo}"


def _rewrite_project_url_value(key: str, value: str, new_url: str) -> str:
    if key == "Issues":
        return f'"{new_url}/issues"'
    if key == "Changelog":
        return f'"{new_url}/blob/main/CHANGELOG.md"'
    if key in {"Homepage", "Repository"} or _url_hostname(value) == "github.com":
        return f'"{new_url}"'
    return value


def _rewrite_script_command(command: str, old_dist: str, old_import: str, new_dist: str, new_import: str) -> str:
    if command in (old_dist, old_import):
        return new_dist
    if command.startswith(f"{old_dist}-"):
        return f"{new_dist}{command[len(old_dist) :]}"
    if command.startswith(f"{old_import}-"):
        return f"{new_import}{command[len(old_import) :]}"
    return command


def _project_section_line(section: str, key: str, line: _KeyLine, ctx: _RenameContext) -> str | None:
    if section == "project" and key == "name":
        return f'{line.indent}{line.raw_key}{line.eq}"{ctx.new_dist}"{line.newline}'
    if section == "project" and key == "description":
        description = ctx.summary["repository.description"].strip() or "A governed Python project."
        return f"{line.indent}{line.raw_key}{line.eq}{json.dumps(description, ensure_ascii=False)}{line.newline}"
    if section == "project" and key == "authors":
        return f'{line.indent}{line.raw_key}{line.eq}[{{ name = "Project contributors" }}]{line.newline}'
    if section == "project.urls":
        value = _rewrite_project_url_value(key, line.value, ctx.new_url)
        return f"{line.indent}{line.raw_key}{line.eq}{value}{line.newline}"
    if section == "project.scripts":
        command = _rewrite_script_command(key, ctx.old_dist, ctx.old_import, ctx.new_dist, ctx.new_import)
        value = _replace_module_tokens(line.value, ctx.old_import, ctx.new_import)
        return f'{line.indent}"{command}"{line.eq}{value}{line.newline}'
    return None


def _tool_pyseed_line(section: str, key: str, line: _KeyLine, new_import: str) -> str | None:
    if section != "tool.pyseed":
        return None
    if key == "is_template":
        return f"{line.indent}{line.raw_key} = false{line.newline}"
    if key == "import_name":
        return f'{line.indent}{line.raw_key} = "{new_import}"{line.newline}'
    return None


def _module_list_value(section: str, key: str, value: str, old_import: str, new_import: str) -> str | None:
    targets = {"tool.coverage.run": "source", "tool.mypy": "packages"}
    if targets.get(section) != key:
        return None
    return re.sub(rf"\b{re.escape(old_import)}\b", new_import, value)


def _generic_key_line(section: str, key: str, line: _KeyLine, ctx: _RenameContext) -> str:
    value = _replace_module_tokens(line.value, ctx.old_import, ctx.new_import)
    targets = {"tool.pyseed.interop.targets", "tool.pyseed.foreign.extensions"}
    if section in targets and key in {"module", "output"}:
        value = re.sub(rf'"({re.escape(ctx.old_import)})(?=[._-])', rf'"{ctx.new_import}', value)
    return f"{line.indent}{line.raw_key}{line.eq}{value}{line.newline}"


def _key_line(section: str, key: str, line: _KeyLine, ctx: _RenameContext) -> str:
    handled = _project_section_line(section, key, line, ctx)
    if handled is not None:
        return handled
    handled = _tool_pyseed_line(section, key, line, ctx.new_import)
    if handled is not None:
        return handled
    module_value = _module_list_value(section, key, line.value, ctx.old_import, ctx.new_import)
    if module_value is not None:
        return f"{line.indent}{line.raw_key}{line.eq}{module_value}{line.newline}"
    return _generic_key_line(section, key, line, ctx)


def _free_line(line: str, section: str, ctx: _RenameContext) -> str:
    line = line.replace(f"src/{ctx.old_import}", f"src/{ctx.new_import}")
    targets = {"tool.pyseed.interop.targets", "tool.pyseed.foreign.extensions"}
    if section in targets:
        line = re.sub(rf'"({re.escape(ctx.old_import)})(?=[._-])', rf'"{ctx.new_import}', line)
    return re.sub(rf"{re.escape(ctx.old_url)}(?![A-Za-z0-9_-])", ctx.new_url, line)


def _final_url_rewrite(text: str, ctx: _RenameContext) -> str:
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if _TEMPLATE_REPOSITORY_RE.match(line):
            out.append(line)
        else:
            out.append(re.sub(rf"{re.escape(ctx.old_url)}(?![A-Za-z0-9_-])", ctx.new_url, line))
    return "".join(out)


def _rewrite_pyproject(
    root: Path,
    old_dist: str,
    old_import: str,
    new_dist: str,
    new_import: str,
    event: dict[str, Any],
) -> tuple[str, str]:
    path = root / PYPROJECT_FILE
    original = path.read_text(encoding="utf-8")
    summary = event_summary(event)
    old_owner, old_repo = _source_repo(original, old_dist)
    old_url = f"https://github.com/{old_owner}/{old_repo}"
    new_url = _target_repo_url(summary, old_owner, old_repo, old_dist, new_dist)
    ctx = _RenameContext(
        old_dist=old_dist,
        old_import=old_import,
        new_dist=new_dist,
        new_import=new_import,
        summary=summary,
        old_url=old_url,
        new_url=new_url,
    )
    section = ""
    out: list[str] = []
    for raw_line in original.splitlines(keepends=True):
        body = raw_line.rstrip("\r\n")
        newline = raw_line[len(body) :]
        header = _TABLE_RE.match(body)
        if header:
            section = header.group(1).strip()
            out.append(raw_line)
            continue
        key_match = _match_key_line(body)
        if key_match:
            indent, raw_key, eq, value = key_match
            key = raw_key.strip('"')
            line = _KeyLine(indent=indent, raw_key=raw_key, eq=eq, value=value, newline=newline)
            out.append(_key_line(section, key, line, ctx))
            continue
        out.append(_free_line(raw_line, section, ctx))
    path.write_text(_final_url_rewrite("".join(out), ctx), encoding="utf-8")
    return old_url, new_url


def _rename_package_dir(root: Path, old_import: str, new_import: str) -> None:
    old_dir = root / "src" / old_import
    new_dir = root / "src" / new_import
    if old_import == new_import:
        return
    if not old_dir.is_dir():
        raise InitError(f"source package directory is missing: src/{old_import}")
    if new_dir.exists():
        raise InitError(f"target package directory already exists: src/{new_import}")
    if (root / ".git").exists():
        tracked = _run_git(root, ["ls-files", "--error-unmatch", f"src/{old_import}/__init__.py"])
        if tracked.returncode == 0:
            moved = _run_git(root, ["mv", f"src/{old_import}", f"src/{new_import}"])
            if moved.returncode == 0:
                return
    shutil.move(str(old_dir), str(new_dir))


def _iter_text_files(base: Path) -> list[Path]:
    found: list[Path] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if any(part in {"__pycache__", "build", ".venv", ".git"} for part in path.parts):
            continue
        found.append(path)
    return found


def _project_owned_files(root: Path) -> list[Path]:
    patterns_path = root / ".github/misc/scaffold-paths.txt"
    patterns = scaffold_gate.load_patterns(root) if patterns_path.is_file() else []
    files = [root / name for name in PROJECT_ROOT_FILES if (root / name).is_file()]
    for dirname in PROJECT_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in _iter_text_files(base):
            rel = path.relative_to(root).as_posix()
            if patterns and scaffold_gate.matches(rel, patterns):
                continue
            files.append(path)
    return files


def _rewrite_project_file(
    path: Path,
    old_import: str,
    old_dist: str,
    new_import: str,
    new_dist: str,
    *,
    old_url: str = "",
    new_url: str = "",
) -> None:
    text = path.read_text(encoding="utf-8")
    if old_url and new_url and old_url != new_url:
        text = text.replace(old_url, new_url)
    if path.name == README_FILE:
        text = re.sub(
            r"^A reusable, governed Python project template.*?\n\n",
            "A governed Python project with `pyproject.toml` as the single configuration\n"
            "entry. It standardizes quality gates, documentation, CI workflows and release\n"
            "automation.\n\n",
            text,
            count=1,
            flags=re.M | re.S,
        )
    # Run module-token rewrites first: the new identity may start with the old
    # identity (for example pyseed -> pyseed-demo), so later literal replaces
    # must not be allowed to match inside an already-rewritten token.
    text = _replace_module_tokens(text, old_import, new_import)
    text = text.replace(f"/{old_dist}.svg", f"/{new_dist}.svg")
    text = text.replace(f"/{old_dist}/", f"/{new_dist}/")

    # Remaining standalone old identity tokens are prose/distribution/string names.
    if path.suffix in {".py", ".pyi"}:
        text = _bare_token(old_import, new_dist, text)
        text = _bare_token(old_dist, new_dist, text)
    elif path.suffix == ".md":
        text = _bare_token(old_dist, new_dist, text)
        text = _bare_token(old_import, new_import, text)
    else:
        text = _rewrite_generic_tokens(text, path.suffix, old_dist, old_import, new_dist, new_import)
    if text != path.read_text(encoding="utf-8"):
        path.write_text(text, encoding="utf-8")


def _bare_token(token: str, replacement: str, source: str) -> str:
    # Keep config namespace tokens such as `[tool.pyseed]` / `tool.pyseed.*` intact.
    return re.sub(rf"(?<![.\w-]){re.escape(token)}(?![.\w-])", replacement, source)


def _rewrite_generic_tokens(
    text: str, suffix: str, old_dist: str, old_import: str, new_dist: str, new_import: str
) -> str:
    if suffix == ".rst":
        text = re.sub(rf"(pip install\s+){re.escape(old_dist)}\b", rf"\1{new_dist}", text)
    text = _bare_token(old_import, new_import, text)
    text = _bare_token(old_dist, new_dist, text)
    return text


def _rewrite_provider(provider: str, old_import: str, new_import: str) -> str:
    if provider == old_import:
        return new_import
    prefixes = (f"{old_import}:", f"{old_import}.")
    if provider.startswith(prefixes):
        return f"{new_import}{provider[len(old_import) :]}"
    return provider


def _rewrite_contract_providers(data: dict[str, Any], old_import: str, new_import: str) -> None:
    symbols = data.get("symbols")
    if not isinstance(symbols, dict):
        return
    for entry in symbols.values():
        if isinstance(entry, dict) and isinstance(entry.get("provider"), str):
            entry["provider"] = _rewrite_provider(entry["provider"], old_import, new_import)


def _rewrite_contract(root: Path, old_import: str, new_import: str) -> bool:
    path = root / ".github/misc/contracts/public_api.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    data["module"] = new_import
    _rewrite_contract_providers(data, old_import, new_import)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def _sync_agent_views(root: Path) -> None:
    cli = root / ".github/skills/_shared/skillkit/cli.py"
    if not cli.is_file():
        return
    done = subprocess.run(
        [sys.executable, str(cli), "sync", "--view-mode", "copy"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        detail = (done.stdout + done.stderr).strip()
        raise InitError(f"could not materialize .agents/skills: {detail}")


def apply_rename(
    root: Path,
    *,
    old_dist: str,
    old_import: str,
    new_dist: str,
    new_import: str,
    event: dict[str, Any],
) -> list[str]:
    changed: list[str] = []
    _rename_package_dir(root, old_import, new_import)
    changed.append(f"src/{old_import} -> src/{new_import}")
    old_url, new_url = _rewrite_pyproject(root, old_dist, old_import, new_dist, new_import, event)
    changed.append(PYPROJECT_FILE)
    for path in _project_owned_files(root):
        _rewrite_project_file(
            path,
            old_import,
            old_dist,
            new_import,
            new_dist,
            old_url=old_url,
            new_url=new_url,
        )
        changed.append(path.relative_to(root).as_posix())
    if _rewrite_contract(root, old_import, new_import):
        changed.append(".github/misc/contracts/public_api.json")
        # Keep the generated review checklist byte-identical to the updated contract.
        gate = root / ".github/misc/gates.py"
        if gate.is_file():
            subprocess.run(
                [sys.executable, str(gate), "api", "--emit-checklist"],
                cwd=str(root),
                check=False,
                capture_output=True,
                text=True,
            )
            changed.append(".github/misc/contracts/CHECKLIST.md")
    _sync_agent_views(root)
    changed.append(".agents/skills")
    changelog = root / "CHANGELOG.md"
    if changelog.is_file():
        changelog.unlink()
        changed.append("CHANGELOG.md (removed template history)")
    return changed


def _project_identity_tokens(root: Path, config: dict[str, Any]) -> set[str]:
    tokens = {
        str(config.get("import_name", "")),
        str(config.get("project", {}).get("name", "")),
    }
    path = root / PYPROJECT_FILE
    if not path.is_file():
        return {token for token in tokens if token}
    section = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        header = re.match(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$", line)
        if header:
            section = header.group(1).strip()
            continue
        if section != "project.urls":
            continue
        for url in re.findall(r'"(https?://[^"]+)"', line):
            base = url.rstrip("/")
            tokens.add(base)
            match = re.match(r"https?://github\.com/([^/]+)/([^/?#]+)", base)
            if match:
                tokens.add(match.group(1))
                tokens.add(match.group(2))
    return {token for token in tokens if token}


def _scrub_identity(text: str, tokens: set[str]) -> str:
    for token in sorted(tokens, key=len, reverse=True):
        text = re.sub(
            rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])",
            "",
            text,
            flags=re.IGNORECASE,
        )
    return text


def _validate_after_rename(root: Path) -> list[str]:
    problems: list[str] = []
    try:
        config = meta.load_config(root)
    except meta.ConfigError as exc:
        return [str(exc)]
    if config["is_template"]:
        problems.append("tool.pyseed.is_template is still true after initialization")
    tokens = _project_identity_tokens(root, config)
    for rel in (README_FILE, PYPROJECT_FILE):
        lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        for lineno, line in enumerate(lines, start=1):
            if rel == PYPROJECT_FILE and re.match(r"^\s*template_repository\s*=", line):
                continue
            scrubbed = _scrub_identity(line, tokens)
            if re.search(r"(?<!\.)\bpyseed\b", scrubbed, re.IGNORECASE):
                problems.append(f"{rel}:{lineno} still references the template identity")
    old_pkg = root / "src" / "pyseed"
    if old_pkg.exists():
        problems.append("src/pyseed/ still exists")
    readme = (root / README_FILE).read_text(encoding="utf-8", errors="replace")
    if "GitHub Template repository" in readme:
        problems.append("README.md still describes the GitHub Template repository lifecycle")
    return problems


def _write_github_output(path: str | None, values: dict[str, str]) -> None:
    if not path:
        return
    try:
        target = path_guard.confine_github_file_path(path)
    except path_guard.UnsafePathError as exc:
        raise InitError(f"refusing GitHub output path: {exc}") from exc
    with target.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            safe = str(value).replace("\n", " ").replace("\r", " ")
            handle.write(f"{key}={safe}\n")


def _noop(github_output: str | None, reason: str, *, status: int = 0) -> int:
    print(f"[init] no-op: {reason}")
    _write_github_output(
        github_output,
        {"should_run": "false", "reason": reason, "package_name": "", "import_name": ""},
    )
    return status


def _is_upstream_repo(template_repo: str, full_name: str) -> bool:
    return bool(template_repo and full_name and full_name.lower() == template_repo.lower())


def _guard_reason(
    config: dict[str, Any],
    summary: dict[str, str],
    *,
    explicit: bool,
    from_event: bool,
    event: dict[str, Any],
    inferred_event: str,
) -> tuple[str, int] | None:
    template_repo = str(config.get("template_repository") or "")
    full_name = summary[REPO_FULL_NAME]
    repo_name = summary[REPO_NAME_KEY]
    if not config["is_template"]:
        return ("project is already initialized (tool.pyseed.is_template=false)", 0)
    if _is_upstream_repo(template_repo, full_name):
        return ("upstream template repository; refusing to rewrite template identity", 0)
    if not explicit:
        if not from_event:
            return ("no --name/--import-name and no --from-event requested", 2)
        if inferred_event != "workflow_dispatch" and not is_template_initial_push(event):
            return ("event is not a template initial push (created/before guard)", 0)
    if not repo_name and not explicit:
        return ("event payload carries no repository.name", 2)
    return None


def _report_invalid_target(github_output: str | None, reason: str, *, from_event: bool, detect: bool) -> int:
    manual = "python .github/misc/init.py --name <valid-package-name> --import-name <valid_import_name>"
    print(f"::notice::template initialization skipped: {reason}")
    print(f"::notice::run manually with an explicit name: {manual}")
    _write_github_output(
        github_output,
        {"should_run": "false", "reason": reason, "package_name": "", "import_name": ""},
    )
    return 0 if (from_event or detect) else 2


def _report_detect(github_output: str | None, target_dist: str, target_import: str) -> int:
    print(f"[init] should_run=true package_name={target_dist} import_name={target_import}")
    _write_github_output(
        github_output,
        {
            "should_run": "true",
            "reason": "template initial push or explicit dispatch",
            "package_name": target_dist,
            "import_name": target_import,
        },
    )
    return 0


def _report_changed(changed: list[str]) -> None:
    print(f"[init] updated {len(changed)} path(s)")
    for item in changed:
        print(f"[init]   {item}")


def _report_problems(problems: list[str]) -> None:
    for problem in problems:
        print(f"[init] validation error: {problem}", file=sys.stderr)


def run(
    root: Path,
    *,
    package_name: str | None = None,
    import_name: str | None = None,
    event_path: str | None = None,
    from_event: bool = False,
    event_name: str | None = None,
    detect: bool = False,
    github_output: str | None = None,
    apply: bool = True,
) -> int:
    root = Path(root).resolve()
    try:
        config = meta.load_config(root)
    except meta.ConfigError as exc:
        print(f"[init] error: {exc}", file=sys.stderr)
        return 2

    # Explicit local runs (--name/--import-name) must ignore an ambient CI event payload;
    # only --from-event (workflow bootstrap/dispatch) reads $GITHUB_EVENT_PATH.
    event = read_event(event_path) if from_event else {}
    summary = event_summary(event)
    if event:
        print("[init] event " + " ".join(f"{key}={value!r}" for key, value in summary.items()))
    inferred_event = event_name or os.environ.get("GITHUB_EVENT_NAME", "")
    old_dist = str(config["project"]["name"])
    old_import = str(config["import_name"])
    template_repo = str(config.get("template_repository") or "")
    full_name = summary[REPO_FULL_NAME]
    repo_name = summary[REPO_NAME_KEY]
    explicit = bool(package_name or import_name)

    guard = _guard_reason(
        config, summary, explicit=explicit, from_event=from_event, event=event, inferred_event=inferred_event
    )
    if guard is not None:
        return _noop(github_output, guard[0], status=guard[1])

    try:
        target_dist, target_import = resolve_target(
            package_override=package_name,
            import_override=import_name,
            repo_name=repo_name,
            old_dist=old_dist,
            old_import=old_import,
            is_upstream=_is_upstream_repo(template_repo, full_name),
        )
    except InitError as exc:
        return _report_invalid_target(github_output, str(exc), from_event=from_event, detect=detect)

    if detect:
        return _report_detect(github_output, target_dist, target_import)
    if not apply:
        return 0
    print(f"[init] initializing: {old_dist}/{old_import} -> {target_dist}/{target_import}")
    changed = apply_rename(
        root,
        old_dist=old_dist,
        old_import=old_import,
        new_dist=target_dist,
        new_import=target_import,
        event=event,
    )
    problems = _validate_after_rename(root)
    if problems:
        _report_problems(problems)
        return 1
    _report_changed(changed)
    _write_github_output(
        github_output,
        {
            "should_run": "false",
            "reason": "renamed in this run",
            "package_name": target_dist,
            "import_name": target_import,
        },
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Initialize project identity from the template.")
    parser.add_argument("--name", "--package-name", dest="package_name", help="explicit distribution name")
    parser.add_argument("--import-name", dest="import_name", help="explicit Python import name")
    parser.add_argument("--event-path", default=os.environ.get("GITHUB_EVENT_PATH", ""))
    parser.add_argument("--from-event", action="store_true", help="use repository.name from the event payload")
    parser.add_argument("--detect", action="store_true", help="compute decision/outputs without modifying files")
    parser.add_argument("--github-output", default="", help="append workflow outputs to this file")
    parser.add_argument("--root", default=str(ROOT))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(
            Path(args.root),
            package_name=args.package_name,
            import_name=args.import_name,
            event_path=args.event_path or None,
            from_event=bool(args.from_event),
            detect=bool(args.detect),
            github_output=args.github_output or None,
        )
    except InitError as exc:
        print(f"[init] error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
