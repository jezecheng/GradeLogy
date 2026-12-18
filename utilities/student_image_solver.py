"""Multimodal, one-shot analysis of a student's uploaded exercise image."""

import base64
import concurrent.futures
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


_PART_PAREN_RE = re.compile(r"[（(]\s*(\d{1,2})\s*[）)]")
_PART_DOTTED_RE = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})(?![\d.])")
_PART_CIRCLE_RE = re.compile(r"[①-⑳]")


def _count_part_markers(text):
    """数题干里成组出现的小问编号（（1）（2） / 1.1 1.2 / ①②），用于识别一题多小问。

    识别模型偶尔把带 1.1、1.2 之类小问的母题判成多道题；同一套编号里出现两个以上
    连续小问时按一题多小问继续，避免学生被迫反复裁图。小数（如 3.5、4.2）分属不同
    整数部分，不会误判。
    """
    if not text:
        return 0
    counts = []
    paren = set(match.group(1) for match in _PART_PAREN_RE.finditer(text))
    if len(paren) >= 2:
        counts.append(len(paren))
    dotted = set((major, minor) for major, minor in
                 (match.groups() for match in _PART_DOTTED_RE.finditer(text)))
    for major in {item[0] for item in dotted}:
        minors = {minor for parent, minor in dotted if parent == major}
        if len(minors) >= 2:
            counts.append(len(minors))
    circled = set(match.group(0) for match in _PART_CIRCLE_RE.finditer(text))
    if len(circled) >= 2:
        counts.append(len(circled))
    return max(counts) if counts else 0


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
    elif image_status == "multiple_questions" and _count_part_markers(question) >= 2:
        # 同一母题下带多个小问编号时按一题多小问处理，不让学生反复裁图。
        image_status = "ready"
        image_note = "已按同一道题的多个小问处理。"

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


# ---------- 综合题交叉验证 ----------
# 综合题由两路互不可见的解答交叉验证：答案一致就直接采信第一路，
# 不一致时才请终审模型独立裁决，避免每道题都多花一次调用。
# 仅供对照展示的第二份解析只保留节选，防止签名草稿令牌无限膨胀。
_VARIANT_SOLUTION_LIMIT = 8000
_REVIEW_ANSWER_LIMIT = 4000
_REVIEW_SOLUTION_LIMIT = 60000
_REVIEW_TIMEOUT = 180
_VERDICT_LABELS = {"adopt_a": "采纳解答 A", "adopt_b": "采纳解答 B",
                   "merged": "综合两路后给出新答案", "uncertain": "暂时无法定论"}


def _is_advanced(data):
    """难度提示为 advanced 的综合题才做双路交叉验证，基础题保持单路。"""
    hint = data.get("difficulty_hint") if isinstance(data, dict) else None
    return str(hint or "").strip().lower() == "advanced"


_ANSWER_NUMBER = r"-?\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?"
# 「0 ≤ MN ≤ 344/7」与「MN 的取值范围为 [0, 344/7]」是同一个答案，比较前统一成区间。
_ANSWER_CHAIN_RE = re.compile(
    rf"({_ANSWER_NUMBER})\s*(?:≤|<)[^≤<,;\[\]]{{0,20}}?(?:≤|<)\s*({_ANSWER_NUMBER})")
_ANSWER_FRACTION_RE = re.compile(r"\\[dt]?frac\{([^{}]+)\}\{([^{}]+)\}")
# 区间前后的中文说明（如「MN 的取值范围为」）不参与比较，只比数学内容。
_ANSWER_FILLER_RE = re.compile(
    r"的取值范围为|的取值范围是|的取值范围|取值范围为|取值范围|范围是|范围|答案|所以|因此|故|即|为|是")
# 区间前的变量（MN∈[0,1]）紧跟区间，比较时把变量记在区间后面。
_ANSWER_INTERVAL_VAR_RE = re.compile(r"([a-z]+)(\[[^\[\]]*\])")


def _answer_chain_key(match):
    """把不等式链折成闭区间，中间变量保留在 key 里，避免 x 与 y 的答案混同。"""
    variable = "".join(re.findall(r"[a-z]+", match.group(0)))
    return "[%s,%s]#%s" % (match.group(1), match.group(2), variable)


