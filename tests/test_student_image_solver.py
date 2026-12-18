"""Validation and prompt contracts for transient multimodal image solving."""

import io
import json

from utilities import student_image_solver as solver


def test_image_mime_uses_only_supported_filename_extensions():
    assert solver.image_mime_type("question.PNG") == "image/png"
    assert solver.image_mime_type("nested\\题目.jpeg") == "image/jpeg"
    assert solver.image_mime_type("question.pdf") is None
    assert solver.image_mime_type("question.png.exe") is None


def test_analyzer_sends_one_image_and_normalizes_reference_fields(monkeypatch):
    captured = {}
    response = {
        "image_status": "ready", "image_note": "题干和图示完整。",
        "question": "如图，求电阻 $R$。", "source_no": "第 2 题",
        "subject": "道德与法治", "subject_confidence": "high",
        "student_work_present": True, "student_work": "列出公式后代入。",
        "work_assessment": "partial", "assessment_note": "公式正确，漏写单位。",
        "answer": "$R=2\\,\\Omega$", "solution": "根据欧姆定律……",
        "difficulty": "中等", "knowledge_tags": ["欧姆定律", "欧姆定律"],
        "method_tags": ["列式计算"], "core_method": "先选公式再统一单位。",
    }

    def fake_chat(api_url, api_key, model, content, **kwargs):
        captured.update(api_url=api_url, api_key=api_key, model=model,
                        content=content, kwargs=kwargs)
        return json.dumps(response, ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    result, error = solver.analyze_image(
        b"image bytes", "image/png", subject_hint="政治", student_prompt="先解释单位",
        api_url="https://offline.example/v1", api_key="test-secret", model="vision-model")

    assert not error
    assert result["image_status"] == "ready" and result["save_allowed"] is True
    assert result["subject"] == "道法"
    assert result["work_assessment"] == "partial"
    assert result["knowledge_tags"] == ["欧姆定律"]
    assert result["method_tags"] == ["列式计算"]
    assert captured["kwargs"]["stage"] == "assistant.image_problem_analysis"
    assert captured["kwargs"]["retries"] == 1
    assert captured["kwargs"]["max_tokens"] == 32768
    prompt, image = captured["content"]
    assert "先解释单位" in prompt["text"]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert "AI 学习参考" in prompt["text"] and "教师批改" in prompt["text"]
    assert '"subquestions"' in prompt["text"]
    assert "编号列表" in prompt["text"]


def test_unreadable_or_unknown_results_are_not_saveable(monkeypatch):
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: (
        json.dumps({"image_status": "unrecognized", "answer": "猜测答案", "solution": "猜测过程"}),
        "stop", ""))
    result, error = solver.analyze_image(
        b"image", "image/jpeg", api_url="https://offline.example/v1",
        api_key="key", model="vision-model")

    assert not error
    assert result["image_status"] == "needs_crop"
    assert result["save_allowed"] is False
    assert result["answer"] == result["solution"] == ""


