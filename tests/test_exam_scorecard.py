"""Scorecard parsing and import contracts, with narrowly tracked known defects."""
import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import pytest

import app as a
from utilities import exam_import, exam_parse, exam_wrong
from werkzeug.security import check_password_hash


def test_csv_preserves_leading_zero_ids_zero_scores_and_explicit_absence(tmp_path):
    path = tmp_path / "scores.csv"
    path.write_text("姓名,准考证号,总分,1,2\n合成学生甲,0003,0,0,0\n合成学生乙,0004,缺考,,\n", encoding="utf-8-sig")
    parsed = exam_import.parse_scorecard(str(path))
    assert len(parsed.rows) == 2
    assert parsed.rows[0].student_no == "0003"
    assert parsed.rows[0].total_score == 0.0
    assert parsed.rows[0].is_absent is False
    assert parsed.rows[0].per_question == {"1": 0.0, "2": 0.0}
    assert parsed.rows[1].is_absent is True
    assert parsed.rows[1].per_question == {}


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gbk"])
def test_csv_header_can_follow_a_title_row(tmp_path, encoding):
    path = tmp_path / "scores.csv"
    path.write_text("合成考试\n姓名,学号,总分,1\n合成学生甲,0003,1.5,1.5\n", encoding=encoding)
    parsed = exam_import.parse_scorecard(str(path))
    assert parsed.question_columns == [(3, 1)]
    assert parsed.rows[0].total_score == 1.5


def test_missing_name_header_is_reported_without_rows(tmp_path):
    path = tmp_path / "scores.csv"
    path.write_text("学号,总分\n0003,20\n")
    parsed = exam_import.parse_scorecard(str(path))
    assert parsed.rows == []
    assert any("未识别到表头" in note for note in parsed.notes)


