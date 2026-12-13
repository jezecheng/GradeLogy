"""按学生错题生成结构化变式题；所有模型输出都按固定 schema 校验。"""
import json

from .prompt_registry import render_prompt_text
from utilities import llm
from utilities.student_variant_types import QUESTION_TYPE_LABELS
from utilities.student_subjects import is_english


VARIANT_PROMPT_ID = "student.variants.english.v2"
QUESTION_TYPES = frozenset({"mixed", *QUESTION_TYPE_LABELS})
DIFFICULTIES = frozenset({"easier", "similar", "harder"})
DEFAULT_VARIANT_OPTIONS = {"question_type": "mixed", "difficulty": "similar", "count": 3}


def normalize_variant_options(values=None):
    """Validate the frozen request options, returning defaults for an absent body."""
    if values is None:
        values = {}
    if not isinstance(values, dict):
        return None, "变式题设置格式无效"
    if set(values) - set(DEFAULT_VARIANT_OPTIONS):
        return None, "包含不支持的变式题设置"
    options = dict(DEFAULT_VARIANT_OPTIONS)
    for name in ("question_type", "difficulty"):
        if name in values:
            value = values[name]
            allowed = QUESTION_TYPES if name == "question_type" else DIFFICULTIES
            if not isinstance(value, str) or value not in allowed:
                return None, f"{name} 设置无效"
            options[name] = value
    if "count" in values:
        value = values["count"]
        if type(value) is not int or not 1 <= value <= 5:
            return None, "count 必须是 1 到 5 之间的整数"
        options["count"] = value
    return options, ""


def _clean_tags(values):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(tag).strip() for tag in values if str(tag).strip()))


def supports_subject(subject):
    """Only English (including known course aliases) is enabled in the first rollout."""
    return is_english(subject)


def generate_variant_questions(stem, tags, subject, api_url, api_key, model, *,
                               usage_hook=None, selected_parts=None, mother_context=None,
                               question_type="mixed", difficulty="similar", count=3):
    options, option_error = normalize_variant_options({
        "question_type": question_type, "difficulty": difficulty, "count": count})
    if option_error:
        return [], option_error
    if not supports_subject(subject):
        return [], "错题变式题目前仅开放英语学科"
    if not isinstance(stem, str) or not stem.strip():
        return [], "题干为空，无法生成变式题"
    tag_list = _clean_tags(tags)
    if selected_parts is None:
        targets = [{"part_key": "", "stem": stem.strip(), "tags": tag_list}]
    elif isinstance(selected_parts, list):
        targets = selected_parts
    else:
        return [], "所选小问格式无效，暂不能生成定向变式"
    if len(targets) > 12:
        return [], "本次选中小问较多，请缩小范围后再生成变式"
    targets = [{
        "part_key": str(part.get("part_key") or ""),
        "stem": str(part.get("stem") or "").strip()[:6000],
        "tags": _clean_tags(part.get("tags")),
    } for part in targets if isinstance(part, dict)]
    if not targets:
        return [], "没有可用于变式生成的已选小问"
    if selected_parts is not None:
        tag_list = list(dict.fromkeys(tag for part in targets for tag in part["tags"]))
    if not tag_list:
        return [], "所选小问没有已确认的考点标签，暂不能生成定向变式"
    if len(tag_list) > 60:
        return [], "本次目标考点标签较多，请缩小已选小问范围后再生成变式"
    reference = mother_context if isinstance(mother_context, dict) else {
        "role": "reference_only", "stem": str(mother_context or ""), "tags": []}
    reference_parts = [{
        "part_key": str(part.get("part_key") or ""),
        "stem": str(part.get("stem") or "").strip()[:6000],
        "answer": str(part.get("answer") or "").strip()[:4000],
        "solution": str(part.get("solution") or "").strip()[:6000],
        "role": "reference_only",
    } for part in (reference.get("parts") or []) if isinstance(part, dict)]
    reference = {"role": "reference_only", "parts": reference_parts,
                 "stem": str(reference.get("stem") or "")[:6000], "tags": [], "method_tags": []}
    prompt = render_prompt_text(
        VARIANT_PROMPT_ID,
        stem=stem.strip()[:8000], tags="、".join(tag_list) or "未匹配到明确考点",
        selected_parts=json.dumps(targets, ensure_ascii=False),
        mother_context=json.dumps(reference, ensure_ascii=False))
    prompt = (prompt.replace("[[QUESTION_TYPE]]", options["question_type"])
              .replace("[[DIFFICULTY]]", options["difficulty"])
              .replace("[[COUNT]]", str(options["count"])))
    reply, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}],
        max_tokens=8192, timeout=120, retries=1, usage_hook=usage_hook,
        stage="student_wrong_question_variants")
    if error:
        return [], f"变式题生成失败：{error}"
    if finish == "length":
        return [], "变式题输出被截断，请稍后重试"
    data = llm.extract_json(reply)
    raw = data.get("variants") if isinstance(data, dict) else None
    if not isinstance(raw, list) or len(raw) != options["count"]:
        return [], f"AI 未返回恰好 {options['count']} 道结构完整的变式题"
    allowed_concepts = set(tag_list)
    variants = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            return [], "变式题格式无效，请重试"
        raw_question_type = item.get("question_type")
        if options["question_type"] != "mixed" and raw_question_type != options["question_type"]:
            return [], "变式题题型与所选题型不一致"
        question_type = str(raw_question_type or "").strip().lower()
        if question_type not in QUESTION_TYPE_LABELS:
            return [], "变式题缺少有效的英语题型标记"
        tested_raw = item.get("tested_concepts")
        if not isinstance(tested_raw, list) or not tested_raw:
            return [], "变式题没有说明实际考查的选中考点"
        tested_concepts = list(dict.fromkeys(
            str(tag).strip() for tag in tested_raw if isinstance(tag, str) and str(tag).strip()))
        if not tested_concepts or not set(tested_concepts).issubset(allowed_concepts):
            return [], "变式题考点超出本次选中的标签范围"
        title, question, answer, solution = [
            str(item.get(field) or "").strip()
            for field in ("title", "stem", "answer", "solution")]
        if (not question or not answer or not solution or len(question) > 6000
                or len(answer) > 4000 or len(solution) > 8000):
            return [], "变式题缺少题干、答案或解析，或内容超过长度限制，请重试"
        variants.append({
            "title": title[:80] or f"变式{index}", "stem": question,
            "answer": answer, "solution": solution,
            "question_type": question_type,
            "question_type_label": QUESTION_TYPE_LABELS[question_type],
            "tested_concepts": tested_concepts,
        })
    return variants, ""
