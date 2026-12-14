"""Source-to-private-project integration without AI or external services."""

import hashlib
import json
import sqlite3
from pathlib import Path

from flask import Blueprint, Flask, jsonify, request, session

import student_tex_workbench_routes
from utilities.student_paper_sources import resolve_paper_questions
from utilities.student_paper_tex import render_paper_project
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import (
    create_project,
    get_project,
    read_project_file,
    save_project_file,
)


ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\nsynthetic-image-data"


def test_sources_generate_private_editable_project_with_separate_answers(tmp_path):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    create_student_tex_workbench_v28(db)
    db.execute("""
        CREATE TABLE student_variant_questions (
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, subject TEXT,
            title TEXT, question_type TEXT, tested_concepts_json TEXT,
            stem TEXT, answer TEXT, solution TEXT, saved_at TEXT NOT NULL
        )
    """)
    db.execute(
        "INSERT INTO student_variant_questions VALUES (41,7,'English','Saved variant',"
        "'grammar','[\"tense\"]','Select the correct tense','B','Because of the time marker','2026-12-14')"
    )
    state = {"student_id": 7}
    wrong_card = {
        "record_id": 31,
        "qid": 310,
        "source_type": "bank",
        "subject": "English",
        "title": "Mother question",
        "context": "Reading passage",
        "no": "5",
        "question_type": "reading",
        "target_parts": [
            {"part_key": "leaf-a", "source_no": "5(a)", "question_type": "reading",
             "stem": "First question", "options": ["A", "B"], "answer": "A",
             "solution": "The text states A.", "tags": ["detail"]},
            {"part_key": "leaf-b", "source_no": "5(b)", "question_type": "reading",
             "stem": "Second question", "options": [], "answer": "B",
             "solution": "The text states B.", "tags": ["inference"]},
        ],
        "mother_context": {"stem": "Read the passage carefully."},
    }

    app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.secret_key = "test-only"
    app.testing = True
    registry = Blueprint("student_tex_integration", __name__)

    @app.before_request
    def require_test_csrf():
        if request.method in ("POST", "PUT") and request.headers.get("X-CSRF-Token") != session.get("csrf"):
            return jsonify(ok=False), 403
        return None

    def role_required(*_roles):
        return lambda function: function

    def normalize_items(items):
        return [{"source_type": item["source_type"], "id": item["id"]} for item in items]

    def item_exists(_db, student_id, item):
        return student_id == 7 and item == {"source_type": "bank", "id": 31}

    def selected_cards(student_id, items):
        if student_id != 7 or items != [{"source_type": "bank", "id": 31}]:
            return None, "unavailable"
        return [wrong_card], ""

    def image_loader(_db, student_id, card, _part):
        if student_id == 7 and card.get("source_type") == "bank":
            return {"content": PNG, "mime_type": "image/png"}
        return None

    student_tex_workbench_routes.register(
        registry,
        role_required,
        get_db=lambda: db,
        get_student_id=lambda: state["student_id"],
        normalize_items=normalize_items,
        item_exists=item_exists,
        selected_cards=selected_cards,
        resolve_paper_questions=resolve_paper_questions,
        render_paper_project=render_paper_project,
        store_create_project=create_project,
        store_get_project=get_project,
        store_read_project_file=read_project_file,
        store_save_project_file=save_project_file,
        storage_root=tmp_path,
        image_asset_loader=lambda card, part: image_loader(
            db, state["student_id"], card, part),
    )
    app.register_blueprint(registry)
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["csrf"] = "valid-csrf"

    created = client.post(
        "/student/tex-workbench/projects",
        json={
            "items": [
                {"source_type": "bank", "id": 31, "part_keys": ["leaf-b", "leaf-a"]},
                {"source_type": "practice_variant", "id": 41},
            ],
            "title": "Integration practice",
            "include_images": True,
        },
        headers={"X-CSRF-Token": "valid-csrf"},
    )

    assert created.status_code == 200
    project_id = created.get_json()["project"]["id"]
    assert created.headers["Cache-Control"] == "private, no-store"
    exam = client.get(f"/student/tex-workbench/projects/{project_id}/files/exam.tex")
    solutions = client.get(f"/student/tex-workbench/projects/{project_id}/files/solutions.tex")
    manifest = json.loads(read_project_file(db, 7, project_id, "manifest.json", tmp_path))

    assert exam.status_code == solutions.status_code == 200
    exam_source = exam.get_json()["file"]["content"]
    solution_source = solutions.get_json()["file"]["content"]
    assert "Q1." in exam_source and "Q2." in exam_source
    assert "First question" in exam_source and "Second question" in exam_source
    assert "Because the time marker" not in exam_source
    assert "Because of the time marker" in solution_source
    assert "The text states A." in solution_source
    bank_manifest = next(entry for entry in manifest["source_manifest"]
                         if entry["source_type"] == "bank")
    assert bank_manifest["included_part_keys"] == ["leaf-a", "leaf-b"]
    assert len(manifest["source_manifest"]) == 2
    assert "\\includegraphics" in exam_source

    asset_name = next(name for name in get_project(db, 7, project_id)["file_names"]
                      if name.startswith("assets/"))
    image = client.get(f"/student/tex-workbench/projects/{project_id}/files/{asset_name}")
    assert image.data == PNG
    assert image.headers["Content-Type"].startswith("image/png")
    assert image.headers["X-Content-Type-Options"] == "nosniff"
    assert hashlib.sha256(PNG).hexdigest() in asset_name

    updated = client.put(
        f"/student/tex-workbench/projects/{project_id}/files/exam.tex",
        json={"content": "user-edited TeX", "expected_revision": 1},
        headers={"X-CSRF-Token": "valid-csrf"},
    )
    assert updated.status_code == 200
    assert updated.get_json()["project"]["revision"] == 2
    assert client.get(
        f"/student/tex-workbench/projects/{project_id}/files/exam.tex"
    ).get_json()["file"]["content"] == "user-edited TeX"

    state["student_id"] = 8
    assert client.get(
        f"/student/tex-workbench/projects/{project_id}/files/exam.tex"
    ).status_code == 404
    db.close()
