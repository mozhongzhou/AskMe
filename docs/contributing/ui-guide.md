# Frontend contribution guide

The AskMe workbench is deliberately zero-build: plain HTML, CSS, and JavaScript. Keep it dependency-free (except vendored KaTeX) and conservative.

## Files and load order

Do not change the script load order in `src/askme/web/workbench.html`:

1. `workbench.css`
2. `i18n/runtime.js` (in `<head>`; loads dictionaries and exposes `window.AskMeI18n`)
3. `workbench-math.js` (KaTeX)
4. `workbench-graph-core.js`
5. `workbench-results.js`
6. `workbench-learning.js`
7. `workbench.js`

All CSS/JS references share one cache-busting query version (`?v=7.62` currently). When changing any asset, bump the version everywhere in `workbench.html` and keep it consistent; `tests/contracts/test_frontend_assets.py` and `scripts/docs_check.py` verify this.

The legacy `index.html`, `app.js`, `style.css`, and `workbench-i18n.js` files were removed; `/legacy` returns 404.

## HTML and DOM conventions

- Keep all required element IDs used by tests and ``$()`` lookups (see `tests/contracts/test_frontend_assets.py`).
- Use semantic buttons, labels, `aria-*` attributes, and keyboard handlers. Focusable graph nodes support Enter/Space; `Esc` closes modals.
- Static strings use English source text plus `data-i18n*` keys. No other CJK text belongs in HTML or JS.
- Build dynamic text with `textContent` / DOM APIs; never inject user or Agent content with `innerHTML`.
- Math in user/Agent content is rendered through `renderMathText`, which supports `$...$` and `$$...$$` and falls back to raw text on parse errors. Do not treat `\[...\]` as a math delimiter.

## JavaScript structure

- `workbench.js` owns state (`S`), the API client (with CSRF and error handling), sidebar/task/workspace rendering, graph layout/rendering, focus/answer flow, drafts, bindings, and boot.
- `workbench-graph-core.js` owns geometry, node measurement, text wrapping, info styles, and duration formatting; keep it free of app state.
- `workbench-graph-core.js`, `workbench-results.js`, `workbench-learning.js`, and `workbench-math.js` expose `window.AskMeGraphCore`, `window.AskMeResults`, `window.AskMeLearningUI`, and `window.AskMeMath` via their `attach({...})` calls from `workbench.js`.
- `I18n.ready` resolves after dictionaries load; boot work (drafts, panel collapse, `boot()`) waits for it. Never assume `t()` works before `ready` for static DOM updates.
- Drafts live in `S.drafts` and persist to `sessionStorage["askme.drafts"]`; clear them on submit, abandon, re-answer, or non-answer confirmation as appropriate.
- Use structured backend fields (`chip_specs`, `reason_code`, `message_key`, `friendly_name_key`) when localizing dynamic content; fall back to legacy text fields for forward/backward compatibility.

## CSS

- Keep layout responsive: top bar wraps gracefully in English, panels collapse via classes (`left-collapsed`, `right-collapsed`), graph canvas uses remaining width.
- Do not reintroduce graph motion effects removed in v7.47; hover spotlight/highlights are allowed.
- Respect reduced-motion preferences where transitions are added.
- `.i18n-loading body { visibility: hidden; }` prevents a flash of untranslated content; the runtime removes the class after dictionaries load (with a timeout fallback).

## i18n rules

See [i18n-guide.md](i18n-guide.md) for details. In short: explicit keys, both dictionaries updated, no CJK/English display literals in source, no runtime DOM scanning, `check_i18n.py` must pass.

## Validation before submitting

```bash
for f in src/askme/web/i18n/runtime.js src/askme/web/workbench-graph-core.js \
         src/askme/web/workbench-results.js src/askme/web/workbench-learning.js \
         src/askme/web/workbench-math.js src/askme/web/workbench.js; do
  node --check "$f"
done
uv run pytest -o addopts="" -q tests/contracts/test_frontend_assets.py tests/contracts/test_i18n.py
uv run python scripts/check_i18n.py
```

For UI behavior changes, run a browser smoke using a temporary `ASKME_HOME` and a free port; never reuse the user's real data directory. Stop the temporary server and clean up afterwards. See [manual-testing.md](manual-testing.md).

The optional real-browser i18n smoke lives at `tests/ui/run_i18n_smoke.py` (drives `tests/ui/i18n_smoke.mjs` through headless Edge/Chromium via CDP, with a temporary data directory and free port). It requires Node.js ≥ 22 (it uses the global `WebSocket`). It checks English/Chinese UI labels, `?lang`/localStorage detection, language toggle reload, side panel collapse/expand, workspace folder collapse/expand, focus modal, draft persistence, and that user-content sentinel words are never rewritten.