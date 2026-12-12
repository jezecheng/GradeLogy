"""按学生错题生成结构化变式题；所有模型输出都按固定 schema 校验。"""
import json

from .prompt_registry import get_prompt_text
from utilities import llm


VARIANT_PROMPT = get_prompt_text("student.variants.english")


def supports_subject(subject):
    """Only the canonical English subject is enabled in the first rollout."""
    return str(subject or "").strip().casefold() in {"英语", "english"}


def generate_variant_questions(stem, tags, subject, api_url, api_key, model, *,
                               usage_hook=None, selected_parts=None, mother_context=None):
    if not supports_subject(subject):
        return [], "错题变式题目前仅开放英语学科"
    if not isinstance(stem, str) or not stem.strip():
        return [], "题干为空，无法生成变式题"
    tag_list = [str(tag).strip() for tag in (tags or []) if str(tag).strip()][:12]
    if selected_parts is not None and not tag_list:
        return [], "所选小问没有已确认的考点标签，暂不能生成定向变式"
    targets = selected_parts if isinstance(selected_parts, list) and selected_parts else [{
        "part_key": "", "stem": stem.strip(), "tags": tag_list,
    }]
    if len(targets) > 12:
        return [], "本次选中小问较多，请缩小范围后再生成变式"
    targets = [{
        "part_key": str(part.get("part_key") or ""),
        "stem": str(part.get("stem") or "").strip()[:6000],
        "tags": [str(tag).strip() for tag in (part.get("tags") or []) if str(tag).strip()][:12],
    } for part in targets if isinstance(part, dict)]
    if not targets:
        return [], "没有可用于变式生成的已选小问"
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
    prompt = VARIANT_PROMPT.format(
        stem=stem.strip()[:8000], tags="、".join(tag_list) or "未匹配到明确考点",
        selected_parts=json.dumps(targets, ensure_ascii=False),
        mother_context=json.dumps(reference, ensure_ascii=False))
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
    if not isinstance(raw, list) or len(raw) != 3:
        return [], "AI 未返回恰好 3 道结构完整的变式题"
    variants = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            return [], "变式题格式无效，请重试"
        title, question, answer, solution = [
            str(item.get(field) or "").strip()
            for field in ("title", "stem", "answer", "solution")]
        if (not question or not answer or not solution or len(question) > 6000
                or len(answer) > 4000 or len(solution) > 8000):
            return [], "变式题缺少题干、答案或解析，或内容超过长度限制，请重试"
        variants.append({
            "title": title[:80] or f"变式{index}", "stem": question,
            "answer": answer, "solution": solution,
        })
    return variants, ""
