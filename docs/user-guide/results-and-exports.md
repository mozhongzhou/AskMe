# Results and exports

English | [简体中文](results-and-exports.zh-CN.md)

AskMe has two output paths: **versioned result artifacts** (structured final deliverables) and **task exports** (Markdown/JSON snapshots of the task). Both keep raw user quotes out by default.

## Result requests and artifacts

1. Click **Generate final result** in the workbench. This creates a result request.
2. If analyses are still pending, the request waits at a barrier (`WAITING_FOR_ANALYSIS`) until they reach a terminal state or are abandoned/cancelled; it then freezes an immutable snapshot (graph revision, graph hash, task revision, counts).
3. A `RESULT` work item is queued for the host Agent. The Agent reads `askme_get_result_context` (the snapshot, required sections, source references, `output_language`, `language_directive`) and commits via `askme_commit_result`.
4. The committed artifact is immutable and versioned (`version_no` increases; old artifacts are never overwritten and become `SUPERSEDED`).
5. If the graph changes after the snapshot is fixed, the request is marked `STALE` (`STALE_RESULT_BASE`); AskMe never auto-rebases. Generate a new version from the current graph.

### Result content sections

Both task modes use the same ten keys with mode-specific titles and localized Markdown headings:

| Key | Handoff title | Coach title |
|---|---|---|
| `task_restatement` | Task restatement | Task restatement |
| `evidence_supported` | Confirmed facts | Mastered / demonstrated understanding |
| `user_preferences` | User preferences | Learning preferences |
| `user_constraints` | Constraints & boundaries | Current constraints & prerequisite gaps |
| `assumptions` | Execution assumptions | Diagnostic assumptions |
| `open_questions` | Open questions | Misconceptions & knowledge gaps |
| `conflicts_and_conditions` | Conflicts & conditions | Contradictions & conditions |
| `recommendations` | Recommendations | Learning map & recommendations |
| `next_steps` | Next steps | Next practice & review |
| `sources_and_versions` | Sources & versions | Sources & versions |

`task_restatement` is a string; the other nine sections are string arrays. Source references must point to valid `answer:`, `analysis:`, or `info_version:` ids from the frozen snapshot.

### Result statuses

`WAITING_FOR_ANALYSIS`, `QUEUED`, `CLAIMED`, `GENERATING`, `READY`, `FAILED`, `STALE`, `CANCELLED`; artifact statuses are `GENERATING`, `READY`, `FAILED`, `SUPERSEDED`.

### Result Markdown download

`GET /api/v1/panel/result-artifacts/{artifact_id}/download?format=md|json` streams the artifact. Pass `lang=en` or `lang=zh-CN` with `format=md` to localize generated headings/boilerplate; the user or Agent content itself is never translated. Without `lang`, the stored `content_markdown` is returned. The workbench download link passes the current UI language.

## Task exports

`POST /api/v1/panel/tasks/{task_id}/export` or the CLI:

```bash
uv run askme export <task_id> --format markdown --preset conclusion --lang en
```

- **Formats**: `markdown`, `json`.
- **Presets**: `conclusion` (active information nodes and the conclusion view) and `full` (includes all task info nodes and event summary metadata).
- **Raw quotes**: `include_raw_quotes` defaults to `false`. Setting `include_raw_quotes=true` requires a confirmation challenge (`POST /api/v1/confirmations/{challenge_id}/approve`) — or, for panel-initiated exports, the panel session confirmation path. The CLI accepts `--include-raw-quotes` with `--challenge-id`.
- **Language**: `lang` (or CLI `--lang zh-CN|en`) localizes generated headings and boilerplate. JSON data values keep their original content language.
- Exports record an artifact file under the data directory (`exports/`), a SHA-256 hash, task revision, and an `ExportCreated` event. Exporting does not change the task revision.

## What is not translated

UI labels, result section titles, export headings, and error `message_key` messages follow the requested UI language. User answers, questions, information node content, result content, and Agent feedback are stored and shown verbatim in their original language. Host Agents follow `output_language` / `language_directive` so generated content matches the user’s dominant language.