"""Pre-created workspace categories for the Panel."""
from __future__ import annotations

from ..domain.events import EventWriter
from ..timeutil import now_iso
from .tx import UnitOfWork

DEFAULT_WORKSPACES = [
    ("ws_default_work", "谋定项目", "设计、方案、文案、决策：先想清楚，再交给 Agent 执行"),
    ("ws_default_learn", "学习教练", "读论文、学概念、练技能：围绕材料诊断理解、逐步引导"),
    ("ws_default_create", "创作与写作", "文案、内容创作、研究与灵感整理"),
    ("ws_default_life", "生活决策", "个人选择、生活规划、消费决策"),
    ("ws_default_other", "其他", "暂时不属于以上分类的任务"),
]
DEFAULT_IDS = {wid for wid, _, _ in DEFAULT_WORKSPACES}
DEFAULT_ORDER = {wid: i for i, (wid, _, _) in enumerate(DEFAULT_WORKSPACES)}


def workspace_view(row, *, task_count: int = 0) -> dict:
    return {
        "workspace_id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "is_default": row["id"] in DEFAULT_IDS,
        "task_count": task_count,
    }


def ensure_default_workspaces(db) -> None:
    """Idempotently create the example workspace types (Panel only)."""
    uow = UnitOfWork(db)
    # Only seed on a database that has never had the default workspaces.
    # If the user deleted some (or all) of them, do not resurrect them on next load.
    ever = uow.query_one("SELECT id FROM workspaces WHERE id LIKE 'ws_default_%' LIMIT 1")
    if ever is not None:
        return
    existing = {r["id"] for r in uow.query("SELECT id FROM workspaces WHERE deleted_at IS NULL")}
    missing = [w for w in DEFAULT_WORKSPACES if w[0] not in existing]
    if not missing:
        return
    now = now_iso()
    with uow.transaction():
        for wid, name, desc in missing:
            # re-check inside the transaction for concurrent callers
            row = uow.query_one("SELECT id FROM workspaces WHERE id=?", (wid,))
            if row is not None:
                continue
            uow.execute(
                "INSERT INTO workspaces(id, name, description, revision, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (wid, name, desc, 1, now, now),
            )
            EventWriter(uow).append(
                event_type="WorkspaceCreated", workspace_id=wid,
                payload={"workspace_id": wid},
                actor_type="PANEL_USER", actor_id="system",
                source_channel="panel", aggregate_revision=1, occurred_at=now,
            )