def test_output_limit_error_does_not_ask_to_reupload_the_same_image(monkeypatch):
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: ("", "length", ""))
    result, error = solver.analyze_image(
        b"image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="vision-model")

    assert result is None
    assert "解答内容超出" in error
    assert "无需重新上传图片" in error


def test_long_solution_is_not_clipped_at_the_old_small_field_limit(monkeypatch):
    long_solution = "关键推导步骤。" * 6000
    payload = {"image_status": "ready", "question": "复杂题目", "subject": "数学",
               "solution": long_solution, "work_assessment": "not_shown"}
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: (
        json.dumps(payload, ensure_ascii=False), "stop", ""))

    result, error = solver.analyze_image(
        b"image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="vision-model")

    assert not error
    assert len(result["solution"]) == len(long_solution)


def test_multi_part_assessments_keep_per_part_difficulty_and_tags(monkeypatch):
    payload = {
        "image_status": "ready", "question": "（1）求 a。（2）证明结论。",
        "subject": "数学", "difficulty": "较难",
        "knowledge_tags": ["二次函数"], "method_tags": ["坐标法"],
        "subquestions": [
            {"label": "（1）", "question": "求 a。", "answer": "a=2", "difficulty": "基础",
             "knowledge_tags": ["抛物线顶点"], "method_tags": ["配方法"],
             "core_method": "化为顶点式。"},
            {"label": "（2）", "question": "证明结论。", "answer": "见解析。",
             "difficulty": "较难", "knowledge_tags": ["垂心"],
             "method_tags": ["坐标法", "垂直关系"], "core_method": "设坐标并列垂直条件。"},
        ],
    }
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: (
        json.dumps(payload, ensure_ascii=False), "stop", ""))

    result, error = solver.analyze_image(
        b"image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="vision-model")

    assert not error
    assert [part["label"] for part in result["subquestions"]] == ["（1）", "（2）"]
    assert result["subquestions"][0]["difficulty"] == 1.0
    assert result["subquestions"][1]["difficulty"] == 4.0
    assert result["difficulty"] == 4.0
    assert result["subquestions"][1]["knowledge_tags"] == ["垂心"]
    assert result["knowledge_tags"] == ["二次函数"]


def test_two_stage_vision_then_text_analysis(monkeypatch):
    calls = []
    ocr_payload = {"image_status": "ready", "image_note": "题干完整。",
                   "question": "已知 $x+1=3$，求 $x$。", "source_no": "第 1 题",
                   "student_work": ""}
    answer_payload = {"answer": "$x=2$", "solution": "移项得 $x=2$。",
                      "subject": "数学", "subject_confidence": "high",
                      "work_assessment": "not_shown", "difficulty": 1}

    def fake_chat(api_url, api_key, model, content, **kwargs):
        calls.append({"api_url": api_url, "api_key": api_key, "model": model,
                      "content": content, "stage": kwargs.get("stage")})
        if kwargs.get("stage") == "assistant.image_question_ocr":
            return json.dumps(ocr_payload, ensure_ascii=False), "stop", ""
        return json.dumps(answer_payload, ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    result, error = solver.analyze_image(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="text-model", ocr_config={"api_url": "https://vision.example/v1",
                                        "api_key": "vision-key", "model": "vision-model"})

    assert not error
    assert result["image_status"] == "ready" and result["save_allowed"] is True
    assert result["question"] == ocr_payload["question"]
    assert result["answer"] == "$x=2$" and result["subject"] == "数学"
    assert [call["stage"] for call in calls] == [
        "assistant.image_question_ocr", "assistant.image_problem_text_analysis"]
    assert calls[0]["model"] == "vision-model"
    assert calls[1]["model"] == "text-model"
    assert calls[1]["content"].count("image_url") == 0
    assert ocr_payload["question"] in calls[1]["content"]


def test_nonstream_analysis_keeps_thinking_on_by_default(monkeypatch):
    calls = []

    def fake_chat(api_url, api_key, model, content, **kwargs):
        calls.append(kwargs.get("request_options"))
        if kwargs.get("stage") == "assistant.image_question_ocr":
            return json.dumps({"image_status": "ready", "image_note": "完整",
                               "question": "求 $x$。", "source_no": "",
                               "difficulty_hint": "basic", "student_work": ""},
                              ensure_ascii=False), "stop", ""
        return json.dumps({"answer": "$x=1$", "solution": "因为……", "subject": "数学",
                           "work_assessment": "not_shown"},
                          ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    analysis, error = solver.analyze_image(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="deepseek-v4-pro", ocr_config={"api_url": "https://vision.example/v1",
                                            "api_key": "vision-key",
                                            "model": "vision-model"})

    assert error == ""
    assert analysis["answer"] == "$x=1$"
    # 非流式是兜底路径，默认不关思考：连 basic 题也不发 thinking=disabled。
    assert calls == [None, None]
    assert analysis["reasoning_mode"] == "deep"


def test_nonstream_analysis_still_honors_an_explicit_thinking_mode(monkeypatch):
    calls = []

    def fake_chat(api_url, api_key, model, content, **kwargs):
        calls.append(kwargs.get("request_options"))
        return json.dumps({"answer": "$x=1$", "solution": "因为……", "subject": "数学",
                           "work_assessment": "not_shown"},
                          ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    analysis, error = solver.analyze_image(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="deepseek-v4-pro", thinking_mode="disabled")

    assert error == ""
    assert calls == [{"thinking": {"type": "disabled"}}]
    assert analysis["reasoning_mode"] == "fast"


def test_two_stage_streams_question_before_answer(monkeypatch):
    ocr_payload = json.dumps({"image_status": "ready", "image_note": "完整",
                              "question": "求 $x$。", "source_no": "",
                              "student_work": ""}, ensure_ascii=False)
    answer_payload = json.dumps({"answer": "$x=1$", "solution": "因为……",
                                 "subject": "数学", "work_assessment": "not_shown"},
                                ensure_ascii=False)
    calls = []

    def fake_chat_stream(api_url, api_key, model, content, **kwargs):
        calls.append({"model": model, "content": content, "stage": kwargs.get("stage")})
        payload = (ocr_payload if kwargs.get("stage") == "assistant.image_question_ocr"
                   else answer_payload)
        events = [{"type": "transport", "transport": "sse"}]
        events += [{"type": "delta", "content": char} for char in payload]
        events.append({"type": "done", "finish_reason": "stop", "first_content_ms": 10,
                       "reasoning_char_count": 0})
        return iter(events)

    monkeypatch.setattr(solver.llm, "chat_stream", fake_chat_stream)
    events = list(solver.analyze_image_stream(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="text-model", ocr_config={"api_url": "https://vision.example/v1",
                                        "api_key": "vision-key", "model": "vision-model"}))

    question = "".join(event["text"] for event in events
                       if event["type"] == "question_delta")
    answer = "".join(event["text"] for event in events
                     if event["type"] == "answer_delta")
    solution = "".join(event["text"] for event in events
                       if event["type"] == "solution_delta")
    assert question == "求 $x$。"
    assert answer == "$x=1$" and solution == "因为……"
    types = [event["type"] for event in events]
    assert types.index("question_delta") < types.index("answer_delta")
    assert types[-1] == "complete"
    assert events[-1]["analysis"]["image_status"] == "ready"
    assert [call["stage"] for call in calls] == [
        "assistant.image_question_ocr", "assistant.image_problem_text_analysis"]
    assert calls[1]["model"] == "text-model"


def _stream_with_hint(monkeypatch, hint, *, second_answer="$x=1$", second_solution="因为……",
                      review_payload=None, review_config=None, with_usage=False):
    """跑一次流式两阶段分析；第二路与终审都换成假 chat，测试不发真实请求。"""
    calls = []
    second_calls = []
    review_answer = review_payload if isinstance(review_payload, dict) else {
        "verdict": "adopt_b", "final_answer": "$x=3$", "final_solution": "另一路的解析。",
        "reason": "代入检验成立。", "confidence": "high"}
    # 每份回文给不同的 token 数，方便断言题卡显示的是「这一路」而不是同一个数。
    usage_by_stage = {
        "assistant.image_problem_text_analysis": (120, 50),
        "assistant.image_problem_text_analysis_second": (110, 40),
        "assistant.image_problem_cross_review": (90, 30),
    }

    def emit_usage(kwargs):
        hook = kwargs.get("usage_hook")
        stage = kwargs.get("stage")
        if with_usage and hook and stage in usage_by_stage:
            prompt, completion = usage_by_stage[stage]
            hook({"stage": stage, "status": "success", "model": "deepseek-v4-pro",
                  "prompt_tokens": prompt, "completion_tokens": completion,
                  "total_tokens": prompt + completion})

    def fake_chat_stream(api_url, api_key, model, content, **kwargs):
        emit_usage(kwargs)
        calls.append(kwargs.get("request_options"))
        if kwargs.get("stage") == "assistant.image_question_ocr":
            payload = json.dumps({"image_status": "ready", "image_note": "完整",
                                  "question": "求 $x$。", "source_no": "",
                                  "difficulty_hint": hint, "student_work": ""},
                                 ensure_ascii=False)
        else:
            payload = json.dumps({"answer": "$x=1$", "solution": "因为……",
                                  "subject": "数学", "work_assessment": "not_shown"},
                                 ensure_ascii=False)
        events = [{"type": "delta", "content": char} for char in payload]
        events.append({"type": "done", "finish_reason": "stop", "first_content_ms": 10,
                       "reasoning_char_count": 0})
        return iter(events)

    def fake_chat(api_url, api_key, model, content, **kwargs):
        stage = kwargs.get("stage")
        emit_usage(kwargs)
        second_calls.append({"stage": stage, "model": model, "api_url": api_url})
        if stage == "assistant.image_problem_cross_review":
            return json.dumps(review_answer, ensure_ascii=False), "stop", ""
        return json.dumps({"answer": second_answer, "solution": second_solution,
                           "subject": "数学", "work_assessment": "not_shown"},
                          ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat_stream", fake_chat_stream)
    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    events = list(solver.analyze_image_stream(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="deepseek-v4-pro", ocr_config={"api_url": "https://vision.example/v1",
                                            "api_key": "vision-key", "model": "vision-model"},
        review_config=review_config))
    metrics = [event for event in events if event["type"] == "stream_metrics"][-1]
    analysis = [event for event in events if event["type"] == "complete"][-1]["analysis"]
    return calls, second_calls, metrics, analysis, events


def test_advanced_question_keeps_thinking_on_for_the_solving_stage(monkeypatch):
    calls, second_calls, metrics, analysis, _ = _stream_with_hint(monkeypatch, "advanced")

    # 综合题不关思考：解题段不发 thinking=disabled，交给模型默认（推理档）。
    assert calls[1] is None
    assert metrics["solve_thinking"] == "enabled"
    assert analysis["reasoning_mode"] == "deep"
    # 综合题会并行跑第二路独立解答，答案一致时不再请终审模型。
    assert [call["stage"] for call in second_calls] == [
        "assistant.image_problem_text_analysis_second"]
    assert analysis["cross_check"]["agreement"] is True
    assert analysis["cross_check"]["review"] is None
    assert len(analysis["cross_check"]["variants"]) == 2


def test_basic_question_still_takes_the_fast_path(monkeypatch):
    calls, second_calls, metrics, analysis, _ = _stream_with_hint(monkeypatch, "basic")

    assert calls[1] == {"thinking": {"type": "disabled"}}
    assert metrics["solve_thinking"] == "default"
    assert analysis["reasoning_mode"] == "fast"
    # 基础题单跑，不额外发第二轮请求。
    assert second_calls == []
    assert "cross_check" not in analysis


def test_advanced_disagreement_calls_the_review_model(monkeypatch):
    calls, second_calls, _, analysis, events = _stream_with_hint(
        monkeypatch, "advanced", second_answer="$x=3$",
        review_config={"api_url": "https://dashscope.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    assert [call["stage"] for call in second_calls] == [
        "assistant.image_problem_text_analysis_second",
        "assistant.image_problem_cross_review"]
    assert second_calls[-1]["model"] == "qwen4-max"
    assert second_calls[-1]["api_url"] == "https://dashscope.example/v1"
    cross = analysis["cross_check"]
    assert cross["agreement"] is False
    assert cross["review"]["verdict"] == "adopt_b"
    # 终审采纳解答 B 后，最终答案与解析都换成 B 的那一份。
    assert analysis["answer"] == "$x=3$" and analysis["solution"] == "另一路的解析。"
    stages = [event["stage"] for event in events if event["type"] == "cross_check"]
    assert stages == ["started", "comparing", "reviewing", "compared"]


def test_cross_check_attaches_token_usage_to_each_model_reply(monkeypatch):
    _, _, _, analysis, _ = _stream_with_hint(
        monkeypatch, "advanced", second_answer="$x=3$", with_usage=True,
        review_config={"api_url": "https://dashscope.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    cross = analysis["cross_check"]
    # 两路解答与终审各自显示自己的用量，不能把一次调用的用量算到另一份回文上。
    assert cross["variants"][0]["usage"] == {
        "total_tokens": 170, "prompt_tokens": 120, "completion_tokens": 50}
    assert cross["variants"][1]["usage"] == {
        "total_tokens": 150, "prompt_tokens": 110, "completion_tokens": 40}
    assert cross["review"]["usage"] == {
        "total_tokens": 120, "prompt_tokens": 90, "completion_tokens": 30}


def test_cross_check_without_provider_usage_keeps_no_usage_fields(monkeypatch):
    _, _, _, analysis, _ = _stream_with_hint(
        monkeypatch, "advanced", second_answer="$x=3$",
        review_config={"api_url": "https://dashscope.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    cross = analysis["cross_check"]
    # 网关没回 usage 时不写 0 充数，前端据此隐藏小字。
    assert "usage" not in cross["variants"][0]
    assert "usage" not in cross["variants"][1]
    assert "usage" not in cross["review"]


def test_advanced_disagreement_without_review_model_only_shows_both_variants(monkeypatch):
    _, second_calls, _, analysis, events = _stream_with_hint(
        monkeypatch, "advanced", second_answer="$x=3$")

    assert [call["stage"] for call in second_calls] == [
        "assistant.image_problem_text_analysis_second"]
    cross = analysis["cross_check"]
    assert cross["agreement"] is False and cross["review"] is None
    assert "未配置终审模型" in cross["message"]
    assert analysis["answer"] == "$x=1$"
    assert [event["stage"] for event in events if event["type"] == "cross_check"] == [
        "started", "comparing", "compared"]


def test_uncertain_verdict_keeps_the_first_variant(monkeypatch):
    """终审也定不了论时不能改写第一路：只记下分歧，保留原答案。"""
    _, second_calls, _, analysis, _ = _stream_with_hint(
        monkeypatch, "advanced", second_answer="$x=3$",
        review_payload={"verdict": "uncertain", "final_answer": "$x=9$",
                        "final_solution": "猜测的解析。", "reason": "缺少初始条件。",
                        "confidence": "low"},
        review_config={"api_url": "https://dashscope.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    assert [call["stage"] for call in second_calls][-1] == "assistant.image_problem_cross_review"
    assert analysis["cross_check"]["review"]["verdict"] == "uncertain"
    assert analysis["answer"] == "$x=1$" and analysis["solution"] == "因为……"


def test_second_pass_without_answer_is_not_treated_as_disagreement(monkeypatch):
    """第二路没给出答案算失败，不能当成「答案不一致」白请一次终审模型。"""
    _, second_calls, _, analysis, _ = _stream_with_hint(
        monkeypatch, "advanced", second_answer="",
        review_config={"api_url": "https://dashscope.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    assert [call["stage"] for call in second_calls] == [
        "assistant.image_problem_text_analysis_second"]
    cross = analysis["cross_check"]
    assert cross["review"] is None
    assert cross["agreement"] is False
    assert "第二路" in cross["message"]
    assert analysis["answer"] == "$x=1$"


def test_two_stage_skips_text_model_when_image_is_unreadable(monkeypatch):
    calls = []

    def fake_chat(api_url, api_key, model, content, **kwargs):
        calls.append(kwargs.get("stage"))
        return json.dumps({"image_status": "needs_crop",
                           "image_note": "题干被裁切。"}), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    result, error = solver.analyze_image(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="text-model", ocr_config={"api_url": "https://vision.example/v1",
                                        "api_key": "vision-key", "model": "vision-model"})

    assert not error
    assert result["image_status"] == "needs_crop" and result["save_allowed"] is False
    assert calls == ["assistant.image_question_ocr"]


def test_answer_comparison_ignores_spacing_and_latex_noise():
    assert solver._answers_agree({"answer": "$x = 2$"}, {"answer": "x=2"}) is True
    assert solver._answers_agree({"answer": "$\\dfrac{1}{2}$"},
                                 {"answer": "\\frac{1}{2}"}) is True
    assert solver._answers_agree({"answer": "$x=2$"}, {"answer": "$x=3$"}) is False
    # 区间写法和不等式链写法是同一个答案，不能当成两路分歧再请终审。
    assert solver._answers_agree(
        {"answer": r"$0 \le MN \le \frac{344}{7}$"},
        {"answer": r"$MN$ 的取值范围为 $\left[0, \frac{344}{7}\right]$"}) is True
    assert solver._answers_agree(
        {"answer": r"$MN \in \left[0, \frac{344}{7}\right]$"},
        {"answer": r"$0 \le MN \le \frac{344}{7}$"}) is True
    assert solver._answers_agree(
        {"answer": r"$0 \le MN \le \frac{344}{7}$"},
        {"answer": r"$MN$ 的取值范围为 $\left[0, \frac{345}{7}\right]$"}) is False
    assert solver._answers_agree(
        {"answer": "x 无解"}, {"answer": "全体实数"}) is False
    # 小问数量不同不能算一致，否则会把漏答的小问当成对上。
    assert solver._answers_agree({"answer": "", "subquestions": [{"answer": "1"}]},
                                 {"answer": "1", "subquestions": []}) is False


def test_nonstream_two_stage_cross_checks_advanced_questions(monkeypatch):
    """非流式兜底也跑双路；两路一致时不再请终审模型。"""
    stages = []

    def fake_chat(api_url, api_key, model, content, **kwargs):
        stages.append(kwargs.get("stage"))
        if kwargs.get("stage") == "assistant.image_question_ocr":
            return json.dumps({"image_status": "ready", "image_note": "完整",
                               "question": "求 $x$。", "source_no": "",
                               "difficulty_hint": "advanced", "student_work": ""},
                              ensure_ascii=False), "stop", ""
        return json.dumps({"answer": "$x=1$", "solution": "因为……", "subject": "数学",
                           "work_assessment": "not_shown"},
                          ensure_ascii=False), "stop", ""

    monkeypatch.setattr(solver.llm, "chat", fake_chat)
    analysis, error = solver.analyze_image(
        b"image", "image/png", api_url="https://text.example/v1", api_key="text-key",
        model="deepseek-v4-pro", ocr_config={"api_url": "https://vision.example/v1",
                                            "api_key": "vision-key", "model": "vision-model"},
        review_config={"api_url": "https://review.example/v1", "api_key": "review-key",
                       "model": "qwen4-max"})

    assert error == ""
    # 第二路与第一路并行，两者的先后不固定，只固定第一段是视觉识别。
    assert stages[0] == "assistant.image_question_ocr"
    assert sorted(stages[1:]) == ["assistant.image_problem_text_analysis",
                                  "assistant.image_problem_text_analysis_second"]
    assert analysis["cross_check"]["agreement"] is True
    assert analysis["cross_check"]["review"] is None


def test_difficulty_is_normalized_to_system_half_star_scale():
    assert solver._difficulty_stars(2.25) == 2.5
    assert solver._difficulty_stars("3.5 星") == 3.5
    assert solver._difficulty_stars("较难") == 4.0
    assert solver._difficulty_stars("无法判断") is None
    assert solver._difficulty_stars(5.5) is None


def test_stream_analyzer_decodes_json_fields_incrementally_after_image_validation(monkeypatch):
    answer = '结果是“正确”。\n下一行'
    solution = '步骤一：令 x="题"。\n步骤二：代入公式。'
    payload = {"image_status": "ready", "question": "求 $x$。", "subject": "数学",
               "answer": answer, "solution": solution, "work_assessment": "not_shown"}
    raw = json.dumps(payload, ensure_ascii=True)
    captured = {}

    def fake_stream(api_url, api_key, model, content, **kwargs):
        captured.update(content=content, kwargs=kwargs)
        yield {"type": "transport", "transport": "sse"}
        yield {"type": "thinking"}
        for char in raw:
            yield {"type": "delta", "content": char}
        yield {"type": "done", "finish_reason": "stop", "model": model,
               "transport": "sse", "first_content_ms": 3,
               "first_reasoning_ms": 1, "reasoning_char_count": 24}

    monkeypatch.setattr(solver.llm, "chat_stream", fake_stream)
    events = list(solver.analyze_image_stream(
        b"image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="deepseek-4.1-flash"))

    assert captured["kwargs"]["max_tokens"] == 32768
    assert captured["kwargs"]["timeout"] == 120
    assert "image_url" in str(captured["content"])
    assert answer not in json.dumps(captured["content"], ensure_ascii=False)
    assert "reasoning_content" not in json.dumps(captured["content"])
    assert captured["kwargs"]["request_options"] == {"thinking": {"type": "disabled"}}
    assert "".join(event["text"] for event in events if event["type"] == "question_delta") == "求 $x$。"
    assert "".join(event["text"] for event in events if event["type"] == "answer_delta") == answer
    assert "".join(event["text"] for event in events if event["type"] == "solution_delta") == solution
    assert any(event["type"] == "thinking" for event in events)
    question_events = [event for event in events if event["type"] == "question_delta"]
    assert len(question_events) > 1
    assert events.index(question_events[0]) < next(
        index for index, event in enumerate(events) if event["type"] == "answer_delta")
    metrics = next(event for event in events if event["type"] == "stream_metrics")
    assert metrics["transport"] == "sse" and metrics["reasoning_char_count"] == 24
    assert isinstance(metrics["upstream_sse_open_ms"], int)
    assert isinstance(metrics["first_answer_delta_ms"], int)
    assert events[-1]["type"] == "complete"
    assert events[-1]["analysis"]["solution"] == solution


def test_stream_analyzer_never_streams_a_solution_for_unreadable_image(monkeypatch):
    payload = {"image_status": "needs_crop", "question": '模糊题干提到 "image_status":"ready"',
               "subject": "数学", "answer": "猜测答案", "solution": "猜测过程"}
    raw = json.dumps(payload, ensure_ascii=False)
    monkeypatch.setattr(solver.llm, "chat_stream", lambda *args, **kwargs: iter(
        [{"type": "delta", "content": raw},
         {"type": "done", "finish_reason": "stop"}]))

    events = list(solver.analyze_image_stream(
        b"image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="vision-model"))

    assert not any(event["type"] in ("question_delta", "answer_delta", "solution_delta")
                   for event in events)
    assert events[-1]["type"] == "complete"
    assert events[-1]["analysis"]["image_status"] == "needs_crop"
    assert events[-1]["analysis"]["solution"] == ""


def test_stream_analyzer_applies_only_supported_qa_thinking_modes(monkeypatch):
    captured = {}
    raw = json.dumps({"image_status": "ready", "question": "求 x。", "subject": "数学",
                      "answer": "2", "solution": "代入。"}, ensure_ascii=False)

    def fake_stream(*args, **kwargs):
        captured.update(kwargs)
        yield {"type": "transport", "transport": "sse"}
        for char in raw:
            yield {"type": "delta", "content": char}
        yield {"type": "done", "finish_reason": "stop"}

    monkeypatch.setattr(solver.llm, "chat_stream", fake_stream)
    events = list(solver.analyze_image_stream(
        b"synthetic-image", "image/png", api_url="https://offline.example/v1",
        api_key="key", model="deepseek-flash", thinking_mode="low", max_tokens=2048))

    assert captured["max_tokens"] == 2048
    assert captured["request_options"] == {
        "thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    assert events[-1]["type"] == "complete"


def test_invalid_subject_or_image_is_rejected_without_model_call(monkeypatch):
    calls = []
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: calls.append(args))
    result, error = solver.analyze_image(
        b"image", "application/pdf", api_url="url", api_key="key", model="model")
    assert result is None and "PNG" in error
    result, error = solver.analyze_image(
        b"image", "image/png", subject_hint="未注册学科",
        api_url="url", api_key="key", model="model")
    assert result is None and "学科提示" in error
    assert calls == []


def _noisy_png(width, height):
    """生成一张接近手机照片的真实 PNG，避免纯色图压缩后反而更小。"""
    import os

    from PIL import Image
    image = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_oversized_photo_is_downscaled_before_the_model_sees_it():
    data = _noisy_png(2400, 1800)
    optimized = solver.optimize_image(data, "image/png")

    assert optimized["error"] == ""
    assert optimized["optimized"] is True
    assert optimized["mime_type"] == "image/jpeg"
    assert max(optimized["width"], optimized["height"]) <= solver.SERVER_IMAGE_MAX_EDGE
    assert optimized["stored_bytes"] == len(optimized["bytes"])
    assert optimized["stored_bytes"] < optimized["original_bytes"] == len(data)


def test_huge_photo_never_shrinks_below_the_readable_floor():
    data = _noisy_png(4000, 3000)
    optimized = solver.optimize_image(data, "image/png")

    assert optimized["optimized"] is True
    long_edge = max(optimized["width"], optimized["height"])
    # 宁可超出 1MB 的体积目标，也不把长边压到底限以下：上下标和分数线会先糊。
    assert solver.SERVER_IMAGE_MIN_EDGE <= long_edge <= solver.SERVER_IMAGE_MAX_EDGE
    assert optimized["quality"] >= min(solver.SERVER_IMAGE_QUALITIES)


def test_small_readable_image_is_sent_unchanged():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), "#ffffff").save(buffer, format="PNG")
    data = buffer.getvalue()

    optimized = solver.optimize_image(data, "image/png")

    assert optimized["optimized"] is False
    assert optimized["bytes"] == data
    assert optimized["mime_type"] == "image/png"
    assert optimized["width"] == 800 and optimized["height"] == 600


def test_unreadable_image_bytes_fall_back_to_the_original_upload():
    optimized = solver.optimize_image(b"not-a-real-image", "image/png")

    assert optimized["optimized"] is False
    assert optimized["bytes"] == b"not-a-real-image"
    assert optimized["error"]


def test_prompts_require_inline_latex_and_logical_steps():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "prompts" / "student"
    for name in ("image_problem_analysis_v1.md", "image_problem_text_analysis_v1.md"):
        text = (root / name).read_text(encoding="utf-8")
        assert "$...$" in text
        assert "$\\sqrt{}$" in text
        assert "∴" in text and "⇒" in text
        assert "self_check" in text


def test_ocr_prompt_asks_for_a_difficulty_hint():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "prompts" / "student"
    text = (root / "image_question_ocr_v1.md").read_text(encoding="utf-8")

    assert "difficulty_hint" in text
    assert "不要解答题目" in text


def _solve_with(monkeypatch, payload):
    monkeypatch.setattr(solver.llm, "chat", lambda *args, **kwargs: (
        json.dumps(payload, ensure_ascii=False), "stop", ""))
    return solver.analyze_image(
        b"image bytes", "image/png", api_url="https://offline.example/v1",
        api_key="test-secret", model="vision-model")


def test_self_check_verified_keeps_answer_trusted(monkeypatch):
    result, error = _solve_with(monkeypatch, {
        "image_status": "ready", "question": "求 $x$。", "subject": "数学",
        "answer": "$x=2$", "solution": "解得 $x=2$。",
        "self_check": {"status": "verified", "issues": []},
    })

    assert not error
    assert result["verification"] == "verified"
    assert result["self_check"] == {"status": "verified", "issues": []}


def test_self_check_failure_marks_card_for_review(monkeypatch):
    result, error = _solve_with(monkeypatch, {
        "image_status": "ready", "question": "求 $x$。", "subject": "数学",
        "answer": "$x=\\frac{14}{3}$", "solution": "代入得 $x=\\frac{14}{3}$。",
        "self_check": {"status": "failed",
                       "issues": ["代入后等式不成立，应为 $x=\\frac{148}{7}$"]},
    })

    assert not error
    assert result["verification"] == "failed"
    assert result["self_check"]["issues"] == ["代入后等式不成立，应为 $x=\\frac{148}{7}$"]


def test_missing_self_check_is_reported_as_unverified(monkeypatch):
    result, error = _solve_with(monkeypatch, {
        "image_status": "ready", "question": "求 $x$。", "subject": "数学",
        "answer": "$x=2$", "solution": "解得 $x=2$。",
    })

    assert not error
    assert result["verification"] == "unverified"
    assert result["self_check"]["status"] == "unverified"


def test_reversed_interval_endpoints_are_caught_even_if_model_claims_verified(monkeypatch):
    result, error = _solve_with(monkeypatch, {
        "image_status": "ready", "question": "求 $MN$ 的取值范围。", "subject": "数学",
        "answer": "$MN\\in[\\frac{98}{3}, 0]$",
        "solution": "由范围得 $MN\\in[\\frac{98}{3}, 0]$。",
        "self_check": {"status": "verified", "issues": []},
    })

    assert not error
    assert result["verification"] == "failed"
    assert any("下限大于上限" in item for item in result["self_check"]["issues"])


def test_self_check_issues_are_trimmed_and_capped(monkeypatch):
    result, error = _solve_with(monkeypatch, {
        "image_status": "ready", "question": "求 $x$。", "subject": "数学",
        "answer": "$x=2$", "solution": "解得 $x=2$。",
        "self_check": {"status": "failed",
                       "issues": ["问题 %d" % index for index in range(9)]},
    })

    assert not error
    assert result["self_check"]["issues"] == ["问题 %d" % index for index in range(5)]


def test_same_mother_question_with_numbered_parts_is_not_rejected(monkeypatch):
    """1.1/1.2 这类小问属于同一道母题，不能让学生反复裁图。"""
    result, error = _solve_with(monkeypatch, {
        "image_status": "multiple_questions", "image_note": "图片中有多道题。",
        "question": "已知函数 $f(x)=x^2-2x$。\n1.1 求 $f(x)$ 的最小值；\n1.2 求 $f(x)$ 的单调递增区间。",
        "subject": "数学", "answer": "最小值 -1；单调递增区间 $[1,+\\infty)$",
        "solution": "配方后逐问作答。",
        "subquestions": [
            {"label": "1.1", "question": "求最小值", "answer": "-1"},
            {"label": "1.2", "question": "求单调递增区间", "answer": "$[1,+\\infty)$"},
        ],
    })

    assert not error
    assert result["image_status"] == "ready" and result["save_allowed"] is True
    assert "多个小问" in result["image_note"]
    assert [part["label"] for part in result["subquestions"]] == ["1.1", "1.2"]


def test_independent_questions_stay_rejected_and_decimals_do_not_merge(monkeypatch):
    """彼此独立的多道题仍然要求裁剪；题干里的小数不会被当成小问编号。"""
    result, error = _solve_with(monkeypatch, {
        "image_status": "multiple_questions",
        "question": "甲重 3.5 千克，乙重 4.2 千克。\n5. 求甲受的重力。\n9. 求乙受的重力。",
        "subject": "物理", "answer": "", "solution": "",
    })

    assert not error
    assert result["image_status"] == "multiple_questions" and result["save_allowed"] is False
