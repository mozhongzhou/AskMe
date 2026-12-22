"""AI learning-strategy recommendation request/result helpers."""
from __future__ import annotations

import json
from typing import Any, Mapping

from .registry import STRATEGIES, get_strategy

REQUEST_KEY = "recommendation.strategy.request"
RESULT_KEY = "recommendation.strategy.result"


def compact_catalog() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sid in STRATEGIES:
        s = STRATEGIES[sid]
        out.append({
            "id": s.id, "name": s.name, "tagline": s.tagline,
            "description": s.description, "best_for": list(s.best_for),
            "is_default": s.is_default,
        })
    return out


def upsert_setting(uow, task_id: str, key: str, payload: Mapping[str, Any], now: str) -> None:
    raw = json.dumps(dict(payload), ensure_ascii=False)
    row = uow.query_one("SELECT key FROM task_settings WHERE task_id=? AND key=?", (task_id, key))
    if row:
        uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key=?", (raw, now, task_id, key))
    else:
        uow.execute("INSERT INTO task_settings(task_id,key,value_json,updated_at) VALUES (?,?,?,?)", (task_id, key, raw, now))


def material_excerpt(settings: Mapping[str, Any], limit: int = 1400) -> str:
    mat = str(settings.get("coach.material") or "").strip()
    if not mat:
        cand = str(settings.get("coach.material_path") or "").strip() or str(settings.get("coach.source_url") or "").strip()
        if cand:
            from ..material_reader import load_text_from_path_cached, looks_like_local_path
            if looks_like_local_path(cand):
                try:
                    mat, _truncated = load_text_from_path_cached(cand)
                    mat = mat.strip()
                except Exception:
                    mat = ""
    return mat[:limit]


def complete_payload(task_id: str, body: Mapping[str, Any], *, now: str, apply: bool) -> dict[str, Any]:
    if body.get("error"):
        return {"status": "FAILED", "error": str(body["error"])[:300], "at": now, "applied": False}
    sid = str(body.get("strategy_id") or "").strip()
    if sid not in STRATEGIES:
        from ...errors import ValidationError
        raise ValidationError("unknown learning strategy")
    strategy = get_strategy(sid)
    return {
        "status": "DONE", "strategy_id": sid, "strategy_name": strategy.name,
        "tagline": strategy.tagline, "reason": str(body.get("reason") or "")[:500],
        "at": now, "apply_requested": bool(apply),
    }
