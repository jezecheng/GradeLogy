"""Dialog-home route compatibility and urgent student task selection."""

from datetime import datetime, timedelta, timezone
import json
from unittest import mock

import app as a


def test_task_sentinel_prefers_overdue_then_unsubmitted_within_24_hours():
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    overdue = {"title": "逾期作业", "id": 20}
    upcoming = [
        {"title": "已提交作业", "my_subs": 1,
         "deadline_iso": (now + timedelta(hours=1)).isoformat()},
        {"title": "明天作业", "my_subs": 0,
         "deadline_iso": (now + timedelta(hours=23)).isoformat()},
        {"title": "下周作业", "my_subs": 0,
         "deadline_iso": (now + timedelta(hours=25)).isoformat()},
    ]

    assert a._student_assistant_task_sentinel([overdue], upcoming, now)["kind"] == "overdue"
    result = a._student_assistant_task_sentinel([], upcoming, now)
    assert result == {"kind": "upcoming", "task": upcoming[1]}
    assert a._student_assistant_task_sentinel([], [upcoming[2]], now) == {"kind": "none"}


def test_student_dashboard_route_preserves_full_overview(client_for):
    response = client_for(3).get("/student/dashboard")

    assert response.status_code == 200
    assert 'id="student-homework"' in response.get_data(as_text=True)


def test_dialog_home_is_primary_and_legacy_overview_remains_reachable(client_for):
    response = client_for(3).get("/student")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-student-assistant-home' in html
    assert "任务哨兵" in html
    assert 'id="student-homework"' in html
    assert html.count('id="assistant"') == 1
    assert 'id="assistant-panel"' in html
    assert '学习概览' in client_for(3).get("/student/dashboard").get_data(as_text=True)


def test_dialog_home_feature_flag_can_fall_back_to_dashboard(teaching_app, client_for):
    teaching_app.config["STUDENT_DIALOG_HOME_V1"] = False

    response = client_for(3).get("/student")

    assert response.status_code == 200
    assert 'id="student-homework"' in response.get_data(as_text=True)


def test_student_skill_catalog_is_student_only_and_hides_server_metadata(
        teaching_app, client_for):
    student = client_for(3).get("/student/assistant/skills")
    assert student.status_code == 200
    catalog = student.get_json()["skills"]
    assert {skill["id"] for skill in catalog} >= {
        "wrong_question_review", "subject_weakness", "similar_questions",
        "capture_wrong_question", "solve_image_question", "memory_card",
        "homework_tasks", "library_lookup",
    }
    assert all("allowed_tools" not in skill for skill in catalog)
    assert client_for(2).get("/student/assistant/skills").status_code == 403


