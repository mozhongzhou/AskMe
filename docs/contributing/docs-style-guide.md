# Documentation style guide

## Goals

Public documentation describes **current** behavior accurately, helps new users and contributors find the right entry point quickly, and does not leak internal working records.

## Directory and naming

- Public docs live under `docs/` with ASCII kebab-case filenames. Chinese translations use the `.zh-CN.md` suffix.
- ADR files keep the existing `ADR-NNN-slug.md` pattern under `docs/adr/`.
- Organize by audience: `getting-started/`, `user-guide/`, `architecture/`, `contracts/`, `contributing/`, and `adr/`.
- Do not create new files under historical paths; history lives outside the public tree.

## Status and language

- **Current** documents (getting-started, user-guide, architecture, contracts) describe the code as it is now. Do not include process logs, dates of internal discussions, or “to be decided” notes unless a user-facing config is explicitly provisional (link to ADR-012).
- **Reference** documents (ADRs) record decisions at the time. Do not rewrite accepted ADR bodies; add an `## Errata` section when counts, paths, or behavior changed.
- **Historical** material is kept locally in a gitignored directory and is never linked from public docs.
- English is the primary language for the project facade, contributing, architecture, and contracts. User guides and getting-started guides provide Simplified Chinese pairs (`.zh-CN.md`) with a language switch line at the top.
- ADRs may remain in their original language; new ADRs should include an English title and summary.

## Links and paths

- Use relative Markdown links for documents and schema files; verify they resolve.
- When referring to repository paths in backticks (for example `src/askme/cli.py`), make sure the path exists. Use angle brackets or descriptive text for placeholders (for example `migrations/NNNN_name.sql` or `migrations/000N_*.sql`).
- Never link to internal/ignored directories in public documents. The only permitted mention is the maintenance rule explaining that `docs/internal/` is gitignored, not tracked, and not distributed with the repository (see [docs/README.md](../../docs/README.md)).
- Prefer linking to `schemas/` and `docs/contracts/` rather than copying large schema definitions.

## Numbers and claims

- Do not hard-code test counts (“N passed”) in documentation; refer to CI or the command.
- MCP tool counts: 33 contract tools, 20 exposed. Migrations are `0001`–`0013` unless updated in the same change.
- Version numbers in prose must match `pyproject.toml` and `src/askme/__init__.py`; the release checklist covers all version locations.
- When behavior is configurable, state the default and the configuration key instead of promising a fixed value.

## Contracts and code references

- `schemas/` is the source of truth. When changing fields, events, MCP tools, or Context Packet fields, update the schema, migrations if needed, tests, and the relevant contract/architecture guide in the same change.
- UI terminology should match user-facing labels in `src/askme/web/i18n/en.json` or `zh-CN.json` (for example task modes “Handoff” / “Coach”, built-in questioning methods `handoff` / `coach`).
- Describe language behavior accurately: UI language follows the browser/switch; content language follows the user's dominant language via `output_language` / `language_directive`; AskMe never machine-translates content.

## Maintenance workflow

1. Add or update the document.
2. Link it from [docs/README.md](../../docs/README.md) or a section index (`docs/adr/README.md`).
3. Run `uv run python scripts/docs_check.py` and `uv run python scripts/check_i18n.py`.
4. Run `uv run python scripts/privacy_scan.py`.
5. Keep changes focused; do not mix documentation restructuring with unrelated code changes.

## What docs_check verifies

- Every public document under `docs/` is indexed from `docs/README.md` or a section index.
- Relative Markdown links and backticked repository paths resolve.
- No public document references internal paths (outside the permitted gitignored explanation).
- Public filenames follow the naming rules.
- `docs/internal/` is not tracked by git.
- Version consistency across `pyproject.toml`, `src/askme/__init__.py`, `CHANGELOG.md`, `README.md`/`README.zh-CN.md`, integration plugin manifests, and the workbench asset `?v=`. `plugin/askme_host/plugin.yaml` is checked against `PLUGIN_VERSION` (the plugin has its own version independent from the app version).
- MCP exposed tool counts mentioned in docs match `schemas/mcp-tools.v1.json`; migration numbering is contiguous.
- Documentation does not contain hard-coded pytest pass counts.