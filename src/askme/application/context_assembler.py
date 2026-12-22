"""Context Assembler: deterministic, budgeted, sensitivity-filtered Context Packet."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping

import jsonschema

from ..config import Config, PROJECT_ROOT
from ..domain.refs import info_version_ref
from ..errors import ValidationError
from ..ids import new_id
from ..timeutil import now_iso
from .tasks_service import (
    TaskService,
    _json_load,
    analysis_summary,
    get_turn,
    load_task_settings,
    question_view,
)
from .tx import UnitOfWork
from .revisions import graph_hash
from .work_items_service import work_item_view
from .questioning import resolve_questioning_method, task_questioning_method
from .language import detect_output_language, language_directive
from .learning_strategies import get_strategy
from .learning_strategies.composition import get_task_engine, load_task_modifiers

logger = logging.getLogger(__name__)


def _context_question(uow: UnitOfWork, qrow: Mapping[str, Any] | None, task_id: str, directive: str = "") -> dict[str, Any] | None:
    if qrow is None or qrow["status"] != "ACTIVE":
        return None
    method_raw = qrow["questioning_method"] if "questioning_method" in qrow.keys() else None
    method = resolve_questioning_method(uow, task_id, method_raw)
    return {
        "question_id": qrow["id"],
        "text": qrow["text"],
        "why_asked": {
            "purpose": qrow["why_purpose"],
            "wanted_info": qrow["why_wanted_info"],
            "helps_with": qrow["why_helps_with"],
        },
        "options": _json_load(qrow["options_json"], []),
        "parent_question_id": qrow["parent_question_id"],
        "activated_at": qrow["activated_at"],
        "questioning_method": method["id"],
        "questioning_method_label": method["label"],
        "questioning_method_instruction": method["instruction"] + (("\n\n" + directive) if directive else ""),
    }


def _coach_material_excerpt(text: str, query: str, limit: int = 12000) -> str:
    """For long papers, pick the most relevant paragraphs deterministically instead of blind truncation."""
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    # Split on blank lines / double newlines, then hard-wrap very long blocks.
    raw_parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    parts: list[str] = []
    for part in raw_parts:
        if len(part) <= 2400:
            parts.append(part)
        else:
            for i in range(0, len(part), 2000):
                parts.append(part[i:i + 2000])
    if not parts:
        return text[:limit]
    terms: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", query or ""):
        for n in (2, 3, 4):
            for i in range(0, max(0, len(run) - n + 1)):
                terms.add(run[i:i + n])
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9_^\-]{1,}", query or ""):
        terms.add(tok.lower())
    skip_terms = {"什么", "为什么", "怎么", "一下", "这个", "那个", "请解释", "解释", "为什么", "用户", "当前"}
    term_list = [t for t in terms if t not in skip_terms][:160]
    def score(part: str) -> int:
        low = part.lower()
        return sum(low.count(t.lower()) for t in term_list)
    selected = [0]  # always keep the opening context
    budget = limit - len(parts[0]) - 80
    ranked = sorted(range(1, len(parts)), key=lambda i: (-score(parts[i]), i))
    picked = set(selected)
    for i in ranked:
        p = parts[i]
        if score(p) <= 0 and len(picked) > 2:
            continue
        if len(p) + 60 <= budget:
            picked.add(i); budget -= len(p) + 60
        if budget <= 0:
            break
    out: list[str] = []
    for i in sorted(picked):
        out.append(f"[材料片段 {i + 1}/{len(parts)}]\n{parts[i]}")
    joined = "\n\n".join(out)
    if len(joined) > limit:
        joined = joined[:limit]
    return "（长材料节选：优先保留开头与和当前问题最相关的段落）\n\n" + joined


def _budget_context_state(state: Any, budget: int) -> tuple[dict[str, Any], int]:
    """Deterministically trim strategy context_state to a character budget.

    Trims long strings first, then removes items from the longest lists until the
    compact JSON fits. Returns (trimmed_state, omitted_item_count).
    """
    if not isinstance(state, dict):
        return {}, 0
    text = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= budget:
        return state, 0

    def _cap(value: Any) -> Any:
        if isinstance(value, str):
            return value if len(value) <= 200 else value[:199] + "…"
        if isinstance(value, list):
            return [_cap(v) for v in value]
        if isinstance(value, dict):
            return {str(k): _cap(v) for k, v in value.items()}
        return value

    data = _cap(state)
    omitted = 0

    def _find_lists(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], list[Any]]]:
        found: list[tuple[tuple[Any, ...], list[Any]]] = []
        if isinstance(value, list):
            found.append((path, value))
            for idx, item in enumerate(value):
                found.extend(_find_lists(item, path + (idx,)))
        elif isinstance(value, dict):
            for key, item in value.items():
                found.extend(_find_lists(item, path + (key,)))
        return found

    def _drop_at(path: tuple[Any, ...], index: int) -> None:
        container: Any = data
        for key in path:
            container = container[key]
        if isinstance(container, list) and 0 <= index < len(container):
            container.pop(index)

    for _ in range(1000):
        if len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))) <= budget:
            break
        lists = [(len(lst), path, lst) for path, lst in _find_lists(data) if lst]
        if not lists:
            break
        lists.sort(key=lambda item: (item[0], len(item[1])), reverse=True)
        count, path, _lst = lists[0]
        _drop_at(path, count - 1)
        omitted += 1
    if len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))) > budget:
        guidance = str(data.get("guidance") or data.get("advice") or "")
        while guidance and len(json.dumps({"guidance": guidance}, ensure_ascii=False, separators=(",", ":"))) > budget:
            guidance = guidance[:-1]
        data = {"guidance": guidance} if guidance else {}
        omitted = max(omitted, 1)
    if omitted:
        data["_truncated"] = True
    return data, omitted


class ContextAssembler:
    def __init__(self, db: Any, config: Config) -> None:
        self.db = db
        self.config = config
        self.tasks = TaskService(db, config)

    def build(
        self,
        *,
        workspace_id: str,
        task_id: str,
        purpose: str = "turn",
        question_id: str | None = None,
        branch_id: str | None = None,
        work_item_id: str | None = None,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
        answer_samples = [
            r["raw_text"] for r in uow.query(
                "SELECT raw_text FROM answers WHERE task_id=? ORDER BY answered_at DESC, id DESC LIMIT 5",
                (task_id,),
            )
        ]
        output_language = detect_output_language(task["head_question"], answer_samples)
        directive = language_directive(output_language)
        work_item_row = None
        if work_item_id:
            work_item_row = uow.query_one(
                "SELECT * FROM work_items WHERE id=? AND task_id=?", (work_item_id, task_id)
            )
            if work_item_row is None:
                raise ValidationError(f"work item not found in task: {work_item_id}")
            if branch_id and work_item_row["branch_id"] and branch_id != work_item_row["branch_id"]:
                raise ValidationError("branch_id does not match work item branch")
            branch_id = branch_id or work_item_row["branch_id"]
        branch_row = None
        if branch_id:
            branch_row = uow.query_one(
                "SELECT * FROM interview_branches WHERE id=? AND task_id=?", (branch_id, task_id)
            )
            if branch_row is None:
                raise ValidationError(f"branch not found in task: {branch_id}")
        else:
            branch_row = uow.query_one(
                "SELECT * FROM interview_branches WHERE task_id=? AND origin_kind='TASK_ROOT' "
                "ORDER BY created_at, id LIMIT 1", (task_id,)
            )
        branch_filter = branch_id
        if question_id:
            qr = uow.query_one("SELECT * FROM question_nodes WHERE id=? AND task_id=?", (question_id, task_id))
            if qr is None:
                from ..errors import QuestionNotFoundError
                raise QuestionNotFoundError(f"question not found: {question_id}")
        policy_row = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (task["policy_binding_id"],))
        if policy_row is None:
            raise ValidationError("task has no policy binding")
        from ..policy.loader import resolve_policy
        policy = resolve_policy(self.config, policy_row["policy_id"])

        current_q = None
        if task["current_question_id"]:
            current_q = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (task["current_question_id"],))
        if question_id:
            current_q = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (question_id,))
        queued_sql = "SELECT id FROM question_nodes WHERE task_id=? AND status='QUEUED'"
        queued_params: list[Any] = [task_id]
        if branch_filter:
            queued_sql += " AND (branch_id IS NULL OR branch_id=?)"
            queued_params.append(branch_filter)
        queued = uow.query(queued_sql + " ORDER BY queue_position, id", queued_params)

        pending_analysis = None
        if task["pending_analysis_id"] and task["pending_answer_id"]:
            ans = uow.query_one("SELECT * FROM answers WHERE id=?", (task["pending_answer_id"],))
            ana = uow.query_one("SELECT * FROM analyses WHERE id=?", (task["pending_analysis_id"],))
            if ans is not None and ana is not None:
                answered_q = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (ans["question_id"],))
                answered_method = resolve_questioning_method(
                    uow, task_id,
                    (answered_q["questioning_method"] if answered_q is not None and "questioning_method" in answered_q.keys() else None),
                )
                last_error = _json_load(ana["last_error_json"], None)
                if last_error is not None and isinstance(last_error, dict):
                    last_error = {
                        "code": str(last_error.get("code", "UNKNOWN"))[:64],
                        "path": (str(last_error["path"])[:256] if last_error.get("path") else None),
                        "message": str(last_error.get("message", ""))[:500],
                    }
                pending_analysis = {
                    "analysis_id": ana["id"],
                    "answer_id": ans["id"],
                    "question_id": ans["question_id"],
                    "exit_kind": ans["exit_kind"],
                    "raw_text": ans["raw_text"] or "",
                    "answered_at": ans["answered_at"],
                    "content_quality": ans["content_quality"],
                    "based_on_task_revision": int(ana["based_on_task_revision"]),
                    "analysis_status": "ANALYSIS_COMMITTED" if ana["status"] == "COMMITTED" else (
                        "ANALYSIS_FAILED" if ana["status"] == "FAILED" else "ANALYSIS_PENDING"
                    ),
                    "last_error": last_error,
                    "origin_type": ans["origin_type"],
                    "questioning_method": answered_method["id"],
                    "questioning_method_label": answered_method["label"],
                    "questioning_method_instruction": answered_method["instruction"] + "\n\n" + directive,
                }

        turn_raw = get_turn(uow, task_id)
        turn = {
            "state": turn_raw["state"],
            "next_expected_action": turn_raw["next_expected_action"],
            "active_question": _context_question(uow, current_q, task_id, directive),
            "queued_question_ids": [r["id"] for r in queued],
            "pending_analysis": pending_analysis,
        }

        if branch_filter and branch_row is not None:
            coverage_row = uow.query_one(
                "SELECT * FROM branch_coverage WHERE branch_id=?", (branch_filter,)
            )
            if coverage_row is None and task["id"]:
                # No branch coverage yet: empty rather than leaking another branch's coverage.
                coverage_row = None
        else:
            coverage_row = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task_id,))
        coverage = {
            "touched_areas": _json_load(coverage_row["touched_areas_json"], []) if coverage_row else [],
            "open_questions": _json_load(coverage_row["open_questions_json"], []) if coverage_row else [],
        }

        candidate_set = None
        if task["active_candidate_set_id"]:
            cs = uow.query_one("SELECT * FROM candidate_sets WHERE id=?", (task["active_candidate_set_id"],))
            if cs is not None and (not branch_filter or not cs["branch_id"] or cs["branch_id"] == branch_filter):
                crows = uow.query(
                    "SELECT * FROM question_candidates WHERE candidate_set_id=? "
                    "ORDER BY CASE WHEN recommended_order IS NULL THEN 1 ELSE 0 END, recommended_order, id",
                    (cs["id"],),
                )
                candidate_set = {
                    "candidate_set_id": cs["id"],
                    "status": cs["status"],
                    "generation_mode": cs["generation_mode"],
                    "trigger_answer_id": cs["trigger_answer_id"],
                    "candidates": [
                        {
                            "candidate_id": r["id"],
                            "text": r["text"],
                            "angle_tag": r["angle_tag"],
                            "why_asked": {
                                "purpose": r["why_purpose"],
                                "wanted_info": r["why_wanted_info"],
                                "helps_with": r["why_helps_with"],
                            },
                            "options": _json_load(r["options_json"], []),
                            "source_refs": _json_load(r["source_refs_json"], []),
                            "recommended_order": r["recommended_order"],
                            "status": r["status"],
                        }
                        for r in crows
                    ],
                }

        char_budget = int(self.config.get("context.char_budget"))
        used_chars = 0
        truncations: list[dict[str, Any]] = []
        # Reserve a small framing overhead so used_chars stays honest and under budget.
        overhead = 300
        used_chars += overhead

        excluded_sensitive = 0
        enabled_rows = uow.query(
            "SELECT r.*, n.scope AS node_scope, n.kind AS node_kind, n.sensitivity AS node_sensitivity, "
            "n.workspace_id AS node_workspace, v.id AS v_id, v.version_no, v.content, v.verification, "
            "v.volatility, v.applicable_scope, v.origin_type AS v_origin, v.content_form AS v_form, "
            "v.source_refs_json AS v_source_refs "
            "FROM task_info_references r "
            "JOIN info_nodes n ON n.id = r.info_node_id "
            "JOIN info_node_versions v ON v.id = r.info_node_version_id "
            "WHERE r.task_id=? AND r.activation_state='ACTIVE' AND r.context_visible=1 "
            "AND n.deleted_at IS NULL ORDER BY r.created_at, r.id",
            (task_id,),
        )
        enabled_versions: list[dict[str, Any]] = []
        source_refs: list[str] = []
        contains_raw = bool(pending_analysis and (pending_analysis.get("raw_text") or "").strip())
        contains_sensitive = False
        for r in enabled_rows:
            if r["node_sensitivity"] == "HIGHLY_SENSITIVE":
                excluded_sensitive += 1
                continue
            content = r["content"]
            truncated = False
            remaining = char_budget - used_chars
            max_len = min(2000, max(0, remaining))
            if max_len <= 0:
                truncations.append({"section": "enabled_info_versions", "omitted_count": 1, "reason": "BUDGET"})
                continue
            if len(content) > max_len:
                content = content[:max_len]
                truncated = True
                truncations.append({"section": "enabled_info_versions", "omitted_count": 1, "reason": "BUDGET"})
            used_chars += len(content)
            if r["v_form"] == "VERBATIM_QUOTE":
                contains_raw = True
            if r["node_sensitivity"] != "NORMAL":
                contains_sensitive = True
            enabled_versions.append({
                "info_node_id": r["info_node_id"],
                "version_id": r["v_id"],
                "kind": r["node_kind"],
                "content": content,
                "verification": r["verification"],
                "volatility": r["volatility"],
                "applicable_scope": r["applicable_scope"],
                "origin_type": r["v_origin"],
                "scope": r["node_scope"],
                "sensitivity": r["node_sensitivity"],
                "inclusion_reason": "ENABLED_IN_TASK",
                "content_truncated": truncated,
                "content_form": r["v_form"],
            })
            source_refs.append(info_version_ref(r["v_id"]))
        if excluded_sensitive:
            truncations.append({
                "section": "enabled_info_versions",
                "omitted_count": excluded_sensitive,
                "reason": "SENSITIVITY",
            })

        conflicts = []
        for c in uow.query(
            "SELECT * FROM conflicts WHERE task_id=? AND status IN ('OPEN','EXPLAINED_UNRESOLVED') "
            "ORDER BY created_at, id", (task_id,)
        ):
            conflicts.append({
                "conflict_id": c["id"],
                "conflict_kind": c["conflict_kind"],
                "description": c["description"],
                "conditions": c["conditions"],
                "node_refs": _json_load(c["node_refs_json"], []),
                "status": c["status"],
            })

        max_ans = int(self.config.get("context.max_recent_answer_summaries"))
        recent_answers = []
        answer_sql = (
            "SELECT ans.*, ana.feedback_json AS feedback_json FROM answers ans "
            "LEFT JOIN analyses ana ON ana.id = ans.latest_analysis_id WHERE ans.task_id=?"
        )
        answer_params: list[Any] = [task_id]
        if branch_filter:
            answer_sql += " AND (ans.branch_id IS NULL OR ans.branch_id=?)"
            answer_params.append(branch_filter)
        answer_sql += " ORDER BY ans.answered_at DESC, ans.id DESC LIMIT ?"
        answer_params.append(max_ans)
        for a in uow.query(answer_sql, answer_params):
            fb = _json_load(a["feedback_json"], {}) if a["feedback_json"] else {}
            summary = (fb.get("summary") if isinstance(fb, dict) else None) or "（暂无反馈摘要）"
            recent_answers.append({
                "answer_id": a["id"],
                "question_id": a["question_id"],
                "exit_kind": a["exit_kind"],
                "summary": str(summary)[:500],
                "answered_at": a["answered_at"],
                "raw_text_included": False,
                "origin_type": a["origin_type"],
            })
            used_chars += len(str(summary)[:500]) + 40

        max_events = int(self.config.get("context.max_recent_events"))
        recent_events = []
        for ev in uow.query(
            "SELECT id, event_type, occurred_at FROM events WHERE task_id=? "
            "ORDER BY task_seq DESC LIMIT ?", (task_id, max_events)
        ):
            recent_events.append({
                "event_id": ev["id"],
                "event_type": ev["event_type"],
                "occurred_at": ev["occurred_at"],
                "summary": ev["event_type"].replace("_", " ")[:300],
            })
            used_chars += len(ev["event_type"]) + 30

        branch_doc = None
        if branch_row is not None:
            branch_doc = {
                "branch_id": branch_row["id"],
                "task_id": branch_row["task_id"],
                "parent_branch_id": branch_row["parent_branch_id"],
                "origin_kind": branch_row["origin_kind"],
                "label": branch_row["label"],
                "status": branch_row["status"],
                "revision": int(branch_row["revision"]),
            }
        work_item_doc = None
        if work_item_row is not None:
            work_item_doc = work_item_view(work_item_row)
            work_item_doc["is_terminal"] = work_item_row["status"] in ("COMPLETED", "CANCELLED")
        opening_doc = None
        if work_item_row is not None and work_item_row["kind"] == "OPENING":
            settings = load_task_settings(uow, task_id)
            chosen = task_questioning_method(uow, task_id, task["head_question"])
            method_doc = resolve_questioning_method(uow, task_id, chosen)
            opening_mode = self.config.effective("product.opening.mode", settings)
            opening_size = int(self.config.get("product.opening.opening_set_size"))
            max_questions = 1 if opening_mode == "anchor_then_expand" else max(1, min(8, opening_size))
            opening_doc = {
                "questioning_method": method_doc["id"],
                "questioning_method_label": method_doc["label"],
                "questioning_method_instruction": method_doc["instruction"] + "\n\n" + directive,
                "opening_mode": opening_mode,
                "max_questions": max_questions,
            }
        q_rows = list(uow.query(
            "SELECT q.id, q.parent_question_id, q.text, q.status, q.why_purpose, "
            "q.why_wanted_info, q.why_helps_with, a.id AS answer_id, a.exit_kind, "
            "a.content_quality, a.raw_text, a.answered_at, "
            "ls.verdict AS learn_verdict, ls.next_move AS learn_next_move, ls.note AS learn_note "
            "FROM question_nodes q LEFT JOIN answers a ON a.id = q.latest_answer_id "
            "LEFT JOIN question_learning_states ls ON ls.question_id = q.id "
            "WHERE q.task_id=? ORDER BY q.created_at, q.id", (task_id,)
        ))
        question_history = []
        for qr in q_rows[-200:]:
            question_history.append({
                "question_id": qr["id"], "parent_question_id": qr["parent_question_id"],
                "text": str(qr["text"])[:260], "status": qr["status"],
                "why_purpose": str(qr["why_purpose"] or "")[:140],
                "answer_exit_kind": qr["exit_kind"],
                "answer_quality": qr["content_quality"],
                "answer_excerpt": str(qr["raw_text"] or "")[:160],
                "verdict": qr["learn_verdict"],
                "next_move": qr["learn_next_move"],
                "learning_note": qr["learn_note"],
            })
        qrel_rows = list(uow.query(
            "SELECT from_question_id, to_question_id, relation, short_label, rationale "
            "FROM question_relations WHERE task_id=? ORDER BY created_at, id LIMIT 30",
            (task_id,),
        ))
        question_relations = [
            {
                "from_question_id": r["from_question_id"], "to_question_id": r["to_question_id"],
                "relation": r["relation"], "short_label": r["short_label"],
                "rationale": str(r["rationale"] or "")[:120] or None,
            }
            for r in qrel_rows
        ]
        # Deterministic repeated-theme hint: frequent 2-3 char CJK terms across questions.
        stop = {"什么", "怎么", "为什么", "是不是", "可以", "如果", "这个", "那个", "一个", "哪些", "哪个", "你还", "你现", "你的", "这一", "不是", "还是", "就是", "有没有", "能不能", "会不会", "我们", "你说", "这种", "这样", "时候", "问题", "情况", "地方", "多少", "怎么做", "哪一个"}
        term_qids: dict[str, set[str]] = {}
        for qr in q_rows:
            text = str(qr["text"] or "")
            for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
                for n in (2, 3):
                    for i in range(0, max(0, len(run) - n + 1)):
                        term = run[i:i+n]
                        if term in stop:
                            continue
                        term_qids.setdefault(term, set()).add(qr["id"])
        repeated = sorted(
            ((len(ids), term) for term, ids in term_qids.items() if len(ids) >= 3),
            key=lambda x: (-x[0], -len(x[1]), x[1]),
        )
        # Drop terms fully contained in a more frequent longer term.
        kept = []
        for count, term in repeated:
            if any(term != t2 and term in t2 and c2 >= count for c2, t2 in kept):
                continue
            kept.append((count, term))
            if len(kept) >= 6:
                break
        repeated_themes = [{"term": term, "question_count": count} for count, term in kept]
        task_settings = load_task_settings(uow, task_id)
        _strategy_setting = task_settings.get("learning.strategy")
        _strategy = get_strategy(_strategy_setting)
        learning_strategy = _strategy.context_view()
        _modifier_ids = load_task_modifiers(uow, task_id)
        if _modifier_ids:
            _mod_specs = [get_strategy(mid) for mid in _modifier_ids]
            learning_strategy["id"] = _strategy.id + "+" + "+".join(_modifier_ids)
            learning_strategy["name"] = _strategy.name + " + " + " + ".join(m.name for m in _mod_specs)
            learning_strategy["tagline"] = _strategy.tagline + " · 组合增强"
            learning_strategy["loop"] = list(_strategy.loop) + [f"增强：{m.name}" for m in _mod_specs]
            extra = "\n\n".join(
                f"【组合增强 {idx + 1}：{m.name}】\n" + m.instruction
                for idx, m in enumerate(_mod_specs)
            )
            learning_strategy["instruction"] = learning_strategy["instruction"] + "\n\n" + extra
        learning_strategy["instruction"] = str(learning_strategy.get("instruction") or "") + "\n\n" + directive
        instruction_budget = int(self.config.get("context.learning_strategy_instruction_budget"))
        instruction = str(learning_strategy.get("instruction") or "")
        if len(instruction) > instruction_budget:
            trimmed = instruction[:max(0, instruction_budget - 1)].rstrip() + "…"
            truncations.append({
                "section": "learning_strategy.instruction",
                "omitted_count": max(1, len(instruction) - len(trimmed)),
                "reason": "BUDGET",
            })
            learning_strategy["instruction"] = trimmed
        state_budget = int(self.config.get("context.learning_context_state_budget"))
        try:
            _state = get_task_engine(uow, task_id).context_state(uow, task_id)
        except Exception:
            logger.exception("learning strategy engine context_state failed")
            _state = {}
        _state, _omitted = _budget_context_state(_state, state_budget)
        if _omitted:
            truncations.append({
                "section": "learning_strategy.context_state",
                "omitted_count": _omitted,
                "reason": "BUDGET",
            })
        coach_task_mode = (task_settings.get("task.mode") or "handoff")
        coach_material_text = str(task_settings.get("coach.material") or "")
        coach_material_path = str(task_settings.get("coach.material_path") or "")
        coach_source_url_value = str(task_settings.get("coach.source_url") or "")
        if coach_task_mode == "coach" and not coach_material_text:
            legacy_candidate = coach_material_path or coach_source_url_value
            if legacy_candidate:
                from .material_reader import (
                    load_text_from_path_cached,
                    looks_like_local_path,
                    normalize_local_path,
                )
                if looks_like_local_path(legacy_candidate):
                    try:
                        norm = normalize_local_path(legacy_candidate)
                        if not coach_material_path:
                            coach_material_path = norm
                        coach_material_text, _truncated = load_text_from_path_cached(norm)
                    except Exception:
                        logger.exception("coach material path extraction failed")

        learning_strategy["context_state"] = _state

        packet = {
            "schema_version": "1.0",
            "context_revision": new_id("ctx"),
            "output_language": output_language,
            "language_directive": directive,
            "generated_at": now_iso(),
            "purpose": purpose,
            "context_policy_version": "1.0",
            "task_revision": int(task["revision"]),
            "graph_revision": int(task["graph_revision"] or 0),
            "graph_hash": graph_hash(uow, task_id),
            "branch": branch_doc,
            "work_item": work_item_doc,
            "task": {
                "workspace_id": task["workspace_id"],
                "task_id": task["id"],
                "interview_mode": (task_settings.get("interview.mode") or "brainstorm"),
                "task_mode": (task_settings.get("task.mode") or "handoff"),
                "coach_material": _coach_material_excerpt(
                    coach_material_text,
                    " ".join([str(task["head_question"] or "")] + [str(r["text"] or "") for r in q_rows[-4:]]),
                ),
                "coach_material_path": coach_material_path,
                "coach_source_title": str(task_settings.get("coach.source_title") or ""),
                "coach_source_url": coach_source_url_value,
                "head_question": task["head_question"],
                "description": task["description"],
                "task_kind": task["task_kind"],
                "task_kind_source": task["task_kind_source"],
                "main_axis": task["main_axis"],
                "status": task["status"],
                "policy": {
                    "policy_id": policy_row["policy_id"],
                    "policy_version": policy_row["policy_version"],
                    "config_hash": policy_row["config_hash"],
                    "config_summary": _json_load(policy_row["config_json"], {}),
                    "focus_areas": policy.focus_areas,
                    "possible_omissions": policy.possible_omissions,
                    "limitations": policy.limitations,
                },
            },
            "turn": turn,
            "coverage": coverage,
            "candidate_set": candidate_set,
            "enabled_info_versions": enabled_versions,
            "conflicts": conflicts,
            "recent_answers": recent_answers,
            "question_history": question_history,
            "question_relations": question_relations,
            "learning_strategy": learning_strategy,
            "repeated_themes": repeated_themes,
            "evidence": [],
            "recent_events": recent_events,
            "todos": [],
            "source_refs": sorted(set(source_refs)),
            "budgets": {
                "char_budget": char_budget,
                "used_chars": min(used_chars, char_budget),
                "truncations": truncations,
            },
            "data_handling": {
                "contains_raw_user_text": contains_raw,
                "contains_sensitive_info": contains_sensitive,
                "excluded_sensitive_count": excluded_sensitive,
                "notice": (
                    "本材料包仅用于当前任务；包含待分析回答原文与信息节点摘要，"
                    "不包含 HIGHLY_SENSITIVE 节点；未经授权不要发送到外部服务。"
                ),
            },
        }
        if opening_doc is not None:
            packet["opening"] = opening_doc
        schema = json.loads((PROJECT_ROOT / "schemas" / "context-packet.v1.schema.json").read_text(encoding="utf-8"))
        try:
            jsonschema.validate(packet, schema)
        except jsonschema.ValidationError as exc:
            raise ValidationError(f"context packet schema invalid: {exc.message}") from exc
        return packet
