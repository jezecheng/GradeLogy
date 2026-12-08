"""课程真题始终按选课 + 学生发布快照授权，不泄露教师草稿或外班资料。"""
import json
from pathlib import Path

import pytest

import app as a
from utilities import exam_export, student_school_exams as school
from tests.test_student_bank import SelectionHeaders, part_open


@pytest.fixture
def school_paper(teaching_app, client_for, route_url):
    candidates = [
        {"key": "q0", "no": "1", "stem": "校内母题公共条件：电压为 U。", "answer": "PRIVATE_PARENT_ANSWER",
         "subquestions": [
             {"key": "q0.1", "no": "(1)", "stem": "校内小问：求电流。", "answer": "PRIVATE_ANSWER_ONE",
              "solution": "PRIVATE_SOLUTION_ONE", "tags": ["欧姆定律"], "difficulty": 2,
              "stem_images": ["school-public.png"], "answer_images": ["school-answer.png"]},
             {"key": "q0.2", "no": "(2)", "stem": "校内小问：求功率。", "answer": "PRIVATE_ANSWER_TWO", "tags": ["电功率"]}]},
        {"key": "q1", "no": "2", "stem": "UNSELECTED_PRIVATE_STEM", "answer": "PRIVATE_ANSWER_NOT_PUBLISHED"},
    ]
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET must_change_password=0 WHERE id=1")
        db.execute("UPDATE exams SET title='本班期中真题',scope_candidates=?,exam_date='2026-12-01',exam_pdf='private-exam.pdf' WHERE id=50",
                   (json.dumps(candidates, ensure_ascii=False),))
        db.execute("INSERT INTO exams(id,course_id,title) VALUES(51,11,'OUTSIDE_COURSE_EXAM')")
        db.commit()
    response = client_for(2).post(route_url("exam_export_publish", eid=50), data={
        "_csrf": "regression-token", "visibility": "students", "selected_parents": ["q0"]})
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        pid = db.execute("SELECT MAX(id) FROM exam_publications WHERE exam_id=50").fetchone()[0]
        outsider = exam_export.save_exam_publication(db, 51, 6, "外班发布", "<p>外班发布</p>",
                                                     visibility="students", questions=candidates)
        teacher_only = exam_export.save_exam_publication(db, 50, 2, "老师资料", "<p>老师资料</p>",
                                                        visibility="teacher", questions=candidates)
        db.commit()
        pub = school.get_publication(db, 3, pid)
    for filename in ("school-public.png", "school-answer.png", "private-exam.pdf"):
        (Path(teaching_app.config["STORAGE_DIR"]) / filename).write_bytes(b"synthetic private/public asset")
    return {"pid": pid, "outside": outsider, "teacher_only": teacher_only, "version": pub["version"], "candidates": candidates}


def collect(client, route_url, paper, keys, revision=0, **extra):
    return client.post(route_url("student_school_selection", pid=paper["pid"], key="q0"),
                       headers={"Accept": "application/json"}, data={"_csrf": "regression-token", "part_key": keys,
                       "revision": revision, "version": paper["version"], **extra})


def test_school_tab_lists_only_enrolled_courses(school_paper, client_for, route_url):
    client = client_for(3)
    html = client.get(route_url("student_school_exams")).get_data(as_text=True)
    assert "校内考试真题" in html and "本班期中真题" in html
    assert "OUTSIDE_COURSE_EXAM" not in html
    assert "本班期中真题" not in client.get(route_url("student_school_exams", course=11)).get_data(as_text=True)
    assert "校内考试真题" in client.get(route_url("student_bank")).get_data(as_text=True)
    assert "校内考试收录" in client.get(route_url("student_wrong_questions")).get_data(as_text=True)


