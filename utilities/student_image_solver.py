"""Multimodal, one-shot analysis of a student's uploaded exercise image."""

import base64
import json
import math
import re
import time

from utilities import llm
from utilities.prompt_registry import render_prompt_text
from utilities.prompts_subjects import supported_subjects
from utilities.student_subjects import normalize_subject


_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_IMAGE_STATUSES = frozenset({"ready", "needs_crop", "not_question", "multiple_questions"})
_WORK_ASSESSMENTS = frozenset({"not_shown", "correct", "incorrect", "partial", "uncertain"})
_DIFFICULTY_ALIASES = {"基础": 1.0, "简单": 2.0, "中等": 3.0,
                       "较难": 4.0, "困难": 5.0, "无法判断": None}
_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]")
_SUBJECT_ALIASES = {"政治": "道法", "道德与法治": "道法"}


def _canonical_subject(value):
    subject = normalize_subject(value)
    if subject.startswith(("初中", "高中")):
        subject = subject[2:]
    return _SUBJECT_ALIASES.get(subject, subject)


def _difficulty_stars(value):
    """Normalize legacy labels and numbers to the system's 1–5 half-star scale."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        rating = float(value)
    elif isinstance(value, str):
        label = value.strip()
        if label in _DIFFICULTY_ALIASES:
            return _DIFFICULTY_ALIASES[label]
        match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])", label)
        if not match:
            return None
        try:
            rating = float(match.group(1))
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(rating) or not 1 <= rating <= 5:
        return None
    return math.floor(rating * 2 + 0.5) / 2


def image_mime_type(filename):
    """Return the supported image MIME from a filename extension, never from a client header."""
    suffix = str(filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    dot = suffix.rfind(".")
    return _IMAGE_MIME_TYPES.get(suffix[dot:].lower()) if dot >= 0 else None


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return _CONTROL_RE.sub("", value).strip()[:limit]


def _labels(value, *, limit=8):
    if not isinstance(value, list):
        return []
    result, seen = [], set()
    for item in value[:limit * 2]:
        label = _text(item, 80)
        key = label.casefold()
        if label and key not in seen:
            seen.add(key)
            result.append(label)
        if len(result) >= limit:
            break
    return result


def _json_top_level_string_field(text, wanted):
    """Read a completed top-level JSON string field from a partial response."""
    start = text.find("{")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    position = start + 1
    while position < len(text):
        while position < len(text) and (text[position].isspace() or text[position] == ","):
            position += 1
        if position >= len(text) or text[position] == "}":
            return None
        try:
            key, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            return None
        if not isinstance(key, str):
            return None
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text) or text[position] != ":":
            return None
        position += 1
        while position < len(text) and text[position].isspace():
            position += 1
        try:
            value, value_end = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            return None
        if key == wanted:
            return value if isinstance(value, str) else None
        position = value_end
    return None


def _json_top_level_string_field_start(text, wanted):
    """Find the content offset of a top-level string field before it is complete."""
    start = text.find("{")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    position = start + 1
    while position < len(text):
        while position < len(text) and (text[position].isspace() or text[position] == ","):
            position += 1
        if position >= len(text) or text[position] == "}":
            return None
        try:
            key, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            return None
        if not isinstance(key, str):
            return None
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text) or text[position] != ":":
            return None
        position += 1
        while position < len(text) and text[position].isspace():
            position += 1
        if key == wanted:
            return position + 1 if position < len(text) and text[position] == '"' else None
        try:
            _, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            return None
    return None


class _JSONTextFieldStream:
    """Incrementally decode one JSON string field without exposing raw JSON."""

    _ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b",
                "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

    def __init__(self, field):
        self.field = field
        self.search_buffer = ""
        self.started = False
        self.ended = False
        self.invalid = False
        self.escaped = False
        self.unicode_remaining = 0
        self.unicode_value = 0
        self.pending_high_surrogate = None

    def feed_prefix(self, text):
        if self.started or self.ended or self.invalid:
            return ""
        self.search_buffer += text
        value_start = _json_top_level_string_field_start(self.search_buffer, self.field)
        if value_start is None:
            return ""
        segment = self.search_buffer[value_start:]
        self.search_buffer = ""
        self.started = True
        return self._decode(segment)

    def feed(self, text):
        if not self.started:
            return self.feed_prefix(text)
        if self.ended or self.invalid:
            return ""
        return self._decode(text)

    def _decode(self, segment):
        output = []

        def append_codepoint(codepoint):
            if self.pending_high_surrogate is not None:
                high = self.pending_high_surrogate
                self.pending_high_surrogate = None
                if 0xDC00 <= codepoint <= 0xDFFF:
                    output.append(chr(0x10000 + ((high - 0xD800) << 10) + codepoint - 0xDC00))
                    return
                output.append("\uFFFD")
            if 0xD800 <= codepoint <= 0xDBFF:
                self.pending_high_surrogate = codepoint
            elif 0xDC00 <= codepoint <= 0xDFFF:
                output.append("\uFFFD")
            else:
                output.append(chr(codepoint))

        for char in segment:
            if self.ended or self.invalid:
                break
            if self.unicode_remaining:
                if char not in "0123456789abcdefABCDEF":
                    self.invalid = True
                    break
                self.unicode_value = (self.unicode_value << 4) | int(char, 16)
                self.unicode_remaining -= 1
                if not self.unicode_remaining:
                    append_codepoint(self.unicode_value)
                    self.unicode_value = 0
                continue
            if self.escaped:
                self.escaped = False
                if char == "u":
                    self.unicode_remaining = 4
                    self.unicode_value = 0
                elif char in self._ESCAPES:
                    append_codepoint(ord(self._ESCAPES[char]))
                else:
                    self.invalid = True
                continue
            if char == "\\":
                self.escaped = True
            elif char == '"':
                self.ended = True
                if self.pending_high_surrogate is not None:
                    output.append("\uFFFD")
                    self.pending_high_surrogate = None
            elif ord(char) < 0x20:
                self.invalid = True
            else:
                if self.pending_high_surrogate is not None:
                    output.append("\uFFFD")
                    self.pending_high_surrogate = None
                output.append(char)
        return "".join(output)


def _normalize_response(response, finish, allowed_subjects, subject_hint):
    if finish == "length":
        return None, ("解答内容超出本次输出长度，未保存任何结果。图片仍保留在当前对话中；"
                      "请指定要讲解的小问或要求简明解法后，再点击“发送并分析”，无需重新上传图片。")
    data = llm.extract_json(response)
    if not isinstance(data, dict):
        return None, "图片分析结果暂时无法解析，请换一张更清晰的图片后重试"

    image_status = data.get("image_status")
    if image_status not in _IMAGE_STATUSES:
        image_status = "needs_crop"
    question = _text(data.get("question"), 8000)
    image_note = _text(data.get("image_note"), 1200)
    if image_status == "ready" and not question:
        image_status = "needs_crop"
        image_note = image_note or "没有识别到完整题干，请补拍题目文字和图中条件。"

    subject = _canonical_subject(data.get("subject") or subject_hint)
    subject_confidence = data.get("subject_confidence")
    if subject not in allowed_subjects:
        subject = "跨学科" if "跨学科" in allowed_subjects else (subject_hint or "")
        subject_confidence = "low"
    elif subject_confidence not in ("high", "medium", "low"):
        subject_confidence = "medium"

    student_work = _text(data.get("student_work"), 5000)
    work_present = data.get("student_work_present") is True or bool(student_work)
    assessment = data.get("work_assessment")
    if assessment not in _WORK_ASSESSMENTS:
        assessment = "uncertain" if work_present else "not_shown"
    if not work_present:
        assessment = "not_shown"
    difficulty = _difficulty_stars(data.get("difficulty"))

    subquestions = []
    raw_subquestions = data.get("subquestions")
    if isinstance(raw_subquestions, list):
        remaining_solution = 40000
        for index, part in enumerate(raw_subquestions[:12]):
            if not isinstance(part, dict):
                continue
            label = _text(part.get("label"), 40) or "（%s）" % (index + 1)
            part_question = _text(part.get("question") or part.get("prompt"), 1800)
            part_answer = _text(part.get("answer"), 2400)
            raw_part_solution = part.get("solution")
            part_solution_limit = min(8000, remaining_solution)
            part_solution = _text(raw_part_solution, part_solution_limit)
            remaining_solution = max(0, remaining_solution - len(part_solution))
            part_difficulty = _difficulty_stars(part.get("difficulty"))
            part_knowledge_tags = _labels(part.get("knowledge_tags"), limit=5)
            part_method_tags = _labels(part.get("method_tags"), limit=5)
            part_core_method = _text(part.get("core_method"), 600)
            if not any((part_question, part_answer, part_solution,
                        part_knowledge_tags, part_method_tags, part_core_method)):
                continue
            subquestions.append({
                "label": label,
                "question": part_question,
                "answer": part_answer,
                "solution": part_solution,
                "difficulty": part_difficulty,
                "knowledge_tags": part_knowledge_tags,
                "method_tags": part_method_tags,
                "core_method": part_core_method,
            })

    if difficulty is None:
        part_ratings = [part["difficulty"] for part in subquestions
                        if part["difficulty"] is not None]
        if part_ratings:
            difficulty = max(part_ratings)

    knowledge_tags = _labels(data.get("knowledge_tags"), limit=5)
    if not knowledge_tags:
        knowledge_tags = _labels(
            [tag for part in subquestions for tag in part["knowledge_tags"]], limit=5)
    method_tags = _labels(data.get("method_tags"), limit=5)
    if not method_tags:
        method_tags = _labels(
            [tag for part in subquestions for tag in part["method_tags"]], limit=5)

    result = {
        "image_status": image_status,
        "image_note": image_note or ("图片中题目条件看起来完整。" if image_status == "ready"
                                      else "请补拍完整、清晰的单题图片。"),
        "question": question,
        "source_no": _text(data.get("source_no"), 80),
        "subject": subject,
        "subject_confidence": subject_confidence,
        "student_work_present": work_present,
        "student_work": student_work,
        "work_assessment": assessment,
        "assessment_note": _text(data.get("assessment_note"), 1200),
        "answer": _text(data.get("answer"), 4000),
        "solution": _text(data.get("solution"), 80000),
        "difficulty": difficulty,
        "knowledge_tags": knowledge_tags,
        "method_tags": method_tags,
        "core_method": _text(data.get("core_method"), 1000),
        "subquestions": subquestions,
    }
    result["save_allowed"] = bool(image_status == "ready" and question and subject)
    if image_status != "ready":
        result.update(answer="", solution="", knowledge_tags=[], method_tags=[],
                      core_method="", subquestions=[])
        result["save_allowed"] = False
    return result, ""


def analyze_image(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                  api_url, api_key, model, usage_hook=None):
    """Analyze one image and return a validated, transient result; this never writes data."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        return None, "请选择一道题目的图片后再继续"
    if mime_type not in set(_IMAGE_MIME_TYPES.values()):
        return None, "图片解题仅支持 PNG、JPG 或 WEBP 图片"

    allowed_subjects = set(supported_subjects())
    subject_hint = _canonical_subject(subject_hint)
    if subject_hint and subject_hint not in allowed_subjects:
        return None, "学科提示无效，请重新选择或留空让助手自动识别"
    student_prompt = _text(student_prompt, 1000)
    prompt = render_prompt_text(
        "student.image_problem_analysis.v1",
        subject_hint=subject_hint or "未指定，请从图片判断",
        student_prompt=student_prompt or "无额外要求",
    )
    image_part = {
        "type": "image_url",
        "image_url": {"url": "data:%s;base64,%s" % (
            mime_type, base64.b64encode(bytes(image_bytes)).decode("ascii"))},
    }
    response, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}, image_part],
        max_tokens=32768, timeout=120, retries=1, usage_hook=usage_hook,
        stage="assistant.image_problem_analysis")
    if error:
        return None, f"图片分析失败：{error}"
    return _normalize_response(response, finish, allowed_subjects, subject_hint)


