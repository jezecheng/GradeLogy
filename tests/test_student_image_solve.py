"""Confirmed image-solving flow, signed save draft, and personal notebook access."""

import hashlib
import io
import json
import time

import pytest

import app as a
from utilities import assistant


PNG = b"\x89PNG\r\n\x1a\ntransient-question-image-bytes"


def _analysis():
    return {
        "image_status": "ready", "image_note": "题干和关键条件清晰。",
        "question": "一个物体以 $2\\,\\mathrm{m/s^2}$ 加速，求 3 秒后的速度。",
        "source_no": "第 1 题", "subject": "物理", "subject_confidence": "high",
        "student_work_present": True, "student_work": "$v=at=6$",
        "work_assessment": "partial", "assessment_note": "公式思路正确，漏写单位。",
        "answer": "$6\\,\\mathrm{m/s}$", "solution": "使用 $v=v_0+at$；若初速度为 0，则 $v=6\\,\\mathrm{m/s}$。",
        "difficulty": "基础", "knowledge_tags": ["匀变速直线运动"],
        "method_tags": ["公式代入"], "core_method": "先确认初速度，再代入速度公式。",
        "save_allowed": True,
    }


def _image_request(client, *, confirm="1", data=None, filename="question.png", stream=False,
                   buffered=False):
    fields = {"_csrf": "regression-token", "confirm_ai": confirm,
              "student_prompt": "请解释单位", "subject": ""}
    fields.update(data or {})
    if stream:
        fields["stream"] = "1"
    fields["file"] = (io.BytesIO(PNG), filename)
    return client.post("/student/assistant/image-solve", data=fields,
                       headers={"X-CSRF-Token": "regression-token",
                                 "Accept": "text/event-stream" if stream else "application/json"},
                       content_type="multipart/form-data", buffered=buffered)


def _save_request(client, token, *, image=PNG, confirm="1", filename="question.png"):
    return client.post(
        "/student/assistant/image-solve/save",
        data={"_csrf": "regression-token", "confirm_save": confirm,
              "draft_token": token,
              "file": (io.BytesIO(image), filename)},
        headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
        content_type="multipart/form-data")


def test_image_analysis_requires_explicit_ai_confirmation(client_for, monkeypatch):
    client = client_for(3)
    with monkeypatch.context() as patch:
        called = []
        patch.setattr(a.llm, "resolve_config", lambda *_, **__: {"api_url": "url", "api_key": "key", "model": "model"})
        from utilities import student_image_solver
        patch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: called.append(args))
        response = _image_request(client, confirm="0")

    assert response.status_code == 409
    assert "确认使用 AI" in response.json["error"]
    assert called == []


def test_image_analysis_rate_limit_runs_before_the_model(teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO student_manual_question_attempts(student_id,created_at) "
            "VALUES(3,CURRENT_TIMESTAMP)", [()] * 3)
        db.commit()
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    from utilities import student_image_solver
    called = []
    monkeypatch.setattr(student_image_solver, "analyze_image",
                        lambda *args, **kwargs: called.append(args))

    response = _image_request(client_for(3))

    assert response.status_code == 429
    assert "稍等一分钟" in response.json["error"]
    assert called == []


def test_output_length_error_returns_actionable_non_retryable_422(client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: (
        None, "解答内容超出本次输出长度；无需重新上传图片。请指定小问后再试。"))

    response = _image_request(client_for(3))

    assert response.status_code == 422
    assert response.json["error_code"] == "output_too_long"
    assert response.json["retryable"] is False
    assert "无需重新上传图片" in response.json["error"]