def test_only_selected_published_stems_are_read_and_can_be_collected(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    response = client.get(route_url("student_school_paper", pid=school_paper["pid"]))
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "校内母题公共条件" in html
    assert "UNSELECTED_PRIVATE_STEM" not in html
    assert "PRIVATE_ANSWER" not in html and "PRIVATE_SOLUTION" not in html
    assert "private-exam.pdf" not in html and "school-answer.png" not in html
    headers = SelectionHeaders(html)
    assert {item["attrs"]["value"] for item in headers.inputs} == {"q0", "q0.1", "q0.2"}
    assert not part_open(html, "q0.1")
    result = collect(client, route_url, school_paper, ["q0.1"], student_id=4)
    assert result.status_code == 200 and result.json["keys"] == ["q0.1"]
    html = client.get(route_url("student_school_notebook")).get_data(as_text=True)
    assert 'class="wq-grid"' in html and 'data-source-type="school"' in html
    assert 'data-lightbox-src="/student/bank/school/papers/' in html
    assert "PRIVATE_ANSWER" not in html and "PRIVATE_SOLUTION" not in html
    detail = client.get(route_url("student_school_question", pid=school_paper["pid"], key="q0", review=1))
    detail_html = detail.get_data(as_text=True)
    assert part_open(detail_html, "q0.1") and not part_open(detail_html, "q0.2")
    assert "本班期中真题" not in client_for(4).get(route_url("student_school_notebook")).get_data(as_text=True)
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews").fetchone()[0] == 0
        assert db.execute("SELECT student_id FROM student_exam_question_reviews").fetchone()[0] == 3


def test_school_review_can_be_physically_removed_and_undone_for_five_seconds(
        school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT id,selected_parts FROM student_exam_question_reviews "
                         "WHERE student_id=3").fetchone()
        review_id, selected_parts = row["id"], row["selected_parts"]
    request_data = {"items": [{"source_type": "school", "id": review_id}]}
    headers = {"X-CSRF-Token": "regression-token"}
    removed = client.post("/student/wrong-questions/dismiss", json=request_data, headers=headers)
    assert removed.status_code == 200
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM student_exam_question_reviews WHERE id=?",
                                  (review_id,)).fetchone()[0] == 0
    assert client_for(4).post("/student/wrong-questions/dismiss", json={
        **request_data, "action": "restore",
    }, headers=headers).status_code == 404
    restored = client.post("/student/wrong-questions/dismiss", json={
        **request_data, "action": "restore",
    }, headers=headers)
    assert restored.status_code == 200
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT id,selected_parts FROM student_exam_question_reviews "
                                 "WHERE student_id=3").fetchone()
        assert tuple(row) == (review_id, selected_parts)


