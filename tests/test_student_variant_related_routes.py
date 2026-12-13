"""Offline route and page tests for saved-variant related questions."""

import re
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import app as a
import student_variant_routes
import pytest


def _insert_manual_source(db, student_id, *, stem="SOURCE_STEM_SECRET"):
    cursor = db.execute(
        "INSERT INTO student_manual_wrong_questions "
        "(student_id,course_id,subject,source_no,stem,answer,solution) "
        "VALUES(?,10,'英语','route-related',?,'SOURCE_ANSWER_SECRET',"
        "'SOURCE_SOLUTION_SECRET')",
        (student_id, stem),
    )
    return cursor.lastrowid


def _insert_variant(db, student_id, source_type, source_record_id, *, title,
                    saved_at="2026-12-13 10:00:00", stem="VARIANT_STEM_SECRET"):
    cursor = db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,subject,title,question_type,"
        "stem,answer,solution,saved_at) VALUES(?,?,?,'英语',?,'grammar',?,?,?,?)",
        (student_id, source_type, source_record_id, title, stem,
         "VARIANT_ANSWER_SECRET", "VARIANT_SOLUTION_SECRET", saved_at),
    )
    return cursor.lastrowid


@pytest.fixture
def related_route_data(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        source_id = _insert_manual_source(db, 3)
        target_id = _insert_variant(
            db, 3, "manual", source_id, title="目标变式")
        sibling_id = _insert_variant(
            db, 3, "manual", source_id, title="同源变式", stem="SIBLING_STEM_SECRET")
        # Same source record ID must not cross source type or student boundaries.
        _insert_variant(db, 3, "bank", source_id, title="跨来源变式")
        _insert_variant(db, 4, "manual", source_id, title="跨学生变式")
        unsaved_id = _insert_variant(
            db, 3, "manual", source_id, title="未保存变式", saved_at="")
        db.commit()
    return {"source_id": source_id, "target_id": target_id,
            "sibling_id": sibling_id, "unsaved_id": unsaved_id}


def _row_ids(db, table):
    return [row[0] for row in db.execute(f"SELECT id FROM {table} ORDER BY id")]


def _has_private_answer_fields(value):
    if isinstance(value, dict):
        return any(key in {"answer", "solution"} or _has_private_answer_fields(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_has_private_answer_fields(item) for item in value)
    return False


def test_related_route_returns_owned_siblings_and_safe_matcher_results(
        teaching_app, client_for, related_route_data, monkeypatch):
    ids = related_route_data
    matcher_result = [{"id": 701, "stem": "SIMILAR_STEM_SAFE", "url": "/bank/701"}]
    policy = {"version": "rules-v1", "granularity": "question"}
    matcher = Mock(return_value=(policy, matcher_result))
    # Patch the module imported by the route, not the underlying matcher.
    monkeypatch.setattr(
        student_variant_routes.related_service, "related_system_questions",
        matcher,
    )

    with teaching_app.app_context():
        db = a.get_db()
        before = {
            "manual": _row_ids(db, "student_manual_wrong_questions"),
            "variants": _row_ids(db, "student_variant_questions"),
            "system_bank": _row_ids(db, "system_bank_questions"),
        }

    response = client_for(3).get(
        f"/student/practice-questions/{ids['target_id']}/related")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["source_visible"] is True
    assert payload["policy"] == policy
    assert payload["similar_questions"] == matcher_result
    assert not _has_private_answer_fields(payload)
    matcher.assert_called_once()
    assert matcher.call_args.args[1] == "manual"
    assert [item["id"] for item in payload["related_variants"]] == [ids["sibling_id"]]
    sibling = payload["related_variants"][0]
    assert set(sibling) == {
        "id", "title", "question_type", "question_type_label", "stem", "url",
    }
    assert sibling["title"] == "同源变式"
    sibling_url = urlsplit(sibling["url"])
    assert parse_qs(sibling_url.query) == {
        "source": ["manual"], "source_record_id": [str(ids["source_id"])],
    }
    assert sibling_url.fragment == f"variant-{ids['sibling_id']}"
    serialized = response.get_data(as_text=True)
    for secret in ("SOURCE_ANSWER_SECRET", "SOURCE_SOLUTION_SECRET",
                   "VARIANT_ANSWER_SECRET", "VARIANT_SOLUTION_SECRET"):
        assert secret not in serialized

    with teaching_app.app_context():
        db = a.get_db()
        after = {
            "manual": _row_ids(db, "student_manual_wrong_questions"),
            "variants": _row_ids(db, "student_variant_questions"),
            "system_bank": _row_ids(db, "system_bank_questions"),
        }
    assert after == before


def test_related_route_hides_foreign_and_unsaved_targets(
        client_for, related_route_data, monkeypatch):
    matcher = []
    monkeypatch.setattr(
        student_variant_routes.related_service, "related_system_questions",
        lambda *args, **kwargs: matcher.append((args, kwargs)),
    )
    ids = related_route_data

    foreign = client_for(4).get(
        f"/student/practice-questions/{ids['target_id']}/related")
    unsaved = client_for(3).get(
        f"/student/practice-questions/{ids['unsaved_id']}/related")

    assert foreign.status_code == 404
    assert unsaved.status_code == 404
    assert matcher == []


def test_related_route_keeps_owned_siblings_when_source_is_deleted(
        teaching_app, client_for, related_route_data, monkeypatch):
    ids = related_route_data
    matcher_calls = []
    monkeypatch.setattr(
        student_variant_routes.related_service, "related_system_questions",
        lambda *args, **kwargs: matcher_calls.append((args, kwargs)),
    )
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "DELETE FROM student_manual_wrong_questions WHERE id=?",
            (ids["source_id"],),
        )
        db.commit()

    response = client_for(3).get(
        f"/student/practice-questions/{ids['target_id']}/related")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["source_visible"] is False
    assert [item["id"] for item in payload["related_variants"]] == [ids["sibling_id"]]
    assert payload["similar_questions"] == []
    assert matcher_calls == []


def test_practice_list_renders_hidden_related_controls_without_loading_api(
        client_for, related_route_data, monkeypatch):
    ids = related_route_data
    saved_lookup_calls = []
    matcher_calls = []
    monkeypatch.setattr(
        student_variant_routes.related_service, "related_saved_variants",
        lambda *args, **kwargs: saved_lookup_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        student_variant_routes.related_service, "related_system_questions",
        lambda *args, **kwargs: matcher_calls.append((args, kwargs)),
    )

    response = client_for(3).get("/student/practice-questions")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    button = re.search(r"<button\b[^>]*data-variant-related[^>]*>", html, re.S)
    panel = re.search(r"<div\b(?=[^>]*data-related-panel)[^>]*>", html, re.S)
    assert button is not None and re.search(r"\shidden(?:\s|>)", button.group(0))
    assert panel is not None and re.search(r"\shidden(?:\s|>)", panel.group(0))
    assert f'data-related-url="/student/practice-questions/{ids["target_id"]}/related"' in html
    assert 'aria-expanded="false"' in html
    assert f'aria-controls="variant-related-{ids["target_id"]}"' in html
    assert f'id="variant-related-{ids["target_id"]}"' in html
    assert "data-related-panel" in html
    assert saved_lookup_calls == []
    assert matcher_calls == []
