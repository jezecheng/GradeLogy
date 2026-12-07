"""单试卷题库的停留点、手动选题、信心与持久化边界；所有模型调用均为合成数据。"""
import copy
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

import app as a
import db as database
from utilities import system_bank as bank, system_bank_workflow as flow
from utilities.ai_task_queue import AiTaskQueue
from tests.test_system_bank import import_zip, package, question_form, manifest

PDF = b"%PDF-1.4\nsynthetic-source\n%%EOF\n"
METADATA = {"title": "合成单试卷", "subject": "数学", "year": "2026", "exam_type": "模拟考试", "full_score": "100"}


def parsed_questions():
    return [{"key": "q0", "no": "1", "source_no": "1", "stem": "求一元一次方程的解。", "stem_confidence": 95, "needs_image": False},
            {"key": "q1", "no": "2", "source_no": "2", "stem": "已知函数公共条件。", "stem_confidence": 93, "needs_image": False,
             "subquestions": [{"key": "q1.1", "no": "2.1", "source_no": "(1)", "stem": "求函数值。", "stem_confidence": 91, "needs_image": False},
                              {"key": "q1.2", "no": "2.2", "source_no": "(2)", "stem": "讨论单调性。", "stem_confidence": None, "needs_image": False}]}]


def generated(key, score=95):
    return {"key": key, "answer": "AI 参考答案", "solution": "1. 使用条件。\n2. 推导并检查。", "difficulty": 3,
            "difficulty_reason": "需要多步推理", "tags": ["函数分析"], "method": "根据函数关系推导", "method_tags": ["代入计算"],
            "full_score": 5, "scoring_points": [{"point": "完整推导", "score": 5, "keywords": ["函数"]}],
            "grading_rules": {"partial_credit": "部分推导可给分", "common_errors": ["漏条件"], "equivalent_answers": ["等价表达"]},
            "confidence": score, "confidences": {field: score for field in ("answer", "solution", "difficulty", "tags", "method", "scoring")},
            "answer_consistent": True, "issues": []}


