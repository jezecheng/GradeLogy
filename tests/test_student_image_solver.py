"""Validation and prompt contracts for transient multimodal image solving."""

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
    prompt, image = captured["content"]
    assert "先解释单位" in prompt["text"]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert "AI 学习参考" in prompt["text"] and "教师批改" in prompt["text"]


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
