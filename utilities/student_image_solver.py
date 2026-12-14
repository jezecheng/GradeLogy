"""Multimodal, one-shot analysis of a student's uploaded exercise image."""

import base64
import re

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
_DIFFICULTIES = frozenset({"基础", "中等", "较难", "无法判断"})
_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]")
_SUBJECT_ALIASES = {"政治": "道法", "道德与法治": "道法"}


def _canonical_subject(value):
    subject = normalize_subject(value)
    if subject.startswith(("初中", "高中")):
        subject = subject[2:]
    return _SUBJECT_ALIASES.get(subject, subject)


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
        max_tokens=7000, timeout=120, retries=1, usage_hook=usage_hook,
        stage="assistant.image_problem_analysis")
    if error:
        return None, f"图片分析失败：{error}"
    if finish == "length":
        return None, "分析结果过长，请重新上传单题图片或补充更具体的问题"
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
    difficulty = data.get("difficulty")
    if difficulty not in _DIFFICULTIES:
        difficulty = "无法判断"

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
        "solution": _text(data.get("solution"), 10000),
        "difficulty": difficulty,
        "knowledge_tags": _labels(data.get("knowledge_tags"), limit=5),
        "method_tags": _labels(data.get("method_tags"), limit=5),
        "core_method": _text(data.get("core_method"), 1000),
    }
    result["save_allowed"] = bool(image_status == "ready" and question and subject)
    if image_status != "ready":
        result.update(answer="", solution="", knowledge_tags=[], method_tags=[], core_method="")
        result["save_allowed"] = False
    return result, ""