def analyze_image_stream(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                         api_url, api_key, model, usage_hook=None,
                         thinking_mode="default", max_tokens=32768):
    """Stream answer/solution string fields while keeping JSON and image transient."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        yield {"type": "error", "error": "请选择一道题目的图片后再继续", "retryable": False}
        return
    if mime_type not in set(_IMAGE_MIME_TYPES.values()):
        yield {"type": "error", "error": "图片解题仅支持 PNG、JPG 或 WEBP 图片", "retryable": False}
        return

    allowed_subjects = set(supported_subjects())
    subject_hint = _canonical_subject(subject_hint)
    if subject_hint and subject_hint not in allowed_subjects:
        yield {"type": "error", "error": "学科提示无效，请重新选择或留空让助手自动识别",
               "retryable": False}
        return
    if thinking_mode == "default":
        request_options = None
    elif thinking_mode == "low":
        request_options = {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    elif thinking_mode == "disabled":
        request_options = {"thinking": {"type": "disabled"}}
    else:
        yield {"type": "error", "error": "图片解题测试思考模式无效", "retryable": False}
        return
    try:
        max_tokens = max(256, min(32768, int(max_tokens)))
    except (TypeError, ValueError):
        max_tokens = 32768
    student_prompt = _text(student_prompt, 1000)
    prompt = render_prompt_text(
        "student.image_problem_analysis.v1",
        subject_hint=subject_hint or "未指定，请从图片判断",
        student_prompt=student_prompt or "无额外要求",
    )
    image_part = {
        "type": "image_url",
        "image_url": {"url": "data:%s;base64,%s" % (
            mime_type, base64.b64encode(bytes(image_bytes)).decode("ascii"))},
    }
    response_parts = []
    parse_prefix = ""
    readiness_checked = False
    answer_stream = _JSONTextFieldStream("answer")
    solution_stream = _JSONTextFieldStream("solution")
    finish = ""
    provider_stream = None
    stream_started = time.perf_counter()
    stream_metrics = {"transport": "unknown", "first_content_ms": None,
                      "upstream_sse_open_ms": None,
                      "first_reasoning_ms": None, "reasoning_char_count": 0,
                      "first_answer_delta_ms": None, "first_solution_delta_ms": None,
                      "public_delta_count": 0}

    def public_delta(event_type, text):
        if not text:
            return None
        elapsed_ms = max(0, round((time.perf_counter() - stream_started) * 1000))
        metric_key = "first_answer_delta_ms" if event_type == "answer_delta" \
            else "first_solution_delta_ms"
        if stream_metrics[metric_key] is None:
            stream_metrics[metric_key] = elapsed_ms
        stream_metrics["public_delta_count"] += 1
        return {"type": event_type, "text": text}

    try:
        provider_stream = llm.chat_stream(
            api_url, api_key, model, [{"type": "text", "text": prompt}, image_part],
            max_tokens=max_tokens, timeout=120, usage_hook=usage_hook,
            request_options=request_options,
            stage="assistant.image_problem_analysis")
        for event in provider_stream:
            if event.get("type") == "delta":
                text = event.get("content")
                if not isinstance(text, str) or not text:
                    continue
                response_parts.append(text)
                if not readiness_checked:
                    parse_prefix += text
                    status = _json_top_level_string_field(parse_prefix, "image_status")
                    question = _json_top_level_string_field(parse_prefix, "question")
                    if status == "ready" and question and question.strip():
                        readiness_checked = True
                        answer_delta = answer_stream.feed_prefix(parse_prefix)
                        solution_delta = solution_stream.feed_prefix(parse_prefix)
                        if answer_delta:
                            yield public_delta("answer_delta", answer_delta)
                        if solution_delta:
                            yield public_delta("solution_delta", solution_delta)
                        parse_prefix = ""
                else:
                    answer_delta = answer_stream.feed(text)
                    solution_delta = solution_stream.feed(text)
                    if answer_delta:
                        yield public_delta("answer_delta", answer_delta)
                    if solution_delta:
                        yield public_delta("solution_delta", solution_delta)
            elif event.get("type") == "thinking":
                yield {"type": "thinking"}
            elif event.get("type") == "transport":
                stream_metrics["transport"] = event.get("transport") or "unknown"
                if stream_metrics["transport"] == "sse" \
                        and stream_metrics["upstream_sse_open_ms"] is None:
                    stream_metrics["upstream_sse_open_ms"] = max(
                        0, round((time.perf_counter() - stream_started) * 1000))
                yield {"type": "transport", "transport": stream_metrics["transport"]}
            elif event.get("type") == "done":
                finish = str(event.get("finish_reason") or "").lower()
                for key in ("transport", "first_content_ms", "first_reasoning_ms",
                            "reasoning_char_count"):
                    if key in event:
                        stream_metrics[key] = event[key]
            elif event.get("type") == "error":
                stream_metrics["transport"] = event.get("transport") or stream_metrics["transport"]
                yield {"type": "stream_metrics", **stream_metrics}
                yield {"type": "error", "error": "图片分析失败：" + str(
                    event.get("error") or "模型流式请求失败"),
                    "error_code": event.get("error_code") or "provider_error",
                    "http_status": event.get("http_status"),
                    "retryable": event.get("retryable") is not False}
                return
    except Exception as exc:
        yield {"type": "error", "error": "图片分析失败：" + str(exc)[:300],
               "retryable": True}
        return
    finally:
        if provider_stream is not None:
            close = getattr(provider_stream, "close", None)
            if close:
                close()

    yield {"type": "stream_metrics", **stream_metrics}
    response = "".join(response_parts)
    result, error = _normalize_response(response, finish, allowed_subjects, subject_hint)
    if error:
        too_long = error.startswith("解答内容超出本次输出长度")
        yield {"type": "error", "error": error,
               "error_code": "output_too_long" if too_long else "analysis_invalid",
               "retryable": not too_long}
        return
    yield {"type": "complete", "analysis": result}