def test_oversized_upload_is_compressed_on_the_server_before_the_model(
        teaching_app, client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "optimize_image", lambda image_bytes, mime_type, **kw: {
        "bytes": b"server-compressed-image", "mime_type": "image/jpeg",
        "original_bytes": len(image_bytes), "stored_bytes": 23,
        "width": 1600, "height": 1200, "optimized": True,
        "elapsed_ms": 12, "error": ""})
    captured = {}

    def fake_analyze(image_bytes, mime_type, **kwargs):
        captured.update(image=image_bytes, mime_type=mime_type)
        return _analysis(), ""

    monkeypatch.setattr(student_image_solver, "analyze_image", fake_analyze)

    response = _image_request(client_for(3))

    assert response.status_code == 200, response.get_data(as_text=True)[:500]
    assert captured == {"image": b"server-compressed-image", "mime_type": "image/jpeg"}
    with teaching_app.app_context():
        claims = a._student_image_solve_serializer().loads(response.json["draft_token"])
    # 保存时仍按学生上传的原图核对，避免压缩后的字节影响错题保存。
    assert claims["image_sha256"] == hashlib.sha256(PNG).hexdigest()
    assert claims["mime_type"] == "image/png"
    with teaching_app.app_context():
        metadata = json.loads(a.get_db().execute(
            "SELECT result_json FROM ai_operations WHERE teacher_id=3 "
            "AND operation_type='student_image_problem_analysis' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0])
    assert metadata["metrics"]["server_optimized"] == 1
    assert metadata["metrics"]["server_optimize_ms"] == 12
    assert metadata["metrics"]["server_stored_bytes"] == 23
    assert metadata["metrics"]["server_original_bytes"] == len(PNG)


def test_image_route_allows_the_dedicated_larger_upload_ceiling(teaching_app):
    with teaching_app.test_request_context(
            "/student/assistant/image-solve", method="POST"):
        a.limit_body_size()
        cap = max(teaching_app.config.get("MAX_UPLOAD_MB", 20),
                  teaching_app.config["STUDENT_IMAGE_SOLVE_MAX_UPLOAD_MB"])
        assert a.request.max_content_length == cap * 1024 * 1024


def test_image_analysis_stream_sends_answer_and_solution_then_signed_draft(
        teaching_app, client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "deepseek-4.1-flash"})
    def fake_stream(*args, **kwargs):
        yield {"type": "transport", "transport": "sse"}
        yield {"type": "thinking"}
        yield {"type": "question_delta", "text": "小车以 6 m/s 匀速行驶。"}
        yield {"type": "answer_delta", "text": "$6\\,\\mathrm{m/s}$"}
        yield {"type": "solution_delta", "text": "先列公式，再代入。"}
        yield {"type": "stream_metrics", "transport": "sse", "upstream_sse_open_ms": 15,
               "first_content_ms": 50, "first_reasoning_ms": 20,
               "reasoning_char_count": 120, "first_answer_delta_ms": 80,
               "first_solution_delta_ms": 90, "public_delta_count": 2}
        yield {"type": "complete", "analysis": _analysis()}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", fake_stream)
    response = _image_request(client_for(3), stream=True,
                              data={"batch_id": "batch-7", "image_id": "q2"})
    assert response.status_code == 200
    assert response.mimetype == "text/event-stream"
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert [event["type"] for event in events] == [
        "status", "status", "thinking", "question_delta", "answer_delta",
        "solution_delta", "complete"]
    assert "连接已建立" in events[1]["message"]
    assert "正在推理" in events[2]["message"]
    assert events[3]["text"] == "小车以 6 m/s 匀速行驶。"
    assert events[4]["text"] == "$6\\,\\mathrm{m/s}$"
    assert events[5]["text"] == "先列公式，再代入。"
    assert events[-1]["draft_token"]
    assert all(event["batch_id"] == "batch-7" and event["image_id"] == "q2"
               for event in events)
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert events[-1]["analysis"]["save_allowed"] is True
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=3"
        ).fetchone()[0] == 0
        claims = a._student_image_solve_serializer().loads(events[-1]["draft_token"])
        assert claims["batch_id"] == "batch-7"
        assert claims["image_id"] == "q2"
        metadata = a.get_db().execute(
            "SELECT result_json FROM ai_operations WHERE teacher_id=3 "
            "AND operation_type='student_image_problem_analysis' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert json.loads(metadata)["stream_metrics"]["transport"] == "sse"
    assert json.loads(metadata)["stream_metrics"]["first_answer_delta_ms"] == 80
    assert json.loads(metadata)["stream_metrics"]["upstream_sse_open_ms"] == 15
    assert "先列公式" not in metadata


def test_image_analysis_stream_forwards_cross_check_status_and_review_config(
        client_for, monkeypatch):
    from utilities import student_image_solver

    captured = {}
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model-a"})
    monkeypatch.setattr(a, "resolve_review", lambda *_, **__: {
        "api_url": "https://dashscope.example/v1", "api_key": "review-key",
        "model": "qwen4-max"})

    def fake_stream(*args, **kwargs):
        captured.update(kwargs)
        yield {"type": "answer_delta", "text": "答案"}
        # 交叉验证进度只转成提示文案，结构化结果仍随 complete 下发。
        yield {"type": "cross_check", "stage": "reviewing",
               "message": "两份答案不一致，正在请终审模型独立复核…"}
        yield {"type": "complete", "analysis": _analysis()}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", fake_stream)
    response = _image_request(client_for(3), stream=True)
    assert response.status_code == 200
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert captured["review_config"]["model"] == "qwen4-max"
    assert captured["cross_check"] is True
    assert any(event["type"] == "status" and "终审模型" in event["message"]
               for event in events)
    assert events[-1]["type"] == "complete"


def test_synthetic_delayed_sse_keeps_connection_open_until_public_answer(client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "synthetic-model"})

    def delayed_stream(*args, **kwargs):
        yield {"type": "thinking"}
        time.sleep(0.04)
        yield {"type": "answer_delta", "text": "合成公开答案"}
        yield {"type": "complete", "analysis": _analysis()}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", delayed_stream)
    response = _image_request(client_for(3), stream=True, buffered=False)
    chunks = iter(response.response)
    first_chunk = next(chunks)
    assert b'"type":"status"' in first_chunk

    started = time.perf_counter()
    answer_chunks = []
    while True:
        chunk = next(chunks)
        answer_chunks.append(chunk)
        if b'"type":"answer_delta"' in chunk:
            break
    delay = time.perf_counter() - started
    response.close()

    assert delay >= 0.03
    assert any("合成公开答案".encode("utf-8") in chunk for chunk in answer_chunks)


