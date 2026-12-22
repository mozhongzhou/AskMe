# Contracts guide

`schemas/` is the single source of truth for machine-readable AskMe contracts. This directory explains them; if a guide and a schema disagree, the schema and contract tests win.

## Schema map

| Schema | Responsibility | Current version |
|---|---|---|
| `askme-common.v1.schema.json` | Shared IDs, timestamps, revision, source refs | v1 |
| `analysis-delta.v1.1.schema.json` | Structured host analysis increment | v1.1 |
| `initial-candidates.v1.1.schema.json` | Opening candidate set | v1.1 |
| `context-packet.v1.schema.json` | Context Packet given to hosts, including `output_language` and `language_directive` | v1 |
| `mcp-tools.v1.json` | 33 MCP tool contracts and schemas; 20 marked `phase1_exposed` | catalog v1.1 |
| `mcp-envelope.v1.schema.json` | Tool response envelope (`ok: true` with `result`, or `ok: false` with `error`) | v1 |
| `domain-events.v1.json` | Event envelope and event payload whitelist | v1 |
| `policy-manifest.v1.schema.json` | Policy-pack manifest validation (used by the loader) | v1 |
| `host-binding.v1.schema.json` | Task-to-host bindings | v1 |
| `host-outbox.v1.schema.json` | Outbox projection of work items | v1 |
| `host-work-item.v1.schema.json` | `OPENING` / `ANALYSIS` / `RESULT` work items | v1 |
| `host-delivery-attempt.v1.schema.json` | Delivery attempt records | v1 |
| `result-request.v1.schema.json` | Result request and barrier state | v1 |
| `result-artifact.v1.schema.json` | Immutable versioned result artifacts | v1 |
| `result-claim.v1.schema.json` | Result claims with source references | v1 |

See also [`schemas/README.md`](../../schemas/README.md).

## Guides

- [analysis-delta.md](analysis-delta.md) — fields, validation, provenance, and commit rules for AnalysisDelta v1.1.
- [mcp-tools.md](mcp-tools.md) — exposed MCP tools, envelope, errors, and bridge behavior.
- [state-machines.md](state-machines.md) — Task, Question, Answer, Analysis, Candidate, InfoNode, Conflict, WorkItem, Result, and turn derivation.
- [domain-model.md](domain-model.md) — entities, relationships, provenance, learning state, and identifiers.

## Evolution rules

- Adding an optional field is allowed when every consumer tolerates its absence; update the schema, examples, contract tests, and docs.
- Changing required fields, enum values, or semantics requires a new versioned schema (for example `v1.2`) and a migration/compatibility path.
- `mcp-tools.v1.json` retains all 33 tools for catalog compatibility. Exposed tools are those with `phase1_exposed: true` (currently 20).
- Events are append-only; new event types must be added to the whitelist in `schemas/domain-events.v1.json` with tests.
- Migrations are append-only (currently `0001`–`0013`); do not edit applied files.
- Error codes in `src/askme/errors.py` are part of the contract. UI-localized errors may include `details.message_key` and `details.params`; canonical `message` strings remain for backward compatibility.
- Markdown output from the server localizes boilerplate with `src/askme/i18n.py`; user and Agent content stays in its original language.
- Host tools and skill instructions use `output_language`/`language_directive` from the Context Packet; instructions themselves are written in Chinese but must not force Chinese output.