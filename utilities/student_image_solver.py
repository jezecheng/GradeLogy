"""Multimodal, one-shot analysis of a student's uploaded exercise image."""

import base64
import io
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
# 自检结论只保留三种状态：通过、发现不一致、无法独立复核。
_SELF_CHECK_STATUSES = frozenset({"verified", "failed", "unverifiable"})
# 服务端只复核能客观判断的部分：闭区间端点顺序、链式不等式端点顺序。
_INTERVAL_NUM = r"-?\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?"
# 端点常写成 \frac{98}{3}，先还原成 98/3 再判定顺序。
_FRACTION_RE = re.compile(
    r"\\[dt]?frac\{(-?\d+(?:\.\d+)?)\}\{(-?\d+(?:\.\d+)?)\}")
_INTERVAL_RE = re.compile(rf"\[\s*({_INTERVAL_NUM})\s*,\s*({_INTERVAL_NUM})\s*\]")
_INTERVAL_CHAIN_RE = re.compile(
    rf"(?<![\d.])({_INTERVAL_NUM})\s*(?:≤|<|\\le|\\leq|\\leqslant)\s*"
    rf"[^,，。;；\n]{{0,30}}?(?:≤|<|\\le|\\leq|\\leqslant)\s*({_INTERVAL_NUM})")


def _interval_value(token):
    """把端点写成的小数或分数换算成浮点数，无法换算时返回 None。"""
    try:
        if "/" in token:
            low, high = token.split("/", 1)
            return float(low) / float(high) if float(high) else None
        return float(token)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _self_check_issues(answers):
    """服务端可独立复核的数值问题：答案区间写反了端点。"""
    issues = []
    for text in answers:
        text = _FRACTION_RE.sub(r"\1/\2", str(text or ""))
        for low, high in _INTERVAL_RE.findall(text):
            left, right = _interval_value(low), _interval_value(high)
            if left is not None and right is not None and left > right:
                issues.append("答案区间 $[%s, %s]$ 的下限大于上限，请核对端点。" % (low, high))
        for low, high in _INTERVAL_CHAIN_RE.findall(text):
            left, right = _interval_value(low), _interval_value(high)
            if left is not None and right is not None and left > right:
                issues.append("答案不等式 $%s \\le \\cdots \\le %s$ 的端点顺序反了，请核对。"
                              % (low, high))
    return issues


def _self_check_block(data, answers):
    """合并模型自报的自检结果与服务端复核，返回 (self_check, verification)。"""
    raw = data.get("self_check") if isinstance(data, dict) else None
    status, issues = "unverified", []
    if isinstance(raw, dict):
        value = str(raw.get("status") or "").strip().lower()
        if value in _SELF_CHECK_STATUSES:
            status = value
        for item in (raw.get("issues") or [])[:5] if isinstance(raw.get("issues"), list) else []:
            text = _text(item, 300)
            if text:
                issues.append(text)
    server_issues = [text for text in _self_check_issues(answers) if text not in issues]
    issues.extend(server_issues)
    # 服务端能独立发现的问题一定是错；模型自报的问题在它自称通过时也算不通过。
    if server_issues or (issues and status == "verified"):
        status = "failed"
    return ({"status": status, "issues": issues[:5]},
            "failed" if status == "failed" else ("verified" if status == "verified" else "unverified"))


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


# 服务端二次压缩：学生手机直出的原图通常几千像素、十几 MB，模型只需要
# 能看清题干的分辨率，因此超大图先在这里缩小，避免上传被拒或请求过慢。
# 题干里的上下标、分数线和几何标注比正文更早糊掉，所以长边放到 2048，
# 并且无论体积是否达标都不再缩到 1200 以下：宁可略超 1MB，也不牺牲可读性。
SERVER_IMAGE_MAX_EDGE = 2048
SERVER_IMAGE_MIN_EDGE = 1200
SERVER_IMAGE_TARGET_BYTES = 1024 * 1024 - 1
# 质量阶梯下限保 78：70 对细笔画、小数点伤害明显，容易把 x₁ 读成 x。
SERVER_IMAGE_QUALITIES = (85, 82, 78)