def _normalize_answer_text(value):
    """把答案压成可直接比较的形式：统一 LaTeX 噪声、全角符号与区间写法。"""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    text = text.replace("$", "").replace("\\left", "").replace("\\right", "")
    text = _ANSWER_FRACTION_RE.sub(r"\1/\2", text)
    text = re.sub(r"\\[dt]?frac", "frac", text)
    text = re.sub(r"\\[,;:! ]", "", text)
    text = re.sub(r"\\(?:leqslant|leq|le)(?![a-z])", "≤", text)
    text = re.sub(r"\\(?:geqslant|geq|ge)(?![a-z])", "≥", text)
    text = re.sub(r"\\in(?![a-z])", "∈", text)
    text = (text.replace("，", ",").replace("。", ".").replace("；", ";")
            .replace("＝", "=").replace("（", "(").replace("）", ")"))
    text = re.sub(r"\s+", "", text)
    text = _ANSWER_FILLER_RE.sub("", text)
    text = _ANSWER_CHAIN_RE.sub(_answer_chain_key, text)
    text = text.replace("∈", "")
    text = _ANSWER_INTERVAL_VAR_RE.sub(r"\2#\1", text)
    return text.strip(".,;")


def _answer_signature(analysis):
    """按「整题答案 + 逐小问答案」的顺序取出可比较的答案序列。"""
    values = [analysis.get("answer") or ""]
    values.extend(str(part.get("answer") or "")
                  for part in analysis.get("subquestions") or [])
    return [_normalize_answer_text(value) for value in values]


def _answers_agree(first, second):
    """两路答案是否一致；小问数量不同或任一非空答案不同都算不一致。"""
    left, right = _answer_signature(first), _answer_signature(second)
    if len(left) != len(right):
        return False
    pairs = [(a, b) for a, b in zip(left, right) if a or b]
    return all(a == b for a, b in pairs)


def _variant_payload(index, analysis, label, usage=None):
    """给学生对照用的单路快照；解析只留节选，答案保留完整。"""
    payload = {
        "index": index,
        "label": label,
        "answer": analysis.get("answer") or "",
        "solution": _text(analysis.get("solution"), _VARIANT_SOLUTION_LIMIT),
        "subquestions": [{"label": part.get("label") or "",
                          "answer": part.get("answer") or ""}
                         for part in analysis.get("subquestions") or []],
        "verification": analysis.get("verification") or "unverified",
    }
    if usage:
        payload["usage"] = usage
    return payload


# 题卡里要标出每份回文的 token 消耗，这三个阶段分别对应解答 A、解答 B 与终审。
_USAGE_STAGE_FIRST = "assistant.image_problem_text_analysis"
_USAGE_STAGE_SECOND = "assistant.image_problem_text_analysis_second"
_USAGE_STAGE_REVIEW = "assistant.image_problem_cross_review"
_USAGE_STAGES = (_USAGE_STAGE_FIRST, _USAGE_STAGE_SECOND, _USAGE_STAGE_REVIEW)


def _usage_meter(usage_hook):
    """包一层用量回调：照旧转发给落库回调，同时按阶段累计 token 供题卡小字显示。

    第二路的用量事件由主线程补记，因此这里不需要加锁。
    """
    totals = {}

    def record(event):
        result = usage_hook(event) if usage_hook else None
        if isinstance(event, dict) and event.get("stage") in _USAGE_STAGES \
                and event.get("status") == "success":
            entry = totals.setdefault(event["stage"], {
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "model": ""})
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = event.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    entry[key] += value
            model = event.get("model")
            if isinstance(model, str) and model:
                entry["model"] = model
        return result

    return record, totals


def _usage_payload(totals, stage):
    """取出某一份回文的 token 消耗；没有数字时返回 None，前端就不显示小字。"""
    entry = totals.get(stage) if isinstance(totals, dict) else None
    if not entry or not entry.get("total_tokens"):
        return None
    payload = {"total_tokens": entry["total_tokens"]}
    for key in ("prompt_tokens", "completion_tokens"):
        if entry.get(key):
            payload[key] = entry[key]
    return payload


def _second_pass(*, prompt, question_text, base_data, subject_hint, allowed_subjects,
                 api_url, api_key, model, usage_hook, request_options,
                 max_tokens, reasoning_mode):
    """第二路独立解答：非流式、静默，只用于与第一路比对。

    usage 回调会写请求上下文里的数据库连接，只能由主线程调用，
    因此这里先把事件缓存下来，等主线程收完流再统一补记。
    """
    buffered = []

    def record(event):
        buffered.append(event)

    response, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}],
        max_tokens=max_tokens, timeout=120, retries=1,
        usage_hook=record if usage_hook else None, request_options=request_options,
        stage="assistant.image_problem_text_analysis_second")
    if error:
        return None, buffered, f"第二路解答失败：{error}"
    combined = dict(base_data) if isinstance(base_data, dict) else {}
    extra = llm.extract_json(response)
    if isinstance(extra, dict):
        combined.update(extra)
    combined.update(image_status="ready", question=question_text,
                    reasoning_mode=reasoning_mode)
    analysis, error = _normalize_response(
        json.dumps(combined, ensure_ascii=False), finish, allowed_subjects, subject_hint)
    if error:
        return None, buffered, error
    if not any(_answer_signature(analysis)):
        # 返回不可解析或压根没写答案时按失败处理：空答案不是「与第一路不一致」，
        # 否则会白请一次终审模型。
        return None, buffered, "第二路没有给出可用的答案"
    return analysis, buffered, ""