def test_image_batch_identifiers_are_validated_before_model_call(client_for, monkeypatch):
    from utilities import student_image_solver

    called = []
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image_stream",
                        lambda *args, **kwargs: called.append(args))

    response = _image_request(client_for(3), stream=True,
                              data={"batch_id": "../other-student", "image_id": "img-1"})

    assert response.status_code == 400
    assert "标识无效" in response.json["error"]
    assert called == []


def test_thinking_mode_override_is_rejected_when_qa_gate_is_off(client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    called = []
    monkeypatch.setattr(student_image_solver, "analyze_image_stream",
                        lambda *args, **kwargs: called.append(kwargs))

    response = _image_request(client_for(3), stream=True,
                              data={"thinking_mode": "low"})

    assert response.status_code == 403
    assert "测试思考模式当前不可用" in response.json["error"]
    assert called == []


@pytest.mark.parametrize("thinking_mode", ["default", "low", "disabled"])
def test_qa_thinking_mode_is_whitelisted_capped_and_reports_safe_usage_without_cot(
        teaching_app, client_for, monkeypatch, thinking_mode):
    from utilities import student_image_solver

    teaching_app.config["STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED"] = True
    teaching_app.config["STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS"] = 8192
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    captured = {}

    def fake_stream(*args, **kwargs):
        captured.update(kwargs)
        kwargs["usage_hook"]({
            "attempt": 1, "request_kind": "chat_completion_stream",
            "stage": "assistant.image_problem_analysis", "status": "success",
            "model": "deepseek-flash", "prompt_tokens": 120,
            "completion_tokens": 50, "reasoning_tokens": 25, "total_tokens": 170,
            "latency_ms": 300,
        })
        yield {"type": "answer_delta", "text": "参考答案"}
        yield {"type": "stream_metrics", "transport": "sse",
               "upstream_sse_open_ms": 80, "first_answer_delta_ms": 100}
        yield {"type": "complete", "analysis": _analysis()}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", fake_stream)
    response = _image_request(client_for(3), stream=True,
                              data={"thinking_mode": thinking_mode})
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]
    complete = events[-1]

    assert response.status_code == 200
    assert captured["thinking_mode"] == thinking_mode
    assert captured["max_tokens"] == 2048
    assert complete["test_thinking_mode"] == thinking_mode
    assert complete["test_usage"]["total_tokens"] == 170
    assert set(complete["test_usage"]) == {
        "model", "prompt_tokens", "completion_tokens", "reasoning_tokens",
        "total_tokens", "latency_ms",
    }
    assert complete["analysis"]["answer"] == _analysis()["answer"]
    assert "reasoning_content" not in json.dumps(complete, ensure_ascii=False)
    with teaching_app.app_context():
        result_json = a.get_db().execute(
            "SELECT result_json FROM ai_operations WHERE operation_type="
            "'student_image_problem_analysis' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    result = json.loads(result_json)
    assert result["stream_metrics"]["test_thinking_mode"] == thinking_mode
    assert result["stream_metrics"]["first_answer_delta_ms"] == 100
    assert "参考答案" not in result_json
    assert "reasoning_content" not in result_json


def test_qa_thinking_mode_refuses_non_sse_without_second_request(
        teaching_app, client_for, monkeypatch):
    from utilities import student_image_solver

    teaching_app.config["STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED"] = True
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    calls = []

    def unsupported_stream(*args, **kwargs):
        calls.append("stream")
        yield {"type": "error", "error": "stream unsupported",
               "error_code": "stream_unsupported", "retryable": False}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", unsupported_stream)
    monkeypatch.setattr(student_image_solver, "analyze_image",
                        lambda *args, **kwargs: calls.append("fallback"))

    response = _image_request(client_for(3), stream=True,
                              data={"thinking_mode": "disabled"})
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert response.status_code == 200
    assert events[-1]["type"] == "error"
    assert "不切换为第二次非流式请求" in events[-1]["error"]
    assert calls == ["stream"]


def test_qa_thinking_mode_error_includes_only_safe_usage_summary(
        teaching_app, client_for, monkeypatch):
    from utilities import student_image_solver

    teaching_app.config["STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED"] = True
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})

    def failing_stream(*_args, **kwargs):
        kwargs["usage_hook"]({
            "attempt": 1, "request_kind": "chat_completion_stream",
            "stage": "assistant.image_problem_analysis", "status": "success",
            "model": "deepseek-flash", "prompt_tokens": 400,
            "completion_tokens": 50, "reasoning_tokens": 20, "total_tokens": 450,
            "latency_ms": 250,
        })
        yield {"type": "error", "error": "synthetic parse failure",
               "error_code": "analysis_invalid", "retryable": True}

    monkeypatch.setattr(student_image_solver, "analyze_image_stream", failing_stream)
    response = _image_request(client_for(3), stream=True,
                              data={"thinking_mode": "disabled"})
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]
    error = events[-1]

    assert error["type"] == "error"
    assert error["test_thinking_mode"] == "disabled"
    assert error["test_usage"]["total_tokens"] == 450
    assert "reasoning_content" not in json.dumps(error, ensure_ascii=False)


