"""The workbench is an explicitly gated deconstruct -> enrich -> approve -> publish flow."""
import json
from unittest import mock

import pytest
from PIL import Image

import app as a
from utilities import exam_images, exam_parse, exam_workspace, tags


def _pdf(path):
    Image.new("RGB", (48, 48), "white").save(path, format="PDF")


def test_deconstruction_stops_before_answer_images_tags_and_generation(teaching_app):
    app = teaching_app
    with app.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "英语")
        root = app.config["STORAGE_DIR"]
        _pdf(root + "/workbench-paper.pdf")
        _pdf(root + "/workbench-answer.pdf")
        eid = db.execute(
            "INSERT INTO exams(course_id,title,exam_pdf,answer_pdf,workspace_mode,workspace_stage) "
            "VALUES(?,'英语合成试卷','workbench-paper.pdf','workbench-answer.pdf','split','deconstructing')",
            (course["id"],)).lastrowid
        db.commit()
        operation = a._start_ai_operation(2, "exam_scope", "mock-model", course_id=course["id"],
                                           resource_key=f"exam:{eid}")
        question = [{"key": "q0", "no": "1", "source_no": "1", "stem": "She ___ here since 2020.",
                     "stem_confidence": 99, "needs_image": False, "subquestions": []}]
        with mock.patch.object(exam_parse, "exam_scope_parse", return_value=(question, "")) as deconstruct, \
                mock.patch.object(exam_parse, "exam_answer_extract") as answers, \
                mock.patch.object(exam_images, "locate_question_images") as images, \
                mock.patch.object(a, "_exam_analyze_ready") as analysis:
            a._exam_scope_runner(db, operation, eid, "split", "workbench-paper.pdf",
                                 "workbench-answer.pdf", ("https://offline.example/v1", "synthetic", "mock-model"))
        deconstruct.assert_called_once()
        answers.assert_not_called()
        images.assert_not_called()
        analysis.assert_not_called()
        saved = db.execute("SELECT parse_status,workspace_stage,scope_candidates FROM exams WHERE id=?", (eid,)).fetchone()
        assert (saved["parse_status"], saved["workspace_stage"]) == ("structure_review", "structure_review")
        assert json.loads(saved["scope_candidates"])[0]["stem"] == question[0]["stem"]
        assert db.execute("SELECT status FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0] == "success"


def test_confirmed_reference_answer_is_preserved_and_tags_index_only_at_publication(
        teaching_app, client_for):
    app = teaching_app
    with app.app_context():
        db = a.get_db()
        workspace = exam_workspace.ensure_course(db, 2, "英语")
        _pdf(app.config["STORAGE_DIR"] + "/flow-paper.pdf")
        _pdf(app.config["STORAGE_DIR"] + "/flow-answer.pdf")
        questions = [{"key": "q0", "no": "1", "source_no": "1", "stem": "She ___ here since 2020.",
                      "stem_confidence": 99, "needs_image": False, "subquestions": []}]
        eid = db.execute(
            "INSERT INTO exams(course_id,title,exam_pdf,answer_pdf,workspace_mode,workspace_stage,parse_status,scope_candidates) "
            "VALUES(?,'英语流程试卷','flow-paper.pdf','flow-answer.pdf','split','structure_review','structure_review',?)",
            (workspace["id"], json.dumps(questions, ensure_ascii=False))).lastrowid
        db.commit()
        inserted = []

    def enqueue(actor, kind, *, model, runner, course_id=None, resource_key="", **kwargs):
        with app.app_context():
            operation = a._start_ai_operation(actor, kind, model, course_id=course_id,
                                              resource_key=resource_key, status="queued")
            a.get_db().execute("UPDATE ai_operations SET status='running' WHERE id=?", (operation["id"],))
            a.get_db().commit()
            inserted.append((runner, operation))
            return operation, ""

    client = client_for(2)
    with mock.patch.object(a, "_ai_endpoint", return_value=("https://offline.example/v1", "synthetic", "mock-model", "")), \
            mock.patch.object(app.extensions["ai_task_queue"], "submit", side_effect=enqueue):
        response = client.post(f"/exam-workspace/{eid}/confirm-structure",
                               headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 302 and len(inserted) == 1
    with app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM tags WHERE tag IN ('英语时态','时间状语')").fetchone()[0] == 0
        operation = inserted[0][1]
        operation["usage_hook"] = None

        def answer_extract(*_args, **_kwargs):
            return {"q0": {"answer": "has lived", "answer_confidence": 99}}, ""

        def no_image_matches(_path, _questions, *_args, side="stem", **_kwargs):
            return {"side": side, "candidate_count": 0, "native_image_count": 0,
                    "request_count": 0, "ignored_formula_count": 0, "rejected_count": 0,
                    "warnings": [], "matches": [], "not_needed_keys": ["q0"]}, ""

        def apply_no_images(current, *_args, **_kwargs):
            return {"attached": 0, "pending": 0, "manual_preserved": 0}

        def synthetic_analysis(database, _operation, exam_id, *_args, **_kwargs):
            current = json.loads(database.execute("SELECT scope_candidates FROM exams WHERE id=?", (exam_id,)).fetchone()[0])
            leaf = current[0]
            leaf.update(solution="现在完成时表示持续到现在。", method="用 since 引导的起点判断时态。",
                        difficulty=2, difficulty_reason="结合 since 判断持续状态。",
                        tags=["英语时态"], method_tags=["时间状语"], full_score=1,
                        answer_review={"status": "correct", "verified_answer": "has lived",
                                       "discrepancy": "", "reasoning": "与参考答案一致", "suggestion": ""},
                        analysis_status="done", tag_resolution=[
                            {"raw": "英语时态", "label": "英语时态", "category": "knowledge", "status": "new",
                             "confidence": None, "reason": "标签库无候选", "candidates": []},
                            {"raw": "时间状语", "label": "时间状语", "category": "method", "status": "new",
                             "confidence": None, "reason": "标签库无候选", "candidates": []}])
            database.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
                             (json.dumps(current, ensure_ascii=False), exam_id))
            database.commit()
            return {"done": 1, "needs_review": 0, "failed": 0, "attempted": 1, "waiting": 0, "stale": 0}

        with mock.patch.object(exam_parse, "exam_answer_extract", side_effect=answer_extract), \
                mock.patch.object(exam_images, "locate_question_images", side_effect=no_image_matches), \
                mock.patch.object(exam_images, "apply_image_matches", side_effect=apply_no_images), \
                mock.patch.object(a, "_exam_analyze_ready", side_effect=synthetic_analysis):
            inserted[0][0](a.get_db(), operation)

        exam = a.get_db().execute("SELECT workspace_stage,parse_status,scope_candidates FROM exams WHERE id=?", (eid,)).fetchone()
        node = json.loads(exam["scope_candidates"])[0]
        assert (exam["workspace_stage"], exam["parse_status"]) == ("content_review", "content_review")
        assert node["answer"] == "has lived" and node["answer_source"] == "teacher_reference"
        assert node["tags"] == ["英语时态"] and node["tag_resolution"][0]["status"] == "new"
        assert a.get_db().execute("SELECT COUNT(*) FROM tags WHERE tag IN ('英语时态','时间状语')").fetchone()[0] == 0

    approved = client.post(f"/exam-workspace/{eid}/approve-content",
                           headers={"X-CSRF-Token": "regression-token"})
    assert approved.status_code == 302
    with app.app_context():
        assert a.get_db().execute("SELECT workspace_stage FROM exams WHERE id=?", (eid,)).fetchone()[0] == "ready"
    transferred = client.post(f"/exam-workspace/{eid}/transfer", data={"course_id": 10},
                              headers={"X-CSRF-Token": "regression-token"})
    assert transferred.status_code == 302
    with app.app_context():
        db = a.get_db()
        imported = db.execute("SELECT id FROM exams WHERE course_id=10 AND title='英语流程试卷'").fetchone()
        assert imported
        counts = {row["tag"]: row["ref_count"] for row in db.execute(
            "SELECT tag,ref_count FROM tags WHERE tag IN ('英语时态','时间状语')")}
        assert counts == {"英语时态": 1, "时间状语": 1}
        tags.sync_scope_candidates(db, scope_candidates=json.loads(db.execute(
            "SELECT scope_candidates FROM exams WHERE id=?", (imported["id"],)).fetchone()[0]),
            exam_id=imported["id"], source_label="published", subject="英语")
        assert {row["tag"]: row["ref_count"] for row in db.execute(
            "SELECT tag,ref_count FROM tags WHERE tag IN ('英语时态','时间状语')")} == counts


def test_unconfirmed_structure_signature_cannot_run_enrichment(teaching_app):
    app = teaching_app
    with app.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "英语")
        _pdf(app.config["STORAGE_DIR"] + "/sig-paper.pdf")
        questions = [{"key": "q0", "stem": "合成题干", "subquestions": []}]
        eid = db.execute("INSERT INTO exams(course_id,title,exam_pdf,workspace_stage,scope_candidates) "
                         "VALUES(?,'签名测试','sig-paper.pdf','structure_review',?)",
                         (course["id"], json.dumps(questions))).lastrowid
        db.commit()
        operation = a._start_ai_operation(2, "exam_analysis", "mock-model", course_id=course["id"],
                                          resource_key=f"exam:{eid}")
        with mock.patch.object(exam_parse, "exam_answer_extract") as model:
            a._exam_workspace_enrichment_runner(db, operation, eid, "sig-paper.pdf", "",
                                                ("https://offline.example/v1", "synthetic", "mock-model"))
        model.assert_not_called()
        assert db.execute("SELECT workspace_stage FROM exams WHERE id=?", (eid,)).fetchone()[0] == "structure_review"


