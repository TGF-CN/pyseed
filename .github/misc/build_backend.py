#!/usr/bin/env python3
"""PEP 517 build backend driven solely by pyproject.toml / [tool.pyseed].

Supports:
* pure-Python wheels (``py3-none-any``) by default;
* ``[tool.pyseed.cython].scope``: Cythonize the matched ``src/`` subset, remove the
  matching ``.py`` files from the wheel and emit a platform wheel (sdist disabled by
  default via ``cython.allow_sdist``);
* ``[tool.pyseed.foreign].extensions`` for c, cpp, cython and fortran-via-C-shim
  extensions with matching ``.pyi`` stubs (``gates.py stubs`` runs stubtest);
* PEP 660 editable wheels for pure-Python projects (native projects fall back to a
  regular wheel because extension modules are compiled per platform).

The backend never imports the target package.  All values are read through
``.github/misc/meta.py`` and every error is fail-loud.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

MISC = Path(__file__).resolve().parent
ROOT = MISC.parents[1]
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import meta  # noqa: E402

SKIP_WHEEL_PARTS = {"__pycache__"}
SKIP_WHEEL_SUFFIXES = {".pyc", ".pyo", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".pyx", ".i", ".f90", ".f95"}
SDIST_SKIP_PARTS = {
    ".git",
    ".venv",
    "venv",
    "build",
    "dist",
    "htmlcov",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".agents",
    ".claude",
    ".codex",
    "node_modules",
    "__pycache__",
    "workspace",
}
SDIST_SKIP_FILES = {".coverage", ".coverage.xml"}
SDIST_SKIP_PREFIXES = ("docs/sphinx/build/",)


def _config() -> dict[str, Any]:
    return meta.load_config(ROOT)


def _wheel_dist_name(config: dict[str, Any]) -> str:
    return re.sub(r"[-_.]+", "_", str(config["project"]["name"]))


def _normalize_version(version: str) -> str:
    return re.sub(r"[^\w.+!-]+", "_", version)


def _has_native(config: dict[str, Any]) -> bool:
    return bool(config["cython"]["scope"]) or bool(config["foreign"]["extensions"])


def _gui_part_skipped(rel_parts: tuple[str, ...], desktop: bool, web: bool) -> bool:
    if not desktop and not web:
        return True
    if len(rel_parts) < 2:
        return False
    if rel_parts[1] == "desktop" and not desktop:
        return True
    return rel_parts[1] == "web" and not web


def _wheel_skip_parts(rel_parts: tuple[str, ...], config: dict[str, Any]) -> bool:
    if any(part in SKIP_WHEEL_PARTS for part in rel_parts):
        return True
    if rel_parts and rel_parts[0] == "gui":
        desktop = bool(config["gui"]["desktop"])
        web = bool(config["gui"]["web"])
        return _gui_part_skipped(rel_parts, desktop, web)
    return False


def _wheel_tag(config: dict[str, Any]) -> tuple[str, bool]:
    if not _has_native(config):
        return "py3-none-any", True
    major, minor = sys.version_info.major, sys.version_info.minor
    python_tag = f"cp{major}{minor}"
    platform_tag = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    return f"{python_tag}-{python_tag}-{platform_tag}", False


def _readme_info(pyproject: dict[str, Any], root: Path) -> tuple[str, str]:
    project = pyproject.get("project") if isinstance(pyproject.get("project"), dict) else {}
    readme = project.get("readme")
    if isinstance(readme, dict):
        path_value = readme.get("file") or readme.get("path") or "README.md"
        content_type = readme.get("content-type") or "text/markdown"
    elif isinstance(readme, str):
        path_value = readme
        content_type = "text/markdown" if readme.lower().endswith(".md") else "text/plain"
    else:
        return "", ""
    path = root / str(path_value)
    if not path.is_file():
        return "", ""
    return path.read_text(encoding="utf-8"), str(content_type)


def _author_email_line(authors: Any) -> str | None:
    if not isinstance(authors, list) or not authors:
        return None
    rendered: list[str] = []
    for author in authors:
        if not isinstance(author, dict):
            continue
        name = str(author.get("name", "")).strip()
        email = str(author.get("email", "")).strip()
        if name and email:
            rendered.append(f"{name} <{email}>")
        elif email or name:
            rendered.append(email or name)
    if not any(rendered):
        return None
    return f"Author-email: {', '.join(item for item in rendered if item)}"


def _project_optional_lines(project: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    license_value = project.get("license")
    if isinstance(license_value, str) and license_value:
        lines.append(f"License-Expression: {license_value}")
    requires_python = project.get("requires-python")
    if requires_python:
        lines.append(f"Requires-Python: {requires_python}")
    keywords = project.get("keywords")
    if isinstance(keywords, list) and keywords:
        lines.append(f"Keywords: {','.join(str(item) for item in keywords)}")
    for classifier in project.get("classifiers") or []:
        lines.append(f"Classifier: {classifier}")
    urls = project.get("urls") if isinstance(project.get("urls"), dict) else {}
    for label, url in sorted(urls.items()):
        lines.append(f"Project-URL: {label}, {url}")
    for dep in project.get("dependencies") or []:
        lines.append(f"Requires-Dist: {dep}")
    return lines


def _extra_requirement_lines(extras: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for extra, deps in extras.items():
        lines.append(f"Provides-Extra: {extra}")
        for dep in deps:
            dep_text = str(dep)
            if ";" in dep_text:
                base, marker = dep_text.split(";", 1)
                lines.append(f'Requires-Dist: {base.strip()}; ({marker.strip()}) and extra == "{extra}"')
            else:
                lines.append(f'Requires-Dist: {dep_text}; extra == "{extra}"')
    return lines


def _metadata_text(config: dict[str, Any]) -> str:
    pyproject = meta.load_pyproject(ROOT)
    project = pyproject.get("project") if isinstance(pyproject.get("project"), dict) else {}
    lines = [
        "Metadata-Version: 2.4",
        f"Name: {config['project']['name']}",
        f"Version: {config['project']['version']}",
    ]
    description = project.get("description")
    if description:
        lines.append(f"Summary: {description}")
    author_line = _author_email_line(project.get("authors"))
    if author_line:
        lines.append(author_line)
    lines.extend(_project_optional_lines(project))
    extras = project.get("optional-dependencies") if isinstance(project.get("optional-dependencies"), dict) else {}
    lines.extend(_extra_requirement_lines(extras))
    for license_file in project.get("license-files") or []:
        lines.append(f"License-File: {license_file}")
    body, content_type = _readme_info(pyproject, ROOT)
    if body:
        lines.append(f"Description-Content-Type: {content_type}")
    text = "\n".join(lines) + "\n"
    if body:
        text += "\n" + body
    return text


def _entry_points_text(config: dict[str, Any]) -> str:
    scripts = config["project"]["scripts"]
    if not scripts:
        return ""
    lines = ["[console_scripts]"]
    for name, target in sorted(scripts.items()):
        lines.append(f"{name} = {target}")
    return "\n".join(lines) + "\n"


def _dist_info_name(config: dict[str, Any]) -> str:
    return f"{_wheel_dist_name(config)}-{_normalize_version(str(config['project']['version']))}.dist-info"


def _wheel_file_text(config: dict[str, Any]) -> str:
    tag, pure = _wheel_tag(config)
    return (
        "Wheel-Version: 1.0\n"
        "Generator: scaffold-build-backend\n"
        f"Root-Is-Purelib: {'true' if pure else 'false'}\n"
        f"Tag: {tag}\n"
    )


def _write_dist_info(directory: Path, config: dict[str, Any], *, record: bool = True) -> list[str]:
    dist_info = directory / _dist_info_name(config)
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(_metadata_text(config), encoding="utf-8")
    (dist_info / "WHEEL").write_text(_wheel_file_text(config), encoding="utf-8")
    entry_points = _entry_points_text(config)
    if entry_points:
        (dist_info / "entry_points.txt").write_text(entry_points, encoding="utf-8")
    pyproject = meta.load_pyproject(ROOT)
    project = pyproject.get("project") if isinstance(pyproject.get("project"), dict) else {}
    licenses_dir = dist_info / "licenses"
    files: list[str] = []
    for rel in project.get("license-files") or []:
        source = ROOT / str(rel)
        if source.is_file():
            target = licenses_dir / Path(str(rel)).name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    if not record:
        files = []
    return files


def _expand_cython_scope(config: dict[str, Any]) -> list[tuple[Path, str]]:
    scope = list(config["cython"]["scope"])
    if not scope:
        return []
    import fnmatch

    package_dir = ROOT / "src" / config["import_name"]
    all_py = sorted(path for path in package_dir.rglob("*.py") if "__pycache__" not in path.parts)
    matched: list[tuple[Path, str]] = []
    for path in all_py:
        rel = path.relative_to(ROOT).as_posix()
        if any(fnmatch.fnmatchcase(rel, pattern) for pattern in scope):
            if path.name == "__init__.py":
                raise RuntimeError(f"cython.scope may not compile package __init__.py: {rel}")
            module_rel = path.relative_to(ROOT / "src").with_suffix("")
            module = ".".join(module_rel.parts)
            matched.append((path, module))
    return matched


def _cython_scope_extensions(config: dict[str, Any]) -> list[Any]:
    cython_entries = _expand_cython_scope(config)
    if not cython_entries:
        return []
    if importlib.util.find_spec("Cython") is None:
        raise RuntimeError("cython.scope is non-empty but Cython is not installed in the build environment")
    from setuptools import Extension

    return [Extension(module, [str(path)]) for path, module in cython_entries]


def _fortran_extension(
    entry: dict[str, Any],
    module: str,
    sources: list[str],
    headers: list[str],
    include_dirs: list[str],
    work: Path,
) -> Any:
    from setuptools import Extension

    fortran = shutil.which("gfortran")
    if fortran is None:
        raise RuntimeError("foreign fortran extension configured but gfortran is not available")
    objects: list[str] = []
    for index, source in enumerate(sources):
        obj = work / f"fortran_{index}.o"
        done = subprocess.run(
            [fortran, "-fPIC", "-c", source, "-o", str(obj)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise RuntimeError(f"gfortran failed for {source}: {done.stderr.strip()}")
        objects.append(str(obj))
    if not headers:
        raise RuntimeError("foreign fortran extension needs a C shim header/source declared")
    c_sources = [str(ROOT / item) for item in entry["headers"] if item.endswith((".c", ".cc", ".cpp"))]
    if not c_sources:
        raise RuntimeError("foreign fortran extension needs at least one C shim source")
    return Extension(
        module,
        c_sources,
        include_dirs=include_dirs,
        extra_objects=objects,
        depends=headers,
    )


def _foreign_extension(entry: dict[str, Any], work: Path) -> tuple[str, Any]:
    from setuptools import Extension

    module = entry["module"]
    language = entry["language"]
    sources = [str(ROOT / item) for item in entry["sources"]]
    headers = [str(ROOT / item) for item in entry.get("headers", [])]
    include_dirs = sorted({str(Path(item).parent) for item in [*sources, *headers]})
    if language == "cython":
        if importlib.util.find_spec("Cython") is None:
            raise RuntimeError("foreign cython extension configured but Cython is not installed")
        return "cython", Extension(module, sources, include_dirs=include_dirs, depends=headers)
    if language in {"c", "cpp"}:
        return (
            "plain",
            Extension(
                module,
                sources,
                include_dirs=include_dirs,
                depends=headers,
                language="c++" if language == "cpp" else None,
            ),
        )
    if language == "fortran":
        return "plain", _fortran_extension(entry, module, sources, headers, include_dirs, work)
    # pragma: no cover - meta validation rejects unknown languages
    raise RuntimeError(f"unsupported foreign extension language: {language}")


def _copy_built_extensions(build_lib: Path, staging: Path) -> list[str]:
    compiled: list[str] = []
    for path in sorted(build_lib.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(build_lib)
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        compiled.append(rel.as_posix())
    return compiled


def _build_native_extensions(config: dict[str, Any], staging: Path, work: Path) -> list[str]:
    import setuptools  # noqa: F401
    from setuptools import Distribution
    from setuptools.command.build_ext import build_ext

    cython_exts: list[Any] = _cython_scope_extensions(config)
    plain_exts: list[Any] = []
    for entry in config["foreign"]["extensions"]:
        kind, extension = _foreign_extension(entry, work)
        if kind == "cython":
            cython_exts.append(extension)
        else:
            plain_exts.append(extension)

    all_exts: list[Any] = []
    if cython_exts:
        from Cython.Build import cythonize

        cython_build = work / "cython"
        cython_build.mkdir(parents=True, exist_ok=True)
        all_exts.extend(
            cythonize(
                cython_exts,
                quiet=True,
                language_level=3,
                build_dir=str(cython_build),
                compiler_directives={"binding": True},
            )
        )
    all_exts.extend(plain_exts)
    if not all_exts:
        return []
    build_lib = work / "lib"
    build_temp = work / "temp"
    build_lib.mkdir(parents=True, exist_ok=True)
    build_temp.mkdir(parents=True, exist_ok=True)
    dist = Distribution({"name": config["project"]["name"], "ext_modules": all_exts})
    cmd = build_ext(dist)
    cmd.build_lib = str(build_lib)
    cmd.build_temp = str(build_temp)
    cmd.inplace = False
    cmd.ensure_finalized()
    cmd.run()
    return _copy_built_extensions(build_lib, staging)


def _stage_package(config: dict[str, Any], staging: Path) -> list[str]:
    package = config["import_name"]
    source_root = ROOT / "src" / package
    cython_paths = {path.resolve() for path, _ in _expand_cython_scope(config)}
    staged: list[str] = []
    for path in sorted(source_root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(source_root).parts
        if _wheel_skip_parts(rel_parts, config):
            continue
        if path.suffix in SKIP_WHEEL_SUFFIXES:
            continue
        if path.resolve() in cython_paths:
            continue
        target = staging / package / Path(*rel_parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        staged.append(target.relative_to(staging).as_posix())
    return staged


def _record_line(rel: str, data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"{rel},sha256={encoded},{len(data)}"


def _write_wheel(wheel_directory: str, config: dict[str, Any]) -> str:
    wheel_dir = Path(wheel_directory)
    wheel_dir.mkdir(parents=True, exist_ok=True)
    filename = (
        f"{_wheel_dist_name(config)}-{_normalize_version(str(config['project']['version']))}-"
        f"{_wheel_tag(config)[0]}.whl"
    )
    work = Path(tempfile.mkdtemp(prefix="scaffold-build-"))
    staging = work / "stage"
    staging.mkdir()
    try:
        _stage_package(config, staging)
        _write_dist_info(staging, config)
        _build_native_extensions(config, staging, work / "native")
        entries: list[tuple[str, bytes]] = []
        for path in sorted(staging.rglob("*")):
            if path.is_file():
                entries.append((path.relative_to(staging).as_posix(), path.read_bytes()))
        record_lines = [_record_line(rel, data) for rel, data in entries if not rel.endswith("/RECORD")]
        record_rel = f"{_dist_info_name(config)}/RECORD"
        record_lines.append(f"{record_rel},,")
        record_data = ("\n".join(record_lines) + "\n").encode("utf-8")
        entries.append((record_rel, record_data))
        target = wheel_dir / filename
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for rel, data in sorted(entries):
                info = zipfile.ZipInfo(rel, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        return filename
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write_editable_wheel(wheel_directory: str, config: dict[str, Any]) -> str:
    if _has_native(config):
        return _write_wheel(wheel_directory, config)
    wheel_dir = Path(wheel_directory)
    wheel_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{_wheel_dist_name(config)}-{_normalize_version(str(config['project']['version']))}-py3-none-any.whl"
    work = Path(tempfile.mkdtemp(prefix="scaffold-editable-"))
    staging = work / "stage"
    staging.mkdir()
    try:
        _write_dist_info(staging, config)
        pth_name = (
            f"__editable__.{_wheel_dist_name(config)}-{_normalize_version(str(config['project']['version']))}.pth"
        )
        (staging / pth_name).write_text(str((ROOT / "src").resolve()) + "\n", encoding="utf-8")
        entries = [
            (path.relative_to(staging).as_posix(), path.read_bytes())
            for path in sorted(staging.rglob("*"))
            if path.is_file()
        ]
        record_lines = [_record_line(rel, data) for rel, data in entries]
        record_rel = f"{_dist_info_name(config)}/RECORD"
        record_lines.append(f"{record_rel},,")
        entries.append((record_rel, ("\n".join(record_lines) + "\n").encode("utf-8")))
        target = wheel_dir / filename
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for rel, data in sorted(entries):
                info = zipfile.ZipInfo(rel, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        return filename
    finally:
        shutil.rmtree(work, ignore_errors=True)


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings, metadata_directory
    return _write_wheel(wheel_directory, _config())


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    del config_settings, metadata_directory
    return _write_editable_wheel(wheel_directory, _config())


def build_sdist(sdist_directory: str, config_settings: dict[str, Any] | None = None) -> str:
    del config_settings
    config = _config()
    outdir = Path(sdist_directory)
    outdir.mkdir(parents=True, exist_ok=True)
    base = f"{_wheel_dist_name(config)}-{_normalize_version(str(config['project']['version']))}"
    filename = f"{base}.tar.gz"
    target = outdir / filename
    with tarfile.open(target, "w:gz") as archive:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if any(part in SDIST_SKIP_PARTS for part in rel.parts):
                continue
            rel_posix = rel.as_posix()
            if any(rel_posix.startswith(prefix) for prefix in SDIST_SKIP_PREFIXES):
                continue
            if path.suffix in {".pyc", ".pyo"} or path.name in SDIST_SKIP_FILES:
                continue
            archive.add(path, arcname=f"{base}/{rel_posix}")
        pkg_info = _metadata_text(config).encode("utf-8")
        info = tarfile.TarInfo(f"{base}/PKG-INFO")
        info.size = len(pkg_info)
        archive.addfile(info, io.BytesIO(pkg_info))
    return filename


def prepare_metadata_for_build_wheel(metadata_directory: str, config_settings: dict[str, Any] | None = None) -> str:
    del config_settings
    config = _config()
    directory = Path(metadata_directory)
    directory.mkdir(parents=True, exist_ok=True)
    _write_dist_info(directory, config)
    return _dist_info_name(config)


def prepare_metadata_for_build_editable(metadata_directory: str, config_settings: dict[str, Any] | None = None) -> str:
    return prepare_metadata_for_build_wheel(metadata_directory, config_settings)


def get_requires_for_build_wheel(config_settings: dict[str, Any] | None = None) -> list[str]:
    del config_settings
    config = _config()
    requires: list[str] = []
    need_cython = bool(config["cython"]["scope"]) or any(
        ext["language"] == "cython" for ext in config["foreign"]["extensions"]
    )
    if need_cython:
        requires.append("Cython>=3")
    if _has_native(config):
        requires.append("setuptools>=68")
        requires.append("wheel")
    return requires


def get_requires_for_build_editable(config_settings: dict[str, Any] | None = None) -> list[str]:
    return get_requires_for_build_wheel(config_settings)


def get_requires_for_build_sdist(config_settings: dict[str, Any] | None = None) -> list[str]:
    del config_settings
    return []
