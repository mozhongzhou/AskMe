"""Coach local material: PDF text layer / txt extraction via upload, path and legacy fallback."""
from __future__ import annotations

import base64
import io
import json

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.context_assembler import ContextAssembler
from askme.application.learning_strategies.recommendation import material_excerpt
from askme.application.material_reader import (
    MAX_COACH_MATERIAL_CHARS,
    extract_text_from_bytes,
    normalize_local_path,
)
from askme.application.tasks_service import TaskService, load_task_settings
from askme.application.tx import UnitOfWork
from askme.config import PROJECT_ROOT, load_config
from askme.errors import ValidationError


def _minimal_pdf_bytes(text: str = "Hello AskMe PDF material") -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        None,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode("latin-1")
    objects[3] = b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size " + str(len(objects) + 1).encode() + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode() + b"\n%%EOF\n"
    )
    return bytes(out)


def _blank_pdf_bytes() -> bytes:
    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _setup(tmp_path):
    cfg = load_config(env={}, overrides={
        "storage.data_dir": str(tmp_path / "home"), "server.port": 18745,
    })
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    return cfg, db


def _panel(cfg):
    app = create_app(cfg)
    client = TestClient(app, base_url="http://127.0.0.1:18745")
    client.__enter__()
    assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
    csrf = client.get("/api/v1/session").json()["csrf_token"]
    return client, {"X-AskMe-CSRF": csrf}


def test_normalize_local_path_variants():
    assert normalize_local_path('"C:\\Users\\me\\paper.pdf"') == "C:\\Users\\me\\paper.pdf"
    assert normalize_local_path("C:\\\\Users\\\\me\\\\paper.pdf") == "C:\\Users\\me\\paper.pdf"
    assert normalize_local_path("file:///C:/Users/me/paper.pdf") == "C:\\Users\\me\\paper.pdf"
    assert normalize_local_path("https://example.com/paper.pdf") == "https://example.com/paper.pdf"


def test_extract_endpoint_handles_pdf_text_and_local_path(tmp_path):
    cfg, db = _setup(tmp_path)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes())
    txt_path = tmp_path / "notes.md"
    txt_path.write_text("力扣笔记：缩放点积注意力。", encoding="utf-8")
    client, h = _panel(cfg)
    try:
        pdf = client.post("/api/v1/panel/coach/extract", headers=h, json={
            "file_name": "paper.pdf",
            "content_base64": base64.b64encode(pdf_path.read_bytes()).decode("ascii"),
        })
        assert pdf.status_code == 200, pdf.text
        body = pdf.json()
        assert "Hello AskMe PDF material" in body["text"]
        assert body["chars"] == len(body["text"]) and body["truncated"] is False

        txt = client.post("/api/v1/panel/coach/extract", headers=h, json={
            "file_name": "notes.md",
            "content_base64": base64.b64encode(txt_path.read_bytes()).decode("ascii"),
        })
        assert txt.status_code == 200 and "缩放点积注意力" in txt.json()["text"]

        by_path = client.post("/api/v1/panel/coach/extract", headers=h, json={"path": str(pdf_path)})
        assert by_path.status_code == 200, by_path.text
        assert "Hello AskMe PDF material" in by_path.json()["text"]
        assert by_path.json()["source_name"] == "paper.pdf"

        missing = client.post("/api/v1/panel/coach/extract", headers=h, json={
            "path": str(tmp_path / "nope.pdf"),
        })
        assert missing.status_code == 400
        bad_type = client.post("/api/v1/panel/coach/extract", headers=h, json={
            "file_name": "paper.docx", "content_base64": base64.b64encode(b"PK").decode("ascii"),
        })
        assert bad_type.status_code == 400
    finally:
        client.__exit__(None, None, None)
        db.close()