def test_student_matching_preview_does_not_create_accounts(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        before = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        result = exam_import.match_or_create_students(db, 10, [exam_import.ScoreRow("新同学", "10000")])
        assert result["items"][0]["status"] == "new"
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == before


def test_student_number_match_takes_precedence_over_name(teaching_app):
    with teaching_app.app_context():
        result = exam_import.match_or_create_students(a.get_db(), 10, [exam_import.ScoreRow("不同姓名", "0003")])
    assert result["items"][0]["user_id"] == 3
    assert result["items"][0]["existing_course_enrolled"] is True


def test_score_matrix_separates_question_scores_from_total_scores():
    exam = {"full_score": 10, "source_no_map": {"1": {"key": "q0", "no": "1"}}}
    candidates = [{"key": "q0", "no": "1", "full_score": 10, "stem": "合成题"}]
    students = [
        {"student_id": 1, "status": "pending", "score": None, "per_question_scores": {}},
        {"student_id": 2, "status": "recorded", "score": 0, "per_question_scores": {"per": {"1": 0}}},
        {"student_id": 3, "status": "pending", "score": None, "per_question_scores": {"1": 3}},
        {"student_id": 4, "status": "absent", "score": 10, "per_question_scores": {"1": 10}},
    ]

    matrix = exam_wrong.build_exam_score_matrix(exam, students, candidates)

    assert matrix["summary"]["students"] == 4
    assert matrix["summary"]["present_students"] == 2
    assert matrix["summary"]["total_score_students"] == 1
    assert matrix["summary"]["total_mean"] == 0.0  # 零分是有效成绩
    assert matrix["columns"][0]["class_stats"]["attempted"] == 2
    assert matrix["columns"][0]["class_stats"]["mean"] == 1.5


def test_exam_detail_labels_missing_scores_instead_of_zero(teaching_app, client_for):
    response = client_for(2).get("/exam/50")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "0/2 人有逐题分" in html
    assert "尚无已录入总分，成绩统计将在录入后显示" in html
    assert "暂无逐题分" in html
    assert "0 人录入" in html
    assert "班均值 0.0" not in html


def test_structure_check_matches_integer_source_numbers():
    mapping = {1: {"key": "q0"}, 2: {"key": "q1"}}
    result = exam_import.check_structure_match(mapping, [(3, 1), (4, 2)])
    assert result.status == "exact"
    assert result.coverage == 1.0


def test_source_number_map_preserves_child_keys_and_listening_flag():
    mapping = exam_parse.build_source_no_map([
        {"key": "q0", "no": "1", "hint": "听力", "subquestions": [
            {"key": "q0.1", "source_no": "1"}, {"key": "q0.2", "source_no": "2"}]},
        {"key": "q1", "no": "2", "source_no": "3", "hint": "阅读"},
    ])
    assert mapping[1]["key"] == "q0.1"
    assert mapping[2]["is_listening"] is True
    assert mapping[3]["is_listening"] is False


def test_wrong_point_generation_skips_listening_and_unmapped_questions(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        result = exam_wrong.generate_wrong_points_from_scorecard(
            db, 50, 10, 3, {"1": 0, "2": 0, "3": 0},
            {1: {"key": "q0"}, 2: {"key": "q1", "is_listening": True}},
            [{"key": "q0", "full_score": 2, "tags": ["力学"]}], exam_full_score=2,
        )
        assert (result["wrong"], result["skipped"]) == (1, 2)
        row = db.execute("SELECT * FROM student_weak_points WHERE student_id=3").fetchone()
        assert row["tag"] == "力学"
        assert row["wrong_count"] == 1


def test_scorecard_check_requires_course_teacher(client_for):
    assert client_for(2).get("/exam/50/scorecard/check").json["count"] == 0
    assert client_for(6).get("/exam/50/scorecard/check").status_code == 200
    assert client_for(3).get("/exam/50/scorecard/check").status_code == 403


@pytest.mark.audit_regression("AUD-01")
def test_scorecard_check_returns_saved_results(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,score,status) VALUES(50,3,'0','recorded')")
        db.commit()
    response = client_for(2).get("/exam/50/scorecard/check")
    assert response.status_code == 200
    assert response.json["rows"][0]["score"] == "0"


def test_scorecard_upload_rejects_unlisted_extension(client_for):
    response = client_for(2).post("/exam/50/scorecard/upload", data={
        "_csrf": "regression-token", "file": (io.BytesIO(b"not a scorecard"), "scores.html"),
    })
    assert response.json["ok"] is False


@pytest.mark.audit_regression("AUD-01")
def test_csv_upload_reaches_valid_preview(client_for):
    response = client_for(2).post("/exam/50/scorecard/upload", data={
        "_csrf": "regression-token",
        "file": (io.BytesIO("姓名,学号,总分,1\n合成学生甲,0003,2,2\n".encode()), "scores.csv"),
    })
    assert response.status_code == 200
    assert response.json["ok"] is True, response.json


@pytest.mark.audit_regression("AUD-01")
def test_preview_supports_sqlite_rows_and_unicode_filenames(client_for):
    response = client_for(2).post("/exam/50/scorecard/upload", data={
        "_csrf": "regression-token",
        "file": (io.BytesIO("姓名,学号,总分,1\n合成学生甲,0003,2,2\n".encode()), "小分表.csv"),
    })
    assert response.status_code == 200
    assert response.json["ok"] is True, response.json
    assert response.json["structure"]["status"] == "exact"
    assert response.json["exam"]["full_score"] == 2


@pytest.mark.audit_regression("AUD-01")
def test_scorecard_commit_saves_a_matched_students_result(client_for, teaching_app):
    response = client_for(2).post("/exam/50/scorecard/commit", headers={"X-CSRF-Token": "regression-token"}, json={
        "rows": [{"name": "合成学生甲", "student_no": "0003", "total_score": 2, "per_question": {"1": 2}}],
    })
    assert response.json["ok"] is True
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT score FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()[0] == "2"


@pytest.mark.audit_regression("AUD-02")
def test_structure_check_accepts_persisted_json_source_numbers():
    mapping = json.loads(json.dumps({1: {"key": "q0"}}))
    assert exam_import.check_structure_match(mapping, [(3, 1)]).status == "exact"


@pytest.mark.audit_regression("AUD-03")
def test_excel_numeric_cells_are_normalized_before_parsing():
    with mock.patch.object(exam_import, "_read_file", return_value=[
            ["姓名", "学号", "总分", "1"], ["合成学生甲", 1234, 2, 2]]):
        parsed = exam_import.parse_scorecard("synthetic.xlsx")
    assert parsed.rows[0].student_no == "1234"


@pytest.mark.audit_regression("AUD-04")
def test_student_matching_cannot_select_a_teacher_account(teaching_app):
    with teaching_app.app_context():
        result = exam_import.match_or_create_students(a.get_db(), 10, [exam_import.ScoreRow("外班老师")])
    assert result["items"][0]["status"] == "new"


@pytest.mark.audit_regression("AUD-05")
def test_reimporting_same_exam_is_idempotent_for_weak_point_counts(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        for _ in range(2):
            exam_wrong.generate_wrong_points_from_scorecard(
                db, 50, 10, 3, {"1": 0}, {1: {"key": "q0"}},
                [{"key": "q0", "tags": ["力学"], "full_score": 2}], exam_full_score=2,
            )
        assert db.execute("SELECT total_count FROM student_weak_points WHERE student_id=3 AND tag='力学'").fetchone()[0] == 1


def commit(client, rows, **values):
    return client.post("/exam/50/scorecard/commit", headers={"X-CSRF-Token": "regression-token"},
                       json={"rows": rows, **values})


def score_row(name="合成学生甲", student_no="0003", score=1, per=None):
    return {"name": name, "student_no": student_no, "total_score": score,
            "per_question": {} if per is None else per}


def test_real_xlsx_normalizes_numeric_cells_and_preserves_text_ids(tmp_path):
    from openpyxl import Workbook
    workbook = Workbook()
    workbook.active.append(["姓名", "学号", "总分", 1.0])
    workbook.active.append(["合成学生甲", 1234.0, 2.0, 2.0])
    workbook.active.append(["合成学生乙", "0004", 0, 0])
    path = tmp_path / "scores.xlsx"
    workbook.save(path)
    workbook.close()
    parsed = exam_import.parse_scorecard(path)
    assert parsed.question_columns == [(3, 1)]
    assert [row.student_no for row in parsed.rows] == ["1234", "0004"]
    assert parsed.rows[1].total_score == 0


@pytest.mark.parametrize("data", [None, [], {"rows": [{"name": "学生", "total_score": -1}]},
                                  {"rows": [], "columns": {"question_cols": [{"col": 1, "num": "<script>"}]}}])
def test_image_parser_rejects_malformed_model_values_without_throwing(tmp_path, data):
    path = tmp_path / "scores.png"
    path.write_bytes(b"synthetic image")
    with mock.patch.object(a.llm, "chat", return_value=(json.dumps(data), "stop", "")):
        parsed = exam_import.parse_scorecard_image(str(path), "url", "key", "model")
    assert parsed.rows == []
    assert any("无效" in note for note in parsed.notes)


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), "-Infinity", True])
def test_invalid_score_is_rejected_before_any_writes(teaching_app, client_for, value):
    response = commit(client_for(2), [score_row(score=value)])
    assert response.status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_scores").fetchone()[0] == 0


