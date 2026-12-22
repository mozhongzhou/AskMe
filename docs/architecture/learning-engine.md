# Learning engine

AskMe's learning strategies are pluggable modules under `src/askme/application/learning_strategies/`. Each module combines three things: metadata and an instruction for the host Agent, a deterministic engine for scheduling and state, and plan localization data for the workbench. The decision record is [ADR-017](../adr/ADR-017-learning-strategies.md).

## Module layout

- `types.py` — `LearningStrategy` dataclass, defaults, and the shared `SIGNAL_APPENDIX` (including output-language rules).
- `registry.py` — `STRATEGIES`, `ENGINES`, `get_strategy`, `get_engine`, `list_strategies`, `strategy_ids`.
- `engine_base.py` — `BaseStrategyEngine`, `CounterEngine`, `build_question_items`, `recommendation_for_item`, `chip_spec`, `with_chip_specs`, and prerequisite/depth helpers.
- One module per strategy: `adaptive` is the default no-op engine from `BaseStrategyEngine`; `prereq_backward.py`, `mastery.py`, `scaffolding.py`, `socratic.py`, `feynman_teachback.py`, `paper_3pass.py`, `case_pbl.py`, `project_based.py`, `inquiry.py`, `contrastive.py`, `retrieval_spaced.py`, `interleaving.py`, `concept_map.py`, `metacognition.py`, `exam_drill.py`.
- `composition.py` — `CompositeEngine` wrapping a primary engine with up to 3 enhancers (`COMPOSABLE_MODIFIERS`, `MAX_MODIFIERS = 3`).

Each strategy module exposes a module-level `STRATEGY` with `id`, `name`, `tagline`, `description`, `icon`, `best_for`, `loop`, and `instruction`, plus an `ENGINE` instance.

## Context injection

For the task's selected strategy (stored in `task_settings["learning.strategy"]`, default `adaptive`, plus optional `learning.strategy_modifiers` list), the Context Packet includes:

```json
{
  "learning_strategy": {
    "id": "mastery",
    "name": "...",
    "tagline": "...",
    "description": "...",
    "icon": "...",
    "best_for": ["..."],
    "loop": ["..."],
    "instruction": "...",
    "context_state": {"...": "..."},
    "modifiers": [{"id": "...", "name": "..."}]
  }
}
```

- Composite strategies use `primary+enhancer...` ids and append `【组合增强 …】` sections to `instruction`.
- The global language directive is appended to `instruction` before budget truncation.
- `context.learning_strategy_instruction_budget` (default 1600) and `context.learning_context_state_budget` (default 1400) bound size; truncation is deterministic and recorded in `budgets.truncations` (`learning_strategy.instruction`, `learning_strategy.context_state`).
- The workbench localizes strategy metadata from its own dictionaries, falling back to server metadata for unknown strategies.

## Signals and state

Hosts report per-answer `answer_feedback.strategy_signal`: `verdict` (`MASTERED`, `PARTIAL`, `NOT_YET`, `UNKNOWN`), `next_move` (`CONTINUE`, `DEEPER`, `HINT`, `REVIEW`, `RETRY`, `COMPLETE`, `NONE`), `note`, and for exam drill an `error_tag` (`CONCEPT`, `CALC`, `READING`, `PREREQ`, `EXPRESSION`, `TIME`, `NONE`).

State is persisted in three tables introduced by migrations 0011–0013:

- `question_learning_states` — latest verdict/next_move/note and per-strategy `strategy_data_json` for each question.
- `task_learning_states` — per-strategy task state `state_json` (counters, stages, due schedules).
- `question_prerequisites` — explicit prerequisite DAG edges (prerequisite → goal) used by `prereq_backward`.

Composite engines run enhancer `on_analysis` hooks first and the primary engine last so the primary `next_move` wins; each enhancer persists its own state.

## Deterministic behaviors

- **Prerequisites** — `prereq_backward` maintains frontier and retry-ready sets, recommends revisiting mastered parents, and draws prerequisite edges in the graph (`prerequisite: true`).
- **Mastery** — two consecutive `MASTERED` verdicts pass; attempts and raw mastery are tracked.
- **Scaffolding** — hint level 0–3 escalates and withdraws support.
- **Socratic** — probe depth increments and falls back after repeated probing.
- **Feynman** — teach-back rounds and mastered explanations.
- **Paper 3-pass** — pass stage progression and stage mastery threshold.
- **Spaced retrieval** — due dates and review scheduling; `ReviewQueueService` materializes due reviews as active questions when a task has no active/queued question, and marks queue entries done when the review is answered. Duplicate materialization per `due_at` is prevented.
- **Exam drill / interleaving / concept map / metacognition / inquiry / contrastive / case PBL / project-based** — bounded counters, error tags, relation/type variety, reflection phases, hypothesis evidence, confusable pairs, case and milestone counts.
- **Bounds** — plan construction considers at most the most recent 400 questions (`MAX_PLAN_QUESTIONS`) and caps prerequisite depth at 20 (`MAX_DEPTH`), using iterative traversal.

## Plan API and structured output

`GET /api/v1/panel/tasks/{task_id}/learning-plan` returns the engine plan with:

- `strategy_id`, `summary.chips` (legacy Chinese fallback texts) and `summary.chip_specs` (`[{key, params, text}]`) for frontend localization;
- `items` (question ids, status, verdict, next move, etc.);
- `recommendation` with `question_id`, `action`, `reason` (legacy Chinese) plus `reason_code` and optional `reason_params`;
- modifier metadata and state for composite strategies;
- pagination (`limit`/`offset`) and a 15-second revision-keyed cache invalidated by task/graph revision or strategy/modifier changes.

Counter-style engines prepend progress chips (`progress` / `progressWithTotal`), and all engines emit `chip_specs` with keys under `learning.chip.*` in the frontend dictionary. `check_i18n.py` verifies that static chip keys and reason codes have translations.

## AI strategy recommendation

`POST /api/v1/panel/tasks/{task_id}/recommend-strategy` registers a request; the Hermes plugin polls `/internal/host/strategy-recommendations`, asks the host LLM to choose among 16 strategies, and posts back to `/internal/host/strategy-recommendations/{task_id}/complete`, which validates the strategy id and stores `learning.strategy`. The feature is optional and does not add LLM/API keys to AskMe.

## Changing or adding a strategy

1. Add a module under `src/askme/application/learning_strategies/` exporting `STRATEGY` and `ENGINE`.
2. Register it in `registry.py` and update `learning_strategy` metadata/locale keys (`learning.strategy.<id>.*`, chip and reason keys).
3. Add tests: roundtrip serialization for every strategy (`tests/integration/test_learning_strategies_all.py`), boundary behavior, context budget, plan pagination, and i18n checks (`scripts/check_i18n.py`).
4. Document it in [user-guide/learning-strategies.md](../user-guide/learning-strategies.md) and add an ADR if it changes architecture.