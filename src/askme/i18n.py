"""Minimal server-side locale helpers for generated Markdown artifacts (results / exports).

The web UI uses its own JSON locale files in ``src/askme/web/i18n/``. This module only
covers documents generated on the server (result Markdown and task export Markdown), so
their headings/boilerplate match the requested language while user/Agent content stays
in its original content language.
"""

from __future__ import annotations

from typing import Any

SUPPORTED_LANGS = ("zh-CN", "en")
DEFAULT_LANG = "zh-CN"


def normalize_lang(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    if s == "en" or s.startswith("en-"):
        return "en"
    return "zh-CN"


def resolve_lang(explicit: str | None = None, accept_language: str | None = None) -> str:
    if explicit:
        return normalize_lang(explicit)
    if accept_language:
        # Respect an explicit English preference; otherwise fall back to zh-CN so older
        # callers/tests keep their original output.
        for part in str(accept_language).split(","):
            tag = part.split(";", 1)[0].strip().lower()
            if tag.startswith("zh"):
                return "zh-CN"
            if tag.startswith("en"):
                return "en"
    return DEFAULT_LANG


_MESSAGES: dict[str, dict[str, str]] = {
    "result.md.title.handoff": {"zh-CN": "# AskMe 执行交接包", "en": "# AskMe Execution Handoff Package"},
    "result.md.title.coach": {"zh-CN": "# AskMe 学习诊断报告", "en": "# AskMe Learning Diagnosis Report"},
    "result.md.taskRestatement": {"zh-CN": "任务重述", "en": "Task restatement"},
    "result.md.none": {"zh-CN": "- （无）", "en": "- (none)"},
    # Handoff sections
    "result.section.handoff.task_restatement": {"zh-CN": "任务重述", "en": "Task restatement"},
    "result.section.handoff.evidence_supported": {"zh-CN": "已确认事实", "en": "Confirmed facts"},
    "result.section.handoff.user_preferences": {"zh-CN": "用户偏好", "en": "User preferences"},
    "result.section.handoff.user_constraints": {"zh-CN": "约束与边界", "en": "Constraints & boundaries"},
    "result.section.handoff.assumptions": {"zh-CN": "执行假设", "en": "Execution assumptions"},
    "result.section.handoff.open_questions": {"zh-CN": "待确认问题", "en": "Open questions"},
    "result.section.handoff.conflicts_and_conditions": {"zh-CN": "冲突与条件", "en": "Conflicts & conditions"},
    "result.section.handoff.recommendations": {"zh-CN": "执行建议", "en": "Recommendations"},
    "result.section.handoff.next_steps": {"zh-CN": "下一步行动", "en": "Next steps"},
    "result.section.handoff.sources_and_versions": {"zh-CN": "来源和版本", "en": "Sources & versions"},
    # Coach sections
    "result.section.coach.task_restatement": {"zh-CN": "任务重述", "en": "Task restatement"},
    "result.section.coach.evidence_supported": {"zh-CN": "已掌握 / 已证明的理解", "en": "Mastered / demonstrated understanding"},
    "result.section.coach.user_preferences": {"zh-CN": "学习方式偏好", "en": "Learning preferences"},
    "result.section.coach.user_constraints": {"zh-CN": "当前约束与前置缺口", "en": "Current constraints & prerequisite gaps"},
    "result.section.coach.assumptions": {"zh-CN": "诊断假设", "en": "Diagnostic assumptions"},
    "result.section.coach.open_questions": {"zh-CN": "误解与知识缺口", "en": "Misconceptions & knowledge gaps"},
    "result.section.coach.conflicts_and_conditions": {"zh-CN": "矛盾与条件", "en": "Contradictions & conditions"},
    "result.section.coach.recommendations": {"zh-CN": "学习地图与建议", "en": "Learning map & recommendations"},
    "result.section.coach.next_steps": {"zh-CN": "下一步练习与复习", "en": "Next practice & review"},
    "result.section.coach.sources_and_versions": {"zh-CN": "来源和版本", "en": "Sources & versions"},
    # Export Markdown
    "export.title": {"zh-CN": "# AskMe 导出：{head_question}", "en": "# AskMe export: {head_question}"},
    "export.exportedAt": {"zh-CN": "- 导出时间：{exported_at}", "en": "- Exported at: {exported_at}"},
    "export.taskId": {"zh-CN": "- 任务 ID：`{task_id}`", "en": "- Task ID: `{task_id}`"},
    "export.taskRevision": {"zh-CN": "- Task revision：{revision}", "en": "- Task revision: {revision}"},
    "export.policy": {"zh-CN": "- 策略：`{policy_id}` {policy_version}", "en": "- Policy: `{policy_id}` {policy_version}"},
    "export.preset": {"zh-CN": "- 预设：`{preset}`", "en": "- Preset: `{preset}`"},
    "export.includesRaw": {"zh-CN": "- 含原始用户原话：{value}", "en": "- Includes raw user quotes: {value}"},
    "export.yes": {"zh-CN": "是", "en": "yes"},
    "export.no": {"zh-CN": "否", "en": "no"},
    "export.overview": {"zh-CN": "## 任务概览", "en": "## Task overview"},
    "export.coverage": {"zh-CN": "## 覆盖范围", "en": "## Coverage"},
    "export.touchedArea": {"zh-CN": "- 已触达：{area}", "en": "- Touched: {area}"},
    "export.openQuestion": {"zh-CN": "- 待明确：{question}", "en": "- Open question: {question}"},
    "export.infoNodes": {"zh-CN": "## 信息节点", "en": "## Info nodes"},
    "export.infoNodeLine": {
        "zh-CN": "- 敏感度：{sensitivity}；核验：{verification}；来源：{origin_type}/{content_form}；激活：{activation_state}",
        "en": "- Sensitivity: {sensitivity}; Verification: {verification}; Origin: {origin_type}/{content_form}; Activation: {activation_state}",
    },
    "export.applicableScope": {"zh-CN": "- 适用范围：{scope}", "en": "- Applicable scope: {scope}"},
    "export.noInfoNodes": {"zh-CN": "（暂无信息节点）", "en": "(no info nodes)"},
    "export.conflicts": {"zh-CN": "## 冲突", "en": "## Conflicts"},
    "export.conflictLine": {
        "zh-CN": "- [{conflict_kind}] {description}（条件：{conditions}；状态：{status}）",
        "en": "- [{conflict_kind}] {description} (conditions: {conditions}; status: {status})",
    },
    "export.noConflicts": {"zh-CN": "（暂无冲突）", "en": "(no conflicts)"},
    "export.qaLog": {"zh-CN": "## 问答记录", "en": "## Q&A log"},
    "export.questionHeading": {"zh-CN": "### 问：{text}", "en": "### Q: {text}"},
    "export.questionMeta": {
        "zh-CN": "- 状态：{status}；为什么问：{purpose} / {wanted_info} / {helps_with}",
        "en": "- Status: {status}; Why asked: {purpose} / {wanted_info} / {helps_with}",
    },
    "export.answerMeta": {
        "zh-CN": "- 回答类型：{exit_kind}；质量：{content_quality}；来源：{origin_type}",
        "en": "- Answer kind: {exit_kind}; Quality: {content_quality}; Origin: {origin_type}",
    },
    "export.feedbackSummary": {"zh-CN": "- 反馈摘要：{summary}", "en": "- Feedback summary: {summary}"},
    "export.rawQuote": {"zh-CN": "- 用户原话：{raw_text}", "en": "- Raw user quote: {raw_text}"},
    "export.rawExcerpts": {"zh-CN": "## 原话节选", "en": "## Raw quote excerpts"},
    "export.rawExcerptLine": {"zh-CN": "- {text}（来源 {answer_id}）", "en": "- {text} (source {answer_id})"},
    "export.eventSummary": {"zh-CN": "## 事件摘要", "en": "## Event summary"},
    "export.eventLine": {"zh-CN": "- {occurred_at} {event_type}（#{task_seq}）", "en": "- {occurred_at} {event_type} (#{task_seq})"},
}


def tr(lang: str, key: str, **params: Any) -> str:
    entry = _MESSAGES.get(key)
    if entry is None:
        return key
    template = entry.get(normalize_lang(lang), entry.get(DEFAULT_LANG, key))
    if not params:
        return template
    out = template
    for name, value in params.items():
        out = out.replace("{" + name + "}", "" if value is None else str(value))
    return out


def result_markdown_title(mode: str, lang: str = DEFAULT_LANG) -> str:
    key = "result.md.title.coach" if mode == "coach" else "result.md.title.handoff"
    return tr(lang, key)


def result_section_title(mode: str, section: str, lang: str = DEFAULT_LANG) -> str:
    m = "coach" if mode == "coach" else "handoff"
    return tr(lang, f"result.section.{m}.{section}")