def optimize_image(image_bytes, mime_type, *, max_edge=SERVER_IMAGE_MAX_EDGE,
                   target_bytes=SERVER_IMAGE_TARGET_BYTES,
                   min_edge=SERVER_IMAGE_MIN_EDGE):
    """把过大的原图压到模型需要的大小；失败时原样返回，不阻断解题。

    返回字典中的 ``bytes`` / ``mime_type`` 是真正发给模型的图片，
    ``original_bytes`` / ``stored_bytes`` / ``elapsed_ms`` 用于记录耗时与大小。
    """
    original_bytes = bytes(image_bytes)
    result = {
        "bytes": original_bytes, "mime_type": mime_type,
        "original_bytes": len(original_bytes), "stored_bytes": len(original_bytes),
        "width": 0, "height": 0, "quality": 0, "optimized": False,
        "elapsed_ms": 0, "error": "",
    }
    if mime_type not in set(_IMAGE_MIME_TYPES.values()) or not original_bytes:
        return result
    started = time.perf_counter()
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(original_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            width, height = image.size
            result.update(width=width, height=height)
            needs_resize = max(width, height) > max_edge
            if len(original_bytes) <= target_bytes and not needs_resize:
                return result
            has_alpha = image.mode in ("RGBA", "LA", "PA") or (
                image.mode == "P" and "transparency" in image.info)
            if has_alpha:
                image = image.convert("RGBA")
                canvas = Image.new("RGB", image.size, "#ffffff")
                canvas.paste(image, mask=image.split()[-1])
                image = canvas
            else:
                image = image.convert("RGB")
            scale = min(1.0, max_edge / float(max(width, height)))
            best = None
            for _ in range(6):
                size = (max(1, round(width * scale)), max(1, round(height * scale)))
                frame = image if size == image.size else image.resize(size, Image.LANCZOS)
                reached = False
                for quality in SERVER_IMAGE_QUALITIES:
                    buffer = io.BytesIO()
                    frame.save(buffer, format="JPEG", quality=quality, optimize=True)
                    data = buffer.getvalue()
                    if best is None or len(data) < len(best[0]):
                        best = (data, size[0], size[1], quality)
                    if len(data) <= target_bytes:
                        reached = True
                        break
                if reached:
                    break
                # 长边已经到底限就不再缩：再压只会把上下标和分数线糊掉。
                if max(size) * 0.8 < min_edge:
                    break
                scale *= 0.8
        if best is not None and len(best[0]) < len(original_bytes):
            data, out_width, out_height, out_quality = best
            result.update(bytes=data, mime_type="image/jpeg",
                          stored_bytes=len(data), optimized=True,
                          width=out_width, height=out_height, quality=out_quality)
    except Exception as exc:  # Pillow 缺失或图片异常时退回原始字节
        result["error"] = str(exc)[:200]
    result["elapsed_ms"] = max(0, round((time.perf_counter() - started) * 1000))
    return result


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
    if data.get("reasoning_mode") in ("fast", "deep"):
        # 记录这次解答用的是快档还是深度推理，学生端据此显示「深度推理」标记。
        result["reasoning_mode"] = data["reasoning_mode"]
    result["save_allowed"] = bool(image_status == "ready" and question and subject)
    if image_status != "ready":
        result.update(answer="", solution="", knowledge_tags=[], method_tags=[],
                      core_method="", subquestions=[])
        result["save_allowed"] = False
    # 自检只对已给出答案的完整题目有意义；不完整的图片不标「待核实」。
    if image_status == "ready":
        answers = [result["answer"]] + [part["answer"] for part in subquestions]
        result["self_check"], result["verification"] = _self_check_block(data, answers)
    else:
        result["self_check"], result["verification"] = {"status": "unverified", "issues": []}, "unverified"
    return result, ""


def analyze_image(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                  api_url, api_key, model, usage_hook=None, ocr_config=None,
                  thinking_mode="default", disable_thinking=False):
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
    if ocr_config:
        return _analyze_two_stage(
            image_part, ocr_config=ocr_config, subject_hint=subject_hint,
            student_prompt=student_prompt, api_url=api_url, api_key=api_key,
            model=model, usage_hook=usage_hook, allowed_subjects=allowed_subjects,
            thinking_mode=thinking_mode, disable_thinking=disable_thinking)
    request_options, mode_error = _request_options_for(
        model, thinking_mode, disable_thinking)
    if mode_error:
        return None, mode_error
    response, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}, image_part],
        max_tokens=32768, timeout=120, retries=1, usage_hook=usage_hook,
        request_options=request_options,
        stage="assistant.image_problem_analysis")
    if error:
        return None, f"图片分析失败：{error}"
    analysis, error = _normalize_response(response, finish, allowed_subjects, subject_hint)
    if analysis is not None:
        analysis["reasoning_mode"] = "fast" if request_options else "deep"
    return analysis, error


