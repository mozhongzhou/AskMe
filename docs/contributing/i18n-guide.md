# Internationalization (i18n) guide

AskMe separates **UI language** from **content language**:

- **UI language** controls labels, buttons, dialogs, errors, and generated Markdown headings. The workbench supports English (`en`) and Simplified Chinese (`zh-CN`).
- **Content language** follows the user's dominant language. User answers, questions, info nodes, feedback, and results are never machine-translated. Host Agents follow `output_language` and `language_directive` from the Context Packet.

## Frontend architecture

- `src/askme/web/i18n/runtime.js` defines `window.AskMeI18n`.
- Dictionaries: `src/askme/web/i18n/en.json` and `zh-CN.json`. They must have identical keys, non-empty values, and matching `{placeholder}` sets.
- `workbench.html` uses English source text plus `data-i18n`, `data-i18n-title`, `data-i18n-placeholder`, and `data-i18n-aria-label` attributes. `data-i18n="TITLE_KEY"` also sets `document.title`.
- JavaScript uses `I18n.t(key, params, fallback)` and `I18n.tn(key, count, params, fallback)` for user-visible text. Do not add CJK or English display literals to HTML or `workbench*.js` (only the language toggle label `中文` is allowed).
- There is no runtime DOM text scanning and no `MutationObserver`. Every rendered element explicitly calls `t()` or carries a data attribute.

### Language detection

`?lang=` query parameter > `localStorage["askme.lang"]` > `navigator.language` > `en`.

- `zh`, `zh-CN`, `zh-Hans`, and other Chinese locale tags map to `zh-CN`.
- Every other language (including unknown or missing values) maps to `en`.
- The top bar installs language toggle slots (`data-lang-toggle`); switching updates dictionaries, static attributes, dynamic UI on re-render, and persists the choice.

### Message format

- **Interpolation**: `{name}` with `params` values.
- **Plurals**: values may be objects `{ "one": "...", "other": "..." }`; `tn()` selects via `Intl.PluralRules` for the current language.
- **Arrays**: `list(key)` returns a localized array when a dictionary value is a JSON array (for example `learning.strategy.<id>.bestFor` and `.loop`).
- **Formatting**: `formatDateTime`, `formatDuration`, `formatNumber` are locale-aware; use them instead of manual string concatenation of dates/durations.

### Errors

Backend errors include canonical `message` text for backward compatibility and may include `details.message_key` + `details.params`. `I18n.translateError(err)` resolves in this order:

1. `details.message_key` → dictionary key `error.<message_key>` (falling back to `err.message` if missing);
2. `error.code.<CODE>`;
3. `err.message`.

When adding a backend error that a user can see, prefer `i18n_details("namespace.key", params...)` from `src/askme/errors.py` and add matching `error.<namespace.key>` entries to both dictionaries. Keep the legacy message unchanged.

## Server-side Markdown locale

Result Markdown and task export Markdown are generated on the server with `src/askme/i18n.py`:

- `SUPPORTED_LANGS = ("zh-CN", "en")`, `normalize_lang`, `resolve_lang`.
- `tr(lang, key, **params)` looks up `_MESSAGES`; every entry must define both languages.
- Result Markdown titles/sections use `result_markdown_title` and `result_section_title`; export Markdown uses `render_markdown(data, lang=...)`.
- APIs accept a `lang` parameter on result download and export; the CLI exposes `--lang zh-CN|en`.
- Only headings and boilerplate are localized; user and Agent content is never translated.

## Adding or changing a UI string

1. Add the key to both `en.json` and `zh-CN.json` (keep keys grouped by feature and use dot namespaces such as `task.`, `focus.`, `learning.`, `result.`).
2. Use it in `workbench.html` via `data-i18n*` or in JS via `t()`/`tn()`.
3. For dynamic values from the backend, prefer structured fields (`chip_specs`, `reason_code`, `message_key`, `friendly_name_key`) and map them to dictionary keys; keep legacy text fields working.
4. Run `uv run python scripts/check_i18n.py` and `uv run pytest -o addopts="" -q tests/contracts/test_i18n.py tests/contracts/test_frontend_assets.py`.

## Adding a new language

1. Add `<lang>.json` and extend `runtime.js`'s supported-language table and locale mapping.
2. Ensure server `_MESSAGES` covers the language if generated Markdown must support it.
3. Update language toggle labels and detection tests; document the language in `docs/README.md`.

## Guardrails

- Never translate or rewrite user-entered text; also verify dynamic DOM rendering does not accidentally translate content containing sentinel words (for example Chinese words inside English UI).
- Do not reintroduce the removed legacy pages or `workbench-i18n.js`.
- `check_i18n.py` verifies key parity, placeholders, missing referenced keys, CJK literals, required dynamic keys (enums, strategies, workspaces, methods, result sections/statuses, learning chips/reason codes), backend `message_key` coverage, all error codes in `errors.py`, and server `_MESSAGES` completeness.

## Testing

- `scripts/check_i18n.py` — static checks.
- `tests/contracts/test_i18n.py` — static checks, dictionary validation, no-DOM-scanning contract, Node `vm` runtime behavior (language detection, interpolation, plurals, error translation, duration/date formats), server Markdown helpers.
- `tests/contracts/test_frontend_assets.py` — HTML IDs, module order/version, no legacy assets, i18n wiring.
- Optional real-browser smoke: `tests/ui/run_i18n_smoke.py` (Node.js ≥ 22; see [ui-guide.md](ui-guide.md) and [manual-testing.md](manual-testing.md)).