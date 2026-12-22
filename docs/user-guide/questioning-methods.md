# Questioning methods

English | [简体中文](questioning-methods.zh-CN.md)

A questioning method tells the host Agent how to conduct follow-up questions. AskMe no longer ships six fixed question types per mode; each task mode has one adaptive built-in method plus an optional user-written custom instruction.

## Methods by task mode

| Task mode | Method | Default | Instruction summary |
|---|---|---|---|
| Handoff | `handoff` (Handoff questioning) | Yes | Adaptively decide what is most important to clarify next across goals, constraints, preferences, trade-offs, risks, and counterexamples; avoid repetition; ask concrete questions that change the plan |
| Handoff | `custom` | No | Follow the user’s custom instruction (must be non-empty) |
| Coach | `coach` (Coach questioning) | Yes | Diagnose from material and answers, break down prerequisites, probe evidence, request teach-back/transfer; no fixed question-type checklist |
| Coach | `custom` | No | Follow the user’s custom instruction (must be non-empty) |

The active method is resolved per question: a question-level override wins; otherwise the task default; otherwise the mode default. When the task default is `custom` but its instruction is empty, AskMe falls back to the mode’s built-in method.

## Setting methods

- **Task default** — click the core question in the workbench, choose the built-in method or Custom, and apply. A custom instruction must be 1–2000 characters. The built-in method shows its read-only default instruction before you apply it.
- **Per-question override** — open any question node and choose a questioning method in the focus view. Overridden nodes keep their choice when the task default changes; untouched nodes follow the default.
- **API** — `GET /api/v1/panel/questioning-methods`, `PUT /api/v1/panel/tasks/{task_id}/questioning-method`, and `PUT /api/v1/panel/tasks/{task_id}/questions/{question_id}/questioning-method`.

## How instructions reach the host Agent

The server resolves a method into:

- `questioning_method` — canonical id (`handoff`, `coach`, `custom`);
- `questioning_method_label` — localized label;
- `questioning_method_instruction` — instruction text with the global output-language directive appended.

These fields appear in the Context Packet under `opening`, `turn.active_question`, and `turn.pending_analysis`. The Agent treats `questioning_method_instruction` as its questioning behavior directive.

Custom instructions only decide *how to ask*. They cannot override output schemas, provenance and evidence rules, “do not fabricate”, or “do not answer for the user”. The server still validates every AnalysisDelta.

## Legacy method keys

Older tasks may store legacy method ids. AskMe canonicalizes them per task mode:

- Legacy ids: `opinion`, `concept`, `decision`, `design`, `exploration`, `general`, `clarify`, `taste`, `scope`, `tradeoff`, `redteam`, `diagnostic`, `socratic`, `scaffold`, `feynman`, `transfer`.
- In handoff mode they map to `handoff`; in coach mode they map to `coach`. `custom` stays `custom`.

The workbench UI `?`/data uses the canonical method and shows the localized label; the API remains backward compatible with legacy ids.

## Output language

The instruction block is followed by the global `language_directive` from the Context Packet (`output_language`: `zh` or `en`). Instructions themselves contain Chinese, but the Agent must generate user-facing text in the user’s dominant language and never translate or rewrite user text. See [Architecture: context and analysis](../architecture/context-and-analysis.md).