def _analyze_two_stage(image_part, *, ocr_config, subject_hint, student_prompt,
                       api_url, api_key, model, usage_hook, allowed_subjects,
                       thinking_mode="default", disable_thinking=False):
    """非流式版本的两阶段分析：视觉识别题干，文本模型解题。

    非流式多用于网关不支持 SSE 时的兜底，学生本来就在等整段结果，
    因此默认保留思考，不为了抢先出字牺牲正确率。
    """
    ocr_options, mode_error = _request_options_for(
        ocr_config.get("model"), thinking_mode, disable_thinking)
    if mode_error:
        return None, mode_error
    ocr_response, finish, error = llm.chat(
        ocr_config["api_url"], ocr_config["api_key"], ocr_config["model"],
        [{"type": "text", "text": render_prompt_text("student.image_question_ocr.v1")},
         image_part],
        max_tokens=8192, timeout=120, retries=1, usage_hook=usage_hook,
        request_options=ocr_options, stage="assistant.image_question_ocr")
    if error:
        return None, f"题目识别失败：{error}"
    normalized, error = _normalize_response(
        ocr_response, finish, allowed_subjects, subject_hint)
    if error:
        return None, error
    if normalized["image_status"] != "ready":
        return normalized, ""
    data1 = llm.extract_json(ocr_response)
    prompt = render_prompt_text(
        "student.image_problem_text_analysis.v1",
        subject_hint=subject_hint or "未指定，请从题干判断",
        student_prompt=student_prompt or "无额外要求",
        question_text=normalized["question"],
    )
    answer_options, mode_error = _request_options_for(
        model, thinking_mode, disable_thinking)
    if mode_error:
        return None, mode_error
    answer_response, finish, error = llm.chat(
        api_url, api_key, model, prompt, max_tokens=32768, timeout=120, retries=1,
        usage_hook=usage_hook, request_options=answer_options,
        stage="assistant.image_problem_text_analysis")
    if error:
        return None, f"解答生成失败：{error}"
    combined = dict(data1) if isinstance(data1, dict) else {}
    data2 = llm.extract_json(answer_response)
    if isinstance(data2, dict):
        combined.update(data2)
    combined.update(image_status="ready", question=normalized["question"],
                    reasoning_mode="fast" if answer_options else "deep")
    return _normalize_response(
        json.dumps(combined, ensure_ascii=False), finish, allowed_subjects, subject_hint)


def _default_thinking_options(model):
    """默认关闭模型思考，让题干和答案尽早出现在学生端。

    只在已知支持该开关的模型上发送参数，未知模型保持原样，避免网关因
    不认识的字段直接报错。调用方仍可整体关闭这一行为。
    """
    name = str(model or "").lower()
    if any(key in name for key in ("qwen", "qwq")):
        return {"enable_thinking": False}
    if any(key in name for key in ("doubao", "volc", "deepseek", "glm", "zhipu", "hunyuan")):
        return {"thinking": {"type": "disabled"}}
    return None


