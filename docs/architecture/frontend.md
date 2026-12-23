# Frontend architecture

The workbench is a zero-build frontend under `src/askme/web/`: plain HTML, CSS, and JavaScript served directly by the FastAPI daemon. There is no bundler, no transpiler, and no third-party UI framework. KaTeX is vendored under `src/askme/web/vendor/`.

## Files and load order

`src/askme/web/workbench.html` loads assets in dependency order with a shared cache-busting version (`?v=7.62` at the time of writing; all assets must use the same version, checked by contract tests and `scripts/docs_check.py`):

1. `workbench.css`
2. `i18n/runtime.js` (head) — loads locale dictionaries and exposes `window.AskMeI18n`
3. `workbench-math.js` — bundled KaTeX loader/rendering helpers
4. `workbench-graph-core.js` — graph geometry, node measurement, text wrapping, info styles, duration formatting
5. `workbench-results.js` — result modal, section titles, version history, downloads
6. `workbench-learning.js` — learning mode dialog, enhancers, learning path, AI recommendation
7. `workbench.js` — application state, API client, task/workspace sidebar, graph rendering, focus/answer flow, bindings, drafts

Contract tests (`tests/contracts/test_frontend_assets.py`) verify required element IDs, module order, version consistency, JS syntax, and the absence of legacy `index.html`/`app.js` routes.

## Layout and interaction

- **Welcome/boot**: the page shows a boot indicator (`html.i18n-loading` hides the body until dictionaries are ready). On load, `workbench.js` creates a local session if needed, or shows the welcome screen with an **Enter workbench** button when the backend is unreachable or the session was logged out.
- **Top bar and sidebars**: left workspace/task list, center SVG graph, right info/question shelf. Collapse state persists in `localStorage` (`askme.leftCollapsed`, `askme.rightCollapsed`, `askme.collapsedWorkspaces`).
- **Graph**: `workbench.js` computes a root-centered radial tree layout (subtree weights assigned to angular sectors; collision pushes nodes apart while the root stays fixed). Nodes are SVG groups with keyboard focus support; hover highlights the node and neighbors via a spotlight mask; edges render relation colors/labels and prerequisite links. Zoom/pan, fit, and spacing (90%–200%) persist in `localStorage`.
- **Focus view**: question details, why-asked hint, evidence references, pending analysis status, options (click to select/cancel), free-text answer, submission summary, non-answer confirmations, abandon/re-answer, prerequisite retry, method override, premise checks/conflicts, and agent trace.
- **Drafts**: `S.drafts` is persisted to `sessionStorage["askme.drafts"]` per question id; it is cleared on submit/abandon/re-answer and restored on boot.
- **Candidates**: new candidates auto-expand into question nodes up to `product.candidates.max_open_questions`; the legacy candidates drawer and button remain hidden in the DOM for compatibility.

## Internationalization (key-based)

The old runtime DOM-scanning translator (`workbench-i18n.js`, `MutationObserver`) was removed. The current design:

- **Source strings**: `workbench.html` contains English source text plus `data-i18n`, `data-i18n-title`, `data-i18n-placeholder`, and `data-i18n-aria-label` keys. JavaScript contains no user-visible CJK/English literals (except the language toggle label); all text uses `window.AskMeI18n.t(key, params, fallback)` or `tn()` for plurals.
- **Dictionaries**: `src/askme/web/i18n/en.json` and `zh-CN.json` must have identical keys, matching `{placeholder}` sets, and non-empty values. Plural entries are objects `{ "one": "...", "other": "..." }` selected via `Intl.PluralRules`.
- **Language detection**: `?lang=` query parameter > `localStorage["askme.lang"]` > `navigator.language`; Chinese locales map to `zh-CN`, all others fall back to `en`. The runtime fetches both dictionaries before removing `i18n-loading`, then applies static attributes (`applyStatic`) and installs top-bar language toggles (`data-lang-toggle` slots).
- **Formatting helpers**: `t`, `tn`, `list` (array lookup for strategy metadata), `has`, `translateError`, `formatDateTime`, `formatDuration`, `formatNumber`.
- **Errors**: `translateError(err)` checks `err.details.message_key` (mapped to `error.<key>` with `details.params`), then `error.code.<CODE>`, then falls back to `err.message`. Backend errors keep canonical `message` text for older clients while adding `details.message_key`.
- **Static check**: `scripts/check_i18n.py` validates key parity, placeholders, missing referenced keys, absence of CJK source literals, absence of `MutationObserver`, required dynamic keys (enum values, strategies, workspaces, methods, result sections/statuses, learning chip/reason codes), backend `message_key` coverage, and server `_MESSAGES` languages. Node `vm` tests in `tests/contracts/test_i18n.py` exercise the runtime.

## Math rendering

`workbench-math.js` uses the vendored KaTeX 0.19 under `/static/vendor/katex/`. Only `$...$` and `$$...$$` are math delimiters; `\[...\]` and `\(...\)` are treated as escaped year/question numbering and displayed as brackets. Unbalanced or invalid expressions fall back to raw text instead of showing KaTeX errors. `scripts/check_katex_content.py` / `.cjs` validate math content in the repository.

## Server-side rendering

Generated Markdown (result artifacts and task exports) is produced by the server using a minimal shared locale module `src/askme/i18n.py` (`zh-CN`, `en`) and `i18n.py` helpers for Markdown titles/sections. This is separate from the frontend JSON dictionaries because it runs without a browser; user and Agent content is never translated.

## UI testing

- Contract tests for static assets, DOM IDs, module order, and i18n.
- Node-based runtime tests for language detection, interpolation, plurals, error translation, and formatting.
- Local browser smoke scripts under `tests/ui/` (optional, not required by CI; they may use a locally installed browser and temporary data directories).
- Manual testing checklist: [contributing/manual-testing.md](../contributing/manual-testing.md).