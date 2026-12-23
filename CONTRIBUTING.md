# Contributing to AskMe

Thank you for helping improve AskMe. Before starting, read [README.md](README.md), [docs/README.md](docs/README.md), and the relevant files in `schemas/`.

## Development setup

Requirements: Python ≥ 3.12, [uv](https://docs.astral.sh/uv/), and Node.js ≥ 20 for JavaScript syntax checks and the i18n runtime test.

```bash
uv sync --extra dev
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
for f in src/askme/web/i18n/runtime.js src/askme/web/workbench-graph-core.js \
         src/askme/web/workbench-results.js src/askme/web/workbench-learning.js \
         src/askme/web/workbench-math.js src/askme/web/workbench.js; do
  node --check "$f"
done
```

`scripts/privacy_scan.py` scans every non-ignored workspace file by default (git-tracked files plus untracked files not excluded by `.gitignore`); pass `--tracked` to scan only the git index. Node.js ≥ 20 is enough for the checks above; the optional real-browser UI smoke (`tests/ui/run_i18n_smoke.py`) requires Node.js ≥ 22. CI runs the test suite on Python 3.12 and 3.14.6; local development uses `.python-version` (3.14.6) unless you override it with `uv sync --python <version>`.

Optional local browser smoke scripts live under `tests/ui/`. They are not required by CI and may depend on a locally installed browser.

## Principles

- **Contract first** — when changing data fields, events, MCP tools, Context Packet fields, or result schemas, update `schemas/`, migrations, and contract tests in the same change. `schemas/` is the single source of truth.
- **No LLM calls on the server** — analysis, candidates, and follow-up questions are produced by the host Agent; the server validates, persists, and projects.
- **Never bypass validation** — `AnalysisDelta` must pass schema and domain validation. Do not loosen reference integrity just to make a test pass.
- **Database changes** — add a new ordered migration `migrations/000N_*.sql`; never edit an applied migration; add migration tests.
- **Zero-build frontend** — `src/askme/web/` uses plain HTML/CSS/JS with no bundler. Keep script module order and bump the shared `?v=` asset version in `src/askme/web/workbench.html` when assets change.
- **Explicit i18n** — user-visible strings belong in `src/askme/web/i18n/en.json` and `zh-CN.json`, referenced from HTML via `data-i18n*` attributes or from JavaScript via `I18n.t()` / `tn()`. Do not add Chinese or English source literals to `workbench.html` or `workbench*.js`, and do not reintroduce runtime DOM scanning. Backend checks may return `details.message_key`; keep the legacy `message` text intact.
- **User text is protected** — never rewrite or machine-translate a user's answer, and do not assume generated content follows the UI language. The Context Packet provides `output_language` and `language_directive`; new Agent-facing instructions must preserve that contract.
- **Skill copies stay identical** — edit `skills/askme/` as the source of truth, then run `uv run python scripts/sync_integrations.py` (use `--check` in CI) to keep the Claude Code and Codex copies in sync.
- **Tests** — new features need automated tests; bug fixes should add a regression test. Do not hard-code test counts in documentation.
- **Documentation** — follow [docs/contributing/docs-style-guide.md](docs/contributing/docs-style-guide.md), update [docs/README.md](docs/README.md) for every new public document, and keep filenames ASCII kebab-case (Chinese translations use the `.zh-CN.md` suffix).

## Internal records

Development logs, stage reports, review evidence, screenshots, and session handoffs belong in `docs/internal/` (gitignored; not tracked and not distributed with the repository). Public documentation must not link to or cite that directory. Do not force-add it to git.

## Pull requests

`main` is protected: every change must go through a pull request and pass the required checks. Direct pushes to `main`, including by administrators, are blocked. Merge commits are disabled and a linear history is required.

### Workflow

1. Start a short-lived branch from up-to-date `main` (for example `fix/<topic>`, `docs/<topic>`, or `feat/<topic>`).
2. Commit your changes and push the branch.
3. Open a pull request against `main` and describe its purpose, what changed, and how you verified it (commands and results).
4. Wait for the three required checks to pass: `test (3.12)`, `test (3.14.6)`, and `wheel-smoke` (defined in `.github/workflows/ci.yml`).
5. Merge with **Squash and merge**. GitHub deletes the merged branch automatically.

### PR content

1. Describe the purpose, affected areas, and how you verified the change (commands and results).
2. Never include `.env`, `~/.askme`, databases, tokens, private word lists, or machine-specific absolute paths.
3. Run the full check list above, including `uv run python scripts/privacy_scan.py` (default: tracked + untracked non-ignored workspace files), `scripts/check_i18n.py`, and `scripts/docs_check.py`.
4. Keep each PR focused on one topic. UI changes should include before/after screenshots without personal data.
5. For packaging changes, verify `uv build` and confirm the wheel contains `schemas/`, `migrations/`, `policies/`, and the `askme/_data` runtime files.

## Reporting issues

Use the GitHub issue templates and include reproduction steps, expected vs. actual behavior, and environment details. Report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md).