def _request_options_for(model, thinking_mode, disable_thinking):
    """把 QA 思考模式映射为请求参数；返回 (options, error)。"""
    if thinking_mode == "default":
        return (_default_thinking_options(model) if disable_thinking else None), ""
    if thinking_mode == "low":
        return {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}, ""
    if thinking_mode == "disabled":
        return {"thinking": {"type": "disabled"}}, ""
    return None, "图片解题测试思考模式无效"


def _stream_two_stage(image_bytes, mime_type, *, ocr_config, subject_hint,
                      student_prompt, api_url, api_key, model, usage_hook,
                      thinking_mode, max_tokens, disable_thinking, allowed_subjects):
    """先由视觉模型流式识别题干，再由文本模型流式给出答案与解析。

    题干 JSON 只包含 image_status/image_note/question/source_no/student_work，
    解析仍是增量 JSON，学生能在第一段时间就看到题干逐字出现。
    """
    image_part = {
        "type": "image_url",
        "image_url": {"url": "data:%s;base64,%s" % (
            mime_type, base64.b64encode(bytes(image_bytes)).decode("ascii"))},
    }
    started = time.perf_counter()
    metrics = {"transport": "unknown", "first_content_ms": None,
               "upstream_sse_open_ms": None, "first_reasoning_ms": None,
               "reasoning_char_count": 0, "first_question_delta_ms": None,
               "first_answer_delta_ms": None, "first_solution_delta_ms": None,
               "public_delta_count": 0}

    def elapsed_ms():
        return max(0, round((time.perf_counter() - started) * 1000))

    def public_delta(event_type, text):
        if not text:
            return None
        metric_key = {"question_delta": "first_question_delta_ms",
                      "answer_delta": "first_answer_delta_ms",
                      "solution_delta": "first_solution_delta_ms"}.get(event_type)
        if metric_key and metrics[metric_key] is None:
            metrics[metric_key] = elapsed_ms()
        metrics["public_delta_count"] += 1
        return {"type": event_type, "text": text}

    def record_transport(transport):
        metrics["transport"] = transport or "unknown"
        if metrics["transport"] == "sse" and metrics["upstream_sse_open_ms"] is None:
            metrics["upstream_sse_open_ms"] = elapsed_ms()
        return {"type": "transport", "transport": metrics["transport"]}

    def record_done(event):
        if metrics["first_content_ms"] is None and "first_content_ms" in event:
            metrics["first_content_ms"] = event["first_content_ms"]
        if metrics["first_reasoning_ms"] is None and "first_reasoning_ms" in event:
            metrics["first_reasoning_ms"] = event["first_reasoning_ms"]
        metrics["reasoning_char_count"] += int(event.get("reasoning_char_count") or 0)

    ocr_options, mode_error = _request_options_for(
        ocr_config.get("model"), thinking_mode, disable_thinking)
    if mode_error:
        yield {"type": "error", "error": mode_error, "retryable": False}
        return

    raw_parts = []
    parse_prefix = ""
    status_known = False
    question_stream = _JSONTextFieldStream("question")
    finish = ""
    provider = None
    try:
        provider = llm.chat_stream(
            ocr_config["api_url"], ocr_config["api_key"], ocr_config["model"],
            [{"type": "text", "text": render_prompt_text("student.image_question_ocr.v1")},
             image_part],
            max_tokens=min(max_tokens, 8192), timeout=120, usage_hook=usage_hook,
            request_options=ocr_options, stage="assistant.image_question_ocr")
        for event in provider:
            event_type = event.get("type")
            if event_type == "delta":
                text = event.get("content")
                if not isinstance(text, str) or not text:
                    continue
                raw_parts.append(text)
                if not status_known:
                    parse_prefix += text
                    status = _json_top_level_string_field(parse_prefix, "image_status")
                    if status is None:
                        continue
                    status_known = True
                    pending, parse_prefix = parse_prefix, ""
                    if status != "ready":
                        continue
                    delta = question_stream.feed_prefix(pending)
                    if delta:
                        yield public_delta("question_delta", delta)
                elif status == "ready":
                    delta = question_stream.feed(text)
                    if delta:
                        yield public_delta("question_delta", delta)
            elif event_type == "thinking":
                yield {"type": "thinking"}
            elif event_type == "transport":
                yield record_transport(event.get("transport"))
            elif event_type == "done":
                finish = str(event.get("finish_reason") or "").lower()
                record_done(event)
            elif event_type == "error":
                yield {"type": "stream_metrics", **metrics}
                yield {"type": "error", "error": "题目识别失败：" + str(
                    event.get("error") or "模型流式请求失败"),
                    "error_code": event.get("error_code") or "provider_error",
                    "http_status": event.get("http_status"),
                    "retryable": event.get("retryable") is not False}
                return
    except Exception as exc:
        yield {"type": "error", "error": "题目识别失败：" + str(exc)[:300],
               "retryable": True}
        return
    finally:
        if provider is not None:
            close = getattr(provider, "close", None)
            if close:
                close()

    raw_question = "".join(raw_parts)
    data1 = llm.extract_json(raw_question)
    normalized1, error = _normalize_response(
        raw_question, finish, allowed_subjects, subject_hint)
    if error:
        yield {"type": "stream_metrics", **metrics}
        too_long = error.startswith("解答内容超出本次输出长度")
        yield {"type": "error", "error": error,
               "error_code": "output_too_long" if too_long else "analysis_invalid",
               "retryable": not too_long}
        return
    if normalized1["image_status"] != "ready":
        yield {"type": "stream_metrics", **metrics}
        yield {"type": "complete", "analysis": normalized1}
        return

    question_text = normalized1["question"]
    # 题干读出来之后再决定解答段要不要开思考：综合题值得多等一会儿，
    # 单一小问仍走快档，避免学生为等推理白耗时间。
    hint = str(data1.get("difficulty_hint") or "").strip().lower()
    solve_disable_thinking = disable_thinking and hint != "advanced"
    metrics["solve_thinking"] = "default" if solve_disable_thinking else "enabled"
    prompt = render_prompt_text(
        "student.image_problem_text_analysis.v1",
        subject_hint=subject_hint or "未指定，请从题干判断",
        student_prompt=student_prompt or "无额外要求",
        question_text=question_text,
    )
    answer_stream = _JSONTextFieldStream("answer")
    solution_stream = _JSONTextFieldStream("solution")
    raw_answer_parts = []
    finish = ""
    provider = None
    try:
        provider = llm.chat_stream(
            api_url, api_key, model, [{"type": "text", "text": prompt}],
            max_tokens=max_tokens, timeout=120, usage_hook=usage_hook,
            request_options=_request_options_for(model, thinking_mode, solve_disable_thinking)[0],
            stage="assistant.image_problem_text_analysis")
        for event in provider:
            event_type = event.get("type")
            if event_type == "delta":
                text = event.get("content")
                if not isinstance(text, str) or not text:
                    continue
                raw_answer_parts.append(text)
                answer_delta = answer_stream.feed(text)
                solution_delta = solution_stream.feed(text)
                if answer_delta:
                    yield public_delta("answer_delta", answer_delta)
                if solution_delta:
                    yield public_delta("solution_delta", solution_delta)
            elif event_type == "thinking":
                yield {"type": "thinking"}
            elif event_type == "transport":
                yield record_transport(event.get("transport"))
            elif event_type == "done":
                finish = str(event.get("finish_reason") or "").lower()
                record_done(event)
            elif event_type == "error":
                yield {"type": "stream_metrics", **metrics}
                yield {"type": "error", "error": "解答生成失败：" + str(
                    event.get("error") or "模型流式请求失败"),
                    "error_code": event.get("error_code") or "provider_error",
                    "http_status": event.get("http_status"),
                    "retryable": event.get("retryable") is not False}
                return
    except Exception as exc:
        yield {"type": "error", "error": "解答生成失败：" + str(exc)[:300],
               "retryable": True}
        return
    finally:
        if provider is not None:
            close = getattr(provider, "close", None)
            if close:
                close()

    combined = dict(data1) if isinstance(data1, dict) else {}
    data2 = llm.extract_json("".join(raw_answer_parts))
    if isinstance(data2, dict):
        combined.update(data2)
    combined.update(image_status="ready", question=question_text,
                    reasoning_mode="fast" if solve_disable_thinking else "deep")
    result, error = _normalize_response(
        json.dumps(combined, ensure_ascii=False), finish, allowed_subjects, subject_hint)
    yield {"type": "stream_metrics", **metrics}
    if error:
        too_long = error.startswith("解答内容超出本次输出长度")
        yield {"type": "error", "error": error,
               "error_code": "output_too_long" if too_long else "analysis_invalid",
               "retryable": not too_long}
        return
    yield {"type": "complete", "analysis": result}


