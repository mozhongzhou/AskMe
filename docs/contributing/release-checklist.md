# Release checklist

Use this checklist before tagging or publishing a release. Release actions (tags, pushes, repository creation, deletions) require explicit owner authorization.

## 1. Version synchronization

Update every version location consistently:

- [ ] `pyproject.toml` `[project] version`
- [ ] `src/askme/__init__.py` `__version__`
- [ ] `CHANGELOG.md` latest release heading (and add entries/notes for the release)
- [ ] `README.md` / `README.zh-CN.md` current version mention
- [ ] `plugin/askme_host/plugin.yaml` `version` and `plugin/askme_host/__init__.py` `PLUGIN_VERSION`
- [ ] Integration plugin manifests (`integrations/claude-code/askme/.claude-plugin/plugin.json`, `integrations/codex/askme/.codex-plugin/plugin.json`) if versioned
- [ ] `src/askme/web/workbench.html` asset `?v=` version (consistent across all assets)
- [ ] `scripts/docs_check.py` version checks pass

## 2. Contracts and migrations

- [ ] Schema changes are in `schemas/` with contract tests updated.
- [ ] New migrations are append-only (`migrations/NNNN_*.sql`), numbered contiguously, and tested.
- [ ] `schemas/mcp-tools.v1.json` still lists 33 tools with 20 `phase1_exposed` unless an intentional contract change is documented.
- [ ] `docs/contracts/` and `docs/architecture/` describe current behavior; ADR Errata added if a prior decision changed.
- [ ] Skill source edited in `skills/askme/SKILL.md` only; run `uv run python scripts/sync_integrations.py` and `--check`.

## 3. Automated checks

```bash
uv sync --extra dev
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
uv run python scripts/sync_integrations.py --check
uv run python scripts/check_katex_content.py --self-test
for f in src/askme/web/i18n/runtime.js src/askme/web/workbench-graph-core.js \
         src/askme/web/workbench-results.js src/askme/web/workbench-learning.js \
         src/askme/web/workbench-math.js src/askme/web/workbench.js; do
  node --check "$f"
done
```

- [ ] All checks pass locally and in CI.
- [ ] `scripts/privacy_scan.py` scans tracked plus untracked non-ignored workspace files by default; `--tracked` is available for a tracked-only scan.
- [ ] Optional browser smoke performed with a temporary data directory and free port (see [manual-testing.md](manual-testing.md)); no personal data in screenshots. The optional real-browser i18n smoke requires Node.js ≥ 22.
- [ ] KaTeX content checks pass (`scripts/check_katex_content.py --self-test` or `--db <askme.db>` / `.cjs`) if content changed.

## 4. Packaging verification

```bash
uv build
uv run python scripts/wheel_smoke.py --wheel dist/askme-0.3.0rc1-py3-none-any.whl
```

- [ ] Wheel is produced under `dist/`; `fastapi` and `uvicorn` are base dependencies, so a plain wheel install (no extra) can run `askme serve`, and the empty `server` extra remains accepted only as a compatibility alias.
- [ ] Wheel contains `askme/_data/schemas/` (including `policy-manifest.v1.schema.json`), `askme/_data/migrations/`, `askme/_data/policies/`, and the static web assets (`i18n/en.json`, `zh-CN.json`, `runtime.js`, JS/CSS, vendor files).
- [ ] Install the wheel in a clean venv (no source checkout on `PYTHONPATH`, temporary `ASKME_HOME`, free port): `askme init`, `askme serve` → `/healthz`, `askme mcp-stdio` `tools/list` + `askme_list_workspaces` all succeed. `scripts/wheel_smoke.py` automates this and verifies the wheel contents.
- [ ] The wheel does not bundle `skills/`, `plugin/`, or `integrations/`; those are copied from a source checkout (state this where wheel installs are documented).
- [ ] No historical/internal docs (gitignored `docs/internal`, `scratch`, Phase 0 / v1.1 baseline packages) or legacy frontend files are bundled in the wheel or sdist (`unzip -l` / `tar -tzf`).

## 5. Privacy and repository hygiene

- [ ] `scripts/privacy_scan.py` passes (default scan covers tracked and untracked non-ignored workspace files, including not-yet-added new files; `--tracked` is optional).
- [ ] `git status --short` contains only intended changes.
- [ ] `git ls-files docs/internal` is empty; no internal records, screenshots, logs, databases, tokens, `.env`, or local paths are tracked.
- [ ] No private profile names or machine-specific paths appear in changes.
- [ ] `.privacy-words.local` is untracked and never printed.

## 6. Documentation and changelog

- [ ] `CHANGELOG.md` entries describe external behavior and note superseded historical statements; no contradictions.
- [ ] All new docs are indexed in `docs/README.md` and pass `scripts/docs_check.py`.
- [ ] `docs/contributing/release-checklist.md` itself is up to date.
- [ ] License and `THIRD_PARTY_NOTICES.md` are accurate for any added dependencies or vendored assets.

## 7. Publish (with explicit authorization)

- [ ] Commit/tag/push only after explicit owner approval.
- [ ] Verify CI on the release commit.
- [ ] Announce release notes drawn from `CHANGELOG.md`.