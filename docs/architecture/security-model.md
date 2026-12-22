# Security model

AskMe runs on a local machine and protects local data and state across three trust boundaries: browser ↔ daemon, host Agent ↔ daemon, and daemon ↔ external tools. The design is recorded in ADR-004, ADR-013, and ADR-014.

## Local HTTP security

- **Loopback only**: `server.host` accepts only `127.0.0.1`, `localhost`, or `::1`. Requests with a non-loopback `Host` header are rejected (`HOST_FORBIDDEN`).
- **Origin checks**: mutating requests with an `Origin` header must match the local origin (`ORIGIN_FORBIDDEN`).
- **Sessions**: panel sessions are issued via local-only endpoints (`/api/v1/auth/local-session`), one-time pairing codes (`askme pair`), or one-time launch tickets issued by host tools. Session tokens are random and stored only as SHA-256 hashes; cookies are `HttpOnly` and `SameSite=Strict`.
- **CSRF**: mutating panel API calls require the per-session CSRF token in the `X-AskMe-CSRF` header; `GET /api/v1/session` rotates and returns the token. Missing/wrong tokens return `CSRF_INVALID`.
- **Runtime tokens**: host and CLI access use bearer tokens stored in `<data-dir>/runtime/agent.token` and `cli.token` with constant-time comparison. Tokens are never stored in config, logs, or the database.
- **Content Security Policy**: the workbench is served with `script-src 'self'` (no inline scripts), so the i18n runtime and modules load as external files. All dynamic text is written with DOM text APIs; user/Agent content is not interpreted as HTML.
- **Panel leases**: Hermes panel mode uses a 20-second heartbeat lease; generic hosts activate a 12-hour lease. Without an active lease, mutating panel requests return HTTP 423 (`panelInactive`), preventing answers from being accepted with no Agent able to analyze them.

## Provenance and trust

The server derives provenance rather than trusting self-reported fields:

- **Answer origin** — panel answers are `PANEL_USER`; MCP answers submitted by a host are `HOST_REPORTED_USER_INPUT`.
- **Content form** — a verbatim substring of a referenced answer becomes `VERBATIM_QUOTE`; speculative kinds (belief, value, assumption, prediction) become `AGENT_INFERENCE` + `INFERENCE`; other analysis output becomes `STRUCTURED_SUMMARY`; quoted external evidence becomes `TOOL_EVIDENCE` + `EXTERNAL_EXCERPT`.
- **Activation clamping** — belief, value, and assumption nodes are never auto-activated; activation depends on policy, verification, sensitivity, and confirmation state.
- **Sensitivity** — `HIGHLY_SENSITIVE` info nodes are excluded from Context Packets; `SENSITIVE` nodes remain subject to budget and policy.
- **Premise checks and conflicts** — stored with explicit status enums and read-only in the current panel; do not trust Agent assertions of “confirmed”.

## Confirmations for high-impact operations

High-impact actions (currently exporting raw user quotes) require a confirmation challenge bound to an operation fingerprint (purpose, task, format, revision, and related fields). Host-submitted confirmed flags are not accepted; the challenge must be created and approved through the panel session, or the action must be initiated directly by a panel session. Challenges expire and are single-use.

## Context boundaries

The Context Packet is filtered and budgeted:

- Only active/visible info versions are eligible; `HIGHLY_SENSITIVE` nodes are omitted.
- Character budget (`context.char_budget`, default 12000) and learning budgets limit size; truncations are reported in `budgets.truncations`.
- Raw user text appears only in bounded fields with `data_handling.contains_raw_user_text=true`.
- The packet includes `output_language` and `language_directive` so the host writes in the user's language without translating source content.

## External tools

AskMe's default policy is local-first:

- `tools.external_retrieval_enabled` defaults to `false`.
- `ToolAuthorizationPolicy` (`src/askme/domain/tool_policy.py`) classifies tools into local compute, public read, write, payment, sensitive send, high impact, and unknown. Local compute is allowed; external access is denied when disabled; low-risk public reads may run automatically when enabled; writes, payments, sensitive sends, high-impact, and unknown tools require confirmation.
- The interface and unit tests exist; external tool execution is planned for a later phase. Hosts must not treat their own tool calls as authorized by AskMe.

## Secrets and repository hygiene

- Never commit `.env`, `auth.json`, databases, `~/.askme`, runtime tokens, or private word lists.
- Internal notes, evidence, and screenshots live in a gitignored directory and are rejected by `scripts/privacy_scan.py` if force-added.
- To rotate runtime tokens: stop the daemon, delete token files under `runtime/`, and run `askme init`.
- Report vulnerabilities privately through GitHub Security Advisories; see [SECURITY.md](../../SECURITY.md).

## Related documents

- [Context and analysis](context-and-analysis.md)
- [Host protocol](host-protocol.md)
- [ADR-004](../adr/ADR-004-local-security.md), [ADR-013](../adr/ADR-013-source-provenance-authorization.md), [ADR-014](../adr/ADR-014-tool-authorization-policy.md)