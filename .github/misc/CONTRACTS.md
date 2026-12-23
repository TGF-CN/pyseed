# pyseed Contracts

`pyproject.toml` is the single source of truth and the only consumer-facing configuration entry.
All project-specific switches live in `[tool.pyseed]` (`schema = 1`) and are read only through
`.github/misc/meta.py`; build tooling, gates and CI never define a second copy.

## Ownership zones

| Zone | Paths | Owner | Change rule |
|---|---|---|---|
| Template surface | patterns in `.github/misc/scaffold-paths.txt` (workflows, generic tooling under `.github/misc/`, skills, editor/devcontainer) | upstream template | modify only via `tolerated` + `patches/scaffold-forks.patch` in `.github/project/scaffold.json` (G1–G7, budget ratchet) |
| Project surface | `pyproject.toml`, `src/`, `tests/`, `README.md`, `docs/`, `.github/project/**`, `workspace/` | consuming project | free to edit; not counted as scaffold drift |
| Template text | `LICENSE`, `NOTICE` | upstream template, byte-pinned | hashed in `scaffold.json:template_text` (G5); never edit; third-party notices go to `.github/misc/THIRD_PARTY_NOTICES.md` |

`[tool.pyseed].is_template` is `true` only in the upstream pyseed repository. Template
instantiation flips it to `false` and renames `src/pyseed/` to `src/<import_name>/`.

## `[tool.pyseed]` fields

| Field | Meaning / default |
|---|---|
| `schema` | contract version; must be `1` |
| `is_template` | `true` only for the upstream template repo; instance identity checks key off this |
| `import_name` | Python package directory under `src/`; defaults to the normalised `[project].name` |
| `scaffold` | pinned template release version used by `scaffold_gate.py` |
| `template_repository` | upstream GitHub repository (`owner/repo`) used to fetch pinned releases |
| `coverage.all` | minimum line coverage floor (hit/found counts, ratchet-only: raise with tests, lower only with reason) |
| `coverage.core_scopes` | optional path prefixes for scope reports |
| `imports.budget_ms` / `imports.forbidden` | lazy-umbrella load guard: median `import <package>` budget (default `100.0` ms) and third-party modules that must not load eagerly (default `PySide6`, `pyqtgraph`, `streamlit`); checked by `gates.py imports` |
| `cython.scope` | explicit subset of `src/` `.py` files Cythonized for source protection; absent/empty = no encryption, all source public; non-empty enables platform-specific wheels and disables sdist publication by default (`cython.allow_sdist = true` explicitly permits it with a warning). Pure `.py` + `.pyx` uses `foreign.extensions[].language = "cython"` instead |
| `foreign.extensions` | non-Python source declarations (`c`, `cpp`, `cython`, `fortran`): each maps `module`, `language`, `sources`, optional `headers`, required `.pyi` `stub` at `src/<module path>.pyi`; template examples live in `_native/{c,cython,swig}/` and modules `<pkg>._native._native_c` / `<pkg>._native._fast`; absent/empty = pure Python project |
| `interop.backend` / `interop.targets` | SWIG (or registered equivalent) external-API targets (`csharp`, `java`, `lua`, `ruby`, `go`; unknown/assembly targets rejected); requires a C ABI source under `foreign.extensions`; interface example `_native/swig/_api.i`; empty = disabled |
| `gui.desktop` / `gui.web` | independent optional GUI toggles; `desktop` = `PySide6-Essentials` + pyqtgraph only (install the `PySide6` namespace, not full Addons); `web` = Streamlit only in a container; both false by default. When enabled they require matching extras and `[project.scripts]` entries; enabled GUI sources are included in the wheel while installers/containers remain separate artifacts, and sources under `gui/{desktop,web}/` must stay independent of core (`gates.py gui-contract`). Desktop packages carry `licenses/` (project license, LGPL/GPL texts, dependency notices/source offer); MSI uses WixUI_InstallDir (license + path), DMG embeds a productbuild PKG wizard (license + destination), deb stays fixed-path/non-interactive with `/usr/share/doc/<pkg>/copyright` |
| `release.platforms` | target platforms for the headless wheel matrix and the `:art:` desktop package matrix (default `linux`, `windows`, `macos`); web remains Linux-only |
| `release.github` | mandatory GitHub Release publishing leg (boolean, default `true`); `false` fails config because semantic-release always creates the tag and GitHub Release |
| `release.pypi` | optional PyPI Trusted Publishing leg (boolean, default `false`); the `publish-pypi` job is skipped unless explicitly set to `true` |
| `workflow_triggers.*` | standing permission switches for CI pipelines (`build`, `tests`, `docs`, `security_scan`, `release`, `gui_package`); commit emoji supply intent; single-token canonical mapping lives in `.github/misc/gitmoji.json` |

