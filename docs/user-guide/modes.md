# Task modes and interview modes

English | [简体中文](modes.zh-CN.md)

AskMe separates three related settings: the **task mode** (what kind of output you want), the **interview mode** (how candidates are generated), and the **opening mode** (how many opening questions are produced).

## Task modes

| Task mode | Default questioning method | Purpose | Result title |
|---|---|---|---|
| **Handoff (谋定型)** | `handoff` | Think through a plan, decision, draft, or design and hand a clear brief to an executor | Execution handoff package |
| **Coach (教练型)** | `coach` | Learn from provided material through diagnosis, prerequisite breakdown, evidence probing, teach-back, and transfer | Learning diagnosis report |

The task mode is stored in task settings (`task.mode`). Both modes share the same graph, answer, analysis, work-item, and result mechanics; they differ in defaults, Agent instructions, material handling, and result section titles.

### Coach material

Coach tasks need learning material. You can provide it by:

- pasting text into the material box;
- uploading a `.pdf` file (the browser sends bytes to `POST /api/v1/panel/coach/extract`; the server extracts the text layer with `pypdf`, truncates at 60,000 characters, and reports clear errors for empty, encrypted, corrupt, scanned/no-text, unsupported, or oversized files);
- entering a local `.pdf`, `.txt`, or `.md` path (normalized for quotes, JSON-escaped slashes, and `file://` URLs; max file size 15 MB);
- providing a source URL as reference metadata.

When the material is longer than 12,000 characters, the Context Packet injects a deterministic excerpt selected around the current question's keywords rather than the whole document. The full material and `coach_material_path` remain in task settings; result snapshots include `coach_material_path` so the host can read it with a read-only file tool when needed.

## Interview modes

| Mode | Meaning |
|---|---|
| **Brainstorm** | Generate a wider set of possible follow-up angles (default bounds 1–4, target 3) |
| **Deliberation** | Narrow down and compare options (default bounds 3–4, target 3) |

Interview mode affects candidate generation hints and validation bounds, not the state machine. It can be adjusted from the workbench mode dialog (`PUT /api/v1/panel/tasks/{task_id}/interview-mode`).

## Opening modes

| Mode | Behavior |
|---|---|
| **anchor_then_expand** (default) | The opening batch contains one anchor question; expansion happens after answers |
| **opening_set** | The opening batch contains `product.opening.opening_set_size` questions (1–8, default 3) |

Opening mode is read from configuration (`product.opening.mode`) and task settings. In both modes the panel queues a single `OPENING` work item after you set the default questioning method and click **Start asking**.

## Concurrency and task lifecycle

- Task statuses: `CREATED`, `ACTIVE`, `PAUSED`, `STAGE_CONVERGED`, `COMPLETED`, `ARCHIVED`.
- Multi-branch mode is enabled by default (`product.branch.multi_branch_enabled = true`): each branch has at most one `ACTIVE` question, and branches proceed in parallel. If the flag is turned off while a task already has multiple branches/ACTIVE questions, the task becomes `LEGACY_READ_ONLY` until the panel or a host runs reconciliation.
- Pausing stops future flow; resume makes the task active again. Deleting a task from the panel soft-deletes it and cancels unfinished work items.

## Related documents

- [Questioning methods](questioning-methods.md)
- [Learning strategies](learning-strategies.md)
- [Results and exports](results-and-exports.md)
- [Architecture: learning engine](../architecture/learning-engine.md)