def _cross_review(*, question_text, subject, first, second, review_config,
                  usage_hook, max_tokens):
    """请终审模型在两份不一致的解答里独立裁决；返回 (review, error)。"""
    prompt = render_prompt_text(
        "student.image_problem_cross_review.v1",
        subject=subject or "未指定",
        question_text=question_text,
        answer_a=first.get("answer") or "（未给出答案）",
        solution_a=_text(first.get("solution"), _VARIANT_SOLUTION_LIMIT) or "（未给出解析）",
        answer_b=second.get("answer") or "（未给出答案）",
        solution_b=_text(second.get("solution"), _VARIANT_SOLUTION_LIMIT) or "（未给出解析）",
    )
    response, finish, error = llm.chat(
        review_config["api_url"], review_config["api_key"], review_config["model"],
        [{"type": "text", "text": prompt}],
        max_tokens=min(max_tokens or 32768, 32768), timeout=_REVIEW_TIMEOUT, retries=1,
        usage_hook=usage_hook, stage="assistant.image_problem_cross_review")
    if error:
        return None, f"终审模型调用失败：{error}"
    data = llm.extract_json(response)
    if not isinstance(data, dict):
        return None, "终审模型返回格式无法解析"
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in _VERDICT_LABELS:
        verdict = "uncertain"
    confidence = str(data.get("confidence") or "").strip().lower()
    return {
        "model": review_config["model"],
        "verdict": verdict,
        "confidence": confidence if confidence in ("high", "medium", "low") else "medium",
        "final_answer": _text(data.get("final_answer"), _REVIEW_ANSWER_LIMIT),
        "final_solution": _text(data.get("final_solution"), _REVIEW_SOLUTION_LIMIT),
        "reason": _text(data.get("reason"), 1200),
    }, ""


def _adopt_review(first, second, review):
    """按终审结论生成最终结果：裁决采纳哪一路就换成哪一路的答案与解析。

    裁决为 uncertain 表示终审自己也无法定论，此时不改写第一路结果，
    只在对照块里说明分歧，避免用低置信猜测替掉原本的解答。
    """
    verdict = review.get("verdict")
    if verdict not in ("adopt_a", "adopt_b", "merged"):
        return dict(first)
    source = second if verdict == "adopt_b" and isinstance(second, dict) else first
    adopted = dict(first)
    adopted["answer"] = (review.get("final_answer") or source.get("answer")
                         or first.get("answer") or "")
    adopted["solution"] = (review.get("final_solution") or source.get("solution")
                           or first.get("solution") or "")
    first_parts = first.get("subquestions") or []
    source_parts = source.get("subquestions") or []
    if source is not first and first_parts and len(first_parts) == len(source_parts):
        # 采纳第二路时把逐小问答案也搬过来；知识点与难度等标签仍沿用第一路。
        merged = []
        for part, other in zip(first_parts, source_parts):
            item = dict(part)
            item["answer"] = other.get("answer") or part.get("answer") or ""
            if other.get("solution"):
                item["solution"] = other["solution"]
            merged.append(item)
        adopted["subquestions"] = merged
    return adopted


def _settle_second_pass(executor, future, usage_hook, timeout=180):
    """等第二路收工并回收线程池，返回 (结果, 错误)。

    第二路把用量事件随结果一起带回来，必须回到主线程补记：
    请求上下文里的数据库连接不能跨线程写。超时就只能放弃这一次补记。
    """
    if future is None:
        return None, ""
    second, error = None, ""
    events = []
    try:
        second, received, error = future.result(timeout=timeout)
        if isinstance(received, list):
            events = received
    except Exception as exc:  # 第二路只是增强，异常不能让第一路白算
        error = f"第二路解答超时或异常：{exc}"[:200]
    finally:
        if executor is not None:
            executor.shutdown(wait=False)
        for event in events:
            if usage_hook:
                usage_hook(event)
    return second, error