def test_unified_wrong_question_grid_includes_visible_school_review_only(
        school_paper, client_for, route_url, teaching_app):
    collect(client_for(3), route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        review_id = a.get_db().execute("SELECT id FROM student_exam_question_reviews "
                                       "WHERE student_id=3").fetchone()[0]
    own = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    assert 'data-source-type="school"' in own
    assert f'data-record-id="{review_id}"' in own
    assert "校内小问：求电流。" in own
    school_only = client_for(3).get("/student/wrong-questions?source=school").get_data(as_text=True)
    assert 'data-source-type="school"' in school_only
    assert 'data-source-type="homework"' not in school_only
    assert 'data-source-type="school"' not in client_for(4).get("/student/wrong-questions").get_data(as_text=True)


@pytest.mark.parametrize("endpoint", ["student_school_paper", "student_school_question", "student_school_selection", "student_school_review"])
def test_school_access_rejects_private_and_outside_publications(school_paper, client_for, route_url, endpoint):
    client = client_for(3)
    for pid in (school_paper["outside"], school_paper["teacher_only"]):
        url = route_url(endpoint, pid=pid, key="q0")
        response = client.post(url, data={"_csrf": "regression-token", "status": "open"}) if endpoint in ("student_school_selection", "student_school_review") else client.get(url)
        assert response.status_code == 404
    assert client_for(2).get(route_url("student_school_paper", pid=school_paper["pid"])).status_code == 403


def test_exam_drafts_do_not_change_published_collected_content(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=50", (json.dumps([{"key": "q0", "stem": "UNPUBLISHED_NEW_DRAFT"}]),))
        a.get_db().commit()
    html = client.get(route_url("student_school_notebook")).get_data(as_text=True)
    assert 'class="wq-grid"' in html and "UNPUBLISHED_NEW_DRAFT" not in html
    detail = client.get(route_url("student_school_question", pid=school_paper["pid"], key="q0", review=1)).get_data(as_text=True)
    assert "校内母题公共条件" in detail and "UNPUBLISHED_NEW_DRAFT" not in detail


def test_school_review_states_revision_and_removal(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    collect(client, route_url, school_paper, ["q0.1"])
    action = route_url("student_school_review", pid=school_paper["pid"], key="q0")
    assert client.post(action, data={"_csrf": "regression-token", "status": "reviewed", "revision": 1}).status_code == 302
    assert collect(client, route_url, school_paper, ["q0.1"], revision=2).json["status"] == "reviewed"
    assert collect(client, route_url, school_paper, ["q0.1", "q0.2"], revision=3).json["status"] == "open"
    assert collect(client, route_url, school_paper, ["q0.1"], revision=0).status_code == 409
    assert collect(client, route_url, school_paper, ["q1"]).status_code == 400
    assert collect(client, route_url, school_paper, [], revision=4).json["keys"] == []
    with teaching_app.app_context():
        assert school.counts(a.get_db(), 3)["total"] == 0


def test_school_image_scope_and_membership_rechecked(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    url = route_url("student_school_file", pid=school_paper["pid"], filename="school-public.png")
    assert client.get(url).status_code == 200
    for filename in ("school-answer.png", "private-exam.pdf", "synthetic-b.png"):
        assert client.get(route_url("student_school_file", pid=school_paper["pid"], filename=filename)).status_code == 404
    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        a.get_db().execute("DELETE FROM enrollments WHERE course_id=10 AND student_id=3")
        a.get_db().commit()
        assert school.counts(a.get_db(), 3)["total"] == 0
    assert client.get(url).status_code == 404
    assert client.get(route_url("student_school_paper", pid=school_paper["pid"])).status_code == 404
    assert "校内母题公共条件" not in client.get(route_url("student_school_notebook")).get_data(as_text=True)


def test_publish_answers_and_republish_deduplicate_stable_exam_key(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        db = a.get_db()
        pid = exam_export.save_exam_publication(db, 50, 2, "新版本", "<p>新版本</p>", visibility="students",
                                               include_answers=True, include_solutions=False, questions=school_paper["candidates"][:1])
        db.commit()
        version = school.get_publication(db, 3, pid)["version"]
    html = client.get(route_url("student_school_question", pid=pid, key="q0")).get_data(as_text=True)
    assert "PRIVATE_ANSWER_ONE" in html and "PRIVATE_SOLUTION_ONE" not in html
    newer = {**school_paper, "pid": pid, "version": version}
    assert collect(client, route_url, newer, ["q0.1"], revision=1).status_code == 200
    with teaching_app.app_context():
        rows = a.get_db().execute("SELECT publication_id FROM student_exam_question_reviews WHERE student_id=3").fetchall()
        assert len(rows) == 1 and rows[0][0] == pid


def test_legacy_publication_never_backfills_from_private_exam_draft(school_paper, client_for, route_url, teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        pid = exam_export.save_exam_publication(db, 50, 2, "旧版", "<p>旧版</p>", visibility="students")
        db.commit()
    html = client_for(3).get(route_url("student_school_paper", pid=pid)).get_data(as_text=True)
    assert "重新发布" in html and "阅读已发布试卷" in html
    assert "PRIVATE_ANSWER" not in html and not SelectionHeaders(html).inputs
    assert client_for(3).get(route_url("student_school_question", pid=pid, key="q0")).status_code == 404


def test_school_feedback_and_teacher_scope(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    url = route_url("student_school_feedback", pid=school_paper["pid"], key="q0")
    data = {"_csrf": "regression-token", "kind": "question", "content": "校内考试小问条件可能不完整，请核实。", "part_key": "q0.1", "version": school_paper["version"]}
    assert client.post(url, data=data).status_code == 302
    assert client.post(url, data=data).status_code == 302
    assert "校内考试小问条件" in client.get(route_url("student_bank_feedbacks")).get_data(as_text=True)
    assert "校内考试小问条件" not in client_for(4).get(route_url("student_bank_feedbacks")).get_data(as_text=True)
    admin = client_for(1)
    admin_html = admin.get(route_url("system_bank_feedbacks")).get_data(as_text=True)
    publication_url = route_url("exam_publication_view", pub_id=school_paper["pid"])
    assert publication_url in admin_html and admin.get(publication_url).status_code == 200
    with teaching_app.app_context():
        teaching_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
        teaching_app.config["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_feedback").fetchone()[0] == 1
        fid = db.execute("SELECT id FROM system_bank_feedback").fetchone()[0]
    assert "校内考试小问条件" in client_for(2).get(route_url("system_bank_feedbacks")).get_data(as_text=True)
    assert "校内考试小问条件" not in client_for(6).get(route_url("system_bank_feedbacks")).get_data(as_text=True)
    action = route_url("system_bank_feedback_resolve", fid=fid)
    assert client_for(6).post(action, data={"_csrf": "regression-token", "status": "checking", "revision": 0}).status_code == 404
    assert client_for(2).post(action, data={"_csrf": "regression-token", "status": "resolved", "revision": 0, "resolution": "已核实，条件完整。"}).status_code == 302


def test_school_csrf_and_unenroll_cleanup(school_paper, client_for, route_url, teaching_app):
    from utilities import deletion
    client = client_for(3)
    assert collect(client, route_url, school_paper, ["q0.1"], _csrf="wrong").status_code == 401
    assert collect(client, route_url, school_paper, ["q0.1"]).status_code == 200
    with teaching_app.app_context():
        deletion.unenroll(a.get_db(), 10, 3)
        a.get_db().commit()
        assert a.get_db().execute("SELECT COUNT(*) FROM student_exam_question_reviews").fetchone()[0] == 0


def test_legacy_publication_schema_migration_preserves_content(school_paper, client_for, route_url, teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        old_html = db.execute("SELECT html_content FROM exam_publications WHERE id=?", (school_paper["pid"],)).fetchone()[0]
        db.execute("ALTER TABLE exam_publications DROP COLUMN questions_json")
        db.commit()
        a.database.init_db()
        a.database.init_db()
        migrated = school.get_publication(db, 3, school_paper["pid"])
        assert migrated["questions"] == [] and migrated["html_content"] == old_html
    html = client_for(3).get(route_url("student_school_paper", pid=school_paper["pid"])).get_data(as_text=True)
    assert "PRIVATE_ANSWER" not in html and "重新发布" in html


def test_deleted_publication_or_student_cleans_school_collection(school_paper, client_for, route_url, teaching_app):
    collect(client_for(3), route_url, school_paper, ["q0.1"])
    collect(client_for(4), route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM users WHERE id=3")
        assert db.execute("SELECT COUNT(*) FROM student_exam_question_reviews WHERE student_id=3").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_exam_question_reviews WHERE student_id=4").fetchone()[0] == 1
        db.execute("DELETE FROM exam_publications WHERE id=?", (school_paper["pid"],))
        assert db.execute("SELECT COUNT(*) FROM student_exam_question_reviews").fetchone()[0] == 0
        db.commit()


def test_unpublished_exam_questions_are_visible_without_publish(school_paper, client_for, route_url, teaching_app):
    client = client_for(3)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM exam_publications WHERE exam_id=50")
        db.commit()
    # 老师无需发布：导入题目后学生直接看到可勾选的考题
    html = client.get(route_url("student_school_exams")).get_data(as_text=True)
    assert "可勾选错题" in html
    with teaching_app.app_context():
        db = a.get_db()
        pid = db.execute("SELECT id FROM exam_publications WHERE exam_id=50 AND visibility='self'").fetchone()[0]
        pub = school.get_publication(db, 3, pid)
    assert pub["include_answers"] == 0 and pub["include_solutions"] == 0
    assert {part["key"] for part in pub["questions"]} == {"q0", "q1"}
    html = client.get(route_url("student_school_paper", pid=pid)).get_data(as_text=True)
    assert "校内母题公共条件" in html and "UNSELECTED_PRIVATE_STEM" in html
    assert "PRIVATE_ANSWER" not in html and "PRIVATE_SOLUTION" not in html
    assert "school-answer.png" not in html
    assert {item["attrs"]["value"] for item in SelectionHeaders(html).inputs} == {"q0", "q0.1", "q0.2", "q1"}
    paper = {"pid": pid, "version": pub["version"]}
    assert collect(client, route_url, paper, ["q0.1"]).json["keys"] == ["q0.1"]
    assert "本班期中真题" in client.get(route_url("student_school_notebook")).get_data(as_text=True)
    # 非本班学生不能通过自选快照访问
    assert client_for(5).get(route_url("student_school_paper", pid=pid)).status_code == 404


def test_invalid_draft_is_hidden_without_publish(school_paper, client_for, route_url, teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM exam_publications WHERE exam_id=50")
        bad = json.loads(json.dumps(school_paper["candidates"]))
        bad[0]["subquestions"][0]["key"] = "q0"
        db.execute("UPDATE exams SET scope_candidates=? WHERE id=50", (json.dumps(bad),))
        db.commit()
    html = client_for(3).get(route_url("student_school_exams")).get_data(as_text=True)
    assert "题目尚未导入" in html and "可勾选错题" not in html


def test_invalid_publish_structure_fails_without_partial_publication(school_paper, client_for, route_url, teaching_app):
    bad = school_paper["candidates"][:1]
    bad[0]["subquestions"][0]["key"] = "q0"
    with teaching_app.app_context():
        db = a.get_db()
        before = db.execute("SELECT COUNT(*) FROM exam_publications").fetchone()[0]
        db.execute("UPDATE exams SET scope_candidates=? WHERE id=50", (json.dumps(bad),))
        db.commit()
    response = client_for(2).post(route_url("exam_export_publish", eid=50), data={"_csrf": "regression-token", "visibility": "students"})
    assert response.status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_publications").fetchone()[0] == before
