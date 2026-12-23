#!/usr/bin/env python3
"""Read and validate pyproject.toml, the single source of configuration for pyseed.

This module is the sole reader of ``[tool.pyseed]`` and ``[project]`` for build
tooling, gates and CI scripts.  All errors are fail-loud: an invalid or missing
field raises :class:`ConfigError` and the command exits with status 2.
"""

from __future__ import annotations

import argparse
import json
import keyword
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[2]

LANGUAGES = ("c", "cpp", "cython", "fortran")
INTEROP_LANGUAGES = ("csharp", "java", "lua", "ruby", "go")
PLATFORMS = ("linux", "windows", "macos")
WORKFLOW_TRIGGERS = ("build", "tests", "docs", "security_scan", "release", "gui_package")
IMPORTS_DEFAULT_BUDGET_MS = 100.0
IMPORTS_DEFAULT_FORBIDDEN = ("PySide6", "pyqtgraph", "streamlit")
FORBIDDEN_GUI_PACKAGES = ("PyQt5", "PyQt6", "wxPython", "Kivy")


class ConfigError(ValueError):
    """One or more configuration invariants failed."""


def _err(messages: list[str], message: str) -> None:
    messages.append(message)


def normalize_dist_name(name: str) -> str:
    """PEP 503 normalisation for distribution names."""
    return re.sub(r"[-_. ]+", "-", name.strip().lower())


def normalize_import_name(name: str) -> str:
    """Derive a valid lowercase Python package identifier from a distribution name."""
    candidate = re.sub(r"\W+", "_", name.strip(), flags=re.ASCII).lower()
    candidate = re.sub(r"_+", "_", candidate).strip("_")
    if not candidate:
        candidate = "pkg"
    if candidate[0].isdigit() or keyword.iskeyword(candidate):
        candidate = f"pkg_{candidate}"
    if not candidate.isidentifier():
        raise ConfigError(f"cannot derive a valid Python import name from {name!r}")
    return candidate


def _confined_pyproject(root: Path) -> Path:
    base = Path(root).resolve()
    path = (base / "pyproject.toml").resolve()
    if not path.is_relative_to(base):
        raise ConfigError(f"{path}: escapes repository root {base}")
    return path


def load_pyproject(root: Path = ROOT) -> dict[str, Any]:
    path = _confined_pyproject(root)
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise ConfigError(f"{path}: file not found") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: cannot parse TOML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top-level document must be a table")
    return data


def _require_table(data: dict[str, Any], key: str, messages: list[str]) -> dict[str, Any]:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        _err(messages, f"tool.pyseed.{key}: expected a table")
        return {}
    return value


def _string_list(value: Any, label: str, messages: list[str], *, allow_empty: bool = True) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        _err(messages, f"{label}: expected a list of non-empty strings")
        return []
    if not value and not allow_empty:
        _err(messages, f"{label}: must not be empty")
    return [item.strip() for item in value]


def _validate_src_path(
    raw: str,
    label: str,
    root: Path,
    messages: list[str],
    *,
    suffixes: tuple[str, ...] | None = None,
    must_exist: bool = True,
    allow_glob: bool = False,
) -> str:
    if not raw or raw.startswith(("/", "\\")) or Path(raw).is_absolute():
        _err(messages, f"{label}: '{raw}' must be a relative path under src/")
        return raw
    parts = Path(raw).parts
    if any(part in ("..", "") for part in parts):
        _err(messages, f"{label}: '{raw}' must not escape src/ via '..'")
        return raw
    if len(parts) < 2 or parts[0] != "src":
        _err(messages, f"{label}: '{raw}' must live under src/")
        return raw
    if any(part == "__pycache__" for part in parts):
        _err(messages, f"{label}: '{raw}' must not reference __pycache__")
        return raw
    has_glob = any(ch in raw for ch in "*?[")
    if has_glob and not allow_glob:
        _err(messages, f"{label}: '{raw}' may not contain wildcards here")
        return raw
    if suffixes and not has_glob and not raw.endswith(suffixes):
        _err(messages, f"{label}: '{raw}' must end with one of {', '.join(suffixes)}")
    if must_exist and not has_glob:
        path = root / raw
        if not path.is_file():
            _err(messages, f"{label}: '{raw}' does not exist")
    return raw