def _run_cross_check(*, first, second, second_error, question_text, subject,
                     review_config, usage_hook, max_tokens, usage_totals=None):
    """比对两路解答，必要时请终审模型；边比对边 yield 进度事件，最终结果用 return 交回。

    生成器形式是为了让「正在请终审复核」的提示能在阻塞调用之前就发给学生；
    非流式调用用 _drain_cross_check 取回结果。
    """
    agreement = second is not None and _answers_agree(first, second)
    review = None
    review_error = ""
    result = first
    if second is None:
        message = "第二路独立解答未完成（%s），本次只采用第一路解答。" % (
            second_error or "模型请求失败")
    elif agreement:
        message = "两路独立解答的答案一致，已直接采信第一路。"
    elif review_config:
        # 先发提示再等终审：这段时间可能长达数分钟，学生不能只看到「正在比对」。
        yield {"type": "cross_check", "stage": "reviewing",
               "message": "两份答案不一致，正在请终审模型独立复核…"}
        review, review_error = _cross_review(
            question_text=question_text, subject=subject, first=first, second=second,
            review_config=review_config, usage_hook=usage_hook, max_tokens=max_tokens)
        if review is not None:
            review_usage = _usage_payload(usage_totals, _USAGE_STAGE_REVIEW)
            if review_usage:
                review["usage"] = review_usage
            result = _adopt_review(first, second, review)
            message = "两份答案不一致，终审模型已裁决：%s。" % _VERDICT_LABELS[review["verdict"]]
        else:
            message = "两份答案不一致，终审模型本次不可用；请对照两份解答自行核对。"
    else:
        message = "两份答案不一致，且未配置终审模型；请对照两份解答自行核对。"
    block = {
        "enabled": True,
        "agreement": agreement,
        "variants": [payload for payload in (
            _variant_payload(1, first, "解答 A",
                             _usage_payload(usage_totals, _USAGE_STAGE_FIRST)),
            _variant_payload(2, second, "解答 B",
                             _usage_payload(usage_totals, _USAGE_STAGE_SECOND))
            if second is not None else None,
        ) if payload],
        "review": review,
        "review_error": review_error,
        "message": message,
    }
    yield {"type": "cross_check", "stage": "compared", "agreement": agreement,
           "reviewed": review is not None, "message": message}
    result["cross_check"] = block
    return result


def _drain_cross_check(events):
    """非流式调用：跑完交叉验证生成器并取回最终结果（进度事件无人接收）。"""
    try:
        while True:
            next(events)
    except StopIteration as stop:
        return stop.value


