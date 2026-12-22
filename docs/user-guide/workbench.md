# Workbench guide

English | [简体中文](workbench.zh-CN.md)

The AskMe workbench is a standalone local web application served at `http://127.0.0.1:18741/`. It does not require a host plugin, although a host Agent is needed to generate questions, analyses, and results.

## Layout

- **Top bar** — current task title and metadata, **Start asking**, **Mode** (brainstorm/deliberation), **Learning mode**, **Learning path**, **Connect Agent**, **Generate final result**, **Left/Right panel** toggles, language toggle, and **Exit** (logs out the local session).
- **Left sidebar** — workspaces and their tasks. Workspaces collapse/expand and remember state in `localStorage["askme.collapsedWorkspaces"]`. You can create workspaces, drag tasks between workspaces, and delete empty workspaces.
- **Center canvas** — the radial question graph.
- **Right shelf** — tabs for information nodes and questions, with counts.
- **Modals** — question focus, task creation, learning mode, learning path, Agent connection, result viewer, and mode adjustment.

Side panels can be collapsed with the top bar buttons or the `‹` / `›` buttons inside each panel; the state is stored in `localStorage["askme.leftCollapsed"]` / `askme.rightCollapsed`. Press `Esc` to close open modals.

## Workspaces and tasks

Default workspaces are seeded on first use: **Planning projects**, **Learning coach**, **Creation & writing**, **Life decisions**, and **Other** (localized in the UI). If you delete a default workspace, AskMe does not recreate it on the next start.

The **New** dialog lets you choose a task mode (handoff or coach), workspace, core question, and—for coach mode—learning material (paste text, upload `.pdf`, enter a local `.pdf`/`.txt`/`.md` path, or provide a link). Candidate count and opening behavior come from task settings and `config.toml` where applicable.

Deleting a task from the sidebar is a soft delete: the task is marked archived and hidden, unfinished work items are cancelled and bindings revoked. Local data is not purged automatically.

## Graph canvas

- The layout is a root-centered radial tree: the core question sits at `(0, 0)`, branches fan out by subtree weight, and the root stays fixed when the layout reflows.
- Nodes containing `$...$` or `$$...$$` math are rendered with the bundled KaTeX. Backslash-delimited `[...]` is treated as escaped year/question numbering, not a block formula.
- Hover or keyboard-focus a question node to highlight it and its neighbors (spotlight) and see a “why was this asked” hint with purpose, wanted information, and what it helps decide.
- Edges show hierarchical and semantic relations (for example `REFINES`, `DEPENDS_ON`, `CONTRADICTS`, `PARALLEL`, `DUPLICATES`) and prerequisite links labeled `prerequisite`.
- Controls: zoom in/out, **Fit**, and a spacing slider (90%–200%) that scales the layout around the root. Zoom and spacing persist in `localStorage`.
- A new analysis or answer refresh reflows the graph; status-only polling keeps your current zoom and pan.

## Opening a task

New tasks contain only the core question. Click the core question to set the default questioning method (or choose Custom with an instruction up to 2000 characters), then click **Start asking**. The server queues one `OPENING` work item.

- If an Agent is connected, it reads the Context Packet and submits the opening question set; AskMe activates the questions and completes the work item.
- If no Agent is connected, the graph shows a waiting state. Open **Connect Agent** to bind a host session.
- In `anchor_then_expand` mode the opening batch is one anchor question; in `opening_set` mode it is the configured set size (1–8, default 3).

## Answering questions

Click an `ACTIVE` question node to open the focus view.

- **Suggested answers** — click an option to select it; click again to cancel. Typing in **Your answer** automatically switches the submission to free text and clears the selected option. A submission summary shows what will be sent.
- **Non-answers** — Skip, Unsure (“don’t know / not sure”), and Didn’t understand have different semantics (see [Learning strategies](learning-strategies.md) and `skills/askme/SKILL.md`):
  - `SKIP` — no information node is created.
  - `UNSURE` — the answer is substantive but exposes a gap; the Agent submits one `UNKNOWN` knowledge-gap node.
  - `DONT_UNDERSTAND` — the question was unclear; no gap node is created; the Agent explains and may restate the question.
- **Drafts** — text drafts are stored per question in `sessionStorage["askme.drafts"]` so switching language or refreshing the same tab keeps them. Closing the tab clears them, and submitting/abandoning/re-answering clears that question’s draft.
- **Pending analysis** — after submission, the graph shows a “Collaborating Agent is thinking” node with real work-item status and elapsed time. You may answer another active question on another branch while this one is pending, but not the same question again.
- **Abandon / re-answer** — abandoning a pending analysis cancels the analysis and its work item, keeps the answer text, and enters re-answer mode. You can retry delivery if the Agent appears stuck.
- **Analysis results** — after commit, the focus view shows the feedback summary, verdict/next move, evidence references, premise checks (five statuses), conflicts (five kinds plus status), related conflicts, and strategy-specific signal. Conflicts are read-only here; conflict resolution UI is future work.

## Candidates and follow-up questions

When an analysis proposes follow-up questions, AskMe automatically expands new candidates into question nodes while respecting the open-question cap (`product.candidates.max_open_questions`, default 6). A hidden candidates drawer remains in the DOM for compatibility, but the old automatic popup is retired. Candidates can still be selected or deferred through the API/host flow when needed.

## Learning mode and learning path

The **Learning mode** dialog lists the 16 strategies with metadata and instructions, supports up to three composable enhancers, and (when the Hermes plugin is available) an **AI pick learning mode** button. The **Learning path** dialog shows the current strategy's deterministic plan (chips, recommended action, and question list with lazy loading). See [Learning strategies](learning-strategies.md).

## Results

Click **Generate final result**. The modal shows:

- a barrier status while unfinished analyses remain;
- a frozen snapshot and result request status;
- the ten result sections rendered in the task mode’s titles and language;
- version history (old versions are kept; new versions never overwrite them);
- Markdown/JSON download links.

See [Results and exports](results-and-exports.md) for details.

## Language

Use the language button in the top bar, or add `?lang=en` / `?lang=zh-CN`. The choice is stored in `localStorage["askme.lang"]`; without a choice AskMe follows `navigator.language`, mapping Chinese locales to `zh-CN` and everything else to `en`. UI language does not change user content or Agent-generated content.

## Connection state

**Connect Agent** shows the current task binding (Hermes profile/session or generic host session), allows disconnecting, and explains how to reconnect. A locked panel (HTTP 423) means no active panel lease exists; reconnect from the Agent (`/askme` in Hermes, `askme_host_open_panel` for generic hosts).