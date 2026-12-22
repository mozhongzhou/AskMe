# Manual testing checklist

Use a temporary data directory and a free port so you never touch your personal AskMe data or Hermes configuration:

```bash
export ASKME_HOME=/tmp/askme-manual-test   # Windows PowerShell: $env:ASKME_HOME = "$env:TEMP\askme-manual-test"
uv run askme --home "$ASKME_HOME" init
uv run askme --home "$ASKME_HOME" serve
```

Stop the server and delete the temporary directory when finished. For host tests, use a disposable Hermes profile or a generic MCP client; do not modify unrelated Hermes settings.

## A. Startup and static delivery

- [ ] `askme --version` matches `pyproject.toml`; `/healthz` returns `status: ok` and the same version.
- [ ] `/` loads the workbench; `/legacy` returns 404; `/static/workbench.js` and `/static/i18n/en.json` load with correct content types.
- [ ] CSP header is present; no inline scripts are required.
- [ ] `/api/v1/panel/tasks` without a session returns 401.

## B. Language and i18n

- [ ] Default browser language English opens in English; Chinese browser locale opens in `zh-CN`; unknown locale falls back to English.
- [ ] `?lang=en` and `?lang=zh-CN` override stored preference; the toggle button changes UI and persists to `localStorage["askme.lang"]`.
- [ ] Static HTML, welcome screen, modals, dropdowns, placeholders, titles, aria-labels, toasts, result section titles, and learning strategy text are translated (no raw keys or missing English/Chinese leftovers).
- [ ] Switching language does not alter a Chinese answer draft or user content in existing info nodes; sentinel words (`关闭`, `事实`, `下一步`, `继续`, `其他`, `学习教练`) inside user content remain untouched in English UI.
- [ ] Error messages from the backend show localized text via `message_key`/error code (for example empty workspace name, too-long instruction, panel locked 423).
- [ ] Result history timestamps and durations follow the UI locale.
- [ ] `scripts/check_i18n.py` passes.

## C. Workspaces and tasks

- [ ] Default workspaces appear once; deleting one does not recreate it after restart.
- [ ] Create a custom workspace; create a task in it; drag/move a task to another workspace; delete an empty workspace; non-empty workspace deletion is blocked with a clear error.
- [ ] Create both Handoff and Coach tasks; verify task meta shows mode, interview mode, learning mode, and counts.
- [ ] Collapse/expand left and right panels; state persists across reload.
- [ ] Delete a task (soft delete) removes it from the list and cancels pending work.

## D. Opening and questioning methods

- [ ] New task shows only the core question and Start asking is gated until a default method is set.
- [ ] Clicking the core question shows built-in method instruction and Custom option; empty custom instruction is rejected; >2000 characters is rejected.
- [ ] With an Agent connected, Start asking queues one `OPENING` work item and first questions appear after commit; without an Agent, the waiting state is clear.
- [ ] Per-question method override persists independently of the task default; legacy method ids canonicalize to `handoff`/`coach`.

## E. Answering and analysis

- [ ] Options click-select and click-cancel; typing switches to free text and clears selection; submission summary matches what is sent.
- [ ] Drafts persist per question across refresh/language switch in the same tab and clear after submit.
- [ ] Submit a substantive answer: answer appears, thinking node shows status/time, then analysis commits and info nodes appear.
- [ ] `SKIP` creates no info node; `UNSURE` creates one `UNKNOWN` gap node; `DONT_UNDERSTAND` explains without a gap node.
- [ ] While analysis is pending, the same question cannot be answered again; another branch's active question can be.
- [ ] Abandon pending analysis keeps the answer and offers re-answer; retry-delivery re-queues stuck work items.
- [ ] Premise checks, conflicts, evidence references, strategy signal, and relation edges display correctly in the focus view.

## F. Learning strategies

- [ ] Learning mode dialog lists 16 strategies with description, best-for, loop, and instruction preview; switching updates the top bar and plan.
- [ ] Up to three enhancers can be selected; selecting the primary strategy as enhancer is rejected; composite name and plan chips appear.
- [ ] Learning path dialog shows chips/recommendation/items and loads more on demand for large tasks.
- [ ] `retrieval_spaced` with a due review materializes a review question when no active/queued question exists; answering updates the due date.
- [ ] AI recommendation button (with Hermes plugin) shows pending/success/failure states; applying updates the strategy.

## G. Results and exports

- [ ] Generate result while an analysis is pending: barrier waits; when analysis completes/cancels, snapshot freezes and result work item queues/completes.
- [ ] Result modal shows correct mode title and ten section titles; old versions remain selectable as superseded; unchanged old versions are not overwritten.
- [ ] Graph change after snapshot marks result stale; regenerating creates a new version.
- [ ] Markdown download with `?lang=en`/`zh-CN` localizes headings only; JSON download returns content.
- [ ] Export Markdown/JSON with `conclusion` and `full`; raw quotes are absent by default; enabling raw quotes requires confirmation in the panel or via challenge.
- [ ] CLI `askme export --lang en` produces English headings and keeps content language.

## H. Host integration

- [ ] Generic MCP: `askme_host_open_panel` → panel binds task → answer → `askme_host_next_work_item` → commit → `askme_host_close_panel`.
- [ ] Hermes: exact `/askme` opens panel and enters panel mode; `/askme-exit` locks panel and restores chat; lease expires after ~20s without heartbeat (423).
- [ ] Claude Code plugin: validate plugin, open panel, hooks/monitor remind processing; Codex plugin/MCP manual registration works.
- [ ] Skill copies are identical: `uv run python scripts/sync_integrations.py --check`.

## I. Data and diagnostics

- [ ] `askme doctor` reports consistent state on a healthy database.
- [ ] `askme pair` code works once; `askme auth revoke` invalidates panel sessions.
- [ ] `scripts/privacy_scan.py` and `scripts/docs_check.py` pass.
- [ ] Temporary server stopped and temporary data directory removed.