def test_create_coach_task_from_local_pdf_path_extracts_material_and_context(tmp_path):
    cfg, db = _setup(tmp_path)
    pdf_path = tmp_path / "attention.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes("Sample PDF text: alpha beta gamma"))
    client, h = _panel(cfg)
    try:
        created = client.post("/api/v1/panel/tasks", headers=h, json={
            "head_question": "带我学 transformer 那篇论文", "interview_mode": "brainstorm",
            "task_mode": "coach", "workspace_name": "学习教练",
            "coach_source_title": "Sample Paper Title",
            "coach_material_path": str(pdf_path),
        })
        assert created.status_code == 200, created.text
        task = created.json()["task"]
        assert task["task_mode"] == "coach"
        assert task["coach_material_chars"] > 0
        assert task["coach_material_path"] == str(pdf_path)
        assert "Sample PDF text: alpha beta gamma" in task["coach_material_preview"]
        settings = load_task_settings(UnitOfWork(db), task["task_id"])
        assert "Sample PDF text: alpha beta gamma" in settings["coach.material"]
        assert settings["coach.material_path"] == str(pdf_path)
        assert settings.get("coach.source_url") in ("", None)
        packet = ContextAssembler(db, cfg).build(
            workspace_id=task["workspace_id"], task_id=task["task_id"], purpose="turn",
        )
        assert "Sample PDF text: alpha beta gamma" in packet["task"]["coach_material"]
        assert packet["task"]["coach_material_path"] == str(pdf_path)
        assert "Sample PDF text: alpha beta gamma" in material_excerpt(settings)
    finally:
        client.__exit__(None, None, None)
        db.close()


def test_double_escaped_quoted_path_in_source_url_is_normalized(tmp_path):
    cfg, db = _setup(tmp_path)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes("Quoted path works"))
    weird = '"' + str(pdf_path).replace("\\", "\\\\") + '"'
    res = TaskService(db, cfg).create_task({
        "idempotency_key": "coach-weird-url", "expected_revision": 0,
        "head_question": "带我学 transformer 的那篇论文", "workspace_name": "学习",
        "task_mode": "coach", "coach_source_url": weird,
    })
    task = res["task"]
    settings = load_task_settings(UnitOfWork(db), task["task_id"])
    assert settings["coach.material_path"] == str(pdf_path)
    assert not settings.get("coach.source_url")
    assert "Quoted path works" in settings["coach.material"]
    db.close()


def test_legacy_source_url_path_task_gets_material_fallback_in_context(tmp_path):
    cfg, db = _setup(tmp_path)
    pdf_path = tmp_path / "legacy.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes("Legacy task fallback text"))
    res = TaskService(db, cfg).create_task({
        "idempotency_key": "coach-legacy", "expected_revision": 0,
        "head_question": "带我学 transformer 那篇论文", "workspace_name": "学习",
        "task_mode": "coach", "coach_material_path": str(pdf_path),
    })
    task = res["task"]
    weird = '"' + str(pdf_path).replace("\\", "\\\\") + '"'
    # Simulate the old task shape: only a quoted, double-escaped path in coach.source_url.
    db.execute("DELETE FROM task_settings WHERE task_id=? AND key IN ('coach.material','coach.material_path')", (task["task_id"],))
    db.execute(
        "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
        (task["task_id"], "coach.source_url", json.dumps(weird, ensure_ascii=False), "2026-12-22T00:00:00Z"),
    )
    packet = ContextAssembler(db, cfg).build(
        workspace_id=task["workspace_id"], task_id=task["task_id"], purpose="turn",
    )
    assert "Legacy task fallback text" in packet["task"]["coach_material"]
    assert packet["task"]["coach_material_path"] == str(pdf_path)
    settings = load_task_settings(UnitOfWork(db), task["task_id"])
    assert "Legacy task fallback text" in material_excerpt(settings)
    db.close()


def test_scanned_or_missing_pdf_is_rejected(tmp_path):
    with pytest.raises(ValidationError):
        extract_text_from_bytes(_blank_pdf_bytes(), "scan.pdf")
    cfg, db = _setup(tmp_path)
    with pytest.raises(ValidationError):
        TaskService(db, cfg).create_task({
            "idempotency_key": "coach-missing", "expected_revision": 0,
            "head_question": "test", "workspace_name": "学习", "task_mode": "coach",
            "coach_material_path": str(tmp_path / "missing.pdf"),
        })
    db.close()
    long_text = "x" * (MAX_COACH_MATERIAL_CHARS + 500)
    text, truncated = extract_text_from_bytes(long_text.encode("utf-8"), "long.txt")
    assert truncated is True and len(text) == MAX_COACH_MATERIAL_CHARS
