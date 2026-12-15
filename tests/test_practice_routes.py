"""Targeted student practice uses the current published schemas and central AI config."""
import json
from unittest import mock

import app as a
from utilities import practice_service, variant_service


def test_practice_dedup_uses_real_edit_distance_and_preserves_distinct_questions():
    assert practice_service._edit_distance("kitten", "sitting") == 3
    assert practice_service._edit_distance("校内公开题干", "She has lived here since 2020") > 10
    items = [
        {"source": "school", "snapshot": {"stem": "校内公开题干"}},
        {"source": "variant", "snapshot": {"stem": "She has lived here since 2020."}},
    ]
    assert len(practice_service._dedupe(items)) == 2


def test_variant_practice_snapshot_uses_question_type_and_only_tested_concepts():
    snapshot = practice_service._snapshot_variant({
        "title": "阅读迁移", "stem": "Read and choose.", "answer": "A",
        "solution": "解析", "question_type": "reading",
        "question_type_label": "阅读练习", "tested_concepts": ["现在完成时"],
    }, 2, ["现在完成时", "被动语态"])
    assert snapshot["question_type"] == "reading"
    assert snapshot["question_type_label"] == "阅读练习"
    assert snapshot["tags"] == snapshot["tested_concepts"] == ["现在完成时"]
    assert "阅读练习" in snapshot["source_meta"]


def _prepare_sources(application):
    questions = [{"key": "q0", "no": "1", "source_no": "1", "stem": "校内公开题干",
                 "answer": "校内参考答案", "solution": "校内解析", "tags": ["力学"],
                 "subquestions": []}]
    with application.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='英语' WHERE id=10")
        db.execute(
            "INSERT INTO question_tags(lecture_id,question_key,question_no,tag,category) "
            "VALUES(20,'q0','1','力学','knowledge')")
        db.execute(
            "INSERT INTO student_weak_points(student_id,course_id,tag,source_submission_id,"
            "wrong_count,total_count) VALUES(3,10,'力学',30,1,1)")
        db.execute(
            "INSERT INTO exam_publications(exam_id,teacher_id,md_content,html_content,content_hash,"
            "visibility,include_answers,include_solutions,questions_json) "
            "VALUES(50,2,'','', 'practice-publication-hash','students',1,1,?)",
            (json.dumps(questions, ensure_ascii=False),))
        db.executemany(
            "INSERT INTO system_ai_settings(key,value,updated_by) VALUES(?,?,2)",
            [("ai_api_url", "https://offline.example/v1"),
             ("ai_api_key", "synthetic-key"), ("ai_model", "practice-mock")])
        db.commit()
        publication_id = db.execute(
            "SELECT id FROM exam_publications WHERE content_hash='practice-publication-hash'"
        ).fetchone()[0]
        return publication_id


