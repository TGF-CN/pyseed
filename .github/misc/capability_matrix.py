#!/usr/bin/env python3
"""Representative headless build matrix for capability configurations (pure, Cython scope, C+Cython, nested pyx)."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

MISC = Path(__file__).resolve().parent
ROOT = MISC.parents[1]
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import meta  # noqa: E402

PYPROJECT_FILE = "pyproject.toml"
EMPTY_EXTENSIONS = "extensions = []"
PURE_WHEEL_SUFFIX = "-none-any.whl"
CYTHON_REQUIREMENT_RE = re.compile(r'(?mi)^[ \t]*"cython')
REQUIRES_OPEN_RE = re.compile(r"^([ \t]*)requires[ \t]*=[ \t]*\[[ \t]*$")


def _copy_repo(dest: Path) -> Path:
    ignore = shutil.ignore_patterns(
        ".git",
        ".venv",
        "venv",
        "build",
        "dist",
        "workspace",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".coverage",
        ".agents",
        ".claude",
        ".codex",
        "__pycache__",
        "node_modules",
    )
    shutil.copytree(ROOT, dest, ignore=ignore)
    shutil.rmtree(dest / "docs/sphinx/build", ignore_errors=True)
    return dest


def _build_and_install(repo: Path) -> tuple[Path, dict[str, object]]:
    config = meta.load_config(repo)
    import_name = str(config["import_name"])
    outdir = repo / "dist-capability"
    done = subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(outdir)],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"build failed:\n{done.stdout}\n{done.stderr}")
    wheels = sorted(outdir.glob("*.whl"))
    if not wheels:
        raise RuntimeError("no wheel produced")
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    gates = subprocess.run(
        [sys.executable, str(repo / ".github/misc/gates.py"), "package", "headless", "--wheel", str(wheel)],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if gates.returncode != 0:
        raise RuntimeError(f"package smoke failed:\n{gates.stdout}\n{gates.stderr}")
    return wheel, {"names": names, "config": config, "import_name": import_name}


def _run_variant(name: str, mutate, expect) -> None:
    work = Path(tempfile.mkdtemp(prefix=f"scaffold-capability-{name}-"))
    try:
        repo = _copy_repo(work / "repo")
        mutate(repo)
        wheel, info = _build_and_install(repo)
        expect(wheel, info)
        print(f"[capabilities] OK {name}: {wheel.name}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _first_cython_target(repo: Path, import_name: str) -> str:
    package = repo / "src" / import_name
    candidates = sorted(
        path
        for path in package.rglob("*.py")
        if path.name != "__init__.py" and "gui" not in path.parts and "__pycache__" not in path.parts
    )
    if not candidates:
        raise RuntimeError("no Python module available for a Cython scope capability variant")
    chosen = next((path for path in candidates if path.name == "core.py"), candidates[0])
    return chosen.relative_to(repo).as_posix()


def _build_system_bounds(lines: list[str]) -> tuple[int, int] | None:
    start = None
    for index, line in enumerate(lines):
        if line.strip() == "[build-system]":
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("["):
            end = index
            break
    return start, end


def _with_cython_requirement(text: str) -> str:
    """Insert Cython into [build-system].requires without matching a pinned setuptools spec."""
    lines = text.splitlines(keepends=True)
    bounds = _build_system_bounds(lines)
    if bounds is None:
        raise RuntimeError("pyproject.toml: [build-system] section not found")
    start, end = bounds
    block = lines[start:end]
    if any(CYTHON_REQUIREMENT_RE.match(line) for line in block):
        return text
    for index, line in enumerate(block):
        body = line.rstrip("\r\n")
        match = REQUIRES_OPEN_RE.match(body)
        if not match:
            continue
        newline = line[len(body) :]
        indent = match.group(1)
        updated = list(block)
        updated[index] = f'{indent}requires = [\n{indent}  "Cython>=3",{newline}'
        return "".join([*lines[:start], *updated, *lines[end:]])
    raise RuntimeError("pyproject.toml: [build-system].requires array not found")


def _enable_cython_scope(repo: Path) -> None:
    config = meta.load_config(repo)
    target = _first_cython_target(repo, str(config["import_name"]))
    path = repo / PYPROJECT_FILE
    text = path.read_text(encoding="utf-8")
    if "scope = []" not in text:
        raise RuntimeError("pyproject.toml: [tool.pyseed.cython].scope empty list not found")
    text = text.replace("scope = []", f'scope = ["{target}"]', 1)
    text = _with_cython_requirement(text)
    path.write_text(text, encoding="utf-8")


def _enable_foreign(repo: Path) -> None:
    config = meta.load_config(repo)
    import_name = str(config["import_name"])
    prefix = f"src/{import_name}"
    path = repo / PYPROJECT_FILE
    text = path.read_text(encoding="utf-8")
    replacement = "\n".join(
        [
            "extensions = [",
            f'  {{ module = "{import_name}._native._native_c", language = "c", '
            f'sources = ["{prefix}/_native/c/module.c", "{prefix}/_native/c/api.c"], '
            f'headers = ["{prefix}/_native/c/api.h"], stub = "{prefix}/_native/_native_c.pyi" }},',
            f'  {{ module = "{import_name}._native._fast", language = "cython", '
            f'sources = ["{prefix}/_native/cython/_fast.pyx"], stub = "{prefix}/_native/_fast.pyi" }},',
            "]",
        ]
    )
    if EMPTY_EXTENSIONS not in text:
        raise RuntimeError("pyproject.toml: [tool.pyseed.foreign].extensions empty list not found")
    text = text.replace(EMPTY_EXTENSIONS, replacement, 1)
    text = _with_cython_requirement(text)
    path.write_text(text, encoding="utf-8")


def _enable_nested_pyx(repo: Path) -> None:
    config = meta.load_config(repo)
    import_name = str(config["import_name"])
    prefix = f"src/{import_name}"
    nested = repo / prefix / "_native" / "quick"
    nested.mkdir(parents=True, exist_ok=True)
    (nested / "__init__.py").write_text("", encoding="utf-8")
    (nested / "_tiny.pyx").write_text("def cube(x):\n    return x * x * x\n", encoding="utf-8")
    (nested / "_tiny.pyi").write_text("def cube(x: int) -> int: ...\n", encoding="utf-8")
    path = repo / PYPROJECT_FILE
    text = path.read_text(encoding="utf-8")
    replacement = "\n".join(
        [
            "extensions = [",
            f'  {{ module = "{import_name}._native.quick._tiny", language = "cython", '
            f'sources = ["{prefix}/_native/quick/_tiny.pyx"], stub = "{prefix}/_native/quick/_tiny.pyi" }},',
            "]",
        ]
    )
    if EMPTY_EXTENSIONS not in text:
        raise RuntimeError("pyproject.toml: [tool.pyseed.foreign].extensions empty list not found")
    text = text.replace(EMPTY_EXTENSIONS, replacement, 1)
    text = _with_cython_requirement(text)
    path.write_text(text, encoding="utf-8")


def _smoke_wheel(wheel: Path, code: str) -> None:
    venv = Path(tempfile.mkdtemp(prefix="scaffold-smoke-venv-"))
    try:
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, capture_output=True)
        python = venv / "bin" / "python"
        if not python.is_file():
            python = venv / "Scripts" / "python.exe"
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "--no-deps", "--no-index", str(wheel)],
            check=True,
            capture_output=True,
        )
        smoke = subprocess.run(
            [str(python), "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        if smoke.returncode != 0:
            raise RuntimeError(f"wheel smoke failed: {smoke.stdout}\n{smoke.stderr}")
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def _smoke_native(repo: Path, wheel: Path, import_name: str) -> None:
    del repo
    _smoke_wheel(
        wheel,
        f"from {import_name}._native._native_c import add; "
        f"from {import_name}._native._fast import square; "
        "assert add(2, 3) == 5 and square(4) == 16",
    )


def _expect_pure(wheel: Path, info: dict[str, object]) -> None:
    names = set(info["names"])  # type: ignore[arg-type]
    import_name = str(info["import_name"])
    if not wheel.name.endswith("-py3-none-any.whl"):
        raise RuntimeError(f"pure wheel unexpected: {wheel.name}")
    if any(name.startswith(f"{import_name}/gui/") for name in names):
        raise RuntimeError("pure headless wheel leaked GUI source")


def _expect_cython(wheel: Path, info: dict[str, object]) -> None:
    names = set(info["names"])  # type: ignore[arg-type]
    config = info["config"]
    import_name = str(info["import_name"])
    target = str(config["cython"]["scope"][0])  # type: ignore[index]
    module_rel = target.removeprefix(f"src/{import_name}/").removesuffix(".py")
    if wheel.name.endswith(PURE_WHEEL_SUFFIX):
        raise RuntimeError("Cython scope wheel must be platform-specific")
    if f"{import_name}/{module_rel}.py" in names:
        raise RuntimeError("Cythonized source leaked into wheel")
    if not any(name.startswith(f"{import_name}/{module_rel}") and name.endswith(".so") for name in names):
        raise RuntimeError("Cython extension missing from wheel")


def _expect_foreign(wheel: Path, info: dict[str, object]) -> None:
    names = set(info["names"])  # type: ignore[arg-type]
    import_name = str(info["import_name"])
    if wheel.name.endswith(PURE_WHEEL_SUFFIX):
        raise RuntimeError("foreign extensions require a platform wheel")
    if f"{import_name}/_native/_native_c.pyi" not in names or f"{import_name}/_native/_fast.pyi" not in names:
        raise RuntimeError("foreign extension stubs missing from wheel")
    if not any(name.startswith(f"{import_name}/_native/_native_c") and name.endswith(".so") for name in names):
        raise RuntimeError("C extension missing from wheel")
    if not any(name.startswith(f"{import_name}/_native/_fast") and name.endswith(".so") for name in names):
        raise RuntimeError("Cython foreign extension missing from wheel")


def _expect_nested_pyx(wheel: Path, info: dict[str, object]) -> None:
    names = set(info["names"])  # type: ignore[arg-type]
    import_name = str(info["import_name"])
    if wheel.name.endswith(PURE_WHEEL_SUFFIX):
        raise RuntimeError("nested pure-pyx extension requires a platform wheel")
    if f"{import_name}/_native/quick/_tiny.pyi" not in names:
        raise RuntimeError("nested pure-pyx stub missing from wheel")
    if f"{import_name}/_native/quick/__init__.py" not in names:
        raise RuntimeError("nested pure-pyx package __init__.py missing from wheel")
    if not any(name.startswith(f"{import_name}/_native/quick/_tiny") and name.endswith(".so") for name in names):
        raise RuntimeError("nested pure-pyx extension missing from wheel")


def _foreign_scenario() -> None:
    work = Path(tempfile.mkdtemp(prefix="scaffold-capability-foreign-"))
    try:
        repo = _copy_repo(work / "repo")
        _enable_foreign(repo)
        wheel, info = _build_and_install(repo)
        _expect_foreign(wheel, info)
        _smoke_native(repo, wheel, str(info["import_name"]))
        print(f"[capabilities] OK foreign-c-cython: {wheel.name}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _nested_pyx_scenario() -> None:
    work = Path(tempfile.mkdtemp(prefix="scaffold-capability-nested-pyx-"))
    try:
        repo = _copy_repo(work / "repo")
        _enable_nested_pyx(repo)
        wheel, info = _build_and_install(repo)
        _expect_nested_pyx(wheel, info)
        _smoke_wheel(
            wheel,
            f"from {info['import_name']}._native.quick._tiny import cube; assert cube(3) == 27",
        )
        print(f"[capabilities] OK nested-pure-pyx: {wheel.name}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    del args
    try:
        _run_variant("pure-python", lambda repo: None, _expect_pure)
        _run_variant("cython-scope", _enable_cython_scope, _expect_cython)
        _foreign_scenario()
        _nested_pyx_scenario()
        print("[capabilities] OK (pure, cython-scope, foreign-c-cython, nested-pure-pyx)")
        return 0
    except Exception as exc:
        print(f"[capabilities] FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
