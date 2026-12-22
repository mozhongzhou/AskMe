"""Markdown export renderer (Phase 1 presets: conclusion/full), localized headings."""

from __future__ import annotations

from typing import Any

from ...i18n import DEFAULT_LANG, tr


def render_markdown(data: dict[str, Any], lang: str = DEFAULT_LANG) -> str:
    task = data["task"]
    lines: list[str] = []
    lines.append(tr(lang, "export.title", head_question=task['head_question']))
    lines.append("")
    lines.append(tr(lang, "export.exportedAt", exported_at=data['exported_at']))
    lines.append(tr(lang, "export.taskId", task_id=task['task_id']))
    lines.append(tr(lang, "export.taskRevision", revision=data['task_revision']))
    lines.append(tr(lang, "export.policy", policy_id=data['policy']['policy_id'], policy_version=data['policy']['policy_version']))
    lines.append(tr(lang, "export.preset", preset=data['preset']))
    lines.append(tr(
        lang, "export.includesRaw",
        value=tr(lang, "export.yes" if data['include_raw_quotes'] else "export.no"),
    ))
    lines.append("")
    lines.append(tr(lang, "export.overview"))
    if task.get("description"):
        lines.append(task["description"])
    lines.append("")
    lines.append(tr(lang, "export.coverage"))
    for area in data["coverage"]["touched_areas"]:
        lines.append(tr(lang, "export.touchedArea", area=area))
    for q in data["coverage"]["open_questions"]:
        lines.append(tr(lang, "export.openQuestion", question=q))
    lines.append("")
    lines.append(tr(lang, "export.infoNodes"))
    for node in data["info_nodes"]:
        lines.append(f"### {node['kind']} · {node['content']}")
        lines.append(tr(
            lang, "export.infoNodeLine",
            sensitivity=node['sensitivity'], verification=node['verification'],
            origin_type=node['origin_type'], content_form=node['content_form'],
            activation_state=node['activation_state'],
        ))
        if node.get("applicable_scope"):
            lines.append(tr(lang, "export.applicableScope", scope=node['applicable_scope']))
        lines.append("")
    if not data["info_nodes"]:
        lines.append(tr(lang, "export.noInfoNodes"))
        lines.append("")
    lines.append(tr(lang, "export.conflicts"))
    for cf in data["conflicts"]:
        lines.append(tr(
            lang, "export.conflictLine",
            conflict_kind=cf['conflict_kind'], description=cf['description'],
            conditions=cf['conditions'], status=cf['status'],
        ))
    if not data["conflicts"]:
        lines.append(tr(lang, "export.noConflicts"))
    lines.append("")
    lines.append(tr(lang, "export.qaLog"))
    answers_by_q = {a["question_id"]: a for a in data.get("answers", [])}
    for q in data.get("questions", []):
        lines.append(tr(lang, "export.questionHeading", text=q['text']))
        lines.append(tr(
            lang, "export.questionMeta",
            status=q['status'], purpose=q['why_asked']['purpose'],
            wanted_info=q['why_asked']['wanted_info'], helps_with=q['why_asked']['helps_with'],
        ))
        ans = answers_by_q.get(q["question_id"])
        if ans:
            lines.append(tr(
                lang, "export.answerMeta",
                exit_kind=ans['exit_kind'], content_quality=ans['content_quality'], origin_type=ans['origin_type'],
            ))
            if ans.get("summary"):
                lines.append(tr(lang, "export.feedbackSummary", summary=ans['summary']))
            if data["include_raw_quotes"] and ans.get("raw_text"):
                lines.append(tr(lang, "export.rawQuote", raw_text=ans['raw_text']))
        lines.append("")
    if data["include_raw_quotes"]:
        lines.append(tr(lang, "export.rawExcerpts"))
        for quote in data.get("raw_quotes", []):
            lines.append(tr(lang, "export.rawExcerptLine", text=quote['text'], answer_id=quote['answer_id']))
        lines.append("")
    if data.get("events"):
        lines.append(tr(lang, "export.eventSummary"))
        for ev in data["events"]:
            lines.append(tr(
                lang, "export.eventLine",
                occurred_at=ev['occurred_at'], event_type=ev['event_type'], task_seq=ev['task_seq'],
            ))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
