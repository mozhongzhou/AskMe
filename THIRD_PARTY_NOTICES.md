# Third-Party Notices

AskMe 本体采用 PolyForm Noncommercial License 1.0.0（见根目录 `LICENSE`，非商业用途许可）。以下第三方组件保留其各自的许可证：

## KaTeX
- Files: `src/askme/web/vendor/katex/` (katex.min.js, katex.min.css, fonts/)
- Version: 0.19.0
- License: MIT — see `src/askme/web/vendor/katex/LICENSE`
- Source: https://github.com/KaTeX/KaTeX

## KaTeX-Agent-Skill
- Files: `third_party/katex-agent-skill/` (vendored reference docs), `skills/askme/references/katex-support-table.md`
- Author: Soham Patwardhan
- License: MIT — see `third_party/katex-agent-skill/LICENSE`
- Source: https://github.com/sohampatwardhan/KaTeX-Agent-Skill
- Modifications: AskMe vendors the upstream support tables as reference material and implements its own runtime `$...$`/`$$...$$` parser, operator-limit normalization, and database content validation gate based on the skill's conventions.
