"""学生自主错题的单题识别、轻量考点匹配与解答生成。"""
from .prompt_registry import get_prompt_text
import json
import re

from utilities import kg_text, llm
from utilities.pdfgrade import _file_parts


MANUAL_QUESTION_PROMPT = get_prompt_text("legacy.student_manual_questions.manual_question_prompt")

MANUAL_SOLUTION_PROMPT = get_prompt_text("legacy.student_manual_questions.manual_solution_prompt")


def extract_single_question(path, api_url, api_key, model, *, usage_hook=None):
    """复用现有 PDF/图片视觉输入与 LLM 记录通道，要求单题切图。"""
    parts, error = _file_parts(path, "自主错题")
    if error:
        return None, error
    content = [{"type": "text", "text": MANUAL_QUESTION_PROMPT}]
    for index, part in enumerate(parts, 1):
        content.extend([{"type": "text", "text": f"【上传页 {index}】"}, part])
    reply, finish, error = llm.chat(
        api_url, api_key, model, content, max_tokens=8192, timeout=120,
        retries=1, usage_hook=usage_hook, stage="student_manual_question_ocr")
    if error:
        return None, f"试题识别失败：{error}"
    if finish == "length":
        return None, "题干识别结果过长，请缩小裁剪范围后重试"
    data = llm.extract_json(reply)
    raw_questions = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(raw_questions, list) or not raw_questions:
        return None, "未能识别出题干，请上传更清晰的单题图片"
    if len(raw_questions) != 1 or not isinstance(raw_questions[0], dict):
        return None, "检测到多道题目，请一次裁剪并上传一道题"
    raw = raw_questions[0]
    stems = [str(raw.get("stem") or "").strip()]
    subquestions = []
    for part in raw.get("subquestions") or []:
        if isinstance(part, dict) and str(part.get("stem") or "").strip():
            no = str(part.get("no") or "").strip()
            part_stem = str(part["stem"]).strip()
            stems.append((f"{no} " if no else "") + part_stem)
            subquestions.append({"label": no, "question": part_stem})
    stem = "\n".join(value for value in stems if value)
    if not stem:
        return None, "未能识别出有效题干，请上传更清晰的单题图片"
    if len(stem) > 8000:
        return None, "识别出的题干过长，请裁剪到一道题后重新上传"
    # 小问结构单独返回，保存时按母题 + 小问入库，供错题详情页逐问标记。
    return {"stem": stem, "source_no": str(raw.get("no") or "").strip(),
            "subquestions": subquestions}, ""


def generate_solution(stem, subject, api_url, api_key, model, *, usage_hook=None):
    """生成带不确定性说明的参考解答；失败不阻止保存 OCR 题干。"""
    prompt = MANUAL_SOLUTION_PROMPT.format(subject=subject, stem=stem[:8000])
    reply, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}],
        max_tokens=4096, timeout=120, retries=1, usage_hook=usage_hook,
        stage="student_manual_question_solution")
    if error:
        return {"answer": "", "solution": ""}, error
    if finish == "length":
        return {"answer": "", "solution": ""}, "解答生成被截断"
    data = llm.extract_json(reply)
    if not isinstance(data, dict):
        return {"answer": "", "solution": ""}, "解答格式无法解析"
    answer = str(data.get("answer") or "").strip()[:4000]
    solution = str(data.get("solution") or "").strip()[:8000]
    return {"answer": answer, "solution": solution}, ""


def _bigrams(value):
    return {value[index:index + 2] for index in range(max(0, len(value) - 1))}


def match_knowledge_nodes(db, student_id, course_id, subject, stem, *, limit=3):
    """在学生课程已关联图谱及内置学科种子中，按名称/别名确定性匹配考点。"""
    course = db.execute(
        "SELECT 1 FROM enrollments WHERE student_id=? AND course_id=?",
        (student_id, course_id)).fetchone()
    if not course:
        return []
    graph_ids = [row[0] for row in db.execute(
        "SELECT DISTINCT g.id FROM knowledge_graphs g WHERE g.subject=? AND ("
        "g.name LIKE '%-CN-Math-Taxonomy' OR g.id IN ("
        "SELECT cg.graph_id FROM course_knowledge_graphs cg WHERE cg.course_id=?)) "
        "ORDER BY g.id", (subject, course_id))]
    if not graph_ids:
        return []
    placeholders = ",".join("?" for _ in graph_ids)
    text = kg_text.normalize_concept(stem)
    text_grams = _bigrams(text)
    matches = []
    for row in db.execute(
            f"SELECT id,graph_id,name,normalized,definition,aliases FROM kg_nodes "
            f"WHERE graph_id IN ({placeholders})", graph_ids):
        names = [str(row["name"] or ""), str(row["normalized"] or "")]
        try:
            aliases = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            aliases = []
        if isinstance(aliases, list):
            names.extend(str(alias) for alias in aliases if isinstance(alias, str))
        normalized_names = [kg_text.normalize_concept(name) for name in names if name]
        normalized_names = [name for name in normalized_names if len(name) >= 2]
        score, reason = 0.0, ""
        for name in normalized_names:
            if name and name in text:
                candidate = min(0.99, 0.84 + len(name) * 0.006)
                if candidate > score:
                    score, reason = candidate, "名称或别名命中"
            else:
                grams = _bigrams(name)
                overlap = len(grams & text_grams) / max(1, len(grams))
                candidate = overlap * 0.72
                if candidate > score:
                    score, reason = candidate, "名称片段相似"
        if score < 0.45:
            definition = kg_text.normalize_concept(row["definition"] or "")
            if len(definition) >= 5 and definition in text:
                score, reason = 0.68, "定义短语命中"
        if score >= 0.45:
            matches.append({"node_id": row["id"], "graph_id": row["graph_id"],
                            "name": row["name"], "definition": row["definition"] or "",
                            "score": round(score, 3), "reason": reason})
    matches.sort(key=lambda item: (-item["score"], item["name"], item["node_id"]))
    unique, seen = [], set()
    for match in matches:
        key = kg_text.normalize_concept(match["name"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(match)
        if len(unique) >= max(1, min(int(limit), 3)):
            break
    return unique