def test_student_context_exposes_remaining_image_analysis_quota(teaching_app, client_for):
    client = client_for(3)
    initial = client.get("/student/assistant/context",
                         headers={"X-CSRF-Token": "regression-token"})
    assert initial.status_code == 200
    assert initial.json["image_solve_limit_per_minute"] == 3
    assert initial.json["image_solve_remaining"] == 3

    with teaching_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO student_manual_question_attempts(student_id) VALUES(3)",
            [(), ()])
        db.commit()

    after_attempts = client.get("/student/assistant/context",
                                headers={"X-CSRF-Token": "regression-token"})
    assert after_attempts.json["image_solve_remaining"] == 1


def test_stream_failure_is_sent_as_non_retryable_event_for_output_limit(client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image_stream", lambda *args, **kwargs: iter([
        {"type": "answer_delta", "text": "临时答案"},
        {"type": "error", "error": "解答内容超出本次输出长度，请补充具体问题。",
         "error_code": "output_too_long", "retryable": False},
    ]))

    response = _image_request(client_for(3), stream=True)
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert response.status_code == 200
    assert events[-1]["type"] == "error"
    assert events[-1]["error_code"] == "output_too_long"
    assert events[-1]["retryable"] is False


def test_image_analysis_falls_back_to_nonstream_when_gateway_rejects_sse(client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image_stream", lambda *args, **kwargs: iter([
        {"type": "error", "error": "HTTP 400 stream not supported",
         "error_code": "stream_unsupported", "http_status": 400, "retryable": False},
    ]))
    fallback_calls = []
    monkeypatch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: (
        fallback_calls.append(args) or _analysis(), ""))

    response = _image_request(client_for(3), stream=True)
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert len(fallback_calls) == 1
    assert [event["type"] for event in events] == ["status", "status", "complete"]
    assert events[-1]["stream_fallback"] is True
    assert events[-1]["draft_token"]


