# Learning strategies

English | [简体中文](learning-strategies.zh-CN.md)

AskMe ships 16 learning strategies (including the default `adaptive`) and 7 composable enhancers. A strategy changes both the instruction given to the host Agent and the deterministic backend engine that schedules questions, tracks state, and computes the learning path. You can change the strategy at any time from the **Learning mode** button; the current task remains, while previously stored strategy-specific state is not migrated.

## Choosing a strategy

| ID | Name | What it does | Best for |
|---|---|---|---|
| `adaptive` | Adaptive | No fixed pedagogy; adapts to answer quality | Not sure yet, general interviews, mixed goals |
| `prereq_backward` | Prerequisite backward | Break blocked concepts into prerequisites and return upward after mastery | Papers/formulas, math and algorithms, hierarchical concepts |
| `mastery` | Mastery learning | Diagnose, remediate below threshold, retest with variants | Exam review, foundations, explicit mastery thresholds |
| `scaffolding` | Scaffolding | Give the smallest hint, then gradually remove support | Problem solving/proofs, coding/writing drills, getting unstuck |
| `socratic` | Socratic | Expose contradictions and boundaries with questions | Concept distinctions, critical thinking, argument evaluation |
| `feynman_teachback` | Feynman teach-back | Ask you to explain in your own words and repair gaps | Checking true understanding, interviews/defense, paper recap |
| `paper_3pass` | Three-pass paper reading | Three passes: problem/contribution → evidence → assumptions | Papers, literature review, research training |
| `case_pbl` | Case / PBL | Start from a real case, pull in concepts on demand, return to apply | Applied knowledge, engineering/management/medicine |
| `project_based` | Project-based | Work toward a small deliverable that forces understanding | Coding/design/writing, skill learning, practice feedback |
| `inquiry` | Hypothesis–verification | Propose hypotheses, predict observations, test with evidence/counterexamples | Research training, experiment design, critical reading |
| `contrastive` | Contrastive | Compare confusable concepts in pairs and use counterexamples | Confusable concept clusters, terminology, conceptual errors |
| `retrieval_spaced` | Retrieval + spaced review | Closed-book recall, immediate feedback, schedule later reviews | Formulas/terms/facts, long-term memory |
| `interleaving` | Interleaving | Mix problem types and first decide which method applies | Exam drills, method recognition, avoiding rote formula matching |
| `concept_map` | Concept map | Expand from a concept and verify relations in a network | Building knowledge networks, chapter review, paper concept maps |
| `metacognition` | Self-explanation / metacognition | Ask why, where you are unsure, and how to adjust | Long-term learning, error review, self-monitoring |
| `exam_drill` | Exam drill + error tagging | Practice, strict grading, classify error tags, generate variants | Standardized exams, certification/entrance exams, mistake analysis |

## Composable enhancers

You can combine a primary strategy with up to **3** enhancers. Available enhancers are `scaffolding`, `feynman_teachback`, `mastery`, `socratic`, `retrieval_spaced`, `metacognition`, and `contrastive`. An enhancer cannot equal the primary strategy or `adaptive`, and duplicates are ignored.

- The composite strategy is identified as `primary+enhancer1+enhancer2`.
- On each analysis, enhancer engines run before the primary engine so the primary mode’s `next_move` wins, while each enhancer still persists its own per-question state.
- The composite plan adds bounded enhancer state and chips (with the enhancer name), and the Context Packet appends `【组合增强 …】` instruction blocks before budget truncation.

## Deterministic engine behaviors

The backend engine—not the LLM—decides scheduling, caps, and state transitions:

- `prereq_backward` maintains an explicit prerequisite DAG (`question_prerequisites`), computes frontier and retry-ready questions, and recommends revisiting mastered parents.
- `mastery` requires two consecutive `MASTERED` verdicts to count as passed and tracks attempts/raw mastery.
- `scaffolding` tracks hint levels 0–3 and raises support step by step.
- `socratic` tracks probe depth and falls back after repeated probing.
- `feynman_teachback` counts teach-back rounds and mastered explanations.
- `paper_3pass` advances through three passes and stage mastery thresholds.
- `retrieval_spaced` schedules `due_at` intervals and feeds the review queue.
- `exam_drill` accumulates rounds and error tags (concept, calculation, reading, prerequisite, expression, time, none).
- Other strategies count rounds, cases, pairs, inquiry rounds, concepts/relations, interleaving rounds, reflection rounds, and phases.

## Learning path and review queue

- **Learning path** (`GET /api/v1/panel/tasks/{task_id}/learning-plan`) returns the strategy id, localized-ready structured `summary.chip_specs` (plus legacy `chip_specs` fallback text), question items, a recommendation with `reason_code`/`reason_params` and legacy `reason`, and modifier information. Large tasks are bounded (most recent 400 questions, prerequisite depth cap 20) with `limit`/`offset` pagination and a short revision-keyed cache.
- **Spaced review queue**: in `retrieval_spaced`, when a task has no `ACTIVE` or `QUEUED` question and a review is due, the server materializes a review question (`Review: …`) as the active question, linked to the original. Answering it updates the original question's next due date and marks the queue entry done. Duplicate materialization for the same due time is prevented.

## AI strategy recommendation

When Hermes is connected, the **Learning mode** dialog offers **AI pick learning mode**. The panel registers a recommendation request; the plugin polls `/internal/host/strategy-recommendations`, calls the host LLM to choose among the 16 strategies from the task goal, type, and material, and returns `strategy_id` plus a reason (≤100 characters). Applying it writes `learning.strategy` for the task. Failures and timeouts are shown without changing the current strategy. This is optional; without a plugin you can pick manually.

## Using strategies with the host Agent

The selected strategy’s metadata and instruction appear in the Context Packet as `learning_strategy`. The Agent must follow the instruction together with the learning instruction/state budgets (`context.learning_strategy_instruction_budget` default 1600, `context.learning_context_state_budget` default 1400). Truncations are reported in `budgets.truncations`. The Agent reports per-answer signals in `answer_feedback.strategy_signal` (`verdict`, `next_move`, `note`, and `error_tag` for exam drill); invalid signals are rejected or handled deterministically.

See [Architecture: learning engine](../architecture/learning-engine.md) for module structure and design, and [ADR-017](../adr/ADR-017-learning-strategies.md) for the decision record.