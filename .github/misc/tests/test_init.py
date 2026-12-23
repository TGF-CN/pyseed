"""Tests for structured template initialization and boundary repository names."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

MISC = Path(__file__).resolve().parents[1]
ROOT = MISC.parents[1]
INIT = MISC / "init.py"

try:
    _PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    _IS_TEMPLATE = bool(_PYPROJECT.get("tool", {}).get("pyseed", {}).get("is_template", False))
except (OSError, tomllib.TOMLDecodeError):
    _IS_TEMPLATE = False

pytestmark = pytest.mark.skipif(not _IS_TEMPLATE, reason="template-only init fixture tests")


def _copy_template(dest: Path) -> Path:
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
    # Remove generated docs output if it slipped through a custom layout.
    shutil.rmtree(dest / "docs/sphinx/build", ignore_errors=True)
    return dest


def _run_init(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / ".github/misc/init.py"), "--root", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _hash(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_rename_demo_pkg_preserves_template_surface_and_license(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    protected = [
        ".github/misc/gates.py",
        ".github/misc/meta.py",
        ".github/workflows/ci-orchestrator.yml",
        ".github/skills/manifest.json",
        ".github/CONTRIBUTING.md",
        "LICENSE",
        "NOTICE",
    ]
    before = {rel: _hash(repo / rel) for rel in protected}
    result = _run_init(repo, "--name", "demo-pkg")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / "src/demo_pkg/__init__.py").is_file()
    assert not (repo / "src/pyseed").exists()
    for rel in protected:
        assert _hash(repo / rel) == before[rel], rel
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    seed = pyproject["tool"]["pyseed"]
    assert project["name"] == "demo-pkg"
    assert seed["import_name"] == "demo_pkg"
    assert seed["is_template"] is False
    assert seed["scaffold"] == "0.1.2"
    assert seed["template_repository"].endswith("/pyseed")
    assert "scripts" not in project
    assert project["authors"] == [{"name": "Project contributors"}]
    assert all("demo-pkg" in url for key, url in project["urls"].items() if key != "Changelog")
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert "demo-pkg" in readme
    assert "[tool.pyseed]" in readme
    assert "from demo_pkg import greet" in readme
    assert "https://github.com/zc0718/demo-pkg/actions/workflows/ci-orchestrator.yml" in readme
    assert "https://github.com/zc0718/pyseed" not in readme
    assert "GitHub Template repository" not in readme
    assert "A governed Python project" in readme
    assert (repo / ".agents/skills/manifest.json").is_file()
    assert not (repo / "src/demo_pkg/cli.py").exists()
    assert not (repo / "src/demo_pkg/__main__.py").exists()
    contract = json.loads((repo / ".github/misc/contracts/public_api.json").read_text(encoding="utf-8"))
    assert contract["module"] == "demo_pkg"
    assert contract["symbols"]["greet"]["provider"] == "demo_pkg._private.core:greet"
    assert contract["symbols"]["__version__"]["provider"] == "demo_pkg._private.version:__version__"
    assert "cli" not in contract
    checklist = (repo / ".github/misc/contracts/CHECKLIST.md").read_text(encoding="utf-8")
    assert "demo_pkg._private.core:greet" in checklist
    assert "## CLI" not in checklist

    gates = [sys.executable, str(repo / ".github/misc/gates.py")]
    for gate in (
        "metadata",
        "config",
        "layout",
        "neutral",
        "imports",
        "gui-contract",
        "api",
        "docs-contract",
        "release-policy",
        "skills-contract",
    ):
        done = subprocess.run(
            [*gates, gate],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert done.returncode == 0, f"{gate}: {done.stdout}\n{done.stderr}"

    env = dict(os.environ, PYTHONPATH=str(repo / "src"))
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/unit", "-q"],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr
    build = subprocess.run(
        [*gates, "build"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert build.returncode == 0, build.stdout + build.stderr


def test_init_is_idempotent_after_first_run(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    assert _run_init(repo, "--name", "demo-pkg").returncode == 0
    first = {p.relative_to(repo).as_posix(): _hash(p) for p in repo.rglob("*") if p.is_file()}
    second = _run_init(repo, "--name", "demo-pkg")
    assert second.returncode == 0
    assert "no-op" in second.stdout
    third = _run_init(repo, "--name", "another-name")
    assert third.returncode == 0
    assert "no-op" in third.stdout
    after = {p.relative_to(repo).as_posix(): _hash(p) for p in repo.rglob("*") if p.is_file()}
    assert after == first


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("class", None),
        ("123abc", None),
        ("bad name", None),
        ("demo-pkg", ("demo-pkg", "demo_pkg")),
        ("Demo.Pkg", ("demo-pkg", "demo_pkg")),
        ("pyseed", None),
    ],
)
def test_name_resolution_boundaries(
    name: str, expected: tuple[str, str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(MISC))
    import init

    if expected is None:
        with pytest.raises(init.InitError):
            init.resolve_target(
                package_override=None,
                import_override=None,
                repo_name=name,
                old_dist="pyseed",
                old_import="pyseed",
                is_upstream=False,
            )
    else:
        assert (
            init.resolve_target(
                package_override=None,
                import_override=None,
                repo_name=name,
                old_dist="pyseed",
                old_import="pyseed",
                is_upstream=False,
            )
            == expected
        )


def test_event_payload_detection_and_invalid_name_notice(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "created": True,
                "before": "0" * 40,
                "repository": {
                    "name": "Demo.Pkg",
                    "full_name": "owner/demo-pkg",
                    "owner": {"login": "owner"},
                    "html_url": "https://github.com/owner/demo-pkg",
                    "default_branch": "main",
                },
                "head_commit": {"message": "Initial commit"},
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "github-output"
    detect = _run_init(repo, "--detect", "--from-event", "--event-path", str(event), "--github-output", str(output))
    assert detect.returncode == 0, detect.stdout + detect.stderr
    assert "repository.name='Demo.Pkg'" in detect.stdout
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert values["should_run"] == "true"
    assert values["package_name"] == "demo-pkg"
    assert values["import_name"] == "demo_pkg"
    applied = _run_init(
        repo,
        "--from-event",
        "--event-path",
        str(event),
        "--name",
        "demo-pkg",
        "--import-name",
        "demo_pkg",
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["urls"]["Homepage"] == "https://github.com/owner/demo-pkg"
    assert pyproject["project"]["authors"] == [{"name": "Project contributors"}]
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert "https://github.com/owner/demo-pkg/actions/workflows/ci-orchestrator.yml" in readme
    assert "https://github.com/zc0718/demo-pkg" not in readme
    assert "A governed Python project" in readme

    # Invalid repository name on event detection must not modify files; it emits a notice + manual command.
    bad_repo = _copy_template(tmp_path / "bad-repo")
    bad_event = tmp_path / "bad-event.json"
    bad_event.write_text(
        json.dumps(
            {
                "created": True,
                "before": "0" * 40,
                "repository": {"name": "class", "full_name": "owner/class"},
            }
        ),
        encoding="utf-8",
    )
    bad_out = tmp_path / "bad-output"
    bad = _run_init(
        bad_repo, "--detect", "--from-event", "--event-path", str(bad_event), "--github-output", str(bad_out)
    )
    assert bad.returncode == 0
    assert "::notice::" in bad.stdout
    assert "init.py --name" in bad.stdout
    assert "should_run=false" in bad_out.read_text(encoding="utf-8")
    assert (bad_repo / "src/pyseed").is_dir()


def test_prefix_sharing_repository_name_rewrites_cleanly(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "created": True,
                "before": "0" * 40,
                "repository": {
                    "name": "pyseed-demo",
                    "full_name": "owner/pyseed-demo",
                    "owner": {"login": "owner"},
                    "html_url": "https://github.com/owner/pyseed-demo",
                    "default_branch": "main",
                },
                "head_commit": {"message": "Initial commit"},
            }
        ),
        encoding="utf-8",
    )
    result = _run_init(
        repo,
        "--from-event",
        "--event-path",
        str(event),
        "--name",
        "pyseed-demo",
        "--import-name",
        "pyseed_demo",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    readme = (repo / "README.md").read_text(encoding="utf-8")
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    assert readme.startswith("# pyseed-demo\n")
    assert "pyseed-demo-demo" not in readme
    assert "src/pyseed_demo_demo" not in readme
    assert pyproject["project"]["urls"]["Homepage"] == "https://github.com/owner/pyseed-demo"
    assert pyproject["project"]["urls"]["Issues"] == "https://github.com/owner/pyseed-demo/issues"
    assert "scripts" not in pyproject["project"]
    contract = json.loads((repo / ".github/misc/contracts/public_api.json").read_text(encoding="utf-8"))
    assert contract["module"] == "pyseed_demo"
    assert contract["symbols"]["greet"]["provider"] == "pyseed_demo._private.core:greet"
    assert "pyseed-demo-demo" not in (repo / "pyproject.toml").read_text(encoding="utf-8")


def test_explicit_override_in_repo_named_with_template_prefix(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "created": True,
                "before": "0" * 40,
                "repository": {
                    "name": "123bad-pyseed-tpl",
                    "full_name": "owner/123bad-pyseed-tpl",
                    "owner": {"login": "owner"},
                    "html_url": "https://github.com/owner/123bad-pyseed-tpl",
                    "default_branch": "main",
                },
                "head_commit": {"message": "Initial commit"},
            }
        ),
        encoding="utf-8",
    )
    result = _run_init(
        repo,
        "--from-event",
        "--event-path",
        str(event),
        "--name",
        "override-demo",
        "--import-name",
        "override_demo",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["urls"]["Homepage"] == "https://github.com/owner/123bad-pyseed-tpl"
    layout = subprocess.run(
        [sys.executable, str(repo / ".github/misc/gates.py"), "layout"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert layout.returncode == 0, layout.stdout + layout.stderr


def test_upstream_template_repository_is_noop(tmp_path: Path) -> None:
    repo = _copy_template(tmp_path / "repo")
    event = tmp_path / "upstream.json"
    event.write_text(
        json.dumps(
            {
                "created": True,
                "before": "0" * 40,
                "repository": {"name": "pyseed", "full_name": "zc0718/pyseed"},
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "out"
    done = _run_init(repo, "--detect", "--from-event", "--event-path", str(event), "--github-output", str(output))
    assert done.returncode == 0
    assert "upstream template repository" in done.stdout
    assert "should_run=false" in output.read_text(encoding="utf-8")
    assert (repo / "src/pyseed").is_dir()