def test_json_compatibility_response_explains_why_live_tokens_are_unavailable(
        client_for, monkeypatch):
    from utilities import student_image_solver

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image_stream", lambda *args, **kwargs: iter([
        {"type": "transport", "transport": "json_fallback"},
        {"type": "stream_metrics", "transport": "json_fallback",
         "public_delta_count": 0},
        {"type": "complete", "analysis": _analysis()},
    ]))

    response = _image_request(client_for(3), stream=True)
    events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
              if line.startswith("data: ")]

    assert events[0]["type"] == "status"
    assert "无法逐字显示" in events[1]["message"]
    assert events[-1]["type"] == "complete"


def test_stream_disconnect_marks_operation_failed_instead_of_leaving_it_running(
        teaching_app, client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    response = _image_request(client_for(3), stream=True)
    iterator = iter(response.response)

    first = next(iterator).decode("utf-8")
    assert '"type":"status"' in first
    iterator.close()

    with teaching_app.app_context():
        status = a.get_db().execute(
            "SELECT status FROM ai_operations WHERE teacher_id=3 "
            "AND operation_type='student_image_problem_analysis' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert status == "failed"


def test_long_solution_survives_signed_draft_and_personal_notebook_save(
        teaching_app, client_for, monkeypatch):
    from utilities import student_image_solver

    analysis = _analysis()
    analysis["solution"] = "推导步骤与必要说明。" * 2500
    analysis["subquestions"] = [{
        "label": "（1）", "question": "求最终速度。", "answer": "$6\\,\\mathrm{m/s}$",
        "difficulty": "基础", "knowledge_tags": ["匀变速运动"],
        "method_tags": ["速度公式"], "core_method": "代入速度公式。",
    }]
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    monkeypatch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: (
        analysis, ""))

    client = client_for(3)
    result = _image_request(client)
    assert result.status_code == 200, result.get_data(as_text=True)[:500]
    assert "（1） · 难度参考：1 / 5 星" in result.json["reply"]
    assert "考点：匀变速运动" in result.json["reply"]
    saved = _save_request(client, result.json["draft_token"])
    assert saved.status_code == 200, saved.get_data(as_text=True)[:500]

    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT answer,solution,knowledge_tags_json,method_tags_json "
            "FROM student_manual_wrong_questions WHERE id=?",
            (saved.json["record_id"],)).fetchone()
    assert row[0] == "（1） $6\\,\\mathrm{m/s}$"
    assert analysis["solution"] in row[1]
    assert "难度参考：1 / 5 星" in row[1] and "方法：速度公式" in row[1]
    assert "匀变速运动" in json.loads(row[2])
    assert "速度公式" in json.loads(row[3])


