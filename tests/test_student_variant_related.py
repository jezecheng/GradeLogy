"""Offline service tests for related saved student variants."""

from unittest import mock

import app as a
import pytest
from utilities import student_wrong_question_similarity
from utilities import student_variant_related


STUDENT_ID = 93001
OTHER_STUDENT_ID = 93002


def _insert_variant(db, student_id, source_type, source_record_id, *, saved_at,
                    title="合成题目", question_type="grammar", stem="合成题干"):
    cursor = db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,title,question_type,stem,answer,solution,saved_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (student_id, source_type, source_record_id, title, question_type, stem,
         "不可输出的答案", "不可输出的解析", saved_at),
    )
    return cursor.lastrowid


@pytest.fixture
def related_db(isolated_app):
    with isolated_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO users(id,username,password_hash,display_name,role) "
            "VALUES(?,?, 'synthetic',?,'student')",
            [(STUDENT_ID, "related_service_student", "合成学生甲"),
             (OTHER_STUDENT_ID, "related_service_other", "合成学生乙")],
        )
        db.commit()
        yield db


def test_related_saved_variants_filters_to_owned_saved_siblings(related_db):
    db = related_db
    target_id = _insert_variant(
        db, STUDENT_ID, "homework", 41, saved_at="2026-01-01 00:00:00")
    sibling_id = _insert_variant(
        db, STUDENT_ID, "homework", 41, saved_at="2026-01-03 00:00:00",
        title="同源已保存", question_type="reading", stem="安全题干")
    _insert_variant(db, STUDENT_ID, "bank", 41, saved_at="2026-01-04 00:00:00",
                    title="来源类型不同")
    _insert_variant(db, STUDENT_ID, "homework", 42, saved_at="2026-01-05 00:00:00",
                    title="来源记录不同")
    _insert_variant(db, OTHER_STUDENT_ID, "homework", 41,
                    saved_at="2026-01-06 00:00:00", title="其他学生")
    _insert_variant(db, STUDENT_ID, "homework", 41, saved_at="",
                    title="尚未保存")

    url_calls = []

    def make_url(candidate_id, source_type, source_record_id):
        url_calls.append((candidate_id, source_type, source_record_id))
        return f"/variants/{candidate_id}"

    result = student_variant_related.related_saved_variants(
        db, STUDENT_ID, target_id, make_url=make_url)

    assert result["source_type"] == "homework"
    assert result["source_record_id"] == 41
    assert result["related_variants"] == [{
        "id": sibling_id,
        "title": "同源已保存",
        "question_type": "reading",
        "question_type_label": "阅读练习",
        "stem": "安全题干",
        "url": f"/variants/{sibling_id}",
    }]
    assert url_calls == [(sibling_id, "homework", 41)]
    assert all(set(item) == {"id", "title", "question_type", "question_type_label",
                             "stem", "url"}
               for item in result["related_variants"])
    assert "answer" not in str(result) and "solution" not in str(result)


def test_related_saved_variants_requires_owned_saved_target_and_limits_order(related_db):
    db = related_db
    target_id = _insert_variant(
        db, STUDENT_ID, "manual", 77, saved_at="2026-02-01 00:00:00")
    foreign_id = _insert_variant(
        db, OTHER_STUDENT_ID, "manual", 77, saved_at="2026-02-02 00:00:00")
    unsaved_id = _insert_variant(db, STUDENT_ID, "manual", 77, saved_at="")
    assert student_variant_related.related_saved_variants(
        db, STUDENT_ID, foreign_id, make_url=lambda *_args: "") is None
    assert student_variant_related.related_saved_variants(
        db, STUDENT_ID, unsaved_id, make_url=lambda *_args: "") is None
    assert student_variant_related.related_saved_variants(
        db, STUDENT_ID, 999999, make_url=lambda *_args: "") is None

    inserted = []
    for index in range(15):
        saved_at = f"2026-02-{index + 3:02d} 12:00:00"
        inserted.append(_insert_variant(
            db, STUDENT_ID, "manual", 77, saved_at=saved_at,
            title=f"排序题目{index}"))
    # Equal timestamps use descending id as the deterministic secondary order.
    tie_first = _insert_variant(
        db, STUDENT_ID, "manual", 77, saved_at="2026-03-01 12:00:00", title="并列一")
    tie_second = _insert_variant(
        db, STUDENT_ID, "manual", 77, saved_at="2026-03-01 12:00:00", title="并列二")

    result = student_variant_related.related_saved_variants(
        db, STUDENT_ID, target_id, make_url=lambda candidate_id, *_args: str(candidate_id))
    related_ids = [item["id"] for item in result["related_variants"]]
    assert len(related_ids) == 12
    assert related_ids[:2] == [tie_second, tie_first]
    assert related_ids == [tie_second, tie_first] + list(reversed(inserted[-10:]))


def test_related_system_questions_delegates_to_existing_matcher(monkeypatch):
    db = object()
    card = {"subject": "数学", "target_tags": ["合成知识点"]}
    make_url = mock.Mock(return_value="/system-question")
    expected = ({"version": "rules-v1", "granularity": "part"}, [{"stem": "匹配题"}])
    matcher = mock.Mock(return_value=expected)
    monkeypatch.setattr(student_wrong_question_similarity, "find_similar", matcher)

    result = student_variant_related.related_system_questions(
        db, "school", card, make_url=make_url)

    assert result is expected
    matcher.assert_called_once_with(db, "school", card, make_url=make_url)