Unknown or malformed values fail loudly (`python .github/misc/gates.py config` / `metadata`).

## `src/` template-level constraints (enforced by `gates.py layout` / `metadata`)

1. `src/` contains exactly one top-level package directory: `src/<import_name>/` with `__init__.py`.
2. Non-public implementation lives under `src/<import_name>/_private/` (or `_`-prefixed modules);
   public modules outside `_private` may not import `_private`; consumers never see `_private` in
   the public API contract or docs.
3. `src/<import_name>/__init__.py` is a thin lazy umbrella (`__all__`, `_LAZY`,
   `__getattr__`, `__dir__`; `__version__` is also lazy from `_private/version.py`). Public API
   symbols are registered in `.github/misc/contracts/public_api.json` with `provider`
   (`module:attr`), `lazy` and a reason; `CHECKLIST.md` is generated. `gates.py imports` checks
   eager imports, provider consistency, forbidden modules and the import-time budget.
   The template ships consumer layout examples: `src/<import_name>/hello/` (`__init__.py` +
   `greeting.py`) for a subpackage and `src/<import_name>/hello_module.py` for a single module.
   Never place a same-named `hello.py` beside `hello/` (the package shadows the module). Every
   directory containing `.py`/`.pyi` requires `__init__.py`; build-source-only `_native/{c,cython,swig}`
   buckets are exempt.
4. `py.typed` stays at the package root; native/Cython modules ship a matching `.pyi` stub at
   `src/<module path>.pyi`; `gates.py stubs` runs `mypy.stubtest` when extensions are configured.
5. Instances (`is_template=false`) may not keep `pyseed` in the package name, `src/pyseed/` or
   project files; template tooling never hardcodes the package name.
6. `src/<import_name>/gui/{desktop,web}/` skeletons are independent of the project package/core;
   GUI code may not import `<import_name>` and core may not import `gui` (`gates.py gui-contract`).
   `tests/gui` loads app files directly.

## File placement (R15)

Root whitelist (`gates.py layout`): `pyproject.toml`, `README.md`, `LICENSE`, `NOTICE`,
`.gitignore`, `.editorconfig`, `pylock.toml`, and a semantic-release-generated `CHANGELOG.md`
(never hand-edited).
Everything else lives under `.github/misc/` (gates, configs, semantic-release/commitlint, contracts,
templates), `.github/workflows/`, `.github/project/` (downstream private gates + patches),
`.github/skills/`, `src/`, `tests/`, `docs/`, `.vscode/`, `.devcontainer/`.

## Tools & environment

No environment manager is assumed: `venv + pip`, `conda`, `mamba` and `uv` all work.
Dev dependencies are `[project.optional-dependencies].dev`; CI runs the same
`.github/misc/gates.py` entry point used locally. Exit codes: `0` clean, `1` gate failure,
`2` setup error. Dependency installs are locked: `pylock.toml` (PEP 751) is committed for
lock detection, and CI/container installs use the hash-locked exports under
`.github/misc/requirements/{build,dev,test,docs}.txt` with
`pip install --only-binary :all: --require-hashes -r`. Regenerate them with `uv export`
from the local (gitignored) `uv.lock` after changing dependencies. Every locked
requirement must publish a wheel; sdist-only tools (for example `actionlint`, whose
`actionlint-py` package never ships wheels) are installed as checksum-pinned binaries by
`.github/misc/install_gitleaks.py` and `.github/misc/install_actionlint.py` instead of
being declared as pip dependencies. When `gui.web = true`,
the container build additionally reads the project-owned
`.github/project/requirements-web.txt` hash-locked requirements file (generated from the
`web` extra); web packaging fails with setup error `2` when it is missing.

## Gates

