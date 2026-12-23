#!/usr/bin/env python3
"""Template scaffold contract: pin, fork ledger, patch reporting and self-tests.

Rules (G1-G7):

  G1 every checked template-surface file matches the pinned upstream sha256 unless tolerated
  G2 a tolerated entry must have why/exit/patch, exist locally, and actually differ upstream
  G3 no local file on the template-owned surface may be missing from checked/tolerated
  G4 tolerated may not grow past tolerance_budget
  G5 template_text files still hash to their pinned values
  G6 reverse-applying a patch to a tolerated file reproduces the upstream bytes exactly,
     and every tolerated file with a patch is actually named by that patch
  G7 the patch revision md5 recorded in patches/README.md matches the patch bytes

In the upstream template repository itself (``[tool.pyseed].is_template = true``)
the upstream comparison is skipped, but manifest/template_text self-consistency is
still verified.  Downstream instances (``is_template = false``) run the full audit
against the pinned template release ``[tool.pyseed].scaffold``.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".github/project/scaffold.json"
PATTERNS_FILE = ".github/misc/scaffold-paths.txt"
BASELINE = ROOT / ".github/project/scaffold-baseline"
README_NAME = "README.md"
FIXTURE_A = "a.txt"
FIXTURE_B = "b.txt"
FIXTURE_PATCH = "p.patch"
FIXTURE_PATCHES_PATCH = "patches/p.patch"
FIXTURE_PATCHES_README = "patches/README.md"
FIXTURE_PATCH_BODY = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1,2 @@\n alpha\n+shown\n"
PATCH_PATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")


def _normalized_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    if b"\r\n" in data:
        data = data.replace(b"\r\n", b"\n")
    return data


def sha256(path: Path) -> str:
    # Normalize CRLF so Windows (autocrlf) and Linux checkouts hash the same bytes.
    return hashlib.sha256(_normalized_bytes(path)).hexdigest()


def repo_files(root: Path) -> set[str]:
    """Tracked + untracked-nonignored paths, or a filesystem walk outside git.

    ``git ls-files`` keeps ignored artifacts such as ``__pycache__/*.pyc`` out of the
    template surface (the exact trap recorded by the downstream infinfer project).
    """
    root = Path(root)
    if (root / ".git").exists():
        done = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 0:
            return {item for item in done.stdout.split("\0") if item}
    files: set[str] = set()
    skip = {
        ".git",
        "__pycache__",
        ".venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "build",
        "dist",
        "htmlcov",
    }
    skip_names = {".coverage", ".coverage.xml"}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in skip for part in rel.parts) or path.suffix == ".pyc" or path.name in skip_names:
            continue
        if rel.as_posix().startswith("docs/sphinx/build/"):
            continue
        files.add(rel.as_posix())
    return files


def load_patterns(base: Path) -> list[str]:
    path = Path(base) / PATTERNS_FILE
    if not path.is_file():
        raise RuntimeError(f"{PATTERNS_FILE} missing under {base}")
    patterns: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            patterns.append(line)
    if not patterns:
        raise RuntimeError(f"{PATTERNS_FILE} contains no patterns")
    return patterns


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def surface(base: Path, patterns: list[str]) -> set[str]:
    return {path for path in repo_files(base) if matches(path, patterns)}


def load_manifest(path: Path = MANIFEST) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"scaffold manifest is missing: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{path}: root must be a JSON object")
    for key in ("checked", "tolerated"):
        if key not in data:
            raise RuntimeError(f"{path}: missing required key {key!r}")
    return data


def _template_text_problems(local: Path, manifest: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    entries = manifest.get("template_text") or {}
    if not isinstance(entries, dict):
        return ["template_text: expected a mapping"]
    for rel, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            problems.append(f"G5 {rel}: template_text entry must be a mapping")
            continue
        expected = str(entry.get("sha256", "")).strip()
        why = str(entry.get("why", "")).strip()
        if not expected:
            problems.append(f"G5 {rel}: pinned without a sha256")
        if not why:
            problems.append(f"G5 {rel}: pinned without a why")
        actual_path = Path(local) / rel
        if not actual_path.is_file():
            problems.append(f"G5 {rel}: missing locally")
        elif expected and sha256(actual_path) != expected:
            problems.append(
                f"G5 {rel}: bytes changed since the pin -- "
                f"update template_text.{rel}.sha256 in the same commit if intended"
            )
    return problems


def _local_patch_file(root: Path, rel: str) -> Path | None:
    if not PATCH_PATH_RE.fullmatch(rel) or rel.startswith("/") or ".." in rel.split("/"):
        return None
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root):
        return None
    return candidate


def undo_patch(local: Path, patch_rel: str) -> tuple[Path | None, str | None]:
    local_root = Path(local).resolve()
    patch_file = local_root / patch_rel
    if not patch_file.is_file():
        return None, f"G6 {patch_rel}: tolerated entries name a patch that is not in the tree"
    rels = re.findall(r"^--- a/(.+)$", patch_file.read_text(encoding="utf-8"), re.M)
    if not rels:
        return None, f"G6 {patch_rel}: the patch carries no file sections"
    work = Path(tempfile.mkdtemp(prefix="scaffold-undo-")).resolve()
    for rel in rels:
        src = _local_patch_file(local_root, rel)
        target = _local_patch_file(work, rel)
        if src is None or target is None or not src.is_file():
            return None, f"G6 {patch_rel}: hunk path {rel!r} is not a confined local file"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    done = subprocess.run(
        ["patch", "-R", "-p1", "--no-backup-if-mismatch", "-i", str(patch_file)],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        tail = (done.stdout + done.stderr).strip().splitlines()[-1:]
        return (
            None,
            f"G6 {patch_rel}: patch does not apply in reverse ({tail[0] if tail else 'failed'})",
        )
    return work, None


def patch_covers_delta(local: Path, upstream: Path, tolerated: dict[str, dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    trees: dict[str, tuple[Path | None, str | None]] = {}
    for rel, entry in sorted(tolerated.items()):
        patch_rel = str(entry.get("patch", "")).strip()
        if not patch_rel:
            continue
        if patch_rel not in trees:
            trees[patch_rel] = undo_patch(local, patch_rel)
        tree, error = trees[patch_rel]
        if error:
            problems.append(error)
            continue
        named = re.findall(r"^--- a/(.+)$", (Path(local) / patch_rel).read_text(encoding="utf-8"), re.M)
        if rel not in named:
            problems.append(f"G6 {rel}: tolerated and pointed at {patch_rel}, but the patch names no hunk for it")
            continue
        if tree is None:
            continue
        after = _normalized_bytes(tree / rel)
        before = _normalized_bytes(Path(upstream) / rel)
        if after != before:
            problems.append(
                f"G6 {rel}: undoing {patch_rel} does not reproduce upstream "
                f"({len(after.splitlines())} vs {len(before.splitlines())} lines) -- "
                "part of the delta is not in the patch"
            )
    return problems


def pin_matches_patch(local: Path, tolerated: dict[str, dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    for entry in tolerated.values():
        patch_rel = str(entry.get("patch", "")).strip()
        if not patch_rel or patch_rel in seen:
            continue
        seen.add(patch_rel)
        patch_path = Path(local) / patch_rel
        readme = patch_path.parent / README_NAME
        if not patch_path.is_file():
            problems.append(f"G7 {patch_rel}: patch file is missing")
            continue
        if not readme.is_file():
            problems.append(
                f"G7 {readme.relative_to(Path(local)).as_posix()}: missing revision pin prose next to {patch_rel}"
            )
            continue
        actual = hashlib.md5(patch_path.read_bytes(), usedforsecurity=False).hexdigest()[:8]
        readme_rel = readme.relative_to(Path(local)).as_posix()
        revisions = [line for line in readme.read_text(encoding="utf-8").splitlines() if "**Revision.**" in line]
        if len(revisions) != 1:
            problems.append(f"G7 {readme_rel}: expected exactly one `**Revision.**` line, found {len(revisions)}")
            continue
        quoted = re.findall(r"md5=([0-9a-f]{8})", revisions[0])
        if not quoted:
            problems.append(f"G7 {readme_rel}: the revision line names no md5= pin (patch is md5={actual})")
        elif quoted[0] != actual:
            problems.append(f"G7 {readme_rel}: pinned md5={quoted[0]} but {patch_rel} is md5={actual}")
    return problems


def _collect_tolerated(entries: list[Any], problems: list[str]) -> dict[str, dict[str, Any]]:
    tolerated: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            problems.append("tolerated: every entry must be a table with a string path")
            continue
        path = entry["path"]
        if path in tolerated:
            problems.append(f"G2 {path}: duplicate tolerated entry")
        tolerated[path] = entry
    return tolerated


def _check_checked_files(
    checked: dict[str, Any],
    tolerated: dict[str, dict[str, Any]],
    local: Path,
    upstream: Path,
    problems: list[str],
) -> None:
    for rel, expected in sorted(checked.items()):
        actual_path = Path(local) / rel
        if not actual_path.is_file():
            problems.append(f"G1 {rel}: missing locally")
            continue
        upstream_path = Path(upstream) / rel
        if not upstream_path.is_file():
            problems.append(f"G1 {rel}: pinned file is missing from the upstream tree")
            continue
        if expected != sha256(upstream_path):
            problems.append(f"G1 {rel}: pinned sha256 does not match upstream bytes")
        if actual_path.read_bytes() == upstream_path.read_bytes():
            if rel in tolerated:
                problems.append(f"G2 {rel}: tolerated but identical to upstream (stale entry)")
            continue
        if rel not in tolerated:
            problems.append(f"G1 {rel}: differs from upstream and is not tolerated")


def _check_tolerated_entries(
    tolerated: dict[str, dict[str, Any]],
    checked: dict[str, Any],
    local: Path,
    upstream: Path,
    problems: list[str],
) -> None:
    for rel, entry in sorted(tolerated.items()):
        if rel not in checked:
            problems.append(f"G3 {rel}: tolerated but not in the checked set")
        if not str(entry.get("why", "")).strip() or not str(entry.get("exit", "")).strip():
            problems.append(f"G2 {rel}: tolerated entry needs non-empty why and exit")
        if not str(entry.get("patch", "")).strip():
            problems.append(f"G2 {rel}: tolerated entry needs a patch path")
        local_path = Path(local) / rel
        upstream_path = Path(upstream) / rel
        if not local_path.is_file():
            problems.append(f"G2 {rel}: tolerated but missing locally")
        elif upstream_path.is_file() and local_path.read_bytes() == upstream_path.read_bytes():
            problems.append(f"G2 {rel}: tolerated but identical to upstream (stale entry)")


def audit(local: Path, upstream: Path, manifest: dict[str, Any]) -> list[str]:
    """Apply G1-G7 to a (local, upstream) pair and return problem strings."""
    problems: list[str] = []
    patterns = load_patterns(upstream)
    checked = manifest.get("checked") or {}
    tolerated_entries = manifest.get("tolerated") or []
    if not isinstance(checked, dict):
        return ["checked: expected a mapping"]
    if not isinstance(tolerated_entries, list):
        return ["tolerated: expected a list"]
    tolerated = _collect_tolerated(tolerated_entries, problems)

    up_surface = surface(upstream, patterns)
    local_surface = surface(local, patterns)
    _check_checked_files(checked, tolerated, local, upstream, problems)
    _check_tolerated_entries(tolerated, checked, local, upstream, problems)
    for rel in sorted(local_surface - set(checked) - set(tolerated)):
        marker = "" if rel in up_surface else " (not in the pinned release)"
        problems.append(f"G3 {rel}: on the template surface but not in checked{marker}")

    budget = manifest.get("tolerance_budget")
    if isinstance(budget, int) and len(tolerated) > budget:
        problems.append(f"G4 tolerated grew to {len(tolerated)} > budget {budget}")

    problems.extend(patch_covers_delta(local, upstream, tolerated))
    problems.extend(pin_matches_patch(local, tolerated))
    problems.extend(_template_text_problems(local, manifest))
    return problems


def pin(upstream: Path, manifest_path: Path = MANIFEST) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    patterns = load_patterns(upstream)
    manifest["checked"] = {rel: sha256(Path(upstream) / rel) for rel in sorted(surface(upstream, patterns))}
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def fetch_upstream(tag: str, template_repository: str) -> Path:
    for candidate in (BASELINE / f"v{tag}", BASELINE):
        if candidate.is_dir() and (candidate / PATTERNS_FILE).is_file():
            return candidate
    explicit = os.environ.get("SCAFFOLD_SOURCE", "").strip()
    if explicit:
        path = Path(explicit)
        if path.is_dir():
            return path
        raise RuntimeError(f"SCAFFOLD_SOURCE is not a directory: {explicit}")
    if not template_repository:
        raise RuntimeError("tool.pyseed.template_repository is required to fetch the upstream template")
    workdir = Path(tempfile.mkdtemp(prefix="scaffold-upstream-"))
    dest = workdir / "upstream"
    url = f"https://github.com/{template_repository}.git"
    done = subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--branch", f"v{tag}", url, str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"cannot fetch {url} tag v{tag}: {done.stderr.strip()}")
    return dest


def _load_pyseed_config(root: Path) -> dict[str, Any]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import meta

    return meta.load_config(root)


def selftest() -> int:
    """One fixture per rule, each built so only that rule can fail."""
    if shutil.which("patch") is None:
        print("[scaffold_gate:selftest] setup error: `patch` is required", file=sys.stderr)
        return 2

    def build(mutator):
        work = Path(tempfile.mkdtemp(prefix="scaffold-selftest-"))
        up = work / "up"
        lo = work / "lo"
        (up / ".github/misc").mkdir(parents=True)
        (up / ".github/misc/scaffold-paths.txt").write_text("*.txt\n", encoding="utf-8")
        for name, body in ((FIXTURE_A, "alpha\n"), (FIXTURE_B, "beta\n")):
            (up / name).write_text(body, encoding="utf-8")
        shutil.copytree(up, lo)
        manifest: dict[str, Any] = {
            "checked": {rel: sha256(up / rel) for rel in sorted(surface(up, load_patterns(up)))},
            "tolerated": [],
            "tolerance_budget": 0,
        }
        mutator(up, lo, manifest)
        return up, lo, manifest

    def clean(up, lo, manifest):
        return None

    cases: list[tuple[str, Any, str | None]] = []

    cases.append(("clean tree passes", clean, None))

    def g1(up, lo, manifest):
        (lo / FIXTURE_A).write_text("ALPHA\n", encoding="utf-8")

    cases.append(
        (
            "G1 modified checked file is red",
            g1,
            "G1 a.txt: differs from upstream and is not tolerated",
        )
    )

    def g2_stale(up, lo, manifest):
        manifest["tolerated"] = [{"path": FIXTURE_B, "why": "w", "exit": "e", "patch": FIXTURE_PATCH}]
        manifest["tolerance_budget"] = 1

    cases.append(
        (
            "G2 stale tolerance is red",
            g2_stale,
            "G2 b.txt: tolerated but identical to upstream (stale entry)",
        )
    )

    def g3_extra(up, lo, manifest):
        (lo / "c.txt").write_text("gamma\n", encoding="utf-8")

    cases.append(
        (
            "G3 undeclared surface file is red",
            g3_extra,
            "G3 c.txt: on the template surface but not in checked",
        )
    )

    def g4(up, lo, manifest):
        (lo / FIXTURE_A).write_text("ALPHA\n", encoding="utf-8")
        (lo / FIXTURE_B).write_text("BETA\n", encoding="utf-8")
        manifest["tolerated"] = [
            {"path": FIXTURE_A, "why": "w", "exit": "e", "patch": FIXTURE_PATCH},
            {"path": FIXTURE_B, "why": "w", "exit": "e", "patch": FIXTURE_PATCH},
        ]
        manifest["tolerance_budget"] = 1
        (lo / FIXTURE_PATCH).write_text("--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-alpha\n+ALPHA\n", encoding="utf-8")

    cases.append(("G4 budget breach is red", g4, "G4 tolerated grew to 2 > budget 1"))

    def g5(up, lo, manifest):
        (lo / "NOTICE").write_text("edited\n", encoding="utf-8")
        manifest["template_text"] = {"NOTICE": {"sha256": hashlib.sha256(b"notice\n").hexdigest(), "why": "fixture"}}

    cases.append(("G5 changed template text is red", g5, "G5 NOTICE: bytes changed since the pin"))

    def g5_ok(up, lo, manifest):
        (lo / "NOTICE").write_text("notice\n", encoding="utf-8")
        manifest["template_text"] = {"NOTICE": {"sha256": hashlib.sha256(b"notice\n").hexdigest(), "why": "fixture"}}

    cases.append(("G5 unchanged template text is green", g5_ok, None))

    def g6_partial(up, lo, manifest):
        (lo / FIXTURE_A).write_text("alpha\nshown\nhidden\n", encoding="utf-8")
        (lo / FIXTURE_PATCH).write_text(FIXTURE_PATCH_BODY, encoding="utf-8")
        (lo / "patches").mkdir()
        (lo / FIXTURE_PATCHES_PATCH).write_text(FIXTURE_PATCH_BODY, encoding="utf-8")
        manifest["tolerated"] = [{"path": FIXTURE_A, "why": "w", "exit": "e", "patch": FIXTURE_PATCHES_PATCH}]
        manifest["tolerance_budget"] = 1

    cases.append(
        (
            "G6 partial patch is red",
            g6_partial,
            "G6 a.txt: undoing patches/p.patch does not reproduce upstream",
        )
    )

    def g6_complete(up, lo, manifest):
        (lo / FIXTURE_A).write_text("alpha\nshown\n", encoding="utf-8")
        (lo / "patches").mkdir()
        (lo / FIXTURE_PATCHES_PATCH).write_text(FIXTURE_PATCH_BODY, encoding="utf-8")
        md5 = hashlib.md5((lo / FIXTURE_PATCHES_PATCH).read_bytes(), usedforsecurity=False).hexdigest()[:8]
        (lo / FIXTURE_PATCHES_README).write_text(
            f"> **Revision.** This document describes the patch as of `md5={md5}`.\n",
            encoding="utf-8",
        )
        manifest["tolerated"] = [{"path": FIXTURE_A, "why": "w", "exit": "e", "patch": FIXTURE_PATCHES_PATCH}]
        manifest["tolerance_budget"] = 1

    cases.append(("G6 complete patch is green", g6_complete, None))

    def g6_undescribed(up, lo, manifest):
        (lo / FIXTURE_B).write_text("beta\nshown\n", encoding="utf-8")
        (lo / "patches").mkdir()
        (lo / FIXTURE_PATCHES_PATCH).write_text(
            "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1,2 @@\n beta\n+shown\n", encoding="utf-8"
        )
        md5 = hashlib.md5((lo / FIXTURE_PATCHES_PATCH).read_bytes(), usedforsecurity=False).hexdigest()[:8]
        (lo / FIXTURE_PATCHES_README).write_text(
            f"> **Revision.** This document describes the patch as of `md5={md5}`.\n",
            encoding="utf-8",
        )
        manifest["tolerated"] = [{"path": FIXTURE_A, "why": "w", "exit": "e", "patch": FIXTURE_PATCHES_PATCH}]
        manifest["tolerance_budget"] = 1

    cases.append(
        (
            "G6 undescribed tolerated file is red",
            g6_undescribed,
            "but the patch names no hunk for it",
        )
    )

    def g7_bad(up, lo, manifest):
        (lo / FIXTURE_A).write_text("alpha\nshown\n", encoding="utf-8")
        (lo / "patches").mkdir()
        (lo / FIXTURE_PATCHES_PATCH).write_text(FIXTURE_PATCH_BODY, encoding="utf-8")
        (lo / FIXTURE_PATCHES_README).write_text(
            "> **Revision.** This document describes the patch as of `md5=00000000`.\n",
            encoding="utf-8",
        )
        manifest["tolerated"] = [{"path": FIXTURE_A, "why": "w", "exit": "e", "patch": FIXTURE_PATCHES_PATCH}]
        manifest["tolerance_budget"] = 1

    cases.append(("G7 wrong revision pin is red", g7_bad, "G7 patches/README.md: pinned md5=00000000"))

    failures = 0
    for name, mutator, expected in cases:
        up, lo, manifest = build(mutator)
        try:
            problems = audit(lo, up, manifest)
        except Exception as exc:
            problems = [f"exception: {exc!r}"]
        joined = "\n".join(problems)
        ok = not problems if expected is None else expected in joined
        print(f"[scaffold_gate:selftest] {'OK  ' if ok else 'FAIL'} {name}")
        if not ok:
            failures += 1
            print(f"[scaffold_gate:selftest]   expected: {expected!r}\n[scaffold_gate:selftest]   got: {problems}")
        shutil.rmtree(lo.parent, ignore_errors=True)
    if failures:
        print(f"[scaffold_gate:selftest] {failures} case(s) FAILED", file=sys.stderr)
        return 1
    print(f"[scaffold_gate:selftest] {len(cases)} case(s) behave as specified")
    return 0


def _print_problems(prefix: str, problems: list[str]) -> None:
    for line in problems:
        print(f"{prefix}{line}")


def _print_contract(config: dict[str, Any], manifest: dict[str, Any]) -> None:
    tag = config.get("scaffold", "")
    print(
        f"scaffold {tag}: {len(manifest.get('checked', {}))} checked, "
        f"{len(manifest.get('tolerated', []))} tolerated "
        f"(budget {manifest.get('tolerance_budget', 0)})"
    )
    for entry in manifest.get("tolerated", []):
        print(f"  {entry.get('path', '?')}: {entry.get('why', '')}")


def _audit_downstream(config: dict[str, Any], manifest: dict[str, Any], *, pin_requested: bool) -> int:
    tag = str(config.get("scaffold", "")).strip()
    if not tag:
        print("[scaffold_gate] error: [tool.pyseed].scaffold is empty", file=sys.stderr)
        return 2
    try:
        upstream = fetch_upstream(tag, str(config.get("template_repository", "")))
    except Exception as exc:
        print(f"[scaffold_gate] error: {exc}", file=sys.stderr)
        return 2
    if pin_requested:
        manifest = pin(upstream, MANIFEST)
    problems = audit(ROOT, upstream, manifest)
    if problems:
        _print_problems("::error:: ", problems)
        print(f"[scaffold_gate] FAIL ({len(problems)} problem(s))", file=sys.stderr)
        return 1
    print(
        f"[scaffold_gate] OK ({len(manifest.get('checked', {}))} file(s) match v{tag}, "
        f"{len(manifest.get('tolerated', []))} declared fork(s))"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pin", action="store_true", help="regenerate checked from the pinned upstream tree")
    parser.add_argument("--selftest", action="store_true", help="prove every rule can fail on its own fixture")
    parser.add_argument("--list", action="store_true", help="show the scaffold contract summary")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()

    try:
        config = _load_pyseed_config(ROOT)
        manifest = load_manifest()
    except Exception as exc:
        print(f"[scaffold_gate] error: {exc}", file=sys.stderr)
        return 2

    if args.list:
        _print_contract(config, manifest)

    if config.get("is_template") and args.pin:
        manifest = pin(ROOT, MANIFEST)
        print(f"[scaffold_gate] pinned {len(manifest.get('checked', {}))} template-surface file(s) from the local tree")

    template_issues = _template_text_problems(ROOT, manifest)
    if template_issues:
        _print_problems("::error:: ", template_issues)
        print(
            f"[scaffold_gate] FAIL ({len(template_issues)} template_text problem(s))",
            file=sys.stderr,
        )
        return 1

    if config.get("is_template"):
        print("[scaffold_gate] template repository: upstream comparison skipped (template mode); template_text pins OK")
        return 0

    return _audit_downstream(config, manifest, pin_requested=args.pin)


if __name__ == "__main__":
    raise SystemExit(main())