def test_workbench_gates_reject_stale_structure_and_content_reviews(teaching_app):
    app = teaching_app
    with app.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "物理")
        initial = [{"key": "q1", "no": "1", "stem": "教师核对后的题干", "subquestions": []}]
        original_scope = json.dumps(initial, ensure_ascii=False)
        eid = db.execute(
            "INSERT INTO exams(course_id,title,exam_pdf,scope_candidates,workspace_stage) "
            "VALUES(?,'并发结构确认','synthetic.pdf',?,'structure_review')",
            (course["id"], original_scope)).lastrowid
        db.commit()
        stale_exam = dict(db.execute("SELECT * FROM exams WHERE id=?", (eid,)).fetchone())
        changed = [{**initial[0], "stem": "另一请求刚刚修改的题干"}]
        db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
                   (json.dumps(changed, ensure_ascii=False), eid))
        db.commit()

        with pytest.raises(exam_workspace.WorkspaceFlowError, match="状态已变化"):
            exam_workspace.confirm_structure_inputs(db, stale_exam, initial, app.config["STORAGE_DIR"])
        after_structure = db.execute(
            "SELECT workspace_stage,structure_confirmed_signature,scope_candidates FROM exams WHERE id=?",
            (eid,)).fetchone()
        assert after_structure["workspace_stage"] == "structure_review"
        assert not after_structure["structure_confirmed_signature"]
        assert json.loads(after_structure["scope_candidates"])[0]["stem"] == "另一请求刚刚修改的题干"

        approved_scope = json.dumps(initial, ensure_ascii=False)
        db.execute("UPDATE exams SET workspace_stage='content_review',scope_candidates=? WHERE id=?",
                   (json.dumps(changed, ensure_ascii=False), eid))
        db.commit()
        with pytest.raises(exam_workspace.WorkspaceFlowError, match="状态已变化"):
            exam_workspace.mark_content_ready(db, eid, approved_scope)
        assert db.execute("SELECT workspace_stage FROM exams WHERE id=?", (eid,)).fetchone()[0] == "content_review"


