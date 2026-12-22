# AskMe documentation

AskMe is a local-first interview engine with a standalone web workbench. The server is deterministic; a host Agent (Hermes, Claude Code, Codex, or any MCP client) performs reasoning through MCP or the Host Bridge.

## Choose an entry point

| I want to… | Read |
|---|---|
| Install and run AskMe for the first time | [getting-started/quickstart.md](getting-started/quickstart.md) · [中文](getting-started/quickstart.zh-CN.md) |
| Deploy AskMe + Hermes plugin with a verification checklist | [getting-started/deployment.md](getting-started/deployment.md) · [中文](getting-started/deployment.zh-CN.md) |
| Set up the optional Hermes plugin | [getting-started/hermes-plugin.md](getting-started/hermes-plugin.md) · [中文](getting-started/hermes-plugin.zh-CN.md) |
| Connect Claude Code, Codex, or another MCP Agent | [getting-started/other-agents.md](getting-started/other-agents.md) · [中文](getting-started/other-agents.zh-CN.md) |
| Use the workbench | [user-guide/workbench.md](user-guide/workbench.md) · [中文](user-guide/workbench.zh-CN.md) |
| Understand task modes (Handoff vs. Coach) | [user-guide/modes.md](user-guide/modes.md) · [中文](user-guide/modes.zh-CN.md) |
| Choose a learning strategy or enhancer | [user-guide/learning-strategies.md](user-guide/learning-strategies.md) · [中文](user-guide/learning-strategies.zh-CN.md) |
| Understand questioning methods and custom instructions | [user-guide/questioning-methods.md](user-guide/questioning-methods.md) · [中文](user-guide/questioning-methods.zh-CN.md) |
| Generate, version, and export results | [user-guide/results-and-exports.md](user-guide/results-and-exports.md) · [中文](user-guide/results-and-exports.zh-CN.md) |
| Understand local data, privacy, and deletion boundaries | [user-guide/data-and-privacy.md](user-guide/data-and-privacy.md) · [中文](user-guide/data-and-privacy.zh-CN.md) |
| Troubleshoot common issues | [user-guide/faq.md](user-guide/faq.md) · [中文](user-guide/faq.zh-CN.md) |
| Understand the current architecture | [architecture/overview.md](architecture/overview.md) |
| Learn about storage, events, and recovery | [architecture/storage-and-recovery.md](architecture/storage-and-recovery.md) |
| Learn about the security model and provenance | [architecture/security-model.md](architecture/security-model.md) |
| Learn how Context Packets and AnalysisDelta work | [architecture/context-and-analysis.md](architecture/context-and-analysis.md) |
| Learn about MCP tools, Host Bridge, work items, and bindings | [architecture/host-protocol.md](architecture/host-protocol.md) |
| Learn how the deterministic learning engines work | [architecture/learning-engine.md](architecture/learning-engine.md) |
| Learn about the zero-build frontend and i18n runtime | [architecture/frontend.md](architecture/frontend.md) |
| Read contract guides (schemas remain authoritative) | [contracts/README.md](contracts/README.md) |
| Review accepted architecture decisions | [adr/README.md](adr/README.md) |
| Contribute documentation, UI, translations, or a release | [contributing/docs-style-guide.md](contributing/docs-style-guide.md) · [contributing/i18n-guide.md](contributing/i18n-guide.md) · [contributing/ui-guide.md](contributing/ui-guide.md) · [contributing/manual-testing.md](contributing/manual-testing.md) · [contributing/release-checklist.md](contributing/release-checklist.md) |

## Document status

- **Current** — user guides, getting-started guides, architecture, and contracts describe the current code. When in doubt, `schemas/` and the tests are authoritative.
- **Reference** — architecture decision records (ADRs) explain decisions; some contain historical counts or Phase 1 wording. Where later changes altered numbers, paths, or scope, the ADR carries an `## Errata` section or a status pointer to current behavior; see [adr/README.md](adr/README.md) for the per-ADR status.
- **Historical** — older specifications, review reports, and update snapshots are kept in a gitignored local directory for maintainers and are not part of the public tree.

## Language policy

- English is the primary language for the project facade, contributing, architecture, and contract documents.
- User-facing guides and getting-started documents have Simplified Chinese versions using the `.zh-CN.md` suffix; each pair links to the other at the top.
- ADRs may remain in their original language; new ADRs should include an English title and summary.
- The web UI language follows `?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`. UI language is independent of content language: user text and Agent-generated content follow the user's dominant language and are never machine-translated.

## Maintenance rules

- Every new public document must be linked from this index (or a section index) and pass `uv run python scripts/docs_check.py`.
- Public filenames are ASCII kebab-case; Chinese translations use `.zh-CN.md`.
- Development logs, review evidence, and session handoffs go under `docs/internal/` (gitignored; not tracked and not distributed with the repository). Public documents must not link there.
- Contract changes start in `schemas/`; documentation under `docs/contracts/` is a guide, not the source of truth.
- Do not hard-code test counts in documentation; refer to CI or the test command instead.