def test_selected_chat_skill_is_optional_context_and_validates_provided_args(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='物理' WHERE id=10")
        db.commit()
    captured = {}
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})

    def reply(*args, **kwargs):
        captured.update(kwargs)
        return "根据你本人的物理记录，建议先复习当前高频知识点。", [], ""

    monkeypatch.setattr(a.assistant, "reply", reply)
    payload = {
        "messages": [{"role": "user", "content": "请分析我的物理薄弱点"}],
        "skill_id": "subject_weakness", "skill_args": {"subject": "物理"},
    }
    response = client_for(3).post(
        "/assistant/chat", json=payload, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert captured["skill_id"] == "subject_weakness"
    assert captured["skill_args"] == {"subject": "物理"}
    assert captured["skill_is_hint"] is True
    assert "可选意图提示" in captured["skill_prompt"]
    assert "allowed_tools" not in captured

    # An incomplete @ hint must not disable natural-language chat; the model can
    # ask which subject the student means rather than rejecting the request.
    incomplete = dict(payload, messages=[{
        "role": "user", "content": "我最近总是做错，能帮我分析一下吗？"}], skill_args={})
    followup = client_for(3).post(
        "/assistant/chat", json=incomplete, headers={"X-CSRF-Token": "regression-token"})
    assert followup.status_code == 200, followup.get_data(as_text=True)
    assert captured["skill_is_hint"] is True
    assert captured["skill_args"] == {}

    bad_args = dict(payload, skill_args={"subject": "未选课程的学科"})
    with mock.patch.object(a.assistant, "reply") as never_reply:
        rejected = client_for(3).post(
            "/assistant/chat", json=bad_args, headers={"X-CSRF-Token": "regression-token"})
    assert rejected.status_code == 400
    assert "subject" in rejected.get_json()["field_errors"]
    never_reply.assert_not_called()


def test_workflow_skill_is_rejected_by_chat_and_teacher_cannot_select_student_skill(
        client_for, monkeypatch):
    payload = {
        "messages": [{"role": "user", "content": "帮我整理成记忆卡"}],
        "skill_id": "memory_card", "skill_args": {},
    }
    response = client_for(3).post(
        "/assistant/chat", json=payload, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 409
    assert "专用确认流程" in response.get_json()["error"]
    image_skill = client_for(3).post(
        "/assistant/chat",
        json={"messages": payload["messages"], "skill_id": "capture_wrong_question"},
        headers={"X-CSRF-Token": "regression-token"})
    assert image_skill.status_code == 409
    solve_skill = client_for(3).post(
        "/assistant/chat",
        json={"messages": payload["messages"], "skill_id": "solve_image_question"},
        headers={"X-CSRF-Token": "regression-token"})
    assert solve_skill.status_code == 409

    with mock.patch.object(a.assistant, "reply") as never_reply:
        denied = client_for(2).post(
            "/assistant/chat", json=payload, headers={"X-CSRF-Token": "regression-token"})
    assert denied.status_code == 403
    never_reply.assert_not_called()

    student = client_for(3)
    invalid_skill = student.post(
        "/assistant/chat",
        json={"messages": payload["messages"], "skill_id": "student_admin_tools"},
        headers={"X-CSRF-Token": "regression-token"})
    assert invalid_skill.status_code == 400
    assert "skill_id" in invalid_skill.get_json()["field_errors"]
    args_without_skill = student.post(
        "/assistant/chat", json={"messages": payload["messages"], "skill_args": {}},
        headers={"X-CSRF-Token": "regression-token"})
    assert args_without_skill.status_code == 400


def test_assistant_reply_hides_and_blocks_tools_outside_selected_skill(monkeypatch):
    payloads = []
    tool_calls = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        payloads.append(payload)
        if len(payloads) == 1:
            return ({"content": "", "tool_calls": [{
                "id": "untrusted-call",
                "function": {"name": "get_bank_question", "arguments": "{}"},
            }]}, "tool_calls", "")
        return ({"content": "我会使用限定技能的数据。"}, "stop", "")

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    monkeypatch.setattr(a.assistant, "call_tool", lambda *args, **kwargs: tool_calls.append(args))
    reply, trace, error = a.assistant.reply(
        [{"role": "user", "content": "分析我的物理薄弱点"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="subject_weakness", skill_args={"subject": "物理"},
        allowed_tools=("my_weak_points",), skill_prompt="只分析本人薄弱点。")

    exposed = {item["function"]["name"] for item in payloads[0]["tools"]}
    assert exposed == {"my_weak_points"}
    assert not tool_calls
    assert trace[0]["tool"] == "get_bank_question"
    assert "不允许调用" in trace[0]["result"]
    assert reply == "我会使用限定技能的数据。"
    assert error == ""


def test_assistant_reply_treats_chat_skill_as_hint_not_tool_allowlist(monkeypatch):
    payloads = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        payloads.append(payload)
        return ({"content": "可以先说说你想分析哪一科。"}, "stop", "")

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    reply, _trace, error = a.assistant.reply(
        [{"role": "user", "content": "我最近總是做錯，幫我分析一下"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="subject_weakness", skill_args={},
        skill_is_hint=True, skill_prompt="此方向仅作为可选提示。")

    exposed = {item["function"]["name"] for item in payloads[0]["tools"]}
    assert exposed == {tool["name"] for tool in a.assistant.tools_for_role("student")}
    assert "本轮意图提示" in payloads[0]["messages"][1]["content"]
    assert reply == "可以先说说你想分析哪一科。"
    assert error == ""


def test_assistant_reply_stream_executes_tools_and_yields_only_public_answer_text(monkeypatch):
    provider_payloads = []
    tool_calls = []

    def chat_completion_stream(api_url, api_key, payload, **kwargs):
        provider_payloads.append(payload)
        if len(provider_payloads) == 1:
            yield {"type": "done", "finish_reason": "tool_calls", "message": {
                "content": "", "tool_calls": [{"id": "weak-points", "type": "function",
                    "function": {"name": "my_weak_points", "arguments": '{"subject":"物理"}'}}]}}
        else:
            yield {"type": "delta", "content": "物理薄弱点主要集中在函数图像。"}
            yield {"type": "done", "finish_reason": "stop", "message": {
                "content": "物理薄弱点主要集中在函数图像。", "tool_calls": []}}

    monkeypatch.setattr(a.assistant.llm, "chat_completion_stream", chat_completion_stream)
    monkeypatch.setattr(a.assistant, "call_tool", lambda name, args, user_id, role: (
        tool_calls.append((name, args, user_id, role)) or '{"weak_points":[]}'))
    events = list(a.assistant.reply_stream(
        [{"role": "user", "content": "分析我的物理薄弱点"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="subject_weakness", skill_args={"subject": "物理"},
        skill_is_hint=True))

    assert [event["type"] for event in events] == [
        "tool_start", "tool_done", "delta", "result"]
    assert events[-1]["reply"] == "物理薄弱点主要集中在函数图像。"
    assert events[-1]["error"] == ""
    assert tool_calls[0][0] == "my_weak_points"
    assert provider_payloads[0]["tools"]
    assert any("非强制模式" in message["content"] or "不是强制模式" in message["content"]
               for message in provider_payloads[0]["messages"] if message["role"] == "system")


def test_assistant_reply_stream_propagates_close_and_marks_truncated_output(monkeypatch):
    closed = []

    def chat_completion_stream(*_args, **_kwargs):
        try:
            yield {"type": "delta", "content": "部分正文"}
            yield {"type": "done", "finish_reason": "length", "message": {
                "content": "部分正文", "tool_calls": []}}
        finally:
            closed.append(True)

    monkeypatch.setattr(a.assistant.llm, "chat_completion_stream", chat_completion_stream)
    arguments = (
        [{"role": "user", "content": "请解释二次函数配方法的步骤"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3,
    )
    stream = a.assistant.reply_stream(*arguments, role="student")
    assert next(stream) == {"type": "delta", "text": "部分正文"}
    stream.close()
    assert closed == [True]

    events = list(a.assistant.reply_stream(*arguments, role="student"))
    assert events[-1]["type"] == "result"
    # 触顶但已有正文时不再丢弃整段回答，改为保留并标注可继续。
    assert events[-1]["error"] == ""
    assert events[-1]["reply"].startswith("部分正文")
    assert "继续" in events[-1]["reply"]


def test_assistant_reply_stream_reports_truncation_without_any_content(monkeypatch):
    def chat_completion_stream(*_args, **_kwargs):
        yield {"type": "done", "finish_reason": "length", "message": {
            "content": "", "tool_calls": []}}

    monkeypatch.setattr(a.assistant.llm, "chat_completion_stream", chat_completion_stream)
    events = list(a.assistant.reply_stream(
        [{"role": "user", "content": "请解释二次函数配方法的步骤"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student"))
    assert events[-1]["error_code"] == "output_too_long"
    assert events[-1]["retryable"] is False


def test_assistant_reply_stream_falls_back_only_on_explicit_unsupported_stream(monkeypatch):
    fallback_calls = []

    def chat_completion_stream(*_args, **_kwargs):
        yield {"type": "error", "error_code": "stream_unsupported",
               "error": "gateway rejected stream", "retryable": False}

    def chat_completion(*_args, **_kwargs):
        fallback_calls.append(True)
        return {"content": "已完成兼容回答。"}, "stop", ""

    monkeypatch.setattr(a.assistant.llm, "chat_completion_stream", chat_completion_stream)
    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    events = list(a.assistant.reply_stream(
        [{"role": "user", "content": "请解释二次函数配方法的步骤"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student"))

    assert [event["type"] for event in events] == ["transport", "delta", "result"]
    assert fallback_calls == [True]
    assert events[-1]["reply"] == "已完成兼容回答。"
    assert events[-1]["error"] == ""


def test_student_assistant_chat_stream_route_emits_sse_completion(
        client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})

    def reply_stream(*args, **kwargs):
        assert kwargs["role"] == "student"
        yield {"type": "delta", "text": "先把一次项系数的一半平方。"}
        yield {"type": "result", "reply": "先把一次项系数的一半平方。", "trace": [], "error": ""}

    monkeypatch.setattr(a.assistant, "reply_stream", reply_stream)
    response = client_for(3).post(
        "/assistant/chat",
        json={"stream": True, "messages": [{"role": "user", "content": "请解释二次函数配方法的步骤"}]},
        headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    assert response.mimetype == "text/event-stream"
    events = [json.loads(block.removeprefix("data: "))
              for block in response.get_data(as_text=True).strip().split("\n\n")]
    assert [event["type"] for event in events] == ["status", "delta", "complete"]
    assert all(event["version"] == 1 for event in events)
    assert len({event["request_id"] for event in events}) == 1
    assert [event["sequence"] for event in events] == [1, 2, 3]
    assert events[1]["text"] == "先把一次项系数的一半平方。"
    assert events[-1]["reply"] == "先把一次项系数的一半平方。"


def test_student_assistant_chat_stream_disconnect_closes_reply_generator(client_for, monkeypatch):
    closed = []
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})

    def reply_stream(*_args, **_kwargs):
        try:
            yield {"type": "delta", "text": "尚未结束的公开步骤"}
            yield {"type": "result", "reply": "尚未结束的公开步骤", "trace": [], "error": ""}
        finally:
            closed.append(True)

    monkeypatch.setattr(a.assistant, "reply_stream", reply_stream)
    response = client_for(3).post(
        "/assistant/chat", buffered=False,
        json={"stream": True, "messages": [{"role": "user", "content": "请解释二次函数配方法的步骤"}]},
        headers={"X-CSRF-Token": "regression-token"})
    iterator = iter(response.response)
    next(iterator)  # initial status
    next(iterator)  # public text delta
    response.close()

    assert closed == [True]


def test_assistant_reply_forces_validated_skill_args_on_tool_calls(monkeypatch):
    calls = []
    attempts = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return ({"content": "", "tool_calls": [{
                "id": "weak-points",
                "function": {"name": "my_weak_points", "arguments": '{"subject":"化学"}'},
            }]}, "tool_calls", "")
        return ({"content": "以下是你的物理薄弱点。"}, "stop", "")

    def call_tool(name, args, user_id, role):
        calls.append((name, args, user_id, role))
        return '{"subject":"物理","weak_points":[]}'

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    monkeypatch.setattr(a.assistant, "call_tool", call_tool)
    reply, _trace, error = a.assistant.reply(
        [{"role": "user", "content": "分析我的薄弱点"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="subject_weakness", skill_args={"subject": "物理"},
        allowed_tools=("my_weak_points",))

    assert calls[0][1]["subject"] == "物理"
    assert reply == "以下是你的物理薄弱点。"
    assert error == ""


def test_library_lookup_skill_cannot_read_an_unselected_candidate(monkeypatch):
    calls = []
    attempts = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return ({"content": "", "tool_calls": [{
                "id": "unselected",
                "function": {"name": "my_library_question",
                             "arguments": '{"question_url":"/student/wrong-question/manual/88"}'},
            }]}, "tool_calls", "")
        return ({"content": "请先从候选列表中选择一道题。"}, "stop", "")

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    monkeypatch.setattr(a.assistant, "call_tool", lambda *args, **kwargs: calls.append(args))
    reply, trace, error = a.assistant.reply(
        [{"role": "user", "content": "请按物理学科查询这类题目的候选"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="library_lookup", skill_args={"query": "普陀 物理 节能灯"},
        allowed_tools=("search_my_library_questions", "my_library_question"),
        skill_prompt="先检索本人可见候选；多候选必须先由学生选择。")

    assert calls == []
    rejected = next(step for step in trace if step["tool"] == "my_library_question")
    assert "先让学生" in rejected["result"]
    assert reply == "请先搜索本人可见的候选题，再选择要读取的题目。"
    assert error == ""


def test_library_lookup_skill_requires_choice_between_multiple_results(monkeypatch):
    calls = []
    attempts = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return ({"content": "", "tool_calls": [{
                "id": "search",
                "function": {"name": "search_my_library_questions",
                             "arguments": '{"query":"物理节能灯"}'},
            }]}, "tool_calls", "")
        if len(attempts) == 2:
            return ({"content": "", "tool_calls": [{
                "id": "read-first",
                "function": {"name": "my_library_question",
                             "arguments": '{"question_url":"/student/bank/questions/first"}'},
            }]}, "tool_calls", "")
        return ({"content": "我已经打开第一题。"}, "stop", "")

    def call_tool(name, args, user_id, role):
        calls.append((name, args))
        return ('{"questions":[{"material":"物理一模","no":"1",'
                '"url":"/student/bank/questions/first"},'
                '{"material":"物理二模","no":"2",'
                '"url":"/student/bank/questions/second"}]}')

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    monkeypatch.setattr(a.assistant, "call_tool", call_tool)
    reply, trace, error = a.assistant.reply(
        [{"role": "user", "content": "请搜索物理节能灯题"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="library_lookup", skill_args={"query": "物理节能灯"},
        allowed_tools=("search_my_library_questions", "my_library_question"))

    assert [call[0] for call in calls] == ["search_my_library_questions"]
    rejected = next(step for step in trace if step["tool"] == "my_library_question")
    assert "明确选择一道题" in rejected["result"]
    assert "明确选择一题" in reply
    assert error == ""


def test_similar_questions_skill_overrides_model_question_url_with_selected_context(monkeypatch):
    calls = []
    attempts = []

    def chat_completion(api_url, api_key, payload, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return ({"content": "", "tool_calls": [{
                "id": "selected-context",
                "function": {"name": "my_library_question",
                             "arguments": '{"question_url":"/student/bank/questions/999"}'},
            }]}, "tool_calls", "")
        return ({"content": "已基于你选中的题目查找相似题。"}, "stop", "")

    def call_tool(name, args, user_id, role):
        calls.append((name, args, user_id, role))
        return '{"question_id":1,"url":"/student/wrong-question/manual/88"}'

    monkeypatch.setattr(a.assistant.llm, "chat_completion", chat_completion)
    monkeypatch.setattr(a.assistant, "call_tool", call_tool)
    reply, trace, error = a.assistant.reply(
        [{"role": "user", "content": "找相似题"}],
        {"api_url": "https://offline.example/v1", "api_key": "key", "model": "test-model"},
        3, role="student", skill_id="similar_questions", skill_args={},
        allowed_tools=("my_library_question", "my_similar_questions"),
        student_context=[{"url": "/student/wrong-question/manual/88"}])

    assert calls[0][0] == "my_library_question"
    assert calls[0][1]["question_url"] == "/student/wrong-question/manual/88"
    assert trace[0]["args"]["question_url"] == "/student/wrong-question/manual/88"
    assert reply == "已基于你选中的题目查找相似题。"
    assert error == ""


def _image_draft_token(teaching_app, client, student_id=3):
    # 先跑一次页面请求，让测试客户端拿到服务端会话 sid，再生成与之一致的草稿。
    client.get("/student")
    with client.session_transaction() as session:
        sid = session.get("sid")
    analysis = {
        "image_status": "ready", "image_note": "题干清晰。",
        "question": "一个物体以 2 m/s² 加速，求 3 秒后的速度。",
        "source_no": "第 1 题", "subject": "物理", "subject_confidence": "high",
        "student_work_present": False, "student_work": "",
        "work_assessment": "not_shown", "assessment_note": "",
        "answer": "$6\\,\\mathrm{m/s}$", "solution": "使用 $v=v_0+at$，初速度为 0 时 $v=6\\,\\mathrm{m/s}$。",
        "difficulty": "基础", "knowledge_tags": ["匀变速直线运动"],
        "method_tags": ["公式代入"], "core_method": "先确认初速度，再代入速度公式。",
        "save_allowed": True,
    }
    with teaching_app.app_context():
        return a._student_image_solve_serializer().dumps({
            "version": 1, "student_id": student_id, "session_id": sid,
            "analysis_id": "a" * 32, "image_sha256": "b" * 64,
            "mime_type": "image/png", "analysis": analysis,
        })


def test_student_chat_revises_and_saves_active_image_draft(
        teaching_app, client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})
    client = client_for(3)
    token = _image_draft_token(teaching_app, client)
    captured = {}

    def reply_stream(*_args, **kwargs):
        captured.update(kwargs)
        revise = json.loads(kwargs["image_action"](
            "revise_current_image_question",
            {"answer": "$7\\,\\mathrm{m/s}$", "difficulty": "中等",
             "knowledge_tags": ["匀变速直线运动", "速度"]}))
        assert revise["ok"] is True
        assert "未重新核验" in revise["message"]
        saved = json.loads(kwargs["image_action"]("save_current_image_question", {}))
        assert saved["ok"] is True
        yield {"type": "delta", "text": "已按你的意见修订。"}
        yield {"type": "result", "reply": "已按你的意见修订。", "error": "",
               "trace": [
                   {"tool": "revise_current_image_question",
                    "result": json.dumps(revise, ensure_ascii=False)},
                   {"tool": "save_current_image_question",
                    "result": json.dumps(saved, ensure_ascii=False)},
               ]}

    monkeypatch.setattr(a.assistant, "reply_stream", reply_stream)
    response = client.post(
        "/assistant/chat",
        json={"stream": True, "draft_token": token,
              "messages": [{"role": "user",
                            "content": "答案应该是 7 m/s，难度也高估了，帮我加入错题本"}]},
        headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    events = [json.loads(block.removeprefix("data: "))
              for block in response.get_data(as_text=True).strip().split("\n\n")]
    complete = events[-1]
    # 服务端把题图草稿作为讨论上下文交给模型
    assert captured["image_context"]["answer"] == "$6\\,\\mathrm{m/s}$"
    assert captured["image_context"]["save_allowed"] is True
    assert captured["image_context"]["revision_count"] == 0
    payload = complete["image_solve"]
    assert payload["action"] == "save"
    assert payload["draft_token"] != token
    assert payload["analysis"]["answer"] == "$7\\,\\mathrm{m/s}$"
    assert payload["analysis"]["difficulty"] == "中等"
    assert payload["analysis"]["knowledge_tags"] == ["匀变速直线运动", "速度"]
    # 答案被对话修订后，题卡保留「AI 修订·未核验」标记，保存前由学生确认
    assert payload["analysis"]["revision"] == {
        "count": 1, "fields": ["answer", "difficulty", "knowledge_tags"]}
    assert payload["analysis"]["verification"] == "unverified"
    assert "未重新自检" in payload["analysis"]["self_check"]["issues"][0]
    with teaching_app.app_context():
        claims = a._student_image_solve_serializer().loads(payload["draft_token"])
    assert claims["analysis"]["answer"] == "$7\\,\\mathrm{m/s}$"


def test_student_chat_records_own_wrong_work_and_clears_difficulty(
        teaching_app, client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})
    client = client_for(3)
    token = _image_draft_token(teaching_app, client)
    captured = {}

    def reply_stream(*_args, **kwargs):
        captured.update(kwargs)
        revise = json.loads(kwargs["image_action"](
            "revise_current_image_question",
            {"student_work": "我算成 4 m/s，忘了初速度是 0。",
             "work_assessment": "incorrect",
             "assessment_note": "把 $v=v_0+at$ 的初速度项漏掉了。",
             "difficulty": "无法判断"}))
        assert revise["ok"] is True
        yield {"type": "result", "reply": "我看到你的错误出在初速度。", "error": "",
               "trace": [{"tool": "revise_current_image_question",
                          "result": json.dumps(revise, ensure_ascii=False)}]}

    monkeypatch.setattr(a.assistant, "reply_stream", reply_stream)
    response = client.post(
        "/assistant/chat",
        json={"stream": True, "draft_token": token,
              "messages": [{"role": "user", "content": "我原来算成 4 m/s，你看看错在哪"}]},
        headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    events = [json.loads(block.removeprefix("data: "))
              for block in response.get_data(as_text=True).strip().split("\n\n")]
    analysis = events[-1]["image_solve"]["analysis"]
    # 学生自述作答被记录，难度可以按学生意见改回「无法判断」
    assert analysis["student_work"] == "我算成 4 m/s，忘了初速度是 0。"
    assert analysis["student_work_present"] is True
    assert analysis["work_assessment"] == "incorrect"
    assert analysis["difficulty"] == "无法判断"
    # 只改学生作答与难度、不动答案时，不额外给题卡加未核验标记
    assert analysis["revision"] == {
        "count": 1, "fields": ["student_work", "assessment_note",
                               "work_assessment", "difficulty"]}
    assert "self_check" not in analysis
    assert captured["image_context"]["question"].startswith("一个物体")


def test_student_chat_ignores_unusable_image_draft_token(client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})
    captured = {}

    def reply_stream(*_args, **kwargs):
        captured.update(kwargs)
        yield {"type": "result", "reply": "可以继续讨论这道题。", "trace": [], "error": ""}

    monkeypatch.setattr(a.assistant, "reply_stream", reply_stream)
    response = client_for(3).post(
        "/assistant/chat",
        json={"stream": True, "draft_token": "broken-token",
              "messages": [{"role": "user", "content": "这道题还能怎么想"}]},
        headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    assert captured.get("image_action") is None
    assert captured.get("image_context") is None


def test_image_draft_tools_are_chat_only_and_need_an_active_draft():
    names = {tool["name"] for tool in a.assistant.STUDENT_TOOLS}
    assert {"revise_current_image_question", "save_current_image_question"} <= names
    mcp_names = {tool["name"] for tool in a.assistant.tools_for_role("student", "mcp")}
    assert not ({"revise_current_image_question",
                 "save_current_image_question"} & mcp_names)
    result = json.loads(a.assistant.call_tool("save_current_image_question", {}, 3, role="student"))
    assert "题图" in result["error"]
