"""Grade one student's practice answer without exposing answer content in usage logs."""
from __future__ import annotations

import json
import math
import re

from utilities import llm
from utilities.prompt_registry import render_prompt_text


PROMPT_ID = "student.practice.grader.v1"
GENERIC_PROVIDER_ERROR = "答案批改服务暂时不可用"
_VERDICTS = frozenset({"correct", "partially_correct", "incorrect", "uncertain"})
_RESULT_KEYS = frozenset({
    "verdict", "confidence", "score", "feedback", "matched_points",
    "missed_points", "possible_error",
})
_QUESTION_FIELDS = ("title", "question_type", "stem", "answer", "solution")
_MAX_POINT_LENGTH = 160
_SAFE_USAGE_FIELDS = (
    "attempt", "provider_request_id", "model", "prompt_tokens",
    "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens",
    "latency_ms", "finish_reason", "status", "usage_event_id",
)
_SINGLE_OPTION = re.compile(r"^\s*([A-D])\s*[.)]?\s*$", re.IGNORECASE)


def _uncertain_result():
    return {
        "verdict": "uncertain",
        "confidence": 0.0,
        "score": None,
        "feedback": "目前无法可靠判断这份作答，请核对题目与参考答案后再试。",
        "matched_points": [],
        "missed_points": [],
        "possible_error": "",
    }


def _single_option(value):
    """Return an A-D choice only when the complete answer is a single option token."""
    if not isinstance(value, str) or not value.strip():
        return None
    match = _SINGLE_OPTION.fullmatch(value)
    return match.group(1).upper() if match else None


def _safe_usage_hook(hook):
    """Wrap the general-purpose LLM hook in a strict, scalar-only privacy boundary."""
    if not callable(hook):
        return None

    def forward(event):
        if not isinstance(event, dict):
            return None
        safe = {}
        for name in _SAFE_USAGE_FIELDS:
            value = event.get(name)
            if value is None or isinstance(value, (str, int, float, bool)):
                if isinstance(value, float) and not math.isfinite(value):
                    continue
                if isinstance(value, str):
                    value = value[:200]
                safe[name] = value
        error = event.get("error")
        if error:
            safe["error"] = GENERIC_PROVIDER_ERROR
        elif "error" in event:
            safe["error"] = ""
        try:
            return hook(safe)
        except Exception:
            # Usage reporting must never interfere with grading or expose its exception.
            return None

    return forward


def _valid_number(value, minimum, maximum):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and minimum <= value <= maximum
    except (OverflowError, TypeError, ValueError):
        return False


def _validate_result(data):
    if not isinstance(data, dict) or set(data) != _RESULT_KEYS:
        return None
    verdict = data.get("verdict")
    confidence = data.get("confidence")
    score = data.get("score")
    feedback = data.get("feedback")
    matched = data.get("matched_points")
    missed = data.get("missed_points")
    possible_error = data.get("possible_error")
    if not isinstance(verdict, str) or verdict not in _VERDICTS:
        return None
    if not _valid_number(confidence, 0, 1):
        return None
    if score is not None and not _valid_number(score, 0, 100):
        return None
    if score is None and verdict != "uncertain":
        return None
    if not isinstance(feedback, str) or len(feedback) > 1200:
        return None
    for points in (matched, missed):
        if (not isinstance(points, list) or len(points) > 6
                or any(not isinstance(point, str) or len(point) > _MAX_POINT_LENGTH
                       for point in points)):
            return None
    if not isinstance(possible_error, str) or len(possible_error) > 240:
        return None
    result = {
        "verdict": verdict,
        "confidence": float(confidence),
        "score": score,
        "feedback": feedback,
        "matched_points": list(matched),
        "missed_points": list(missed),
        "possible_error": possible_error,
    }
    if result["confidence"] < 0.65:
        result["verdict"] = "uncertain"
        result["score"] = None
    return result


def grade_answer(question, student_answer, api_url, api_key, model, *, usage_hook=None):
    """Return ``(grade, error)`` for a single practice response.

    Option-only answers are compared locally. All other judgments use the registered
    prompt and a privacy-filtered usage hook; provider details are never returned.
    """
    if not isinstance(question, dict) or not isinstance(student_answer, str):
        return _uncertain_result(), ""
    question_data = {field: question.get(field, "") for field in _QUESTION_FIELDS}
    if any(not isinstance(value, str) for value in question_data.values()):
        return _uncertain_result(), ""
    if not question_data["stem"].strip() or not question_data["answer"].strip():
        return _uncertain_result(), ""

    reference_option = _single_option(question_data["answer"])
    student_option = _single_option(student_answer)
    if reference_option is not None and student_option is not None:
        correct = reference_option == student_option
        return {
            "verdict": "correct" if correct else "incorrect",
            "confidence": 1.0,
            "score": 100 if correct else 0,
            "feedback": "答案与参考选项一致。" if correct else "所选选项与参考答案不一致。",
            "matched_points": [],
            "missed_points": [],
            "possible_error": "",
        }, ""

    if not student_answer.strip():
        return _uncertain_result(), ""
    try:
        prompt = render_prompt_text(
            PROMPT_ID,
            question_payload=json.dumps(question_data, ensure_ascii=False),
            student_answer=json.dumps(student_answer, ensure_ascii=False),
        )
    except Exception:
        return _uncertain_result(), ""

    try:
        message, _finish, error = llm.chat_completion(
            api_url,
            api_key,
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 1600,
                "temperature": 0,
            },
            timeout=120,
            retries=1,
            usage_hook=_safe_usage_hook(usage_hook),
            stage="student.practice.grader",
            log_events=False,
        )
    except Exception:
        return None, GENERIC_PROVIDER_ERROR
    if error:
        return None, GENERIC_PROVIDER_ERROR

    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        return _uncertain_result(), ""
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError, ValueError):
        return _uncertain_result(), ""
    result = _validate_result(parsed)
    return (result if result is not None else _uncertain_result()), ""