def test_transient_analysis_saves_no_image_or_answer_until_separate_confirmation(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "INSERT INTO users(id,username,password_hash,display_name,role,student_no,active) "
            "VALUES(7,'image_only_student','unused','无课程学生','student','0007',1)")
        db.commit()

    client = client_for(7)
    response_body = json.dumps(_analysis(), ensure_ascii=False)
    captured = {}

    def fake_chat(api_url, api_key, model, content, *, usage_hook=None, **kwargs):
        captured.update(content=content, kwargs=kwargs)
        if usage_hook:
            usage_hook({
                "status": "success", "attempt": 1, "stage": kwargs.get("stage"),
                "prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30,
                "call_key": "image-flow-test", "request_body": PNG,
                "response_body": b"private generated solution",
            })
        return response_body, "stop", ""

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "test-secret", "model": "vision-model"})
    monkeypatch.setattr(a.llm, "chat", fake_chat)
    result = _image_request(client, data={
        "client_original_bytes": "12000000", "client_prepared_bytes": str(len(PNG)),
        "client_optimization_ms": "480", "client_ready_ms": "760",
        "client_source_width": "4032", "client_source_height": "3024",
        "client_prepared_width": "3200", "client_prepared_height": "2400",
    })

    assert result.status_code == 200, result.get_data(as_text=True)
    payload = result.json
    assert payload["ok"] and payload["analysis"]["save_allowed"]
    assert payload["draft_token"] and payload["draft_expires_in"] == 1800
    assert "image_url" in str(captured["content"])

    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 0
        operation = db.execute(
            "SELECT operation_type,result_json,metadata_json FROM ai_operations WHERE teacher_id=7"
        ).fetchone()
        assert operation[0] == "student_image_problem_analysis"
        assert "物理" in operation[1] and "公式代入" not in operation[1]
        metrics = json.loads(operation[1])["metrics"]
        assert metrics == {
            "received_bytes": len(PNG), "original_bytes": 12000000,
            "prepared_bytes": len(PNG), "optimization_ms": 480,
            "ready_ms": 760, "source_width": 4032,
            "source_height": 3024, "prepared_width": 3200,
            "prepared_height": 2400,
            "server_original_bytes": len(PNG), "server_stored_bytes": len(PNG),
            "server_optimize_ms": 0, "server_optimized": 0,
        }
        assert json.loads(operation[2])["image_metrics"] == metrics
        assert "private generated solution" not in operation[1]
        usage = db.execute(
            "SELECT request_path,response_path,request_sha256,response_sha256 "
            "FROM ai_usage_events WHERE operation_id=(SELECT id FROM ai_operations WHERE teacher_id=7)"
        ).fetchone()
        assert tuple(usage) == ("", "", "", "")
        assert list(db.execute(
            "SELECT id FROM student_manual_wrong_questions WHERE student_id=7")) == []
        import os
        assert not os.path.exists(os.path.join(
            a._upload_dir(), "manual_questions", "student_7"))

        unconfirmed = _save_request(client, payload["draft_token"], confirm="0")
        assert unconfirmed.status_code == 409
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 0

    saved = _save_request(client, payload["draft_token"])
    assert saved.status_code == 200, saved.get_data(as_text=True)
    assert saved.json["ok"] and saved.json["already_saved"] is False
    record_id = saved.json["record_id"]

    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute(
            "SELECT course_id,subject,stem,answer,solution,difficulty,knowledge_tags_json,"
            "method_tags_json,core_method,student_work,work_assessment,assessment_note,image_path "
            "FROM student_manual_wrong_questions WHERE id=? AND student_id=7", (record_id,)).fetchone()
        assert row[0] is None and row[1] == "物理"
        assert row[2] == _analysis()["question"] and row[3] == _analysis()["answer"]
        assert row[5] == "1" and json.loads(row[6]) == ["匀变速直线运动"]
        assert json.loads(row[7]) == ["公式代入"] and row[8] == _analysis()["core_method"]
        assert row[9] == _analysis()["student_work"] and row[10] == "partial"
        assert row[11] == _analysis()["assessment_note"]
        assert row[12].startswith("manual_questions/student_7/")
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_question_nodes WHERE question_id=?", (record_id,)
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM student_weak_points WHERE student_id=7"
        ).fetchone()[0] == 0

    repeat = _save_request(client, payload["draft_token"])
    assert repeat.status_code == 200 and repeat.json["already_saved"] is True
    assert repeat.json["record_id"] == record_id
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 1

    file_response = client.get(f"/files/{row[12]}")
    assert file_response.status_code == 200
    assert client_for(3).get(f"/files/{row[12]}").status_code in (403, 404)

    detail = client.get(saved.json["detail_url"])
    assert detail.status_code == 200
    assert "AI 参考答案（未核验）" in detail.text
    assert "作答参考判断（AI 生成，不是教师判定）" in detail.text
    assert 'class="difficulty-stars"' in detail.text and "1 / 5 星" in detail.text
    assert "个人错题本" in detail.text
    notebook_page = client.get("/student/wrong-questions?source=manual")
    assert notebook_page.status_code == 200
    assert f'id="manual-{record_id}"' in notebook_page.text
    assert "AI 难度参考" in notebook_page.text and "公式代入" in notebook_page.text
    assert "wq-difficulty-stars" in notebook_page.text

    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])
    notebook = assistant.my_wrong_questions(7, source="manual")
    assert notebook["summary"]["manual"] == 1
    assert notebook["questions"][0]["course"] == "个人错题本"
    reference = assistant.my_library_question(7, saved.json["detail_url"])
    assert reference["question_id"] == record_id
    assert reference["student_work_assessment"] == "partial"