`.github/misc/gates.py <gate>`: `metadata`, `config`, `layout`, `neutral`, `imports`,
`gui-contract`, `ci-policy`, `docs-contract`, `api`, `stubs`, `lint`, `format`, `types`, `test`,
`build`, `package headless|desktop|web` (`cli` is a deprecated alias for `headless`), `scaffold`,
`all`, `selfcheck` (append `--selftest` where supported; `selfcheck --selftest` runs every
data-gate fixture suite). `scaffold_gate.py` implements G1–G7, `--pin`, `--selftest`, `--list`,
`SCAFFOLD_SOURCE` and the offline baseline.

## CI wiring

`ci-orchestrator.yml` is the sole event-entry workflow (`push`, `pull_request`,
`workflow_dispatch` with `simulate_messages`, `package_name`, `import_name`). Every other
workflow declares only `workflow_call`; `ci-policy` verifies that local targets exist, every
reusable workflow is called by the orchestrator, every orchestrator job appears in dashboard
`needs` and `RESULTS`, and trigger mapping/`metadata-controller.yml` outputs stay consistent.
`template-bootstrap.yml` and `gui-package.yml` are reusable workflows called as orchestrator
jobs. The dashboard renders `bootstrap`, `gui_package`, `cancelled` (not a failure) and all
selected/skipped lines. Release publishing is split into a mandatory GitHub Release leg
(`release.github = true`) and an optional PyPI leg (`release.pypi`, default `false`);
`publish-pypi` is skipped unless explicitly enabled. `:art:` GUI packaging is additive: not PR
shift-left, not a release blocker; desktop legs follow `release.platforms`, web uses Docker
plus an optional Podman fifth leg controlled by repository variable `PYSEED_GUI_PODMAN=true`.
When the docs switch is enabled, docs is forced and required for release verification; the full
release and signing checklist lives in `docs/sphinx/source/reference/release-checklist.rst`.

## Documentation & Gallery contract

- `docs/build.py` is the single documentation build entry (`python docs/build.py`), defines
  `_validate_doc_sources` (HeT-AI-Gallery tree-sync marker), runs Sphinx in strict mode, outputs
  `docs/sphinx/build/html/`, and stages `docs/images/` into `docs/sphinx/images/` for
  `html_logo = '../images/OUT_logo.svg'` and `html_favicon = '../images/ALL_logo.jpg'`.
  Source assets use neutral names (`docs/images/logo.svg`, `docs/images/favicon.jpg`);
  `OUT_logo.svg` and `ALL_logo.jpg` remain generated Gallery-compatible output names.
  `docs/images/ALL_title_card.png` keeps its exact name and is copied to `_images/`; the
  output validator requires both icon and logo. `docs/sphinx/source/_static/custom.css` is
  loaded via `html_static_path = ['_static']`.
- Documentation is separated from implementation: no `sphinx.ext.autodoc`, `viewcode` or
  `linkcode`; `html_show_sourcelink = False`, `html_copy_source = False`; API pages render from
  static contract + `.pyi` stubs without importing the package; `informatics` is not a required
  dependency.
- Gallery registration (in `HeT-AI-Gallery`): `config/repos.yml` + `config/gallery.json`; the
  gallery workflow clones the repo and runs `docs/build.py` (Ubuntu-only in our own CI too).

## Bootstrap / instantiation

`triggers.py` computes a `bootstrap` decision (template-creation initial push with `event.created`
or zero `before`, or an explicit `workflow_dispatch` `package_name`/`import_name` override; upstream
template and initialized projects return false). The orchestrator calls the reusable
`template-bootstrap.yml` as the `bootstrap` job; normal jobs skip while bootstrap runs and the
unified dashboard includes the `bootstrap` row. Bootstrap reads `github.event.repository.name`
(user-entered e.g. `aaa`) from the native event payload via `$GITHUB_EVENT_PATH`, runs
`.github/misc/init.py` (structured rename, no blind sed), sets `is_template=false`, rewrites
README/PyPI/GitHub links and metadata, materializes `.agents/skills` via `skillkit sync` and
commits both in one non-release `chore(:wrench:)` commit. After push, bootstrap dispatches a
simulated full CI verification run via `workflow_dispatch` (works around GitHub's GITHUB_TOKEN
push event suppression). Local `.github/misc/init.py --name ...` is available and also
materializes `.agents/skills`; template surface files are never modified by init (scaffold gate
stays green).
