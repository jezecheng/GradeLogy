"""按学生错题生成结构化变式题；所有模型输出都按固定 schema 校验。"""
from .prompt_registry import get_prompt_text
from utilities import llm


VARIANT_PROMPT = get_prompt_text("student.variants.english")


def supports_subject(subject):
    """Only the canonical English subject is enabled in the first rollout."""
    return str(subject or "").strip().casefold() in {"英语", "english"}


def generate_variant_questions(stem, tags, subject, api_url, api_key, model, *, usage_hook=None):
    if not supports_subject(subject):
        return [], "错题变式题目前仅开放英语学科"
    if not isinstance(stem, str) or not stem.strip():
        return [], "题干为空，无法生成变式题"
    tag_list = [str(tag).strip() for tag in (tags or []) if str(tag).strip()][:12]
    prompt = VARIANT_PROMPT.format(
        stem=stem.strip()[:8000], tags="、".join(tag_list) or "未匹配到明确考点")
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