def test_signed_analysis_cannot_be_changed_replayed_by_another_student_or_saved_with_new_image(
        teaching_app, client_for, monkeypatch):
    client = client_for(3)
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_, **__: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    from utilities import student_image_solver
    monkeypatch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: (_analysis(), ""))
    result = _image_request(client)
    assert result.status_code == 200
    token = result.json["draft_token"]

    tampered = _save_request(client, token + "x")
    assert tampered.status_code == 400
    changed_image = _save_request(client, token, image=PNG + b"changed")
    assert changed_image.status_code == 409
    other_student = _save_request(client_for(4), token)
    assert other_student.status_code == 403
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE image_analysis_id<>''"
        ).fetchone()[0] == 0


def test_history_cross_check_keeps_token_usage_for_each_model_reply():
    """重新打开历史会话时，两路解答与终审的 token 小字不能丢。"""
    block = a._student_assistant_history_cross_check({
        "enabled": True, "agreement": False, "message": "两份答案不一致……",
        "variants": [
            {"label": "解答 A", "answer": "$x=1$", "solution": "解析", "verification": "verified",
             "usage": {"prompt_tokens": 120, "completion_tokens": 50, "total_tokens": 170}},
            {"label": "解答 B", "answer": "$x=3$", "solution": "解析", "verification": "unverified",
             "usage": {"total_tokens": "150"}},
        ],
        "review": {"model": "qwen4-max", "verdict": "adopt_b", "confidence": "high",
                   "final_answer": "$x=3$", "reason": "代入成立。",
                   "usage": {"prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120}},
    })

    assert block["variants"][0]["usage"] == {
        "prompt_tokens": 120, "completion_tokens": 50, "total_tokens": 170}
    # 字符串或 0 都不算有效数字，整条 usage 丢掉，前端就不显示小字
    assert "usage" not in block["variants"][1]
    assert block["review"]["usage"] == {
        "prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120}
