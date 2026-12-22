# AskMe schemas

This directory is the single source of truth for machine-readable contracts. Documentation under `docs/contracts/` explains these files; update the schema, contract tests, and documentation together.

| File | Purpose | Version / notes |
|---|---|---|
| [`askme-common.v1.schema.json`](askme-common.v1.schema.json) | Shared definitions: IDs, timestamps, revision, source refs | v1 |
| [`analysis-delta.v1.1.schema.json`](analysis-delta.v1.1.schema.json) | Structured analysis increment submitted by host Agents | v1.1; `additionalProperties: false` |
| [`initial-candidates.v1.1.schema.json`](initial-candidates.v1.1.schema.json) | Opening question batch | v1.1 |
| [`context-packet.v1.schema.json`](context-packet.v1.schema.json) | Context Packet assembled for the host Agent, including `output_language` and `language_directive` | v1 |
| [`mcp-tools.v1.json`](mcp-tools.v1.json) | Machine-readable MCP tool catalog (33 contract tools, 20 `phase1_exposed`) and input/result schemas | catalog v1.1 |
| [`mcp-envelope.v1.schema.json`](mcp-envelope.v1.schema.json) | MCP tool response envelope | v1 |
| [`domain-events.v1.json`](domain-events.v1.json) | Event envelope schema and event payload whitelist | v1 |
| [`policy-manifest.v1.schema.json`](policy-manifest.v1.schema.json) | Policy-pack manifest schema validated at load time | v1 (moved here from the historical package) |
| [`host-binding.v1.schema.json`](host-binding.v1.schema.json) | Host binding records | v1 |
| [`host-outbox.v1.schema.json`](host-outbox.v1.schema.json) | Host outbox records | v1 |
| [`host-work-item.v1.schema.json`](host-work-item.v1.schema.json) | Work items (`OPENING` / `ANALYSIS` / `RESULT`) | v1 |
| [`host-delivery-attempt.v1.schema.json`](host-delivery-attempt.v1.schema.json) | Delivery attempt records | v1 |
| [`result-request.v1.schema.json`](result-request.v1.schema.json) | Result request and barrier state | v1 |
| [`result-artifact.v1.schema.json`](result-artifact.v1.schema.json) | Immutable versioned result artifact | v1 |
| [`result-claim.v1.schema.json`](result-claim.v1.schema.json) | Source claims extracted from result content | v1 |

## Evolution rules

1. JSON Schema files are validated by `tests/contracts/test_phase0_contracts.py` (meta-validity, examples, minimal instances, and catalog counts).
2. Breaking changes require a new versioned schema or an optional additive field plus updated contract tests; do not silently change required fields or enum values.
3. `mcp-tools.v1.json` keeps all 33 contract tools for compatibility; only tools marked `phase1_exposed: true` are registered by the runtime bridge (currently 20).
4. The legacy `analysis-delta.v1.schema.json` baseline has been retired; current contracts use `analysis-delta.v1.1.schema.json`.
5. Migration files live in `migrations/` and are append-only; `schema_migrations` records checksums.