def analyze_image_stream(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                         api_url, api_key, model, usage_hook=None,
                         thinking_mode="default", max_tokens=32768,
                         disable_thinking=True, ocr_config=None):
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
    request_options, mode_error = _request_options_for(
        model, thinking_mode, disable_thinking)
    if mode_error:
        yield {"type": "error", "error": mode_error, "retryable": False}
        return
    if ocr_config:
        # 配置了视觉识别模型时，题干先由视觉模型出，解题交给文本模型。
        yield from _stream_two_stage(
            image_bytes, mime_type, ocr_config=ocr_config,
            subject_hint=subject_hint, student_prompt=student_prompt,
            api_url=api_url, api_key=api_key, model=model,
            usage_hook=usage_hook, thinking_mode=thinking_mode,
            max_tokens=max_tokens, disable_thinking=disable_thinking,
            allowed_subjects=allowed_subjects)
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
    status_known = False
    question_stream = _JSONTextFieldStream("question")
    answer_stream = _JSONTextFieldStream("answer")
    solution_stream = _JSONTextFieldStream("solution")
    public_fields_enabled = False
    finish = ""
    provider_stream = None
    stream_started = time.perf_counter()
    stream_metrics = {"transport": "unknown", "first_content_ms": None,
                      "upstream_sse_open_ms": None,
                      "first_reasoning_ms": None, "reasoning_char_count": 0,
                      "first_question_delta_ms": None,
                      "first_answer_delta_ms": None, "first_solution_delta_ms": None,
                      "public_delta_count": 0}

    def public_delta(event_type, text):
        if not text:
            return None
        elapsed_ms = max(0, round((time.perf_counter() - stream_started) * 1000))
        metric_key = {"question_delta": "first_question_delta_ms",
                      "answer_delta": "first_answer_delta_ms",
                      "solution_delta": "first_solution_delta_ms"}.get(event_type)
        if metric_key and stream_metrics[metric_key] is None:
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
                if not status_known:
                    # 只等 image_status 这个排在题目前的字段，而不是等整段题干结束。
                    parse_prefix += text
                    status = _json_top_level_string_field(parse_prefix, "image_status")
                    if status is None:
                        continue
                    status_known = True
                    public_fields_enabled = status == "ready"
                    pending, parse_prefix = parse_prefix, ""
                    if not public_fields_enabled:
                        continue
                    for stream, event_type in ((question_stream, "question_delta"),
                                               (answer_stream, "answer_delta"),
                                               (solution_stream, "solution_delta")):
                        delta = stream.feed_prefix(pending)
                        if delta:
                            yield public_delta(event_type, delta)
                elif public_fields_enabled:
                    question_delta = question_stream.feed(text)
                    answer_delta = answer_stream.feed(text)
                    solution_delta = solution_stream.feed(text)
                    if question_delta:
                        yield public_delta("question_delta", question_delta)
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