def _dep_names(pyproject: dict[str, Any], group: str) -> list[str]:
    project = pyproject.get("project") or {}
    if group == "dependencies":
        raw = project.get("dependencies") or []
    else:
        extras = project.get("optional-dependencies") or {}
        raw = extras.get(group) or []
    names: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        match = re.match(r"\s*([A-Za-z0-9_.-]+)", str(item))
        if match:
            names.append(match.group(1).lower().replace("_", "-"))
    return names


@dataclass
class _ValidationContext:
    root: Path
    pyproject: dict[str, Any]
    project: dict[str, Any]
    seed: dict[str, Any]
    messages: list[str]
    name: str
    import_name: str = "pkg"


def _norm_dep(name: str) -> str:
    return name.lower().replace("_", "-")


def _bool_field(table: dict[str, Any], key: str, label: str, messages: list[str], *, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        _err(messages, f"{label}: expected boolean")
        return default
    return value


def _project_identity(project: dict[str, Any], messages: list[str]) -> tuple[str, str]:
    name = project.get("name")
    if not isinstance(name, str) or not name.strip():
        _err(messages, "project.name: required non-empty string")
        name = ""
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        _err(messages, "project.version: required static version string (semantic-release owns it)")
        version = ""
    dynamic = project.get("dynamic") or []
    if isinstance(dynamic, list) and "version" in dynamic:
        _err(
            messages,
            "project.dynamic: version must not be dynamic; semantic-release updates project.version",
        )
    return name, version


def _import_name(seed: dict[str, Any], name: str, messages: list[str]) -> str:
    import_name_raw = seed.get("import_name")
    if import_name_raw is None or import_name_raw == "":
        try:
            return normalize_import_name(name)
        except ConfigError as exc:
            _err(messages, str(exc))
            return "pkg"
    if not isinstance(import_name_raw, str) or not import_name_raw.isidentifier() or keyword.iskeyword(import_name_raw):
        _err(messages, f"tool.pyseed.import_name: {import_name_raw!r} is not a valid Python identifier")
        return "pkg"
    return import_name_raw


def _seed_identity(ctx: _ValidationContext) -> dict[str, Any]:
    seed = ctx.seed
    messages = ctx.messages
    schema = seed.get("schema")
    if schema != 1:
        _err(messages, f"tool.pyseed.schema: expected 1, got {schema!r}")
    is_template = seed.get("is_template", False)
    if not isinstance(is_template, bool):
        _err(messages, "tool.pyseed.is_template: expected boolean")
        is_template = False
    import_name = _import_name(seed, ctx.name, messages)
    scaffold = seed.get("scaffold")
    if not isinstance(scaffold, str) or not scaffold.strip():
        _err(messages, "tool.pyseed.scaffold: required template version pin (e.g. '0.1.0')")
        scaffold = ""
    template_repository = seed.get("template_repository", "")
    if template_repository is not None and not isinstance(template_repository, str):
        _err(messages, "tool.pyseed.template_repository: expected string")
        template_repository = ""
    return {
        "schema": schema,
        "is_template": is_template,
        "import_name": import_name,
        "scaffold": scaffold,
        "template_repository": template_repository,
    }


def _coverage_config(ctx: _ValidationContext) -> dict[str, Any]:
    coverage_tbl = _require_table(ctx.seed, "coverage", ctx.messages)
    floor = coverage_tbl.get("all")
    if floor is None:
        _err(ctx.messages, "tool.pyseed.coverage.all: coverage floor is required")
    elif not isinstance(floor, (int, float)) or isinstance(floor, bool) or not (0 <= float(floor) <= 100):
        _err(ctx.messages, "tool.pyseed.coverage.all: expected number in [0, 100]")
    core_scopes = _string_list(coverage_tbl.get("core_scopes"), "tool.pyseed.coverage.core_scopes", ctx.messages)
    for scope in core_scopes:
        _validate_src_path(scope, "tool.pyseed.coverage.core_scopes", ctx.root, ctx.messages, must_exist=False)
    return {"all": floor, "core_scopes": core_scopes}


def _validate_cython_item(ctx: _ValidationContext, item: str) -> None:
    _validate_src_path(
        item,
        "tool.pyseed.cython.scope",
        ctx.root,
        ctx.messages,
        suffixes=(".py",),
        allow_glob=True,
        must_exist=True,
    )
    if any(ch in item for ch in "*?["):
        matched = sorted(ctx.root.glob(item))
        if not matched:
            _err(ctx.messages, f"tool.pyseed.cython.scope: pattern '{item}' matches no files")
        for candidate in matched:
            if candidate.suffix != ".py":
                _err(ctx.messages, f"tool.pyseed.cython.scope: pattern '{item}' matches non-.py file {candidate.name}")
    elif item.endswith("__init__.py"):
        _err(ctx.messages, f"tool.pyseed.cython.scope: '{item}' may not be a package __init__.py")


def _cython_config(ctx: _ValidationContext) -> dict[str, Any]:
    cython_tbl = _require_table(ctx.seed, "cython", ctx.messages)
    scope = _string_list(cython_tbl.get("scope"), "tool.pyseed.cython.scope", ctx.messages)
    allow_sdist = _bool_field(cython_tbl, "allow_sdist", "tool.pyseed.cython.allow_sdist", ctx.messages, default=False)
    for item in scope:
        _validate_cython_item(ctx, item)
    if len(set(scope)) != len(scope):
        _err(ctx.messages, "tool.pyseed.cython.scope: duplicate entries are not allowed")
    if scope:
        build_requires = (ctx.pyproject.get("build-system") or {}).get("requires") or []
        if not any(str(req).lower().startswith("cython") for req in build_requires):
            _err(ctx.messages, "tool.pyseed.cython.scope is non-empty but build-system.requires lacks cython")
    return {"scope": scope, "allow_sdist": allow_sdist}


def _foreign_module(ctx: _ValidationContext, label: str, entry: dict[str, Any], seen_modules: set[str]) -> str:
    module = entry.get("module")
    if not isinstance(module, str) or not module.strip():
        _err(ctx.messages, f"{label}.module: required dotted module name")
        module = ""
    elif (
        f".{ctx.import_name}." not in f".{module}."
        and module != ctx.import_name
        and not module.startswith(f"{ctx.import_name}.")
    ):
        _err(ctx.messages, f"{label}.module: '{module}' must be inside package '{ctx.import_name}'")
    if module in seen_modules:
        _err(ctx.messages, f"{label}.module: duplicate module '{module}'")
    seen_modules.add(module)
    return module


def _foreign_path_list(ctx: _ValidationContext, label: str, field_name: str, raw: Any, *, required: bool) -> list[str]:
    if not isinstance(raw, list) or (required and not raw):
        suffix = "required non-empty list" if required else "expected a list"
        _err(ctx.messages, f"{label}.{field_name}: {suffix}")
        return []
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            _err(ctx.messages, f"{label}.{field_name}: entries must be strings")
            continue
        _validate_src_path(item, f"{label}.{field_name}", ctx.root, ctx.messages)
        values.append(item)
    return values


def _foreign_stub(ctx: _ValidationContext, label: str, stub: Any, module: str) -> str:
    if not isinstance(stub, str) or not stub.strip():
        _err(ctx.messages, f"{label}.stub: required .pyi stub path for the extension module")
        return ""
    _validate_src_path(stub, f"{label}.stub", ctx.root, ctx.messages, suffixes=(".pyi",))
    if module.startswith(f"{ctx.import_name}."):
        expected_stub = f"src/{module.replace('.', '/')}.pyi"
        if stub and stub != expected_stub:
            _err(ctx.messages, f"{label}.stub: must be '{expected_stub}' to match module '{module}'")
    return stub


def _foreign_entry(ctx: _ValidationContext, index: int, entry: Any, seen_modules: set[str]) -> dict[str, Any] | None:
    label = f"tool.pyseed.foreign.extensions[{index}]"
    if not isinstance(entry, dict):
        _err(ctx.messages, f"{label}: expected a table")
        return None
    module = _foreign_module(ctx, label, entry, seen_modules)
    language = entry.get("language")
    if language not in LANGUAGES:
        _err(ctx.messages, f"{label}.language: expected one of {', '.join(LANGUAGES)}, got {language!r}")
    sources = _foreign_path_list(ctx, label, "sources", entry.get("sources"), required=True)
    headers = _foreign_path_list(ctx, label, "headers", entry.get("headers", []), required=False)
    stub = _foreign_stub(ctx, label, entry.get("stub"), module)
    return {
        "module": module,
        "language": language,
        "sources": sources,
        "headers": headers,
        "stub": stub,
    }


def _foreign_config(ctx: _ValidationContext) -> list[dict[str, Any]]:
    foreign_tbl = _require_table(ctx.seed, "foreign", ctx.messages)
    raw_exts = foreign_tbl.get("extensions", [])
    if raw_exts is None:
        raw_exts = []
    if not isinstance(raw_exts, list):
        _err(ctx.messages, "tool.pyseed.foreign.extensions: expected a list")
        raw_exts = []
    extensions: list[dict[str, Any]] = []
    seen_modules: set[str] = set()
    for index, entry in enumerate(raw_exts):
        normalized = _foreign_entry(ctx, index, entry, seen_modules)
        if normalized is not None:
            extensions.append(normalized)
    return extensions


def _check_interop_enabled(messages: list[str], interop_tbl: dict[str, Any], extensions: list[dict[str, Any]]) -> None:
    backend = interop_tbl.get("backend", "swig")
    if backend != "swig":
        _err(messages, f"tool.pyseed.interop.backend: expected 'swig', got {backend!r}")
    if not any(ext["language"] in ("c", "cpp", "fortran") for ext in extensions):
        _err(
            messages,
            "tool.pyseed.interop: enabled targets require a native C ABI source in tool.pyseed.foreign.extensions",
        )


def _interop_entry(ctx: _ValidationContext, index: int, entry: Any) -> dict[str, Any] | None:
    label = f"tool.pyseed.interop.targets[{index}]"
    if not isinstance(entry, dict):
        _err(ctx.messages, f"{label}: expected a table")
        return None
    language = entry.get("language")
    if language not in INTEROP_LANGUAGES:
        allowed = ", ".join(INTEROP_LANGUAGES)
        _err(
            ctx.messages,
            f"{label}.language: expected one of {allowed} (assembly/unlisted targets are rejected), got {language!r}",
        )
    interface = entry.get("interface")
    if not isinstance(interface, str) or not interface.strip():
        _err(ctx.messages, f"{label}.interface: required .i interface path")
    else:
        _validate_src_path(interface, f"{label}.interface", ctx.root, ctx.messages, suffixes=(".i",))
    if not isinstance(entry.get("module"), str) or not entry["module"].strip():
        _err(ctx.messages, f"{label}.module: required")
    return dict(entry)


def _interop_config(ctx: _ValidationContext, extensions: list[dict[str, Any]]) -> dict[str, Any]:
    interop_tbl = _require_table(ctx.seed, "interop", ctx.messages)
    raw_targets = interop_tbl.get("targets", [])
    if raw_targets is None:
        raw_targets = []
    if not isinstance(raw_targets, list):
        _err(ctx.messages, "tool.pyseed.interop.targets: expected a list")
        raw_targets = []
    if raw_targets:
        _check_interop_enabled(ctx.messages, interop_tbl, extensions)
    targets: list[dict[str, Any]] = []
    for index, entry in enumerate(raw_targets):
        normalized = _interop_entry(ctx, index, entry)
        if normalized is not None:
            targets.append(normalized)
    backend = interop_tbl.get("backend", "swig") if targets else "swig"
    return {"backend": backend, "targets": targets}


def _extra_dependency_names(extras: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for group in extras.values():
        if not isinstance(group, list):
            continue
        for dependency in group:
            match = re.match(r"\s*([A-Za-z0-9_.-]+)", str(dependency))
            if match:
                names.append(_norm_dep(match.group(1)))
    return names


def _gui_forbidden_checks(
    ctx: _ValidationContext, desktop: bool, web: bool, desktop_deps: list[str], web_deps: list[str]
) -> None:
    extras = ctx.project.get("optional-dependencies") or {}
    extras_dict = extras if isinstance(extras, dict) else {}
    all_deps = [*_dep_names(ctx.pyproject, "dependencies"), *_extra_dependency_names(extras_dict)]
    forbidden = {_norm_dep(pkg) for pkg in FORBIDDEN_GUI_PACKAGES}
    for dependency in all_deps:
        if dependency in forbidden:
            _err(
                ctx.messages,
                f"project dependencies: forbidden GUI framework '{dependency}' "
                "(only PySide6+pyqtgraph or Streamlit are allowed)",
            )
    if not desktop and desktop_deps:
        _err(ctx.messages, "project.optional-dependencies.desktop: declared while tool.pyseed.gui.desktop=false")
    if not web and web_deps:
        _err(ctx.messages, "project.optional-dependencies.web: declared while tool.pyseed.gui.web=false")


def _gui_script_checks(project: dict[str, Any], messages: list[str], desktop: bool, web: bool) -> None:
    scripts = project.get("scripts") or {}
    entries = scripts.items() if isinstance(scripts, dict) else []
    for script_name, target in entries:
        target_text = str(target)
        if not desktop and ".gui.desktop" in target_text:
            _err(messages, f"project.scripts.{script_name}: desktop entry point declared while gui.desktop=false")
        if not web and ".gui.web" in target_text:
            _err(messages, f"project.scripts.{script_name}: web entry point declared while gui.web=false")


def _has_script(project: dict[str, Any], *needles: str) -> bool:
    scripts = project.get("scripts") or {}
    if not isinstance(scripts, dict):
        return False
    return any(needle in str(key) for key in scripts for needle in needles)


def _desktop_requirements(ctx: _ValidationContext, desktop_deps: list[str]) -> None:
    if "pyside6-essentials" not in desktop_deps or "pyqtgraph" not in desktop_deps:
        _err(
            ctx.messages,
            "tool.pyseed.gui.desktop=true requires optional-dependencies.desktop with "
            "PySide6-Essentials and pyqtgraph (the full PySide6 meta-package adds heavyweight Addons)",
        )
    if not _has_script(ctx.project, "desktop", "gui"):
        _err(ctx.messages, "tool.pyseed.gui.desktop=true requires a desktop entry point in project.scripts")
    if not (ctx.root / f"src/{ctx.import_name}/gui/desktop").is_dir():
        _err(ctx.messages, f"tool.pyseed.gui.desktop=true requires src/{ctx.import_name}/gui/desktop/")


def _web_requirements(ctx: _ValidationContext, web_deps: list[str]) -> None:
    if "streamlit" not in web_deps:
        _err(ctx.messages, "tool.pyseed.gui.web=true requires optional-dependencies.web with streamlit")
    if not _has_script(ctx.project, "web", "gui"):
        _err(ctx.messages, "tool.pyseed.gui.web=true requires a web entry point in project.scripts")
    if not (ctx.root / f"src/{ctx.import_name}/gui/web").is_dir():
        _err(ctx.messages, f"tool.pyseed.gui.web=true requires src/{ctx.import_name}/gui/web/")


def _gui_config(ctx: _ValidationContext) -> dict[str, bool]:
    gui_tbl = _require_table(ctx.seed, "gui", ctx.messages)
    desktop = _bool_field(gui_tbl, "desktop", "tool.pyseed.gui.desktop", ctx.messages, default=False)
    web = _bool_field(gui_tbl, "web", "tool.pyseed.gui.web", ctx.messages, default=False)
    desktop_deps = _dep_names(ctx.pyproject, "desktop")
    web_deps = _dep_names(ctx.pyproject, "web")
    _gui_forbidden_checks(ctx, desktop, web, desktop_deps, web_deps)
    _gui_script_checks(ctx.project, ctx.messages, desktop, web)
    if desktop:
        _desktop_requirements(ctx, desktop_deps)
    if web:
        _web_requirements(ctx, web_deps)
    return {"desktop": desktop, "web": web}


def _release_github_flag(release_tbl: dict[str, Any], messages: list[str]) -> bool:
    github_release = release_tbl.get("github", True)
    if not isinstance(github_release, bool):
        _err(messages, "tool.pyseed.release.github: expected boolean")
        return True
    if not github_release:
        _err(
            messages,
            "tool.pyseed.release.github: GitHub Release is the mandatory publishing leg and cannot be disabled",
        )
    return github_release


def _release_config(seed: dict[str, Any], messages: list[str]) -> dict[str, Any]:
    release_tbl = _require_table(seed, "release", messages)
    platforms = release_tbl.get("platforms", list(PLATFORMS))
    if not isinstance(platforms, list) or not platforms or any(p not in PLATFORMS for p in platforms):
        _err(messages, f"tool.pyseed.release.platforms: expected non-empty subset of {', '.join(PLATFORMS)}")
        platforms = list(PLATFORMS)
    github_release = _release_github_flag(release_tbl, messages)
    pypi_release = _bool_field(release_tbl, "pypi", "tool.pyseed.release.pypi", messages, default=False)
    for key in release_tbl:
        if key not in {"platforms", "github", "pypi"}:
            _err(messages, f"tool.pyseed.release.{key}: unknown key")
    return {"platforms": platforms, "github": github_release, "pypi": pypi_release}


def _imports_budget(imports_tbl: dict[str, Any], messages: list[str]) -> float:
    budget_raw = imports_tbl.get("budget_ms", IMPORTS_DEFAULT_BUDGET_MS)
    if not isinstance(budget_raw, (int, float)) or isinstance(budget_raw, bool) or float(budget_raw) < 0:
        _err(messages, "tool.pyseed.imports.budget_ms: expected a non-negative number")
        return IMPORTS_DEFAULT_BUDGET_MS
    return float(budget_raw)


def _imports_forbidden(imports_tbl: dict[str, Any], messages: list[str]) -> list[str]:
    forbidden_raw = imports_tbl.get("forbidden", list(IMPORTS_DEFAULT_FORBIDDEN))
    if not isinstance(forbidden_raw, list):
        _err(messages, "tool.pyseed.imports.forbidden: expected a list of module names")
        return []
    forbidden: list[str] = []
    for item in forbidden_raw:
        if not isinstance(item, str) or not item.strip():
            _err(messages, "tool.pyseed.imports.forbidden: entries must be non-empty strings")
            continue
        forbidden.append(item.strip())
    return forbidden


def _imports_config(seed: dict[str, Any], messages: list[str]) -> dict[str, Any]:
    imports_tbl = seed.get("imports", {})
    if not isinstance(imports_tbl, dict):
        _err(messages, "tool.pyseed.imports: expected a table")
        imports_tbl = {}
    budget_ms = _imports_budget(imports_tbl, messages)
    forbidden = _imports_forbidden(imports_tbl, messages)
    for key in imports_tbl:
        if key not in {"budget_ms", "forbidden"}:
            _err(messages, f"tool.pyseed.imports.{key}: unknown key")
    return {"budget_ms": budget_ms, "forbidden": forbidden}


def _triggers_config(seed: dict[str, Any], messages: list[str]) -> dict[str, bool]:
    triggers_tbl = _require_table(seed, "workflow_triggers", messages)
    triggers: dict[str, bool] = {}
    for key in WORKFLOW_TRIGGERS:
        value = triggers_tbl.get(key, True)
        if not isinstance(value, bool):
            _err(messages, f"tool.pyseed.workflow_triggers.{key}: expected boolean")
            value = False
        triggers[key] = value
    for key in triggers_tbl:
        if key not in WORKFLOW_TRIGGERS:
            _err(messages, f"tool.pyseed.workflow_triggers.{key}: unknown trigger switch")
    return triggers


def _license_config(project: dict[str, Any], root: Path, messages: list[str]) -> Any:
    license_value = project.get("license")
    if not isinstance(license_value, str) or not license_value.strip():
        _err(messages, "project.license: expected an SPDX license expression")
    license_files = project.get("license-files") or []
    if not isinstance(license_files, list):
        _err(messages, "project.license-files: expected a list")
        license_files = []
    for required in ("LICENSE", "NOTICE"):
        if required not in license_files:
            _err(messages, f"project.license-files: must include '{required}'")
        if not (root / required).is_file():
            _err(messages, f"{required}: file is missing")
    return license_value


def validate_config(pyproject: dict[str, Any], root: Path = ROOT) -> dict[str, Any]:
    """Validate pyproject.toml + [tool.pyseed] and return a normalised config."""
    messages: list[str] = []
    project = pyproject.get("project")
    if not isinstance(project, dict):
        raise ConfigError("pyproject.toml: [project] table is missing")
    tool = pyproject.get("tool") if isinstance(pyproject.get("tool"), dict) else {}
    seed = tool.get("pyseed") if isinstance(tool, dict) else None
    if not isinstance(seed, dict):
        raise ConfigError("pyproject.toml: [tool.pyseed] table is missing")

    name, version = _project_identity(project, messages)
    ctx = _ValidationContext(root=root, pyproject=pyproject, project=project, seed=seed, messages=messages, name=name)
    identity = _seed_identity(ctx)
    ctx.import_name = str(identity["import_name"])
    coverage = _coverage_config(ctx)
    cython = _cython_config(ctx)
    extensions = _foreign_config(ctx)
    interop = _interop_config(ctx, extensions)
    gui = _gui_config(ctx)
    release = _release_config(seed, messages)
    imports = _imports_config(seed, messages)
    triggers = _triggers_config(seed, messages)
    license_value = _license_config(project, root, messages)

    if messages:
        raise ConfigError("\n".join(f"- {msg}" for msg in messages))

    return {
        "root": str(root),
        "project": {
            "name": name,
            "normalized_name": normalize_dist_name(name),
            "version": version,
            "license": license_value,
            "requires_python": project.get("requires-python", ""),
            "scripts": dict(project.get("scripts") or {}),
        },
        "schema": identity["schema"],
        "is_template": identity["is_template"],
        "import_name": identity["import_name"],
        "scaffold": identity["scaffold"],
        "template_repository": identity["template_repository"],
        "coverage": {"all": float(coverage["all"]), "core_scopes": coverage["core_scopes"]},
        "imports": imports,
        "cython": cython,
        "foreign": {"extensions": extensions},
        "interop": interop,
        "gui": gui,
        "release": release,
        "workflow_triggers": triggers,
    }


def load_config(root: Path = ROOT) -> dict[str, Any]:
    return validate_config(load_pyproject(root), root)


def get_dotted(config: dict[str, Any], dotted: str) -> Any:
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(dotted)
        node = node[part]
    return node


def _print_value(value: Any) -> None:
    if isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False, sort_keys=True))
    elif isinstance(value, bool):
        print("true" if value else "false")
    elif value is None:
        print("null")
    else:
        print(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read a single value from pyproject.toml/[tool.pyseed].")
    parser.add_argument(
        "field",
        help="version | name | import-name | scaffold | is-template | template-repository | dump | <dotted.path>",
    )
    args = parser.parse_args(argv)
    try:
        pyproject = load_pyproject(ROOT)
        config = validate_config(pyproject, ROOT)
    except ConfigError as exc:
        print(f"meta.py: {exc}", file=sys.stderr)
        return 2

    project = pyproject.get("project") or {}
    aliases = {
        "version": project.get("version"),
        "name": project.get("name"),
        "normalized-name": config["project"]["normalized_name"],
        "import-name": config["import_name"],
        "import_name": config["import_name"],
        "scaffold": config["scaffold"],
        "is-template": config["is_template"],
        "is_template": config["is_template"],
        "template-repository": config["template_repository"],
        "template_repository": config["template_repository"],
        "dump": config,
    }
    field = args.field
    if field in aliases:
        _print_value(aliases[field])
        return 0
    try:
        value = get_dotted(config, field)
    except KeyError:
        print(f"meta.py: no field {field!r}", file=sys.stderr)
        return 2
    _print_value(value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