def analyze_image(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                  api_url, api_key, model, usage_hook=None, ocr_config=None,
                  thinking_mode="default", disable_thinking=False,
                  review_config=None, cross_check=True):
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
            thinking_mode=thinking_mode, disable_thinking=disable_thinking,
            review_config=review_config, cross_check=cross_check)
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
                       thinking_mode="default", disable_thinking=False,
                       review_config=None, cross_check=True):
    """非流式版本的两阶段分析：视觉识别题干，文本模型解题。

    非流式多用于网关不支持 SSE 时的兜底，学生本来就在等整段结果，
    因此默认保留思考，不为了抢先出字牺牲正确率。
    """
    usage_hook, usage_totals = _usage_meter(usage_hook)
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
    # 综合题先并行起第二路独立解答，与第一路同时算，答案不一致再请终审。
    executor = None
    future = None
    reasoning_mode = "fast" if answer_options else "deep"
    if cross_check and _is_advanced(data1):
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            _second_pass, prompt=prompt, question_text=normalized["question"],
            base_data=data1, subject_hint=subject_hint, allowed_subjects=allowed_subjects,
            api_url=api_url, api_key=api_key, model=model, usage_hook=usage_hook,
            request_options=answer_options, max_tokens=32768,
            reasoning_mode=reasoning_mode)
    answer_response, finish, error = llm.chat(
        api_url, api_key, model, prompt, max_tokens=32768, timeout=120, retries=1,
        usage_hook=usage_hook, request_options=answer_options,
        stage="assistant.image_problem_text_analysis")
    if error:
        # 第一路已经失败，没必要继续等第二路；只给它 10 秒把已产生的用量补记掉。
        _settle_second_pass(executor, future, usage_hook, timeout=10)
        return None, f"解答生成失败：{error}"
    second, second_error = _settle_second_pass(executor, future, usage_hook)
    combined = dict(data1) if isinstance(data1, dict) else {}
    data2 = llm.extract_json(answer_response)
    if isinstance(data2, dict):
        combined.update(data2)
    combined.update(image_status="ready", question=normalized["question"],
                    reasoning_mode=reasoning_mode)
    result, error = _normalize_response(
        json.dumps(combined, ensure_ascii=False), finish, allowed_subjects, subject_hint)
    if error or result is None:
        return result, error
    if future is not None:
        result = _drain_cross_check(_run_cross_check(
            first=result, second=second, second_error=second_error,
            question_text=normalized["question"], subject=result.get("subject") or subject_hint,
            review_config=review_config, usage_hook=usage_hook, max_tokens=32768,
            usage_totals=usage_totals))
    return result, ""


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
                      thinking_mode, max_tokens, disable_thinking, allowed_subjects,
                      review_config=None, cross_check=True):
    """先由视觉模型流式识别题干，再由文本模型流式给出答案与解析。

    题干 JSON 只包含 image_status/image_note/question/source_no/student_work，
    解析仍是增量 JSON，学生能在第一段时间就看到题干逐字出现。
    """
    usage_hook, usage_totals = _usage_meter(usage_hook)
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
    solve_options = _request_options_for(model, thinking_mode, solve_disable_thinking)[0]
    # 综合题并行起第二路独立解答：与第一路同时算、互不可见，题卡里给出两份对照。
    executor = None
    cross_future = None
    if cross_check and hint == "advanced":
        yield {"type": "cross_check", "stage": "started",
               "message": "综合题：已并行发起第二份独立解答，稍后交叉核对答案…"}
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        cross_future = executor.submit(
            _second_pass, prompt=prompt, question_text=question_text, base_data=data1,
            subject_hint=subject_hint, allowed_subjects=allowed_subjects,
            api_url=api_url, api_key=api_key, model=model, usage_hook=usage_hook,
            request_options=solve_options, max_tokens=max_tokens,
            reasoning_mode="fast" if solve_disable_thinking else "deep")
    answer_stream = _JSONTextFieldStream("answer")
    solution_stream = _JSONTextFieldStream("solution")
    raw_answer_parts = []
    finish = ""
    provider = None
    try:
        provider = llm.chat_stream(
            api_url, api_key, model, [{"type": "text", "text": prompt}],
            max_tokens=max_tokens, timeout=120, usage_hook=usage_hook,
            request_options=solve_options,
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
                # 第一路已经失败，第二路不必等满；只补记它已经产生的用量。
                _settle_second_pass(executor, cross_future, usage_hook, timeout=10)
                yield {"type": "stream_metrics", **metrics}
                yield {"type": "error", "error": "解答生成失败：" + str(
                    event.get("error") or "模型流式请求失败"),
                    "error_code": event.get("error_code") or "provider_error",
                    "http_status": event.get("http_status"),
                    "retryable": event.get("retryable") is not False}
                return
    except Exception as exc:
        _settle_second_pass(executor, cross_future, usage_hook, timeout=10)
        yield {"type": "error", "error": "解答生成失败：" + str(exc)[:300],
               "retryable": True}
        return
    finally:
        if provider is not None:
            close = getattr(provider, "close", None)
            if close:
                close()

    yield {"type": "stream_metrics", **metrics}
    second, second_error = None, ""
    if cross_future is not None:
        yield {"type": "cross_check", "stage": "comparing",
               "message": "两份解答已生成，正在比对答案…"}
        second, second_error = _settle_second_pass(executor, cross_future, usage_hook)
    combined = dict(data1) if isinstance(data1, dict) else {}
    data2 = llm.extract_json("".join(raw_answer_parts))
    if isinstance(data2, dict):
        combined.update(data2)
    combined.update(image_status="ready", question=question_text,
                    reasoning_mode="fast" if solve_disable_thinking else "deep")
    result, error = _normalize_response(
        json.dumps(combined, ensure_ascii=False), finish, allowed_subjects, subject_hint)
    if error:
        too_long = error.startswith("解答内容超出本次输出长度")
        yield {"type": "error", "error": error,
               "error_code": "output_too_long" if too_long else "analysis_invalid",
               "retryable": not too_long}
        return
    if cross_future is not None:
        result = yield from _run_cross_check(
            first=result, second=second, second_error=second_error,
            question_text=question_text, subject=result.get("subject") or subject_hint,
            review_config=review_config, usage_hook=usage_hook, max_tokens=max_tokens,
            usage_totals=usage_totals)
    yield {"type": "complete", "analysis": result}


def analyze_image_stream(image_bytes, mime_type, *, subject_hint="", student_prompt="",
                         api_url, api_key, model, usage_hook=None,
                         thinking_mode="default", max_tokens=32768,
                         disable_thinking=True, ocr_config=None,
                         review_config=None, cross_check=True):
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
            allowed_subjects=allowed_subjects,
            review_config=review_config, cross_check=cross_check)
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
