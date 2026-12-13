import json

import pytest

from utilities import prompt_registry, student_practice_grader as grader


def _question(answer="x = 2"):
    return {
        "title": "Solve",
        "question_type": "short_answer",
        "stem": "Solve x + 1 = 3.",
        "answer": answer,
        "solution": "Subtract 1 from both sides.",
    }


def _grade_json(**updates):
    result = {
        "verdict": "correct",
        "confidence": 0.95,
        "score": 100,
        "feedback": "正确。",
        "matched_points": ["求得 x = 2"],
        "missed_points": [],
        "possible_error": "",
    }
    result.update(updates)
    return json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize(
    ("reference", "student", "expected", "score"),
    [("B.", " b ) ", "correct", 100),
     ("A", "c", "incorrect", 0)],
)
def test_single_option_grading_is_deterministic(monkeypatch, reference, student, expected, score):
    def unexpected_call(*_args, **_kwargs):
        pytest.fail("option grading must not call the model")

    monkeypatch.setattr(grader.llm, "chat_completion", unexpected_call)
    result, error = grader.grade_answer(_question(reference), student, "url", "key", "model")
    assert error == ""
    assert result["verdict"] == expected
    assert result["confidence"] == 1.0
    assert result["score"] == score


@pytest.mark.parametrize("reference,student", [
    ("B. Paris", "B."),
    ("A or C", "A"),
    ("A", "A because I think so"),
    ("(A)", "A"),
    ("AB", "A"),
    ("A", "A,"),
])
def test_non_single_option_answers_use_mocked_grader(monkeypatch, reference, student):
    calls = []

    def mocked_grader(*_args, **_kwargs):
        calls.append(True)
        return {"content": _grade_json(verdict="partially_correct", score=50)}, "stop", ""

    monkeypatch.setattr(grader.llm, "chat_completion", mocked_grader)
    result, error = grader.grade_answer(_question(reference), student, "url", "key", "model")
    assert error == ""
    assert calls == [True]
    assert result["verdict"] == "partially_correct"


@pytest.mark.parametrize("verdict", ["correct", "partially_correct", "incorrect", "uncertain"])
def test_accepts_each_strict_grader_verdict(monkeypatch, verdict):
    raw = _grade_json(verdict=verdict, score=None if verdict == "uncertain" else 62)
    monkeypatch.setattr(
        grader.llm, "chat_completion",
        lambda *_args, **_kwargs: ({"content": raw}, "stop", ""),
    )
    result, error = grader.grade_answer(_question(), "x is two", "url", "key", "model")
    assert error == ""
    assert result["verdict"] == verdict
    assert result["score"] == (None if verdict == "uncertain" else 62)
    assert set(result) == grader._RESULT_KEYS


def test_low_confidence_forces_uncertain_and_clears_score(monkeypatch):
    monkeypatch.setattr(
        grader.llm, "chat_completion",
        lambda *_args, **_kwargs: ({"content": _grade_json(confidence=0.64)}, "stop", ""),
    )
    result, error = grader.grade_answer(_question(), "x=2", "url", "key", "model")
    assert error == ""
    assert result["verdict"] == "uncertain"
    assert result["score"] is None


@pytest.mark.parametrize("content", [
    "not json",
    _grade_json(verdict="maybe"),
    _grade_json(extra="not allowed"),
    _grade_json(feedback="x" * 1201),
])
def test_malformed_or_out_of_schema_output_is_safe_uncertain(monkeypatch, content):
    monkeypatch.setattr(
        grader.llm, "chat_completion",
        lambda *_args, **_kwargs: ({"content": content}, "stop", ""),
    )
    result, error = grader.grade_answer(_question(), "x=2", "url", "key", "model")
    assert error == ""
    assert result["verdict"] == "uncertain"
    assert result["score"] is None
    assert "x=2" not in result["feedback"]


def test_provider_failure_returns_only_generic_error(monkeypatch):
    secret = "student answer secret"

    def fail(*_args, **_kwargs):
        return {}, "", f"HTTP response leaked {secret}"

    monkeypatch.setattr(grader.llm, "chat_completion", fail)
    result, error = grader.grade_answer(_question(), secret, "url", "key", "model")
    assert result is None
    assert error == grader.GENERIC_PROVIDER_ERROR
    assert secret not in error


def test_practice_grader_prompt_is_registered_with_exact_variables():
    record = prompt_registry.get_prompt(grader.PROMPT_ID)
    assert record.schema == "student_practice_grade_v1"
    assert record.variables == ("question_payload", "student_answer")
    rendered = prompt_registry.render_prompt_text(
        grader.PROMPT_ID,
        question_payload='{"stem":"题干"}',
        student_answer='"作答"',
    )
    assert '{"stem":"题干"}' in rendered
    assert '"作答"' in rendered


def test_usage_hook_receives_only_sanitized_scalars(monkeypatch):
    student_secret = "private-student-answer"
    response_secret = "private-provider-response"
    observed = []

    def usage_hook(event):
        observed.append(event)
        return "safe-event-id"

    def fake_chat_completion(_url, _key, _payload, **kwargs):
        assert kwargs["log_events"] is False
        safe_hook = kwargs["usage_hook"]
        event_id = safe_hook({"attempt": 1, "status": "running"})
        safe_hook({
            "attempt": 1,
            "provider_request_id": "request-123",
            "model": "hai-openai/gpt-6-luna",
            "prompt_tokens": 10,
            "latency_ms": 25,
            "status": "error",
            "usage_event_id": event_id,
            "error": response_secret,
            "usage": {"raw": student_secret},
            "request_body": student_secret,
            "response_body": response_secret,
            "debug": {"answer": student_secret},
            "_debug_secrets": [student_secret],
        })
        return {"content": _grade_json()}, "stop", ""

    monkeypatch.setattr(grader.llm, "chat_completion", fake_chat_completion)
    result, error = grader.grade_answer(
        _question(), student_secret, "url", "key", "hai-openai/gpt-6-luna",
        usage_hook=usage_hook,
    )

    assert error == ""
    assert result["verdict"] == "correct"
    assert len(observed) == 2
    safe = observed[-1]
    assert safe["error"] == grader.GENERIC_PROVIDER_ERROR
    assert safe["usage_event_id"] == "safe-event-id"
    assert safe["provider_request_id"] == "request-123"
    assert not ({"usage", "request_body", "response_body", "debug", "_debug_secrets"} & set(safe))
    assert student_secret not in repr(safe)
    assert response_secret not in repr(safe)
    assert all(value is None or isinstance(value, (str, int, float, bool))
               for value in safe.values())