@pytest.fixture
def workflow_app(teaching_app, monkeypatch):
    teaching_app.config["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    teaching_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    with teaching_app.app_context():
        a.get_db().execute("UPDATE users SET must_change_password=0 WHERE id=1")
        a.get_db().commit()
    monkeypatch.setattr(a, "_ai_endpoint", lambda uid: ("https://invalid.example/v1", "synthetic-key", "model-test", ""))
    monkeypatch.setattr(a, "_offpeak_block_if_enabled", lambda uid: None)
    monkeypatch.setattr(flow, "pdf_page_count", lambda path: 1)
    return teaching_app


@pytest.fixture
def deferred_queue(workflow_app, monkeypatch):
    class Queue:
        jobs = []
        failure = False

        def __init__(self):
            self.jobs = []

        def submit(self, uid, kind, **kwargs):
            if self.failure:
                return None, "synthetic enqueue failure"
            operation = a._start_ai_operation(uid, kind, kwargs["model"], resource_key=kwargs["resource_key"], status="queued")
            self.jobs.append((operation, kwargs["runner"]))
            return operation, None

        def run(self, index=-1):
            operation, runner = self.jobs[index]
            with workflow_app.app_context():
                db = a.get_db()
                changed = db.execute("UPDATE ai_operations SET status='running' WHERE id=? AND status='queued'", (operation["id"],)).rowcount
                db.commit()
                if changed:
                    runner(db, operation)
            return operation
    queue = Queue()
    monkeypatch.setattr(a, "_ai_task_queue", queue)
    return queue


@pytest.fixture
def fake_deconstruction(monkeypatch):
    fake = mock.Mock(side_effect=lambda *args: (parsed_questions(), [], [], []))
    monkeypatch.setattr(flow, "deconstruct", fake)
    return fake


def upload_pdf(client, route_url, *, payload=PDF, filename="paper.pdf", fields=None):
    return client.post(route_url("system_bank_pdf_import"), data={**METADATA, **(fields or {}), "_csrf": "regression-token",
                       "exam_pdf": (io.BytesIO(payload), filename)})


def state(application):
    with application.app_context():
        db = a.get_db()
        paper = dict(db.execute("SELECT * FROM system_bank_papers ORDER BY id DESC LIMIT 1").fetchone())
        questions = bank.paper_questions(db, paper["id"])["rows"]
        return paper, questions


def finish_deconstruction(application, client, route_url, queue):
    response = upload_pdf(client, route_url)
    assert response.status_code == 302
    queue.run()
    paper, questions = state(application)
    assert paper["workflow_status"] == "review"
    return paper, questions


def request_generation(client, route_url, paper, ids, confirmed="1"):
    return client.post(route_url("system_bank_generate", pid=paper["id"]), data={"_csrf": "regression-token",
                       "version": paper["content_hash"], "review_confirmed": confirmed, "mother_id": [str(qid) for qid in ids]})


def test_native_pdf_stops_after_deconstruction_and_gets_never_generate(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    generate = mock.Mock(side_effect=AssertionError("must not generate before manual action"))
    monkeypatch.setattr(flow, "generate_mother", generate)
    response = upload_pdf(client_for(2), route_url)
    assert response.status_code == 302
    paper, questions = state(workflow_app)
    assert paper["source_type"] == "pdf" and paper["workflow_status"] == "parse_queued" and questions == []
    assert len(deferred_queue.jobs) == 1
    operation = deferred_queue.run()
    paper, questions = state(workflow_app)
    assert operation["finished"] and paper["workflow_status"] == "review" and paper["question_count"] == 2
    for q in questions:
        for part in bank.walk_parts(q["data"]):
            assert part["answer"] == "" and part["tags"] == [] and part["difficulty"] is None
    assert questions[1]["data"]["subquestions"][1]["stem_confidence"] is None
    for _ in range(2):
        assert client_for(6).get(response.location).status_code == 200
        assert client_for(6).get(route_url("system_bank_workflow_status", pid=paper["id"])).json["active"] is False
    assert fake_deconstruction.call_count == 1
    generate.assert_not_called()
    with workflow_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 1
        assert a.get_db().execute("SELECT COUNT(*) FROM ai_operations WHERE operation_type='bank_generate'").fetchone()[0] == 0


def test_actual_deconstruction_discards_any_model_answers_and_does_not_chain_analysis(workflow_app, monkeypatch, tmp_path):
    raw = parsed_questions()
    raw[0].update(answer="must drop", tags=["must drop"], difficulty=5, solution="must drop")
    monkeypatch.setattr(flow.exam_parse, "exam_scope_parse", lambda *args, **kwargs: (raw, ""))
    questions, assets, files, warnings = flow.deconstruct("synthetic.pdf", ("url", "key", "model"), None, str(tmp_path), lambda message: None)
    assert not any(field in questions[0] for field in ("answer", "solution", "tags", "difficulty"))
    assert assets == files == [] and warnings == []
    assert all(part["stem_images"] == [] for q in questions for part in bank.walk_parts(q))


def test_deconstruction_stops_without_auto_attaching_images(workflow_app, deferred_queue, client_for, route_url, monkeypatch):
    pdf = io.BytesIO()
    with Image.new("RGB", (100, 100), "blue") as image:
        image.save(pdf, format="PDF")
    monkeypatch.setattr(flow.exam_parse, "exam_scope_parse", lambda *args, **kwargs: (parsed_questions(), ""))
    generate = mock.Mock(side_effect=AssertionError("figures must not bypass the pause"))
    monkeypatch.setattr(flow, "generate_mother", generate)
    assert upload_pdf(client_for(2), route_url, payload=pdf.getvalue()).status_code == 302
    deferred_queue.run()
    paper, questions = state(workflow_app)
    assert paper["workflow_status"] == "review" and paper["workflow_error"] in (None, "")
    assert questions[0]["data"]["needs_image"] is False
    for question in questions:
        for part in bank.walk_parts(question["data"]):
            assert part["stem_images"] == [] and not part["stem_image_meta"].get("confidence")
    generate.assert_not_called()


@pytest.mark.parametrize("ids,confirmed", [([], "1"), ([1], ""), ([99999], "1")])
def test_manual_confirmation_and_explicit_selection_required(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, ids, confirmed):
    paper, _ = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    before = len(deferred_queue.jobs)
    response = request_generation(client_for(6), route_url, paper, ids, confirmed)
    assert response.status_code == 400
    assert len(deferred_queue.jobs) == before
    assert state(workflow_app)[0]["workflow_status"] == "review"


def test_only_selected_mother_including_all_children_is_generated_and_usage_is_recorded(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    before = copy.deepcopy(questions[0])
    def chat(*args, **kwargs):
        payload = json.loads(args[3][1]["text"])
        assert [leaf["key"] for leaf in payload["leaves"]] == ["q1.1", "q1.2"]
        assert payload["leaves"][0]["ancestors"][0]["stem"] == "已知函数公共条件。"
        kwargs["usage_hook"]({"attempt": 1, "status": "success", "prompt_tokens": 10, "completion_tokens": 2,
                              "total_tokens": 12, "model": "model-test", "stage": kwargs["stage"]})
        return json.dumps({"results": [generated("q1.1"), generated("q1.2")]}), "stop", ""
    spy = mock.Mock(side_effect=chat)
    monkeypatch.setattr(flow.llm, "chat", spy)
    response = request_generation(client_for(6), route_url, paper, [questions[1]["id"]])
    assert response.status_code == 302
    assert state(workflow_app)[0]["workflow_status"] == "generation_queued"
    deferred_queue.run()
    current, after = state(workflow_app)
    assert spy.call_count == 1
    assert current["workflow_status"] == "ready" and current["generation_started"] == 1
    assert after[0] == before and after[1]["id"] == questions[1]["id"]
    assert after[1]["tags"] == ["函数分析"] and after[1]["difficulty"] == 3
    for child in after[1]["data"]["subquestions"]:
        assert child["answer"] == "AI 参考答案" and child["analysis_confidence"] == 95
        assert child["scoring_points"][0]["score"] == 5 and child["method_tags"] == ["代入计算"]
    with workflow_app.app_context():
        db = a.get_db()
        assert "未选母题" in flow.status_data(db, current)["label"]
        assert db.execute("SELECT total_tokens FROM ai_usage_events").fetchone()[0] == 12
        assert db.execute("SELECT teacher_id FROM ai_operations WHERE operation_type='bank_generate'").fetchone()[0] == 6
        assert bank.search_questions(db, tags="函数分析")["rows"][0]["id"] == questions[1]["id"]


@pytest.mark.parametrize("score", [74, None])
def test_low_or_unknown_confidence_is_candidate_until_manually_adopted(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch, score):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    monkeypatch.setattr(flow.llm, "chat", lambda *args, **kwargs: (json.dumps({"results": [generated("q0", score)]}), "stop", ""))
    request_generation(client_for(2), route_url, paper, [questions[0]["id"]])
    deferred_queue.run()
    current, after = state(workflow_app)
    q = after[0]
    assert q["data"]["analysis_status"] == "needs_review" and q["data"]["answer"] == ""
    assert q["data"]["analysis_suggestion"]["answer"] == "AI 参考答案"
    assert q["data"]["analysis_confidence"] == score
    page = client_for(6).get(route_url("system_bank_paper", pid=paper["id"])).get_data(as_text=True)
    assert "AI 候选资料" in page and "模型自评" in page
    response = client_for(6).post(route_url("system_bank_adopt", qid=q["id"]), data={"_csrf": "regression-token", "version": current["content_hash"]})
    assert response.status_code == 302
    adopted = state(workflow_app)[1][0]
    assert adopted["data"]["answer"] == "AI 参考答案" and adopted["data"]["analysis_status"] == "reviewed"
    assert adopted["data"]["analysis_confidence"] == score
    assert adopted["id"] == questions[0]["id"]


def test_teacher_edits_at_pause_do_not_generate_and_are_protected(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    data = question_form(workflow_app, questions[0]["id"], {"q0": {"stem": "人工核对的新题干", "answer": "人工答案", "tags": ["人工标签"]}})
    response = client_for(6).post(route_url("system_bank_question_edit", qid=questions[0]["id"]), data=data)
    assert response.status_code == 302 and len(deferred_queue.jobs) == 1
    paper, edited = state(workflow_app)
    assert edited[0]["data"]["stem_confidence"] is None
    monkeypatch.setattr(flow.llm, "chat", lambda *args, **kwargs: (json.dumps({"results": [generated("q0")]}), "stop", ""))
    request_generation(client_for(2), route_url, paper, [questions[0]["id"]])
    deferred_queue.run()
    current = state(workflow_app)[1][0]
    assert current["data"]["stem"] == "人工核对的新题干"
    assert current["data"]["answer"] == "人工答案" and current["tags"] == ["人工标签"]
    assert current["data"]["solution"]


def test_stale_suggestion_cannot_be_adopted_after_input_edit(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    monkeypatch.setattr(flow.llm, "chat", lambda *args, **kwargs: (json.dumps({"results": [generated("q0", 70)]}), "stop", ""))
    request_generation(client_for(2), route_url, paper, [questions[0]["id"]])
    deferred_queue.run()
    data = question_form(workflow_app, questions[0]["id"], {"q0": {"stem": "修改后题干"}})
    client_for(6).post(route_url("system_bank_question_edit", qid=questions[0]["id"]), data=data)
    current = state(workflow_app)[0]
    response = client_for(6).post(route_url("system_bank_adopt", qid=questions[0]["id"]), data={"_csrf": "regression-token", "version": current["content_hash"]})
    assert response.status_code == 409
    assert state(workflow_app)[1][0]["data"]["answer"] == ""


@pytest.mark.parametrize("shape", ["missing-child", "extra-key", "duplicate-key", "truncated", "invalid-score"])
def test_mother_results_are_atomic_and_invalid_output_never_partially_writes(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch, shape):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    results = [generated("q1.1"), generated("q1.2")]
    finish = "stop"
    if shape == "missing-child": results.pop()
    if shape == "extra-key": results.append(generated("foreign"))
    if shape == "duplicate-key": results.append(generated("q1.1"))
    if shape == "truncated": finish = "length"
    if shape == "invalid-score": results[1]["scoring_points"][0]["score"] = -1
    monkeypatch.setattr(flow.llm, "chat", lambda *args, **kwargs: (json.dumps({"results": results}), finish, ""))
    request_generation(client_for(2), route_url, paper, [questions[1]["id"]])
    deferred_queue.run()
    current, after = state(workflow_app)
    assert current["workflow_status"] == "generation_failed"
    assert after[1]["data"]["analysis_status"] == "failed"
    assert all(child["answer"] == "" and child["tags"] == [] for child in after[1]["data"]["subquestions"])


def test_selected_batch_keeps_successful_mother_when_another_fails(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    def generate(mother, *args):
        if mother["key"] == "q1": raise RuntimeError("synthetic failure")
        return {"q0": flow.normalize_result(generated("q0"))}
    monkeypatch.setattr(flow, "generate_mother", generate)
    request_generation(client_for(6), route_url, paper, [q["id"] for q in questions])
    operation = deferred_queue.run()
    current, after = state(workflow_app)
    assert current["workflow_status"] == "generation_failed" and operation["finished"]
    assert after[0]["data"]["answer"] == "AI 参考答案" and after[1]["data"]["analysis_status"] == "failed"


def test_busy_workflow_blocks_cross_teacher_queueing_and_editing(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    assert request_generation(client_for(2), route_url, paper, [questions[0]["id"]]).status_code == 302
    assert request_generation(client_for(6), route_url, paper, [questions[1]["id"]]).status_code == 409
    assert client_for(6).get(route_url("system_bank_question_edit", qid=questions[0]["id"])).status_code == 409
    assert len(deferred_queue.jobs) == 2


def test_duplicate_pdf_never_requeues_or_reverts_edits(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, _ = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    response = upload_pdf(client_for(6), route_url, fields={"title": "should not replace original"})
    assert response.status_code == 302 and len(deferred_queue.jobs) == 1
    current = state(workflow_app)[0]
    assert current["title"] == paper["title"] and current["imported_by"] == 2


def test_enqueue_failure_releases_reservation_and_preserves_retryable_pdf(workflow_app, deferred_queue, client_for, route_url):
    deferred_queue.failure = True
    response = upload_pdf(client_for(2), route_url)
    assert response.status_code == 400
    paper, questions = state(workflow_app)
    assert paper["workflow_status"] == "parse_failed" and paper["workflow_token"] == "" and questions == []
    assert (Path(workflow_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"] / "exam.pdf").is_file()


def test_restart_marks_interrupted_native_jobs_failed_without_auto_generation(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    upload_pdf(client_for(2), route_url)
    with workflow_app.app_context():
        a.init_db(recover_interrupted=False)
        assert a.get_db().execute("SELECT workflow_status FROM system_bank_papers").fetchone()[0] == "parse_queued"
        a.init_db(recover_interrupted=True)
    paper, _ = state(workflow_app)
    assert paper["workflow_status"] == "parse_failed" and not paper["workflow_token"]
    deferred_queue.run()
    fake_deconstruction.assert_not_called()
    assert len(deferred_queue.jobs) == 1


def test_structure_edit_preserves_existing_ids_and_can_add_missing_question_before_generation(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    with workflow_app.app_context(): raw = flow.structure_data(a.get_db(), paper)
    raw.reverse()
    raw[1]["stem"] = "人工补全的题干"
    raw.append({"key": "extra", "no": "3", "source_no": "3", "stem": "遗漏的题目", "needs_image": False, "stem_images": [], "subquestions": []})
    response = client_for(6).post(route_url("system_bank_structure_edit", pid=paper["id"]), data={"_csrf": "regression-token",
                                 "version": paper["content_hash"], "structure_confirmed": "1", "structure_json": json.dumps(raw)})
    assert response.status_code == 302
    current, after = state(workflow_app)
    assert current["question_count"] == 3 and len(deferred_queue.jobs) == 1
    assert [q["id"] for q in after[:2]] == [questions[1]["id"], questions[0]["id"]]
    assert after[1]["data"]["stem_confidence"] is None


def test_structure_edit_cannot_attach_pdf_or_forge_confidence_or_delete_collected_questions(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    with workflow_app.app_context(): original = flow.structure_data(a.get_db(), paper)
    for change in ({"stem_images": ["exam.pdf"]}, {"stem_confidence": 100}, {"needs_image": "false"}):
        raw = copy.deepcopy(original)
        raw[0].update(change)
        response = client_for(6).post(route_url("system_bank_structure_edit", pid=paper["id"]), data={"_csrf": "regression-token",
                                     "version": paper["content_hash"], "structure_confirmed": "1", "structure_json": json.dumps(raw)})
        assert response.status_code == 400
    with workflow_app.app_context():
        bank.collect_for_review(a.get_db(), 3, [questions[0]["id"]])
        a.get_db().commit()
    response = client_for(6).post(route_url("system_bank_structure_edit", pid=paper["id"]), data={"_csrf": "regression-token",
                                 "version": paper["content_hash"], "structure_confirmed": "1", "structure_json": json.dumps(original[1:])})
    assert response.status_code == 400 and state(workflow_app)[0]["question_count"] == 2


def test_missing_required_figure_blocks_generation_before_model_queue(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    data = question_form(workflow_app, questions[0]["id"], {"q0": {"stem": "如图求解"}})
    data.update(part_0_needs_image_present="1", part_0_needs_image="1")
    assert client_for(2).post(route_url("system_bank_question_edit", qid=questions[0]["id"]), data=data).status_code == 302
    paper, _ = state(workflow_app)
    assert request_generation(client_for(2), route_url, paper, [questions[0]["id"]]).status_code == 400
    assert len(deferred_queue.jobs) == 1


def test_material_zip_is_current_public_data_not_private_original_or_debug(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    monkeypatch.setattr(flow.llm, "chat", lambda *args, **kwargs: (json.dumps({"results": [generated("q0")]}), "stop", ""))
    request_generation(client_for(2), route_url, paper, [questions[0]["id"]])
    deferred_queue.run()
    response = client_for(6).get(route_url("system_bank_material_export", pid=paper["id"]))
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["exam"]["subject"] == "数学" and manifest["exam"]["year"] == 2026
        assert manifest["questions"][0]["answer"] == "AI 参考答案"
        assert bundle.read("exam.pdf") == PDF
        assert not any(name.startswith("ai_") for name in bundle.namelist())
    assert client_for(6).get(route_url("system_bank_file", pid=paper["id"], filename="source.zip")).status_code == 404


@pytest.mark.parametrize("endpoint,method", [("system_bank_pdf_import", "get"), ("system_bank_pdf_import", "post"),
                                          ("system_bank_generate", "post"), ("system_bank_workflow_status", "get"),
                                          ("system_bank_structure_edit", "get"), ("system_bank_material_export", "get")])
def test_native_routes_never_open_to_students_or_anonymous(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, endpoint, method):
    paper, _ = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    url = route_url(endpoint, **({} if endpoint == "system_bank_pdf_import" else {"pid": paper["id"]}))
    student = client_for(3)
    response = getattr(student, method)(url, **({"data": {"_csrf": "regression-token"}} if method == "post" else {}))
    assert response.status_code == 403
    if method == "get": assert workflow_app.test_client().get(url).status_code == 302


def test_invalid_pdf_or_missing_ai_config_never_creates_draft(workflow_app, deferred_queue, client_for, route_url, monkeypatch):
    assert upload_pdf(client_for(2), route_url, payload=b"<html>not pdf</html>").status_code == 400
    assert upload_pdf(client_for(2), route_url, filename="paper.zip").status_code == 400
    monkeypatch.setattr(a, "_ai_endpoint", lambda uid: ("", "", "", "missing configuration"))
    assert upload_pdf(client_for(2), route_url).status_code == 400
    with workflow_app.app_context(): assert a.get_db().execute("SELECT COUNT(*) FROM system_bank_papers").fetchone()[0] == 0
    assert deferred_queue.jobs == []


def test_legacy_zip_only_schema_is_migrated_without_changing_ids_or_reviews(workflow_app, manifest):
    result = import_zip(workflow_app, package(manifest))
    with workflow_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        qid = bank.paper_questions(db, result.paper_id)["rows"][0]["id"]
        bank.collect_for_review(db, 3, [qid])
        db.commit()
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='system_bank_papers'").fetchone()[0]
        lines = [line for line in sql.splitlines() if not re.match(r"\s*(workflow_\w+|generation_started|pdf_pages)\s", line)]
        legacy = "\n".join(lines).replace("system_bank_papers(", "system_bank_legacy_test(")
        legacy = legacy.replace("CHECK(question_count >= 0)", "CHECK(question_count > 0)").replace("CHECK(source_type IN ('zip','pdf'))", "CHECK(source_type='zip')")
        db.execute(legacy)
        columns = [row[1] for row in db.execute("PRAGMA table_info(system_bank_legacy_test)")]
        names = ",".join(columns)
        db.execute(f"INSERT INTO system_bank_legacy_test({names}) SELECT {names} FROM system_bank_papers")
        db.execute("DROP TABLE system_bank_papers")
        db.execute("ALTER TABLE system_bank_legacy_test RENAME TO system_bank_papers")
        db.commit()
        a.init_db()
        a.init_db()
        migrated = bank.get_paper(db, result.paper_id)
        assert migrated["package_sha256"] == paper["package_sha256"] and migrated["workflow_status"] == "ready"
        assert db.execute("SELECT question_id FROM student_bank_question_reviews").fetchone()[0] == qid
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cancelled_queued_job_releases_workflow_and_never_restarts(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    upload_pdf(client_for(2), route_url)
    operation = deferred_queue.jobs[0][0]
    url = route_url("grading_queue_delete", op_id=operation["id"])
    assert client_for(6).post(url, data={"_csrf": "regression-token"}).status_code == 403
    assert client_for(2).post(url, data={"_csrf": "regression-token"}).json["canceled"]
    assert state(workflow_app)[0]["workflow_status"] == "parse_failed"
    deferred_queue.run()
    fake_deconstruction.assert_not_called()
    with workflow_app.app_context():
        assert a.get_db().execute("SELECT status FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0] == "canceled"


def test_cancel_during_ocr_stops_workflow_before_persisting(workflow_app, deferred_queue, client_for, route_url, monkeypatch):
    upload_pdf(client_for(2), route_url)
    operation = deferred_queue.jobs[0][0]
    def parse(*args, **kwargs):
        response = client_for(2).post(route_url("grading_queue_delete", op_id=operation["id"]), data={"_csrf": "regression-token"})
        assert response.status_code == 200
        return parsed_questions(), ""
    monkeypatch.setattr(flow.exam_parse, "exam_scope_parse", parse)
    deferred_queue.run()
    paper, questions = state(workflow_app)
    assert paper["workflow_status"] == "parse_failed" and questions == []


@pytest.mark.parametrize("timing", ["during_model", "after_saved"])
def test_cancel_generation_preserves_completed_mothers_and_never_starts_next(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch, timing):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    def cancel(operation):
        response = client_for(2).post(route_url("grading_queue_delete", op_id=operation["id"]), data={"_csrf": "regression-token"})
        assert response.status_code == 200 and response.json["canceled"]
    def generate(mother, *args):
        if timing == "during_model":
            cancel(deferred_queue.jobs[-1][0])
        return {"q0": flow.normalize_result(generated("q0"))}
    spy = mock.Mock(side_effect=generate)
    monkeypatch.setattr(flow, "generate_mother", spy)
    progress = a._log_ai_progress
    def report(operation, message, *args, **kwargs):
        progress(operation, message, *args, **kwargs)
        if timing == "after_saved" and message.startswith("母题 1："):
            cancel(operation)
    monkeypatch.setattr(a, "_log_ai_progress", report)
    assert request_generation(client_for(2), route_url, paper, [q["id"] for q in questions]).status_code == 302
    operation = deferred_queue.run()
    current, after = state(workflow_app)
    assert spy.call_count == 1 and operation["finished"]
    assert current["workflow_status"] == "generation_failed" and not current["workflow_token"]
    assert after[0]["id"] == questions[0]["id"] and after[1] == questions[1]
    assert after[0]["data"]["answer"] == ("AI 参考答案" if timing == "after_saved" else "")
    with workflow_app.app_context():
        assert a.get_db().execute("SELECT status FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0] == "canceled"


def test_real_queue_does_not_revive_canceled_bank_operation(workflow_app, deferred_queue, client_for, route_url):
    upload_pdf(client_for(2), route_url)
    operation = deferred_queue.jobs[0][0]
    assert client_for(2).post(route_url("grading_queue_delete", op_id=operation["id"]), data={"_csrf": "regression-token"}).json["canceled"]
    queue = AiTaskQueue(get_db=a.get_db, close_db=a.close_db, start_operation=a._start_ai_operation,
                        finish_operation=a._finish_ai_operation, app_context=workflow_app.app_context)
    runner = mock.Mock()
    key = (2, "system_bank|1")
    queue._active.add(key)
    try:
        queue._execute(key, runner, operation)
    finally:
        queue._pool.shutdown(wait=True)
    runner.assert_not_called()
    assert key not in queue._active
    with workflow_app.app_context():
        assert a.get_db().execute("SELECT status FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0] == "canceled"


def test_queue_item_names_native_paper_and_links_to_pause(workflow_app, deferred_queue, client_for, route_url):
    upload_pdf(client_for(2), route_url)
    paper, _ = state(workflow_app)
    queue = client_for(2).get(route_url("grading_queue")).json
    assert queue["jobs"][0]["title"] == METADATA["title"]
    assert queue["jobs"][0]["url"] == route_url("system_bank_paper", pid=paper["id"])


def test_pdf_page_preview_is_authorized_and_does_not_generate(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    output = io.BytesIO()
    with Image.new("RGB", (80, 80), "white") as image:
        image.save(output, format="PDF")
    upload_pdf(client_for(2), route_url, payload=output.getvalue())
    paper, _ = state(workflow_app)
    url = route_url("system_bank_file", pid=paper["id"], filename="exam.pdf")
    assert client_for(6).get(url + "?meta=1").json["pages"] == 1
    assert client_for(6).get(url + "?page=1").data.startswith(b"\xff\xd8")
    assert client_for(3).get(url + "?page=1").status_code == 403
    assert client_for(6).get(url + "?page=0").status_code == 400
    assert len(deferred_queue.jobs) == 1
    fake_deconstruction.assert_not_called()


def test_failed_generation_enqueue_does_not_consume_first_generation_gate(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    deferred_queue.failure = True
    assert request_generation(client_for(2), route_url, paper, [questions[0]["id"]]).status_code == 400
    current, after = state(workflow_app)
    assert current["generation_started"] == 0 and current["workflow_token"] == ""
    assert after == questions


def test_pending_pdf_source_hash_stays_unset_across_nonrecovering_initialization(workflow_app, deferred_queue, client_for, route_url):
    upload_pdf(client_for(2), route_url)
    with workflow_app.app_context():
        a.init_db(recover_interrupted=False)
    paper, _ = state(workflow_app)
    assert paper["source_content_hash"] == "" and paper["workflow_status"] == "parse_queued"


def test_generation_failure_and_parse_failure_do_not_expose_api_secret(workflow_app, deferred_queue, client_for, route_url, monkeypatch):
    monkeypatch.setattr(flow, "deconstruct", mock.Mock(side_effect=RuntimeError("provider failed synthetic-key")))
    upload_pdf(client_for(2), route_url)
    deferred_queue.run()
    paper, _ = state(workflow_app)
    assert "synthetic-key" not in paper["workflow_error"] and "[REDACTED]" in paper["workflow_error"]


def test_unknown_generated_confidence_is_not_fabricated_from_overall_score():
    result = generated("q0")
    result.pop("confidences")
    output = flow.normalize_result(result)
    assert output["confidence"] == 95
    assert all(value is None for value in output["confidences"].values())


def test_structure_round_trip_defaults_optional_image_requirement(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, _ = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    with workflow_app.app_context():
        db = a.get_db()
        raw = flow.structure_data(db, paper)
        raw.append({"key": "extra", "stem": "人工补充的题目"})
        flow.save_structure(db, paper["id"], raw, 2, paper["content_hash"])
        current = bank.get_paper(db, paper["id"])
        exported = flow.structure_data(db, current)
        assert exported[-1]["needs_image"] is False
        flow.save_structure(db, paper["id"], exported, 2, current["content_hash"])
        assert bank.get_paper(db, paper["id"])["question_count"] == 3


def test_unknown_legacy_columns_are_not_discarded_by_migration():
    with sqlite3.connect(":memory:") as con:
        con.execute("CREATE TABLE system_bank_papers(id INTEGER PRIMARY KEY,question_count INTEGER CHECK(question_count>0),"
                    "source_type TEXT CHECK(source_type='zip'),teacher_annotation TEXT)")
        con.execute("INSERT INTO system_bank_papers VALUES(1,1,'zip','preserve user work')")
        with pytest.raises(RuntimeError, match="未知字段"):
            database._migrate_bank_pdf_schema(con)
        assert con.execute("SELECT teacher_annotation FROM system_bank_papers").fetchone()[0] == "preserve user work"


def test_parse_commit_failure_rolls_back_indices_and_new_figures(workflow_app, deferred_queue, client_for, route_url, monkeypatch):
    def deconstruct(pdf, endpoint, usage, staging, progress, check):
        path = Path(staging) / "figure.png"
        with Image.new("RGB", (40, 40), "blue") as image:
            image.save(path)
        import hashlib
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        questions = parsed_questions()
        questions[0]["stem_images"] = ["image_parse_test.png"]
        return questions, [{"name": "image_parse_test.png", "kind": "image", "sha256": digest}], [(str(path), "image_parse_test.png")], []
    monkeypatch.setattr(flow, "deconstruct", deconstruct)
    finish = a._finish_ai_operation
    def fail_success(operation, status, *args, **kwargs):
        if status == "success":
            raise sqlite3.OperationalError("synthetic finish failure before commit")
        return finish(operation, status, *args, **kwargs)
    monkeypatch.setattr(a, "_finish_ai_operation", fail_success)
    upload_pdf(client_for(2), route_url)
    deferred_queue.run()
    paper, questions = state(workflow_app)
    assert paper["workflow_status"] == "parse_failed" and questions == []
    directory = Path(workflow_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
    assert {path.name for path in directory.iterdir()} == {"exam.pdf"}


def _complement(client, route_url, paper, values):
    return client.post(route_url("system_bank_complement", pid=paper["id"]),
                       data={"_csrf": "regression-token", "selected": [str(v) for v in values]})


def _usage_chat(keys_log):
    def chat(*args, **kwargs):
        payload = json.loads(args[3][1]["text"])
        keys = [leaf["key"] for leaf in payload["leaves"]]
        keys_log.append(keys)
        kwargs["usage_hook"]({"attempt": 1, "status": "success", "prompt_tokens": 10, "completion_tokens": 2,
                              "total_tokens": 12, "model": "model-test", "stage": kwargs["stage"]})
        return json.dumps({"results": [generated(key) for key in keys]}), "stop", ""
    return mock.Mock(side_effect=chat)


def test_complement_fills_only_missing_fields_keeps_existing_and_counts_usage(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    data = question_form(workflow_app, questions[0]["id"], {"q0": {"answer": "人工答案", "solution": "人工解析",
                                                                 "tags": ["人工标签"], "difficulty": 4,
                                                                 "method_tags": ["人工方法"]}})
    assert client_for(6).post(route_url("system_bank_question_edit", qid=questions[0]["id"]), data=data).status_code == 302
    paper, questions = state(workflow_app)
    keys_log = []
    monkeypatch.setattr(flow.llm, "chat", _usage_chat(keys_log))
    response = _complement(client_for(2), route_url, paper, [questions[0]["id"], questions[1]["id"]])
    assert response.status_code == 302
    assert state(workflow_app)[0]["workflow_status"] == "complement_queued"
    deferred_queue.run()
    current, after = state(workflow_app)
    assert current["workflow_status"] == "ready" and current["workflow_error"] in (None, "")
    # 只对仍有缺失项的小问调用模型：q0 缺方法论标签，q1 两个小问全空
    assert keys_log == [["q0"], ["q1.1", "q1.2"]]
    # 已有内容一律保留，只补空字段
    assert after[0]["answer"] == "人工答案" and after[0]["tags"] == ["人工标签"]
    assert after[0]["difficulty"] == 4 and after[0]["data"]["method_tags"] == ["代入计算"]
    for child in after[1]["data"]["subquestions"]:
        assert child["answer"] == "AI 参考答案" and child["method_tags"] == ["代入计算"]
        assert child["is_complete"] is True and child["completeness_issues"] == []
    assert after[1]["tags"] == ["函数分析"] and after[1]["data"]["is_complete"] is True
    with workflow_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT total_tokens FROM ai_usage_events").fetchone()[0] >= 12
        assert db.execute("SELECT COUNT(*) FROM ai_operations WHERE operation_type='bank_complement'").fetchone()[0] == 1


def test_complement_part_selection_touches_only_checked_leaf(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    keys_log = []
    monkeypatch.setattr(flow.llm, "chat", _usage_chat(keys_log))
    response = _complement(client_for(2), route_url, paper, [questions[1]["data"]["subquestions"][1]["key"]])
    assert response.status_code == 302
    deferred_queue.run()
    current, after = state(workflow_app)
    assert current["workflow_status"] == "ready"
    first, second = after[1]["data"]["subquestions"]
    assert first["answer"] == "" and first["tags"] == []
    assert second["answer"] == "AI 参考答案" and second["tags"] == ["函数分析"]


@pytest.mark.parametrize("values", [[], ["foreign.key"], ["0"], ["x" * 500]])
def test_complement_rejects_empty_or_foreign_selection(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, values):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    before = len(deferred_queue.jobs)
    response = _complement(client_for(2), route_url, paper, values)
    assert response.status_code == 400
    assert len(deferred_queue.jobs) == before
    assert state(workflow_app)[0]["workflow_status"] == "review"


def test_complement_failure_marks_paper_and_keeps_successful_mother(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url, monkeypatch):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    def generate(mother, *args, **kwargs):
        if mother["key"] == "q1":
            raise RuntimeError("synthetic complement failure")
        return {"q0": flow.normalize_result(generated("q0"))}
    monkeypatch.setattr(flow, "generate_mother", generate)
    response = _complement(client_for(6), route_url, paper, [q["id"] for q in questions])
    assert response.status_code == 302
    operation = deferred_queue.run()
    current, after = state(workflow_app)
    assert current["workflow_status"] == "complement_failed" and operation["finished"]
    assert "部分母题补齐失败" in (current["workflow_error"] or "")
    assert after[0]["answer"] == "AI 参考答案"
    assert after[1]["data"]["analysis_status"] == "failed"
    assert all(child["answer"] == "" for child in after[1]["data"]["subquestions"])


def test_paper_page_offers_complement_checkboxes_for_teacher_and_admin(workflow_app, deferred_queue, fake_deconstruction, client_for, route_url):
    paper, questions = finish_deconstruction(workflow_app, client_for(2), route_url, deferred_queue)
    for role_id in (2, 6):
        page = client_for(role_id).get(route_url("system_bank_paper", pid=paper["id"])).get_data(as_text=True)
        assert "补齐选中项缺失内容" in page
        assert 'id="complement-form"' in page
        assert 'form="complement-form"' in page and f'value="{questions[0]["id"]}"' in page
        assert f'value="{questions[1]["data"]["subquestions"][0]["key"]}"' in page