def test_practice_prepare_checks_group_course_and_does_not_consume_rate_on_mismatch(
        teaching_app, client_for):
    _prepare_sources(teaching_app)
    student = client_for(3)

    mismatched = student.post("/student/practice/prepare", json={
        "course_id": 11, "group": "t:力学",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert mismatched.status_code == 404

    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM student_practice_sessions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_practice_requests").fetchone()[0] == 0


def test_practice_prepare_answer_save_finish_and_collect_school_question(
        teaching_app, client_for):
    publication_id = _prepare_sources(teaching_app)
    variants = [
        {"title": "动词填空", "stem": "She (live) in Shanghai for five years. 用括号内动词填空。",
         "answer": "has lived", "solution": "for five years 表示持续到现在。"},
        {"title": "阅读理解", "stem": "The family moved to London in 2020. She has worked there since then. 问：她何时开始工作？",
         "answer": "In 2020.", "solution": "since then 指从 2020 年持续到现在。"},
        {"title": "句型转换", "stem": "They moved here three years ago. 改写句子，表达他们到现在仍住在这里。",
         "answer": "They have lived here for three years.", "solution": "把过去时间点改成 for 引出的持续时间。"},
    ]

    def generate(*_args, usage_hook=None, **_kwargs):
        assert usage_hook is not None
        usage_hook({"attempt": 1, "status": "success", "prompt_tokens": 10,
                    "completion_tokens": 12, "total_tokens": 22, "model": "practice-mock",
                    "stage": "student_wrong_question_variants"})
        return variants, ""

    student = client_for(3)
    with mock.patch.object(variant_service, "generate_variant_questions", side_effect=generate) as model:
        response = student.post("/student/practice/prepare", json={
            "course_id": 10, "group": "t:力学",
        }, headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200, response.get_data(as_text=True)
    payload = response.get_json()
    assert payload["has_ai"] is True and payload["ai_error"] == ""
    assert payload["sources"] == {"bank": 0, "school": 1, "variant": 3}, payload
    model.assert_called_once()
    assert model.call_args.kwargs["stem"] == "合成题干"
    assert model.call_args.kwargs["subject"] == "英语"

    sid = payload["session_id"]
    with teaching_app.app_context():
        db = a.get_db()
        items = [dict(row) for row in db.execute(
            "SELECT item_index,source,source_json FROM student_practice_items "
            "WHERE session_id=? ORDER BY item_index", (sid,))]
    school_item = next(item for item in items if item["source"] == "school")
    variant_item = next(item for item in items if item["source"] == "variant")
    school_page = student.get(
        f"/student/practice/sessions/{sid}?item={school_item['item_index']}")
    variant_page = student.get(
        f"/student/practice/sessions/{sid}?item={variant_item['item_index']}")
    assert school_page.status_code == 200 and "校内公开题干" in school_page.text, school_item["source_json"]
    stem_start = variant_page.text.find('class="pp-question-stem')
    variant_stem_html = variant_page.text[stem_start:stem_start + 600]
    variant_stem = json.loads(variant_item["source_json"])["stem"]
    assert variant_page.status_code == 200 and variant_stem in variant_page.text, variant_stem_html
    school_item = next(item for item in items if item["source"] == "school")
    for item in items:
        saved = student.post(
            f"/student/practice/sessions/{sid}/items/{item['item_index']}/save",
            json={"my_answer": "合成作答", "my_judge": "wrong" if item is school_item else "right"},
            headers={"X-CSRF-Token": "regression-token"})
        assert saved.status_code == 200, saved.get_data(as_text=True)

    finished = student.post(f"/student/practice/sessions/{sid}/finish", json={},
                            headers={"X-CSRF-Token": "regression-token"})
    assert finished.status_code == 200 and finished.get_json()["ok"]
    summary = student.get(f"/student/practice/sessions/{sid}?mode=summary")
    assert summary.status_code == 200 and "校内公开题干" in summary.text

    with teaching_app.app_context():
        db = a.get_db()
        review = db.execute(
            "SELECT publication_id,exam_id,source_key,selected_parts FROM student_exam_question_reviews "
            "WHERE student_id=3 AND exam_id=50").fetchone()
        assert review is not None
        assert (review["publication_id"], review["exam_id"], review["source_key"]) == (
            publication_id, 50, "q0")
        assert json.loads(review["selected_parts"]) == ["q0"]
        operation = db.execute(
            "SELECT status,operation_type FROM ai_operations WHERE resource_key LIKE 'practice:%'"
        ).fetchone()
        assert tuple(operation) == ("success", "student_variants")
        assert db.execute(
            "SELECT COUNT(*) FROM ai_usage_events WHERE operation_id=(SELECT id FROM ai_operations "
            "WHERE resource_key LIKE 'practice:%')").fetchone()[0] == 1


def test_practice_without_ai_uses_published_school_sources_and_reports_reason(
        teaching_app, client_for):
    _prepare_sources(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_ai_settings")
        db.commit()
    student = client_for(3)
    variants = [{"title": "unused", "stem": "unused", "answer": "x", "solution": "x"}]
    with mock.patch.object(variant_service, "generate_variant_questions", return_value=(variants, "")) as model:
        response = student.post("/student/practice/prepare", json={
            "course_id": 10, "group": "t:力学",
        }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["sources"] == {"bank": 0, "school": 1, "variant": 0}, payload
    assert payload["has_ai"] is False and "AI" in payload["ai_error"]
    model.assert_not_called()


def test_unanswered_practice_page_does_not_ship_reference_answer(teaching_app, client_for):
    _prepare_sources(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_ai_settings")
        db.commit()
    student = client_for(3)
    prepared = student.post("/student/practice/prepare", json={
        "course_id": 10, "group": "t:力学",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert prepared.status_code == 200
    sid = prepared.get_json()["session_id"]
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT item_index,source FROM student_practice_items "
            "WHERE session_id=? ORDER BY item_index LIMIT 1", (sid,)).fetchone()
        assert row["source"] == "school"
        item_index = row["item_index"]

    unanswered = student.get(f"/student/practice/sessions/{sid}?item={item_index}")
    assert unanswered.status_code == 200
    assert "校内参考答案" not in unanswered.text
    assert "校内解析" not in unanswered.text
    assert "提交作答并选择自我判定后" in unanswered.text

    saved = student.post(
        f"/student/practice/sessions/{sid}/items/{item_index}/save",
        json={"my_answer": "我的合成作答", "my_judge": "wrong"},
        headers={"X-CSRF-Token": "regression-token"})
    assert saved.status_code == 200
    after_answer = student.get(f"/student/practice/sessions/{sid}?item={item_index}")
    assert after_answer.status_code == 200
    assert "校内参考答案" in after_answer.text
    assert "校内解析" in after_answer.text


def test_practice_rate_limit_reserves_before_ai_generation(teaching_app, client_for):
    _prepare_sources(teaching_app)
    variants = [{"title": "唯一变式", "stem": "A completely different English practice question.",
                 "answer": "B", "solution": "Synthetic solution."}]
    student = client_for(3)
    with mock.patch.object(variant_service, "generate_variant_questions",
                           return_value=(variants, "")) as model:
        first = student.post("/student/practice/prepare", json={
            "course_id": 10, "group": "t:力学",
        }, headers={"X-CSRF-Token": "regression-token"})
        second = student.post("/student/practice/prepare", json={
            "course_id": 10, "group": "t:力学",
        }, headers={"X-CSRF-Token": "regression-token"})
    assert first.status_code == 200
    assert second.status_code == 429
    model.assert_called_once()
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM student_practice_requests WHERE student_id=3").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM ai_operations WHERE resource_key LIKE 'practice:%'").fetchone()[0] == 1


def test_practice_school_source_excludes_self_select_snapshot_without_answers(
        teaching_app):
    publication_id = _prepare_sources(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exam_publications SET visibility='self',include_answers=0 WHERE id=?",
                   (publication_id,))
        db.commit()
        assert practice_service._fetch_school_items(db, 3, 10, ["力学"], 3) == []


def test_practice_abandon_is_persisted_and_does_not_collect_wrong_items(
        teaching_app, client_for):
    _prepare_sources(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_ai_settings")
        db.commit()
    student = client_for(3)
    prepared = student.post("/student/practice/prepare", json={
        "course_id": 10, "group": "t:力学",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert prepared.status_code == 200
    sid = prepared.get_json()["session_id"]
    with teaching_app.app_context():
        db = a.get_db()
        item = db.execute("SELECT item_index FROM student_practice_items "
                          "WHERE session_id=? AND source='school'", (sid,)).fetchone()
    student.post(f"/student/practice/sessions/{sid}/items/{item['item_index']}/save",
                 json={"my_answer": "错答", "my_judge": "wrong"},
                 headers={"X-CSRF-Token": "regression-token"})
    abandoned = student.post(f"/student/practice/sessions/{sid}/abandon", json={},
                             headers={"X-CSRF-Token": "regression-token"})
    assert abandoned.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT status FROM student_practice_sessions WHERE id=?",
                          (sid,)).fetchone()[0] == "abandoned"
        assert db.execute("SELECT COUNT(*) FROM student_exam_question_reviews WHERE student_id=3")\
            .fetchone()[0] == 0


def test_practice_finish_does_not_collect_a_stale_school_publication_snapshot(
        teaching_app, client_for):
    publication_id = _prepare_sources(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_ai_settings")
        db.commit()
    student = client_for(3)
    prepared = student.post("/student/practice/prepare", json={
        "course_id": 10, "group": "t:力学",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert prepared.status_code == 200
    sid = prepared.get_json()["session_id"]
    with teaching_app.app_context():
        db = a.get_db()
        item = db.execute("SELECT item_index FROM student_practice_items "
                          "WHERE session_id=? AND source='school'", (sid,)).fetchone()
    saved = student.post(f"/student/practice/sessions/{sid}/items/{item['item_index']}/save",
                         json={"my_answer": "旧版题目的答案", "my_judge": "wrong"},
                         headers={"X-CSRF-Token": "regression-token"})
    assert saved.status_code == 200

    updated_questions = [{"key": "q0", "no": "1", "source_no": "1",
                          "stem": "更新后的题干", "answer": "更新后的答案",
                          "solution": "更新后的解析", "tags": ["力学"],
                          "subquestions": []}]
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exam_publications SET content_hash='new-version',questions_json=? WHERE id=?",
                   (json.dumps(updated_questions, ensure_ascii=False), publication_id))
        db.commit()

    finished = student.post(f"/student/practice/sessions/{sid}/finish", json={},
                            headers={"X-CSRF-Token": "regression-token"})
    assert finished.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT status FROM student_practice_sessions WHERE id=?",
                          (sid,)).fetchone()[0] == "done"
        assert db.execute("SELECT COUNT(*) FROM student_exam_question_reviews "
                          "WHERE student_id=3 AND publication_id=?", (publication_id,)).fetchone()[0] == 0
