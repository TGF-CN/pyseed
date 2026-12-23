"""Local-only independent GUI smoke tests (skipped when optional GUI stacks are absent).

The apps are loaded directly from their files so a broken core import cannot make
these checks fail; this mirrors the desktop/web packaging paths.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _gui_file(*parts: str) -> Path:
    src = ROOT / "src"
    packages = sorted(path for path in src.iterdir() if path.is_dir() and path.name != "__pycache__")
    assert len(packages) == 1, f"expected one package under src/, found {packages}"
    path = packages[0] / "gui" / Path(*parts)
    assert path.is_file(), path
    return path


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_desktop_window_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    pytest.importorskip("pyqtgraph")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app_module = _load(_gui_file("desktop", "app.py"), "pyseed_gui_desktop_smoke")
    assert app_module.main(["--smoke"]) == 0


def test_web_apptest_smoke() -> None:
    pytest.importorskip("streamlit")
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(_gui_file("web", "app.py")))
    app.run()
    assert not app.exception
