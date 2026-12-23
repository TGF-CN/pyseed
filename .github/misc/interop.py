#!/usr/bin/env python3
"""Generate external-language interoperability artifacts from [tool.pyseed.interop].

The headless wheel never contains these artifacts.  When no targets are configured
the script is a clean no-op and requires no SWIG installation; when targets are
present it requires SWIG (and for csharp, dotnet when --smoke is requested) and
fails loudly if a required toolchain is missing.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MISC = Path(__file__).resolve().parent
ROOT = MISC.parents[1]
if str(MISC) not in sys.path:
    sys.path.insert(0, str(MISC))

import meta  # noqa: E402
import path_guard  # noqa: E402

SWIG_FLAGS = {
    "csharp": "-csharp",
    "java": "-java",
    "lua": "-lua",
    "ruby": "-ruby",
    "go": "-go",
}


def _run(cmd: list[str], cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=False)


def _c_build_inputs(config: dict[str, Any], root: Path) -> tuple[list[str], set[str]]:
    c_sources: list[str] = []
    include_dirs: set[str] = {str(root / "src"), str(root / "src" / config["import_name"])}
    for ext in config["foreign"]["extensions"]:
        if ext["language"] in {"c", "cpp"}:
            for source in ext["sources"]:
                c_sources.append(str(root / source))
                include_dirs.add(str((root / source).parent))
            for header in ext.get("headers", []):
                include_dirs.add(str((root / header).parent))
    py_include = sysconfig.get_path("include")
    if py_include:
        include_dirs.add(str(py_include))
    return c_sources, include_dirs


def _platform_library(module: str) -> tuple[str, list[str]]:
    if sys.platform == "darwin":
        return f"lib{module}.dylib", ["-dynamiclib"]
    if sys.platform.startswith("win"):
        return f"{module}.dll", ["-shared"]
    return f"lib{module}.so", ["-shared"]


def _swig_command(
    swig: str, target: dict[str, Any], root: Path, outdir: Path, interface: Path
) -> tuple[list[str], Path]:
    language = str(target["language"])
    module = str(target["module"])
    wrapper = outdir / f"{module}_wrap.c"
    cmd = [swig, SWIG_FLAGS[language], "-I" + str(root / "src")]
    if language == "csharp" and target.get("namespace"):
        cmd += ["-namespace", str(target["namespace"])]
    cmd += ["-outdir", str(outdir), "-o", str(wrapper), str(interface)]
    return cmd, wrapper


def _find_compiler(c_sources: list[str]) -> str | None:
    compiler = shutil.which("g++") if any(src.endswith((".cpp", ".cc", ".cxx")) for src in c_sources) else None
    return compiler or shutil.which("gcc") or shutil.which("cc")


def _compile_command(
    compiler: str,
    link_flags: list[str],
    include_dirs: set[str],
    c_sources: list[str],
    wrapper: Path,
    lib_path: Path,
) -> list[str]:
    return [
        compiler,
        *link_flags,
        "-fPIC",
        "-O2",
        *[f"-I{directory}" for directory in sorted(include_dirs)],
        *c_sources,
        str(wrapper),
        "-o",
        str(lib_path),
    ]


def _run_csharp_smoke(dotnet: str, outdir: Path) -> int:
    project_dir = outdir / "csharp-smoke"
    project_dir.mkdir(exist_ok=True)
    for cs_file in outdir.glob("*.cs"):
        shutil.copy2(cs_file, project_dir / cs_file.name)
    (project_dir / "InteropSmoke.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup><TargetFramework>net8.0</TargetFramework>"
        "<Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings></PropertyGroup>\n"
        "</Project>\n",
        encoding="utf-8",
    )
    dotnet_build = _run([dotnet, "build", "--nologo", "-c", "Release"], cwd=project_dir)
    if dotnet_build.returncode != 0:
        print(
            f"[interop] dotnet build failed: {dotnet_build.stdout}\n{dotnet_build.stderr}",
            file=sys.stderr,
        )
        return 1
    return 0


def _zip_outdir(outdir: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(outdir.rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(outdir).as_posix())


@dataclass
class _InteropContext:
    root: Path
    config: dict[str, Any]
    swig: str
    smoke: bool
    c_sources: list[str]
    include_dirs: set[str]


def _process_target(target: dict[str, Any], ctx: _InteropContext) -> int:
    root = ctx.root
    language = str(target["language"])
    module = str(target["module"])
    interface = root / str(target["interface"])
    output_name = str(target.get("output") or module)
    outdir = root / "build" / "interop" / output_name
    shutil.rmtree(outdir, ignore_errors=True)
    outdir.mkdir(parents=True)
    cmd, wrapper = _swig_command(ctx.swig, target, root, outdir, interface)
    done = _run(cmd)
    if done.returncode != 0:
        print(f"[interop] SWIG failed for {language}: {done.stdout}\n{done.stderr}", file=sys.stderr)
        return 1
    compiler = _find_compiler(ctx.c_sources)
    if compiler is None:
        print("[interop] FAIL: a C/C++ compiler is required", file=sys.stderr)
        return 2
    lib_name, link_flags = _platform_library(module)
    lib_path = outdir / lib_name
    built = _run(_compile_command(compiler, link_flags, ctx.include_dirs, ctx.c_sources, wrapper, lib_path))
    if built.returncode != 0:
        print(f"[interop] shared library build failed: {built.stdout}\n{built.stderr}", file=sys.stderr)
        return 1
    if language == "csharp" and ctx.smoke:
        dotnet = shutil.which("dotnet")
        if dotnet is None:
            print("[interop] FAIL: --smoke requires dotnet for csharp targets", file=sys.stderr)
            return 2
        status = _run_csharp_smoke(dotnet, outdir)
        if status != 0:
            return status
    archive_dir = root / "dist"
    archive_dir.mkdir(exist_ok=True)
    archive = archive_dir / f"{output_name}-{ctx.config['project']['version']}-interop-{language}.zip"
    _zip_outdir(outdir, archive)
    print(f"[interop] OK: {language} -> {archive.relative_to(root).as_posix()} ({lib_name})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="also compile generated C# bindings when dotnet exists")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    try:
        root = path_guard.confine_repo_path(args.root)
    except path_guard.UnsafePathError as exc:
        print(f"[interop] error: {exc}", file=sys.stderr)
        return 2
    try:
        config = meta.load_config(root)
    except meta.ConfigError as exc:
        print(f"[interop] error: {exc}", file=sys.stderr)
        return 2
    targets = config["interop"]["targets"]
    if not targets:
        print("[interop] OK (interop.targets is empty; SWIG not required)")
        return 0
    swig = shutil.which("swig")
    if swig is None:
        print("[interop] FAIL: interop targets configured but SWIG is not installed", file=sys.stderr)
        return 2
    c_sources, include_dirs = _c_build_inputs(config, root)
    if not c_sources:
        print("[interop] FAIL: interop requires at least one declared C/C++ foreign source", file=sys.stderr)
        return 2
    ctx = _InteropContext(
        root=root, config=config, swig=swig, smoke=args.smoke, c_sources=c_sources, include_dirs=include_dirs
    )
    for target in targets:
        status = _process_target(target, ctx)
        if status != 0:
            return status
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
