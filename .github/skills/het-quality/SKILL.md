---
name: het-quality
description: "Quality and DevSecOps gate workflow. Use for ruff, mypy strict, gitleaks, workflow policy, pip-audit, SARIF reports and project-owned gate hooks. 质量与安全门禁：ruff、mypy、密钥扫描、工作流策略、依赖审计、SARIF 报告和项目私有门禁钩子。"
argument-hint: "Which quality or security question should be checked? / 要检查哪项质量或安全问题？"
user-invocable: true
license: Apache-2.0
---

# S4 · het-quality — Quality（质量）

- Run the shared gates: `lint` (ruff with `S` security rules), `format --check`, `types`
  (mypy strict), `config`, `metadata`, `layout`, `neutral`, `imports`, `gui-contract`,
  `ci-policy`, `docs-contract`, `api`, `selfcheck`.
- `ci-policy` includes the workflow wiring gate: only `ci-orchestrator.yml` may declare
  event triggers, every reusable workflow must be called by it, every orchestrator job
  must appear in dashboard needs/RESULTS, and trigger mapping/controller outputs must be
  consistent. It needs PyYAML (installed in the schema preflight job).
- CI security line: gitleaks and actionlint (checksum-pinned binaries fetched by
  `.github/misc/install_gitleaks.py` / `install_actionlint.py`, since the Python
  `actionlint-py` distribution is sdist-only and cannot be installed with
  `--only-binary :all:`), zizmor, pip-audit, conditional native lint when foreign C/C++
  sources are configured, plus SAST SARIF reporting. Required quality gates must block;
  report-only layers upload SARIF without masking required failures.
- `.github/misc/.pre-commit-config.yaml` runs the same local entry points; CI never
  auto-fixes.
- Downstream private gates belong under `.github/project/` and are invoked through an
  executable `.github/project/ci.sh`; absence prints a notice instead of failing.
- Never dump the whole secrets context in workflows; the ci-policy gate rejects
  `toJSON(secrets)`, bare action refs and moving branch refs.
