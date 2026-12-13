"""Saved variant bank filters and pagination; all data is synthetic and offline."""

import pytest

import app as a
import student_variant_routes
from utilities import student_practice_attempts as attempt_store
from utilities import student_practice_errors as error_store
from utilities import student_wrong_question_variants as variant_store
from utilities import student_practice_attempts as attempt_store


def _insert_variant(db, student_id, title, *, subject="英语", question_type="grammar",
                    source_type="manual", source_record_id=701, saved_at="2026-01-01 12:00:00"):
    return db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,subject,title,question_type,stem,answer,solution,saved_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (student_id, source_type, source_record_id, subject, title, question_type,
         "合成题干", "合成答案", "合成解析", saved_at)).lastrowid


@pytest.fixture
def variant_bank(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        _insert_variant(db, 3, "英语语法手动题")
        _insert_variant(db, 3, "英语阅读题", question_type="reading", source_type="bank",
                        source_record_id=702)
        _insert_variant(db, 3, "数学未标注题", subject="数学", question_type="",
                        source_type="homework", source_record_id=703)
        _insert_variant(db, 3, "数学完形校内题", subject="数学", question_type="cloze",
                        source_type="school", source_record_id=702)
        _insert_variant(db, 3, "尚未保存题", subject="未保存学科", saved_at="")
        _insert_variant(db, 4, "其他学生私有题", subject="其他学生学科")
        for index in range(25):
            _insert_variant(db, 3, f"分页题{index:02}", subject="分页学科",
                            saved_at="2026-02-01 08:00:00")
        db.commit()
    return True


def test_saved_bank_filters_are_scoped_to_own_saved_variants(
        variant_bank, client_for):
    client = client_for(3)

    subject = client.get("/student/practice-questions?subject=%E6%95%B0%E5%AD%A6")
    assert subject.status_code == 200
    subject_html = subject.get_data(as_text=True)
    assert "数学未标注题" in subject_html and "数学完形校内题" in subject_html
    assert "英语语法手动题" not in subject_html

    unknown = client.get("/student/practice-questions?question_type=unknown")
    assert "数学未标注题" in unknown.get_data(as_text=True)
    assert "英语语法手动题" not in unknown.get_data(as_text=True)

    source = client.get("/student/practice-questions?source=bank")
    assert "英语阅读题" in source.get_data(as_text=True)
    assert "数学完形校内题" not in source.get_data(as_text=True)

    record = client.get("/student/practice-questions?source_record_id=702")
    record_html = record.get_data(as_text=True)
    assert "英语阅读题" in record_html and "数学完形校内题" in record_html
    assert "英语语法手动题" not in record_html

    combined = client.get("/student/practice-questions?source=bank&source_record_id=702")
    assert "英语阅读题" in combined.get_data(as_text=True)
    assert "数学完形校内题" not in combined.get_data(as_text=True)

    complete = client.get("/student/practice-questions")
    complete_html = complete.get_data(as_text=True)
    assert "尚未保存题" not in complete_html
    assert "其他学生私有题" not in complete_html
    assert "尚未保存题" not in client.get(
        "/student/practice-questions?subject=%E6%9C%AA%E4%BF%9D%E5%AD%98%E5%AD%A6%E7%A7%91").get_data(as_text=True)
    assert "其他学生私有题" not in client.get(
        "/student/practice-questions?subject=%E5%85%B6%E4%BB%96%E5%AD%A6%E7%94%9F%E5%AD%A6%E7%A7%91").get_data(as_text=True)


def test_saved_bank_pages_sort_stably_and_clamp_to_last_page(variant_bank, teaching_app,
                                                              client_for):
    with teaching_app.app_context():
        db = a.get_db()
        first_page = variant_store.list_saved_variant_page(
            db, 3, subject="分页学科", question_type="grammar", source_type="manual",
            source_record_id=701, page=1)
        second_page = variant_store.list_saved_variant_page(
            db, 3, subject="分页学科", question_type="grammar", source_type="manual",
            source_record_id=701, page=2)
        clamped = variant_store.list_saved_variant_page(
            db, 3, subject="分页学科", question_type="grammar", source_type="manual",
            source_record_id=701, page=99)

    assert first_page["total"] == 25
    assert first_page["page"] == 1 and first_page["page_size"] == 20
    assert first_page["pages"] == 2 and len(first_page["items"]) == 20
    assert second_page["page"] == 2 and len(second_page["items"]) == 5
    assert clamped["page"] == 2
    assert [item["id"] for item in first_page["items"]] == sorted(
        (item["id"] for item in first_page["items"]), reverse=True)
    assert [item["id"] for item in second_page["items"]] == [
        item["id"] for item in clamped["items"]]

    client = client_for(3)
    page_two = client.get("/student/practice-questions?subject=%E5%88%86%E9%A1%B5%E5%AD%A6%E7%A7%91&page=2")
    beyond_end = client.get("/student/practice-questions?subject=%E5%88%86%E9%A1%B5%E5%AD%A6%E7%A7%91&page=99")
    blank_source_id = client.get(
        "/student/practice-questions?subject=%E5%88%86%E9%A1%B5%E5%AD%A6%E7%A7%91"
        "&page=2&source_record_id=")
    assert "分页题00" in page_two.get_data(as_text=True)
    assert "分页题00" in beyond_end.get_data(as_text=True)
    assert "分页题24" not in page_two.get_data(as_text=True)
    assert blank_source_id.status_code == 200
    assert "分页题00" in blank_source_id.get_data(as_text=True)


def test_route_passes_filter_options_and_pagination_context(variant_bank, client_for,
                                                             monkeypatch):
    monkeypatch.setattr(
        student_variant_routes, "render_template",
        lambda _template, **context: context)
    response = client_for(3).get(
        "/student/practice-questions?subject=%E6%95%B0%E5%AD%A6&question_type=unknown"
        "&source=homework&source_record_id=703&practice_status=not_started&page=8")

    assert response.status_code == 200
    context = response.json
    assert [item["title"] for item in context["questions"]] == ["数学未标注题"]
    assert set(context["subjects"]) == {"分页学科", "数学", "英语"}
    assert ("unknown", "题型待标注") in [tuple(option)
                                         for option in context["question_type_options"]]
    assert len(context["source_options"]) == 4
    assert ("not_started", "未开始") in [tuple(option)
                                          for option in context["practice_status_options"]]
    assert context["filters"] == {
        "subject": "数学", "question_type": "unknown", "source": "homework",
            "source_record_id": 703, "variant_id": "", "mastery": "active",
            "practice_status": "not_started",
        "practice_error_category": "", "practice_error_concept": "", "active": True,
    }
    assert context["questions"][0]["latest_attempt"] is None
    assert context["pagination"] == {
        "page": 1, "page_size": 20, "total": 1, "pages": 1,
        "has_previous": False, "has_next": False,
    }


def test_practice_status_context_includes_latest_safe_attempt(variant_bank, teaching_app,
                                                              client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = db.execute(
            "SELECT id FROM student_variant_questions WHERE student_id=3 "
            "AND title='英语语法手动题'").fetchone()["id"]
        created = attempt_store.create_attempt(
            db, 3, variant_id, "filter-context-key", "context-only answer")
        db.commit()
    monkeypatch.setattr(
        student_variant_routes, "render_template",
        lambda _template, **context: context)

    response = client_for(3).get("/student/practice-questions?practice_status=pending")

    assert response.status_code == 200
    context = response.json
    assert [item["title"] for item in context["questions"]] == ["英语语法手动题"]
    assert context["filters"] == {
        "subject": "", "question_type": "", "source": "",
            "source_record_id": "", "variant_id": "", "mastery": "active",
            "practice_status": "pending",
        "practice_error_category": "", "practice_error_concept": "", "active": True,
    }
    latest = context["questions"][0]["latest_attempt"]
    assert latest["id"] == created["attempt"]["id"]
    assert latest["status"] == "queued"
    assert "answer_text" not in latest and "operation_id" not in latest


def test_confirmed_error_filters_search_attempt_history_not_only_latest(
        variant_bank, teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = db.execute(
            "SELECT id FROM student_variant_questions WHERE student_id=3 "
            "AND title='英语语法手动题'").fetchone()["id"]
        db.execute(
            "UPDATE student_variant_questions SET tested_concepts_json=? WHERE id=?",
            ('["被动语态"]', variant_id))
        old_attempt = attempt_store.create_attempt(
            db, 3, variant_id, "confirmed-error-history", "答案一")["attempt"]
        assert attempt_store.mark_running(db, old_attempt["id"])
        assert attempt_store.mark_completed(db, old_attempt["id"], {
            "verdict": "incorrect", "confidence": 0.95, "score": 0,
            "feedback": "练习反馈", "matched_points": [],
            "missed_points": ["被动语态"], "possible_error": "混淆了时态条件",
        })
        candidate = error_store.create_candidate(db, 3, old_attempt["id"])
        confirmed = error_store.review_event(
            db, 3, candidate["id"], "confirm", category="concept_gap",
            student_text="没有识别持续状态")
        assert confirmed["status"] == "confirmed"
        # A newer correct attempt makes latest_attempt.error_event empty; the
        # confirmed historical event must still be findable by summary filters.
        newer = attempt_store.create_attempt(
            db, 3, variant_id, "newer-correct-attempt", "答案二")["attempt"]
        assert attempt_store.mark_running(db, newer["id"])
        assert attempt_store.mark_completed(db, newer["id"], {
            "verdict": "correct", "confidence": 0.98, "score": 100,
            "feedback": "练习反馈", "matched_points": ["被动语态"],
            "missed_points": [], "possible_error": "",
        })
        db.commit()

    client = client_for(3)
    by_category = client.get(
        "/student/practice-questions?practice_error_category=concept_gap")
    by_concept = client.get(
        "/student/practice-questions?practice_error_concept=%E8%A2%AB%E5%8A%A8%E8%AF%AD%E6%80%81")
    assert by_category.status_code == 200 and by_concept.status_code == 200
    assert "英语语法手动题" in by_category.get_data(as_text=True)
    assert "英语语法手动题" in by_concept.get_data(as_text=True)
    assert client.get(
        "/student/practice-questions?practice_error_category=unclassified").status_code == 400
    assert client_for(4).get(
        "/student/practice-questions?practice_error_category=concept_gap").status_code == 200
    assert "英语语法手动题" not in client_for(4).get(
        "/student/practice-questions?practice_error_category=concept_gap").get_data(as_text=True)


@pytest.mark.parametrize("query", [
    "?question_type=essay", "?source=unknown", "?source_record_id=0",
    "?source_record_id=abc", "?page=0", "?page=-1", "?page=abc",
    "?subject=" + "x" * 41,
])
def test_saved_bank_rejects_invalid_filter_values(variant_bank, client_for, query):
    response = client_for(3).get("/student/practice-questions" + query)
    assert response.status_code == 400
