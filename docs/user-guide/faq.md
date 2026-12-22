# FAQ and troubleshooting

English | [简体中文](faq.zh-CN.md)

## Installation and startup

**`uv run askme serve` says the port is in use.**  
Check `uv run askme status` and `uv run askme stop`, or change `[server] port` in `<data-dir>/config.toml` and restart.

**Where is my data? Can I use another directory?**  
Default is `~/.askme`. Use `--home <dir>`, `ASKME_HOME`, or `[storage] data_dir`. Run `askme init` after choosing a new home.

**The browser opens the welcome screen instead of the workbench.**  
The local session may have expired or the backend is unreachable. Click **Enter workbench** or retry; if the server is down, start `uv run askme serve`.

**I forgot or want to refresh access.**  
`uv run askme pair` creates a one-time pairing code for another local browser. `uv run askme auth revoke` revokes all panel sessions. To rotate runtime tokens, stop the daemon, delete `<data-dir>/runtime/*.token`, and run `askme init`.

## Workbench behavior

**Why does the panel show locked / HTTP 423?**  
There is no active panel lease. With Hermes, send `/askme` again (the lease expires after 20 seconds without heartbeats). With Claude Code/Codex/generic hosts, call `askme_host_open_panel` again.

**Why do I only see the core question after creating a task?**  
That is the two-stage opening. Click the core question, set the default questioning method, then click **Start asking**. AskMe queues an `OPENING` work item for the host Agent; the first questions appear when it commits them.

**Clicking Start asking reports a missing method.**  
Set the default questioning method on the core question first. If a custom method is selected, its instruction must be non-empty (≤2000 characters).

**My draft disappeared.**  
Drafts live in `sessionStorage` for the current tab. They survive a refresh or language switch in the same tab, and are cleared by closing the tab, submitting, abandoning, or clearing the answer.

**Why did my answer disappear / mark as stale?**  
AskMe never silently overwrites newer state. If another write changed the task revision first, the second request returns `STALE_REVISION`; reload the task and retry. Answers submitted through the panel are saved before analysis, so a failed analysis does not lose the answer text.

**Can I answer two questions at once?**  
You can answer an active question on another branch while one analysis is pending, but you cannot answer the same question again until its pending analysis is committed or abandoned. Use **Abandon this analysis** to re-answer if needed.

## Coach material

**Why did PDF extraction fail?**  
Only PDFs with an extractable text layer are supported. Encrypted, corrupt, scanned/image-only, unsupported, empty, or oversized files (over 15 MB) produce specific errors. Paste the text or export a text version instead. Extracted text is truncated at 60,000 characters.

**What local paths are accepted?**  
Absolute `.pdf`, `.txt`, and `.md` paths; `file://` URLs and JSON-escaped paths (double backslashes or surrounding quotes) are normalized. Relative paths are rejected for safety.

**Why does the Agent not see the whole book?**  
Context uses a deterministic excerpt (default 12,000 characters around current-question keywords) to respect the Context Packet budget. The full material remains in task settings; the Agent may read `coach_material_path` with a read-only file tool when needed.

## Results and exports

**The result is stuck at “Waiting for unfinished analyses”.**  
The result barrier waits for pending analyses to commit or be cancelled. If the Agent is not connected, connect it or abandon the pending analysis; the result request continues automatically.

**Why is my result marked stale?**  
The graph changed after the request froze its snapshot. AskMe never auto-rebases; generate a new version. Old versions stay available.

**How do I include raw user quotes in an export?**  
Set `include_raw_quotes=true` and complete the confirmation challenge (or confirm in the panel). The CLI accepts `--include-raw-quotes --challenge-id <id>`. Raw quotes are excluded by default.

**Which export presets exist?**  
`conclusion` and `full` (Markdown or JSON). Unsupported presets/formats are rejected with `SCHEMA_VIOLATION`.

**Can I download results in English while content is Chinese?**  
Yes. Result Markdown download accepts `lang=en` / `lang=zh-CN`; task exports accept `lang` / `--lang`. Generated headings change; user and Agent content stays in its original language.

## Language

**How is UI language chosen?**  
`?lang=` overrides everything; then `localStorage["askme.lang"]`; then `navigator.language`; otherwise `en`. Chinese locales select `zh-CN`, all other locales select `en`. A language toggle is available in the workbench.

**Why did content stay Chinese when I switched the UI to English?**  
Content language is decoupled from UI language by design. AskMe never machine-translates user text or Agent output. Host Agents follow `output_language` / `language_directive` from the Context Packet to write in the user's dominant language.

**I want to add or change UI text.**  
Add keys to both `src/askme/web/i18n/en.json` and `zh-CN.json`, reference them via `data-i18n*` or `I18n.t()`, and run `uv run python scripts/check_i18n.py`. See [contributing/i18n-guide.md](../contributing/i18n-guide.md).

## Host integration

**How many MCP tools are exposed?**  
20 tools are registered at runtime out of 33 tool contracts in `schemas/mcp-tools.v1.json`. The 20 include the generic host tools `askme_host_open_panel`, `askme_host_next_work_item`, and `askme_host_close_panel`.

**Hermes `/askme` does nothing.**  
Only the exact `/askme` command works. Check the gateway reload, plugin directory name `askme-host`, `plugins.enabled`, `allow_gateway_injection: true`, and the skill directory. See [getting-started/hermes-plugin.md](../getting-started/hermes-plugin.md).

**Analysis submission returns `STALE_REVISION`.**  
Re-read the Context Packet and rebuild the AnalysisDelta against the latest revision. Never retry the same payload blindly. The skill documents the retry loop.

**Why does the Agent write Chinese when I write English?**  
Check that the Agent follows the Context Packet's `output_language` / `language_directive` and the updated `skills/askme/SKILL.md`. The directive is appended to questioning and learning instructions; instructions being written in Chinese does not mean output must be Chinese.

## Errors and diagnostics

Run `uv run askme doctor` to verify projection, event, and checkpoint consistency. Common error codes:

| Code | Meaning |
|---|---|
| `SCHEMA_VIOLATION` | Request or payload failed validation; fix inputs or schema |
| `STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION` | State changed; re-read context and retry |
| `ANALYSIS_PENDING` | An analysis is already pending for this answer/question |
| `RESULT_BARRIER_PENDING` | Unfinished analyses block the result snapshot |
| `STALE_RESULT_BASE` / `STALE_REFERENCE` | Graph changed after snapshot; regenerate the result |
| `IDEMPOTENCY_CONFLICT` | Same idempotency key with a different request fingerprint |
| `CONFIRMATION_REQUIRED` / `CONFIRMATION_INVALID` | Confirmation challenge missing, invalid, or expired |
| `LEGACY_READ_ONLY` | Multi-branch task needs reconciliation before writes |
| `UNAUTHORIZED` / `CSRF_INVALID` / `SESSION_INVALID` | Session or CSRF problem; re-enter the workbench |

UI errors are localized from `details.message_key` when present, otherwise from `error.code.*`, otherwise the server message is shown.