import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from flask import Blueprint, Flask, jsonify, request, session

import student_tex_workbench_routes as routes
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import (
    create_project,
    get_project,
    read_project_file,
    save_project_file,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def harness(tmp_path):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    create_student_tex_workbench_v28(db)
    db.execute("""
        CREATE TABLE student_variant_questions(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, subject TEXT,
            title TEXT, question_type TEXT, tested_concepts_json TEXT,
            stem TEXT, answer TEXT, solution TEXT, saved_at TEXT NOT NULL DEFAULT ''
        )
    """)
    db.executemany(
        "INSERT INTO student_variant_questions "
        "(id,student_id,subject,title,question_type,tested_concepts_json,stem,answer,solution,saved_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        [
            (101, 1, "English", "Visible", "grammar", '["tense","articles"]',
             "Owned stem", "Owned answer", "Owned solution", "saved"),
            (102, 2, "English", "Other student", "grammar", '["private"]',
             "Private stem", "Private answer", "Private solution", "saved"),
            (103, 1, "English", "Not saved", "grammar", '[]',
             "Unsaved stem", "", "", ""),
        ],
    )

    state = {
        "student_id": 1,
        "wrong_cards": {
            ("bank", 7): {
                "source_type": "bank", "record_id": 7, "subject": "English",
                "target_parts": [{"part_key": "a", "stem": "Bank stem"}],
            },
        },
        "resolve_calls": [],
        "render_calls": [],
        "image_loader": object(),
    }

    def normalize_items(items):
        normalized = []
        for item in items:
            normalized.append({"source_type": item["source_type"], "id": int(item["id"])})
        return normalized

    def item_exists(connection, student_id, item):
        return student_id == 1 and (item["source_type"], item["id"]) in state["wrong_cards"]

    def selected_cards(student_id, items):
        if student_id != 1:
            return None, "not available"
        return [state["wrong_cards"][(item["source_type"], item["id"])] for item in items], ""

    def resolve(items, wrong_cards, variant_cards, *, image_asset_loader=None):
        state["resolve_calls"].append({
            "items": items,
            "wrong_cards": wrong_cards,
            "variant_cards": variant_cards,
            "image_asset_loader": image_asset_loader,
        })
        questions = []
        variants = {card["id"]: card for card in variant_cards}
        wrong = {(card["source_type"], card["record_id"]): card for card in wrong_cards}
        for index, item in enumerate(items, start=1):
            card = (variants.get(item["id"]) if item["source_type"] == "practice_variant"
                    else wrong.get((item["source_type"], item["id"])))
            if card is None:
                raise ValueError("unavailable")
            questions.append({
                "source_type": item["source_type"], "source_id": item["id"],
                "subject": card.get("subject", "English"), "original_order": index,
                "parts": [],
            })
        image = b"synthetic image"
        digest = hashlib.sha256(image).hexdigest()
        assets = ([{
            "path": f"assets/{digest}.png", "mime_type": "image/png",
            "content_hash": digest, "content": image,
        }] if image_asset_loader is not None else [])
        return questions, assets

    def render(questions, title, subject, assets=()):
        state["render_calls"].append((questions, title, subject, assets))
        return {
            "contract_version": 1,
            "title": title,
            "subject": subject,
            "exam_tex": "\\begin{document}Exam\\end{document}",
            "solutions_tex": "\\begin{document}Solutions\\end{document}",
            "assets": list(assets),
            "source_manifest": [{
                "source_type": question["source_type"],
                "source_id": question["source_id"],
                "source_revision": "synthetic",
                "included_part_keys": [],
                "generated_question_numbers": [str(index)],
            } for index, question in enumerate(questions, start=1)],
            "group_order": ["grammar"],
            "engine": "xelatex",
            "texlive_version": "2026",
            "package_manifest": {"graphicx": "available"},
        }

    app = Flask(
        __name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.secret_key = "test-only"
    app.testing = True
    app.jinja_env.filters["legacytime"] = str
    app.jinja_env.globals["csrf_token"] = lambda: "test-csrf"
    registry = Blueprint("student_routes", __name__)

    def role_required(*_roles):
        def decorate(function):
            return function
        return decorate

    @app.before_request
    def enforce_test_csrf():
        if request.method in ("POST", "PUT"):
            if request.headers.get("X-CSRF-Token") != session.get("csrf_token"):
                return jsonify(ok=False, error="CSRF required"), 403
        return None

    routes.register(
        registry,
        role_required,
        get_db=lambda: db,
        get_student_id=lambda: state["student_id"],
        normalize_items=normalize_items,
        item_exists=item_exists,
        selected_cards=selected_cards,
        resolve_paper_questions=resolve,
        render_paper_project=render,
        store_create_project=create_project,
        store_get_project=get_project,
        store_read_project_file=read_project_file,
        store_save_project_file=save_project_file,
        storage_root=tmp_path,
        image_asset_loader=state["image_loader"],
    )
    app.register_blueprint(registry)
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["csrf_token"] = "valid-csrf"
    yield client, db, state
    db.close()


def post(client, payload, *, csrf=True):
    headers = {"X-CSRF-Token": "valid-csrf"} if csrf else {}
    return client.post(
        "/student/tex-workbench/projects", json=payload, headers=headers)


def create_bank_project(client, *, include_images=False):
    response = post(client, {
        "items": [{"source_type": "bank", "id": 7, "part_keys": ["a"]}],
        "title": "Practice paper",
        "include_images": include_images,
    })
    assert response.status_code == 200, response.get_json()
    return response.get_json()["project"]


def test_create_uses_current_owner_callbacks_and_only_source_refs(harness):
    client, _db, state = harness
    response = post(client, {
        "items": [{"source_type": "bank", "id": 7, "part_keys": ["a"]}],
        "title": "  Owner paper  ",
        "include_images": True,
    })

    assert response.status_code == 200
    result = response.get_json()
    assert result["ok"] is True
    assert set(result["project"]) == {"id", "title", "url", "revision"}
    assert result["project"]["title"] == "Owner paper"
    assert result["project"]["revision"] == 1
    assert response.headers["Cache-Control"] == "private, no-store"
    resolved = state["resolve_calls"][0]
    assert resolved["items"] == [{
        "source_type": "bank", "id": 7, "part_keys": ["a"],
    }]
    assert resolved["image_asset_loader"] is state["image_loader"]
    assert state["render_calls"][0][1:3] == ("Owner paper", "English")
    assert "content" not in resolved["items"][0]


@pytest.mark.parametrize("payload", [
    {"items": [], "title": "T", "include_images": False},
    {"items": [{"source_type": "surprise", "id": 7}], "title": "T", "include_images": False},
    {"items": [{"source_type": ["bank"], "id": 7}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": True}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": 0}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": 7, "part_keys": []}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": 7, "part_keys": ["a", "a"]}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": 7, "stem": "client answer"}], "title": "T", "include_images": False},
    {"items": [{"source_type": "bank", "id": 7}], "title": " ", "include_images": False},
    {"items": [{"source_type": "bank", "id": 7}], "title": "T", "include_images": 1},
    {"items": [{"source_type": "bank", "id": 7}], "title": "T", "include_images": False, "exam_tex": "fake"},
])
def test_create_rejects_invalid_refs_and_fields_before_resolution(harness, payload):
    client, _db, state = harness
    response = post(client, payload)
    assert response.status_code == 400
    assert response.headers["Cache-Control"] == "private, no-store"
    assert state["resolve_calls"] == []


def test_create_rejects_hidden_wrong_question_and_does_not_accept_client_file_content(harness):
    client, _db, state = harness
    hidden = post(client, {
        "items": [{"source_type": "bank", "id": 999}],
        "title": "Hidden", "include_images": False,
    })
    forged = post(client, {
        "items": [{"source_type": "bank", "id": 7}],
        "title": "Forged", "include_images": False,
        "solutions_tex": "client answer",
    })
    assert hidden.status_code == 404
    assert forged.status_code == 400
    assert state["resolve_calls"] == []


def test_variant_lookup_is_saved_and_owner_scoped_and_decodes_concepts(harness):
    client, _db, state = harness
    response = post(client, {
        "items": [{"source_type": "practice_variant", "id": 101}],
        "title": "Variant", "include_images": False,
    })
    assert response.status_code == 200, response.get_json()
    cards = state["resolve_calls"][0]["variant_cards"]
    assert len(cards) == 1
    assert cards[0]["id"] == 101
    assert cards[0]["tested_concepts"] == ["tense", "articles"]
    assert "tested_concepts_json" not in cards[0]

    for unavailable in (102, 103):
        hidden = post(client, {
            "items": [{"source_type": "practice_variant", "id": unavailable}],
            "title": "Unavailable", "include_images": False,
        })
        assert hidden.status_code == 404


def test_csrf_is_enforced_by_host_middleware_for_mutations(harness):
    client, _db, _state = harness
    denied_post = post(client, {
        "items": [{"source_type": "bank", "id": 7}],
        "title": "No token", "include_images": False,
    }, csrf=False)
    project = create_bank_project(client)
    denied_put = client.put(
        f"/student/tex-workbench/projects/{project['id']}/files/exam.tex",
        json={"content": "stolen", "expected_revision": 1},
    )
    assert denied_post.status_code == 403
    assert denied_put.status_code == 403


def test_owner_scoped_project_page_files_assets_and_private_headers(harness):
    client, _db, _state = harness
    project = create_bank_project(client, include_images=True)
    page = client.get(project["url"])
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == "private, no-store"
    page_html = page.get_data(as_text=True)
    assert "Practice paper" in page_html
    assert f"/student/tex-workbench/projects/{project['id']}/files/exam.tex" in page_html
    assert "/student/wrong-question/bank/7" in page_html

    source = client.get(f"/student/tex-workbench/projects/{project['id']}/files/exam.tex")
    assert source.status_code == 200
    assert source.is_json
    assert source.get_json()["file"]["content"].startswith("\\begin{document}")
    assert source.headers["Cache-Control"] == "private, no-store"

    manifest = client.get(f"/student/tex-workbench/projects/{project['id']}/files/manifest.json")
    assert manifest.status_code == 200
    manifest_data = json.loads(manifest.get_json()["file"]["content"])
    assert manifest_data["engine"] == "xelatex"

    digest = hashlib.sha256(b"synthetic image").hexdigest()
    image = client.get(
        f"/student/tex-workbench/projects/{project['id']}/files/assets/{digest}.png")
    assert image.status_code == 200
    assert image.data == b"synthetic image"
    assert image.mimetype == "image/png"
    assert image.headers["Cache-Control"] == "private, no-store"

    _state["student_id"] = 2
    assert client.get(project["url"]).status_code == 404
    foreign = client.get(f"/student/tex-workbench/projects/{project['id']}/files/exam.tex")
    assert foreign.status_code == 404
    assert foreign.headers["Cache-Control"] == "private, no-store"
    assert client.get(
        f"/student/tex-workbench/projects/{project['id']}/files/../secret").status_code in (400, 404)


def test_put_saves_only_tex_with_revision_conflicts_and_rejects_invalid_files(harness):
    client, _db, _state = harness
    project = create_bank_project(client)
    url = f"/student/tex-workbench/projects/{project['id']}/files/exam.tex"
    headers = {"X-CSRF-Token": "valid-csrf"}
    updated = client.put(url, json={"content": "updated source", "expected_revision": 1}, headers=headers)
    assert updated.status_code == 200
    assert updated.headers["Cache-Control"] == "private, no-store"
    assert updated.get_json()["project"]["revision"] == 2

    stale = client.put(
        f"/student/tex-workbench/projects/{project['id']}/files/solutions.tex",
        json={"content": "stale", "expected_revision": 1}, headers=headers,
    )
    assert stale.status_code == 409
    assert stale.headers["Cache-Control"] == "private, no-store"
    assert client.put(
        f"/student/tex-workbench/projects/{project['id']}/files/manifest.json",
        json={"content": "no", "expected_revision": 2}, headers=headers,
    ).status_code == 400
    assert client.put(
        url, json={"content": "bad", "expected_revision": True}, headers=headers,
    ).status_code == 400
    assert client.put(
        url, json={"content": "bad", "expected_revision": 2, "answer": "extra"}, headers=headers,
    ).status_code == 400