def test_empty_selection_does_not_import_everyone(teaching_app, client_for):
    assert commit(client_for(2), [score_row()], include_rows=[]).status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_scores").fetchone()[0] == 0


@pytest.mark.parametrize("user_id", [1, 2, 6, 999])
def test_forged_student_choice_cannot_target_nonstudent_accounts(teaching_app, client_for, user_id):
    response = commit(client_for(2), [score_row()], match_items=[{
        "row_index": 0, "status": "fuzzy_confirmed", "user_id": user_id,
    }])
    assert response.status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_scores").fetchone()[0] == 0


def test_filtered_fuzzy_choice_keeps_original_row_index(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET display_name='陈一' WHERE id=3")
        db.execute("UPDATE users SET display_name='陈二' WHERE id=4")
        db.commit()
    response = commit(client_for(6), [None, score_row("陈一二", "", 2)], include_rows=[1], match_items=[{
        "row_index": 1, "status": "fuzzy_confirmed", "user_id": 4,
    }])
    assert response.json["written"] == 1
    with teaching_app.app_context():
        rows = a.get_db().execute("SELECT student_id,score FROM exam_scores WHERE exam_id=50").fetchall()
        assert [tuple(row) for row in rows] == [(4, "2")]


def test_ambiguous_students_require_explicit_choice(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET display_name='同名学生' WHERE id IN (3,4)")
        db.commit()
    assert commit(client_for(2), [score_row("同名学生", "")]).status_code == 400


def test_inactive_student_cannot_be_selected_and_usernames_include_disabled_users(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET username='s_9000',display_name='停用学生',student_no='9000',active=0 WHERE id=4")
        parsed = [exam_import.ScoreRow("停用学生", "9000")]
        preview = exam_import.match_or_create_students(db, 10, parsed)
        assert preview["items"][0]["status"] == "new"
        assert preview["items"][0]["created_username"] == "s_9000_1"
        with pytest.raises(exam_import.ScorecardError):
            exam_import.match_or_create_students(db, 10, parsed, commit=True, student_choices={0: 4})


def test_new_password_is_only_returned_after_creation_and_not_logged(teaching_app, client_for, caplog):
    with teaching_app.app_context():
        preview = exam_import.match_or_create_students(a.get_db(), 10, [exam_import.ScoreRow("新报名", "9001")])
    assert preview["items"][0]["created_temp_password"] == ""
    response = commit(client_for(2), [score_row("新报名", "9001")])
    account = response.json["created_accounts"][0]
    assert account["temporary_password"]
    assert account["temporary_password"] not in caplog.text
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT * FROM users WHERE username=?", (account["username"],)).fetchone()
        assert row["role"] == "student" and row["must_change_password"] == 1
        assert check_password_hash(row["password_hash"], account["temporary_password"])
        assert a.get_db().execute("SELECT 1 FROM enrollments WHERE course_id=10 AND student_id=?", (row["id"],)).fetchone()


def test_existing_matched_student_is_enrolled_without_exposing_score_to_peers(teaching_app, client_for):
    response = commit(client_for(6), [score_row("外班学生", "0005", 2)])
    assert response.json["written"] == 1
    assert "小分表导入: 总分 2" in client_for(5).get("/student").text
    assert "小分表导入: 总分 2" not in client_for(3).get("/student").text


def test_import_failure_rolls_back_accounts_scores_and_tag_results(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,score,status) VALUES(50,3,'1','recorded')")
        db.commit()
        before_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    real_generate = exam_wrong.generate_wrong_points_from_scorecard

    def fail_new_student(database, exam_id, course_id, student_id, *args, **kwargs):
        if student_id == 3:
            return real_generate(database, exam_id, course_id, student_id, *args, **kwargs)
        raise RuntimeError("synthetic persistence failure")

    with mock.patch.object(exam_wrong, "generate_wrong_points_from_scorecard", side_effect=fail_new_student):
        response = commit(client_for(2), [score_row(score=0, per={"1": 0}), score_row("新报名", "9001")])
    assert response.status_code == 500
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == before_users
        assert db.execute("SELECT score FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()[0] == "1"
        assert db.execute("SELECT COUNT(*) FROM exam_tag_results").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_weak_points").fetchone()[0] == 0


def test_explicit_skip_mapping_removes_default_question_match(teaching_app, client_for):
    response = commit(client_for(2), [score_row(score=0, per={"1": 0})], question_mapping_overrides={"1": ""})
    assert response.json["written"] == 1
    assert response.json["wrong_points"] == 0
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_tag_results").fetchone()[0] == 0


def test_invalid_question_mapping_does_not_write_scores(client_for):
    response = commit(client_for(2), [score_row()], question_mapping_overrides={"1": "foreign-question"})
    assert response.status_code == 400


def test_import_replacement_and_absence_clear_only_current_exam_contribution(teaching_app, client_for):
    client = client_for(2)
    assert commit(client, [score_row(score=0, per={"1": 0})]).json["ok"] is True
    assert commit(client, [score_row(score=1, per={"1": 1})]).json["ok"] is True
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT wrong_count,partial_count,total_count FROM student_weak_points WHERE student_id=3").fetchone()
        assert tuple(row) == (0, 1, 1)
    absent = {**score_row(score=0, per={"1": 0}), "is_absent": True}
    assert commit(client, [absent]).json["ok"] is True
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM exam_tag_results").fetchone()[0] == 0
        assert db.execute("SELECT score,status FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()["score"] == ""
    assert commit(client, [score_row(score=0, per={"1": 0})]).json["ok"] is True
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT status FROM student_weak_points WHERE student_id=3").fetchone()[0] == "weak"


def test_exam_stats_survive_lecture_recalculation_and_cleanup(teaching_app, client_for):
    metadata = [{"key": "q0", "full_score": 2, "tags": ["力学"]}]
    mapping = {1: {"key": "q0"}}
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO question_tags(lecture_id,question_no,tag) VALUES(20,'1','力学')")
        db.execute("INSERT INTO exams(id,course_id,title) VALUES(53,10,'第二场合成考试')")
        db.executemany("INSERT INTO exam_scores(exam_id,student_id,score,status) VALUES(?,3,'0','recorded')", [(50,), (53,)])
        exam_wrong.generate_wrong_points_from_scorecard(db, 50, 10, 3, {"1": 0}, mapping, metadata)
        exam_wrong.generate_wrong_points_from_scorecard(db, 53, 10, 3, {"1": 0}, mapping, metadata)
        exam_wrong.generate_wrong_points_from_scorecard(db, 50, 10, 3, {"1": 1}, mapping, metadata)
        sub = db.execute("SELECT * FROM submissions WHERE id=30").fetchone()
        a._update_student_weak_points(db, sub)
        row = db.execute("SELECT wrong_count,partial_count,total_count FROM student_weak_points WHERE student_id=3").fetchone()
        assert tuple(row) == (2, 1, 3)
        assert a._weak_point_groups(db, 3)["t:力学"]["total_count"] == 3
        a.deletion.delete_submissions(db, "id=?", (30,))
        row = db.execute("SELECT wrong_count,partial_count,total_count FROM student_weak_points WHERE student_id=3").fetchone()
        assert tuple(row) == (1, 1, 2)
        db.commit()
    response = client_for(6).post("/exam/50/scores", data={
        "_csrf": "regression-token", "score_3": "", "status_3": "absent",
    })
    assert response.status_code == 302
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT wrong_count,total_count FROM student_weak_points WHERE student_id=3").fetchone()
        assert tuple(row) == (1, 1)
    assert client_for(6).post("/exam/53/delete", headers={"X-CSRF-Token": "regression-token"}).status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exam_tag_results").fetchone()[0] == 0
        assert a._weak_point_groups(a.get_db(), 3) == {}


def test_all_correct_exam_does_not_create_weak_points_and_reimport_preserves_student_notes(teaching_app, client_for):
    client = client_for(2)
    assert commit(client, [score_row(score=2, per={"1": 2})]).json["ok"] is True
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM student_weak_points").fetchone()[0] == 0
    assert commit(client, [score_row(score=0, per={"1": 0})]).json["ok"] is True
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE student_weak_points SET status='mastered',student_note='个人复习备注' WHERE student_id=3")
        db.commit()
    assert commit(client, [score_row(score=0, per={"1": 0})]).json["ok"] is True
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT status,student_note,total_count FROM student_weak_points WHERE student_id=3").fetchone()
        assert tuple(row) == ("mastered", "个人复习备注", 1)


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required for rendered JavaScript syntax checks")
def test_rendered_scorecard_scripts_have_valid_javascript(client_for):
    response = client_for(2).get("/exam/50")
    assert response.status_code == 200
    scripts = [body for attributes, body in re.findall(r"<script([^>]*)>(.*?)</script>", response.text, re.S)
               if body.strip() and "application/json" not in attributes]
    result = subprocess.run([shutil.which("node"), "--check"], input="\n".join(scripts),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required for scorecard JavaScript contracts")
def test_browser_payload_requires_fuzzy_confirmation_and_preserves_skip_mapping():
    script = Path(__file__).resolve().parents[1] / "static" / "exam_scorecard.js"
    code = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const context = {window: {}};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const helpers = context.window.GradeLogyScorecard;
const parsed = {filename: 'scores.csv', rows: [{}, {}], match: {items: [
  {row_index: 1, status: 'fuzzy', fuzzy_candidates: [{user_id: 4}]}]}};
assert(helpers.buildCommitPayload(parsed, [], {}, {}).error);
assert(helpers.buildCommitPayload(parsed, [1], {}, {}).error);
const result = helpers.buildCommitPayload(parsed, [1], {1: 4}, {'1': ''});
assert.strictEqual(result.payload.match_items[0].row_index, 1);
assert.strictEqual(result.payload.match_items[0].user_id, 4);
assert.strictEqual(result.payload.question_mapping_overrides['1'], '');
assert.strictEqual(helpers.escapeHtml('<script>"\''), '&lt;script&gt;&quot;&#39;');
"""
    result = subprocess.run([shutil.which("node"), "-e", code, str(script)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
