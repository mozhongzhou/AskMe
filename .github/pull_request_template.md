## What changed

## Why

## Verification

- [ ] `uv run pytest -o addopts="" -q`
- [ ] `uv run python scripts/privacy_scan.py`
- [ ] `uv run python scripts/check_i18n.py`
- [ ] `uv run python scripts/docs_check.py`
- [ ] `uv run python scripts/sync_integrations.py --check`
- [ ] JavaScript syntax checked for all workbench modules (`node --check`)
- [ ] Schema / migration / contract docs updated when fields, events, MCP tools, or Context Packet changed
- [ ] UI changes verified in a browser with a temporary `ASKME_HOME` (screenshots contain no personal data)

## Risks / compatibility

Do not include tokens, credentials, machine-specific absolute paths, internal development records, or private user data.