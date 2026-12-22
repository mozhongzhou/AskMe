# Security Policy

## Supported versions

The `main` branch and the latest 0.x release are maintained. Pre-release candidates receive fixes on a best-effort basis.

## Reporting a vulnerability

Please use GitHub **Security Advisories** (private vulnerability reporting) for this repository. Do not disclose exploit details, real tokens, raw user answers, or personal data in public issues.

Include the affected version or commit, reproduction steps, impact, and minimal redacted evidence. We will acknowledge the report and coordinate a fix and disclosure.

## Security boundaries

- AskMe listens on `127.0.0.1` by default. The server rejects non-loopback bind addresses, and local auth endpoints validate the `Origin` and `Host` headers. Do not expose the port directly to a public network.
- The data directory (`~/.askme` by default, or `ASKME_HOME`) contains the SQLite database, exports, backups, logs, and runtime tokens (`runtime/agent.token`, `runtime/cli.token`). Do not commit, zip, or share it.
- Host Agents use runtime tokens for internal HTTP/MCP access. Never write tokens into logs, reports, screenshots, or plugin configuration.
- High-impact operations require a confirmation challenge issued to the Panel (for example, exporting raw user quotes). Do not trust a host-reported `confirmed=true`.
- Custom questioning instructions are user-authored prompt text that only affects questioning style; server validation and skill rules do not allow them to override output schemas, provenance rules, or safety constraints.
- Panel sessions are stored as token hashes and can be revoked with `askme auth revoke`. To rotate runtime tokens, stop the daemon, delete the token files under `<data-dir>/runtime/`, and run `askme init` again (it regenerates missing tokens). Never print token contents.
- `scripts/privacy_scan.py` runs before release and rejects internal development artifacts, forbidden credential files, and local private words across all non-ignored workspace files (tracked and untracked).