def test_reference_answer_conflict_blocks_approval_until_teacher_adjudicates(teaching_app, client_for):
    app = teaching_app
    with app.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "物理")
        questions = []
        for key in ("keep", "adopt"):
            questions.append({
                "key": key, "no": key, "stem": "合成计算题", "answer": "教师参考答案",
                "answer_source": "teacher_reference", "answer_review": {
                    "status": "suspicious", "verified_answer": "AI 修订建议",
                    "discrepancy": "与教师参考答案不同", "reasoning": "合成核验", "suggestion": "请核对"},
                "answer_consistent": False, "answer_decision": "", "solution": "解题步骤",
                "method": "建立关系", "difficulty": 2, "difficulty_reason": "一步推理",
                "full_score": 2, "tags": ["力学"], "method_tags": ["信息提取"],
                "analysis_status": "needs_review", "confirmed": True, "subquestions": [],
            })
        exam_ids = []
        for key, question in zip(("keep", "adopt"), questions):
            eid = db.execute(
                "INSERT INTO exams(course_id,title,scope_candidates,workspace_stage) VALUES(?,?,?,'content_review')",
                (course["id"], f"答案裁定-{key}", json.dumps([question], ensure_ascii=False))).lastrowid
            exam_ids.append(eid)
        db.commit()

    client = client_for(2)
    for eid in exam_ids:
        blocked = client.post(f"/exam-workspace/{eid}/approve-content",
                              headers={"X-CSRF-Token": "regression-token"})
        assert blocked.status_code == 302
        with app.app_context():
            assert a.get_db().execute("SELECT workspace_stage FROM exams WHERE id=?", (eid,)).fetchone()[0] == "content_review"

    for eid, decision, expected_answer, expected_source in (
            (exam_ids[0], "keep_reference", "教师参考答案", "teacher_reference"),
            (exam_ids[1], "adopt_suggestion", "AI 修订建议", "ai_revised")):
        updated = client.post(f"/exam/{eid}/scope/edit", json={
            "question_key": "keep" if decision == "keep_reference" else "adopt",
            "field": "answer_decision", "value": decision,
        }, headers={"X-CSRF-Token": "regression-token"})
        assert updated.status_code == 200
        with app.app_context():
            node = json.loads(a.get_db().execute(
                "SELECT scope_candidates FROM exams WHERE id=?", (eid,)).fetchone()[0])[0]
            assert node["answer"] == expected_answer and node["answer_source"] == expected_source
            assert node["answer_decision"] == decision
        if decision == "adopt_suggestion":
            confirmed = client.post(f"/exam/{eid}/scope/edit", json={
                "question_key": "adopt", "field": "confirmed", "value": True,
            }, headers={"X-CSRF-Token": "regression-token"})
            assert confirmed.status_code == 200
        approved = client.post(f"/exam-workspace/{eid}/approve-content",
                               headers={"X-CSRF-Token": "regression-token"})
        assert approved.status_code == 302
        with app.app_context():
            stage = a.get_db().execute("SELECT workspace_stage FROM exams WHERE id=?", (eid,)).fetchone()[0]
        if stage != "ready":
            import re
            flashes = re.findall(r'<div class="flash">(.*?)</div>', client.get(approved.location).text)
            assert stage == "ready", flashes
