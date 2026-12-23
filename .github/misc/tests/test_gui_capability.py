"""Fixture proving the template GUI skeletons can be enabled without core coupling."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

MISC = Path(__file__).resolve().parents[1]
ROOT = MISC.parents[1]


def test_windows_wxs_document_installs_full_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(MISC))
    import gates

    bundle = tmp_path / "demo"
    (bundle / "_internal" / "libs").mkdir(parents=True)
    (bundle / "demo.exe").write_text("exe", encoding="utf-8")
    (bundle / "_internal" / "base.dll").write_text("dll", encoding="utf-8")
    (bundle / "_internal" / "libs" / "data.bin").write_text("data", encoding="utf-8")
    license_rtf = tmp_path / "license.rtf"
    license_rtf.write_text("{\\rtf1 demo}", encoding="utf-8")

    document = gates._windows_wxs_document(bundle, "demo", "1.2.3", license_rtf=license_rtf)

    assert '<Directory Id="ProgramFiles64Folder">' in document
    assert 'Name="_internal"' in document
    assert 'Name="libs"' in document
    assert str(bundle / "demo.exe") in document
    assert str(bundle / "_internal" / "base.dll") in document
    assert str(bundle / "_internal" / "libs" / "data.bin") in document
    assert 'UpgradeCode="00000000-0000-0000-0000-000000000000"' not in document
    assert '<Property Id="WIXUI_INSTALLDIR" Value="INSTALLDIR" />' in document
    assert '<Property Id="WixUILicenseRtf" Value="' in document
    assert str(license_rtf) in document
    assert '<UIRef Id="WixUI_InstallDir" />' in document
    assert document.count('<Component Id="Comp') == 2
    assert document.count('<ComponentRef Id="Comp') == 2
    assert '<ComponentRef Id="MainExecutable" />' in document


def test_desktop_license_bundle_contains_project_and_lgpl_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(MISC))
    import gates

    files = gates._materialize_desktop_licenses(tmp_path / "licenses", distributions=())
    names = {path.name for path in files}
    assert {
        "LICENSE",
        "NOTICE",
        "THIRD_PARTY_NOTICES.md",
        "LGPL-3.0-only.txt",
        "GPL-3.0-only.txt",
        "DESKTOP_SOURCE_OFFER.md",
    } <= names
    assert (tmp_path / "licenses" / "DESKTOP_SOURCE_OFFER.md").is_file()


def test_plain_text_to_rtf_escapes_license_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(MISC))
    import gates

    document = gates._plain_text_to_rtf("a {b} \\ c\n\u00e9")
    assert document.startswith("{\\rtf1")
    assert "a \\{b\\} \\\\ c" in document
    assert "\\u233?" in document


def _copy_template(dest: Path) -> Path:
    shutil.copytree(
        ROOT,
        dest,
        ignore=shutil.ignore_patterns(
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
        ),
    )
    return dest


def _enable_gui(repo: Path) -> tuple[str, str]:
    sys.path.insert(0, str(repo / ".github/misc"))
    import meta

    config = meta.load_config(repo)
    dist_name = str(config["project"]["name"])
    import_name = str(config["import_name"])
    pyproject = repo / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    scripts = (
        f'{dist_name}-desktop = "{import_name}.gui.desktop.app:main"\n'
        f'{dist_name}-web = "{import_name}.gui.web.app:main"\n'
    )
    if "[project.scripts]\n" in text:
        additions = ""
        if f"{dist_name}-desktop =" not in text:
            additions += f'{dist_name}-desktop = "{import_name}.gui.desktop.app:main"\n'
        if f"{dist_name}-web =" not in text:
            additions += f'{dist_name}-web = "{import_name}.gui.web.app:main"\n'
        text = text.replace("[project.scripts]\n", "[project.scripts]\n" + additions, 1)
    else:
        text = text.replace(
            "[project.optional-dependencies]\n",
            "[project.scripts]\n" + scripts + "\n[project.optional-dependencies]\n",
            1,
        )
    extras_additions = ""
    if "\ndesktop = [" not in text:
        extras_additions += 'desktop = ["PySide6-Essentials", "pyqtgraph"]\n'
    if "\nweb = [" not in text:
        extras_additions += 'web = ["streamlit"]\n'
    text = text.replace(
        "[project.optional-dependencies]\n",
        "[project.optional-dependencies]\n" + extras_additions,
        1,
    )
    text = re.sub(
        r"(\[tool\.pyseed\.gui\]\ndesktop = )(?:true|false)(\nweb = )(?:true|false)",
        r"\1true\2true",
        text,
    )
    pyproject.write_text(text, encoding="utf-8")
    return dist_name, import_name


def test_template_gui_skeletons_can_be_enabled(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    _enable_gui(repo)
    gates = repo / ".github/misc/gates.py"
    for gate in ("config", "metadata", "layout", "gui-contract"):
        done = subprocess.run(
            [sys.executable, str(gates), gate],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert done.returncode == 0, f"{gate}: {done.stdout}\n{done.stderr}"


def test_enabled_gui_sources_are_shipped_in_wheel(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    _, import_name = _enable_gui(repo)
    gates = repo / ".github/misc/gates.py"
    done = subprocess.run(
        [sys.executable, str(gates), "build"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    wheels = sorted((repo / "dist").glob("*.whl"))
    assert wheels
    with zipfile.ZipFile(wheels[-1]) as archive:
        names = set(archive.namelist())
    assert f"{import_name}/gui/desktop/app.py" in names
    assert f"{import_name}/gui/web/app.py" in names
