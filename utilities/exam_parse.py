# -*- coding: utf-8 -*-
"""考试 OCR 与题目解析模块。

与作业（lecture）完全独立的链路，核心函数 exam_scope_parse() 支持两种上传模式：

- mode='split'  分开上传：exam_pdf 是纯试卷（题干完整），answer_pdf 是单独答案页
- mode='combined' 一体上传：一份 PDF 同时含题干和答案（prompt 会指示 AI 只提取题干，忽略答案）

设计：
- 复用 pdfgrade.py 的 _file_parts / MAX_STEM_CHARS / llm.chat / llm.extract_json
- 不碰作业的 analyze_answer_pdf，是独立的 exam_scope_parse
- scope 输出结构与作业一致（key/no/stem/hint/subquestions），方便后续复用知识点标签等能力
"""

import logging
import math
import re

from .prompt_registry import get_prompt_text
from . import llm
from .exam_analysis import confidence
from .pdfgrade import _file_parts, MAX_STEM_CHARS

log = logging.getLogger("gradelogy.exam_parse")


# ---------------------------------------------------------------------------
# 考试专用 scope prompt —— 区分一体 / 分开两种场景
# ---------------------------------------------------------------------------

EXAM_SCOPE_SPLIT_PROMPT = get_prompt_text("exam.deconstruct.pdf_split")

EXAM_SCOPE_COMBINED_PROMPT = get_prompt_text("exam.deconstruct.pdf_combined")


EXAM_SCOPE_TEXT_PROMPT = get_prompt_text("exam.deconstruct.docx")

TEXT_CHUNK_CHARS = 12000


def _as_num(val, default=0.0):
    """安全转浮点数。"""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


# 图片需求检测关键词
_IMAGE_KEYWORDS = {
    # 通用
    "如图": "图片",
    "如下图": "图片",
    "见图": "图片",
    "图中": "图片",
    "图所示": "图片",
    "图示": "图片",
    "下图": "图片",
    "上图": "图片",
    "右图": "图片",
    "左图": "图片",
    "图甲": "图片",
    "图乙": "图片",
    "图丙": "图片",
    "图1": "图片",
    "图2": "图片",
    "图一": "图片",
    "图二": "图片",
    # 物理
    "电路图": "电路图",
    "电路如图": "电路图",
    "电路": "电路图",
    "滑动变阻器": "电路图",
    "电流表": "电路图",
    "电压表": "电路图",
    "开关闭合": "电路图",
    "串联": "电路图",
    "并联": "电路图",
    "光路图": "光路图",
    "入射光": "光路图",
    "折射": "光路图",
    "反射": "光路图",
    "力的示意图": "受力分析图",
    "受力分析": "受力分析图",
    "斜面": "力学图",
    "滑轮": "力学图",
    "杠杆": "力学图",
    # 化学
    "实验装置": "实验装置图",
    "装置图": "实验装置图",
    "仪器": "实验仪器图",
    "试管": "实验仪器图",
    "烧杯": "实验仪器图",
    "酒精灯": "实验仪器图",
    "集气瓶": "实验仪器图",
    "锥形瓶": "实验仪器图",
    "长颈漏斗": "实验仪器图",
    # 数学
    "几何图形": "几何图形",
    "三角形ABC": "几何图形",
    "四边形": "几何图形",
    "圆O": "几何图形",
    "直角三角形": "几何图形",
    "平行四边形": "几何图形",
    "梯形": "几何图形",
    "坐标系": "函数图像",
    "函数图像": "函数图像",
    "图象": "函数图像",
    "抛物线": "函数图像",
    # 生物
    "显微镜": "显微镜图",
    "细胞结构": "细胞结构图",
    "生态系统": "生态图",
}


def _detect_image_need(stem, parent_stem=""):
    """检测题干是否可能需要图片。
    
    返回 (needs_image: bool, image_type: str)
    """
    combined = (stem + " " + parent_stem).lower()
    
    for keyword, img_type in _IMAGE_KEYWORDS.items():
        if keyword.lower() in combined:
            return True, img_type
    
    return False, ""


def normalise_scope_items(raw):
    """把 AI 返回的题目 JSON 标准化为系统 scope 结构。

    PDF 与 DOCX 两条链路共用；只接受列表，非字典条目会被忽略。
    """
    out = []
    for q in raw or []:
        if not isinstance(q, dict):
            continue
        parent_index = len(out) + 1
        parent_key = f"q{len(out)}"
        source_no = str(q.get("no", "")).strip()
        parent_stem = str(q.get("stem", "")).strip()[:MAX_STEM_CHARS]
        raw_parts = q.get("subquestions") or []
        subs = []
        if isinstance(raw_parts, list):
            for part in raw_parts:
                if not isinstance(part, dict):
                    continue
                part_stem = str(part.get("stem", "")).strip()[:MAX_STEM_CHARS]
                needs_img, img_type = _detect_image_need(part_stem, parent_stem)
                subs.append({
                    "key": f"{parent_key}.{len(subs) + 1}",
                    "no": f"{parent_index}.{len(subs) + 1}",
                    "source_no": str(part.get("no", "")).strip(),
                    "parent_key": parent_key,
                    "parent_no": str(parent_index),
                    "hint": str(part.get("hint", "")).strip(),
                    "stem": part_stem,
                    "stem_confidence": confidence(part.get("stem_confidence")) if
                                       len(str(part.get("stem") or "")) <= MAX_STEM_CHARS else None,
                    "needs_image": needs_img or part.get("needs_image") is True,
                    "image_type": img_type,
                })
        # 对于无小问的母题也检测图片需求
        needs_img, img_type = _detect_image_need(parent_stem)
        out.append({
            "key": parent_key,
            "no": str(parent_index),
            "source_no": source_no,
            "max": _as_num(q.get("max"), 0.0),
            "hint": str(q.get("hint", "")).strip(),
            "stem": parent_stem,
            "stem_confidence": confidence(q.get("stem_confidence")) if
                               len(str(q.get("stem") or "")) <= MAX_STEM_CHARS else None,
            "subquestions": subs,
            "needs_image": needs_img or q.get("needs_image") is True,
            "image_type": img_type,
        })

    # 题号连续性校验：检查 source_no 是否有跳号或断裂，发出警告
    source_numbers = []
    for parent in out:
        for sq in parent.get("subquestions") or []:
            sn = str(sq.get("source_no") or "")
            match = re.search(r"(\d+)", sn)
            if match:
                source_numbers.append((int(match.group(1)), parent["key"], sq["key"]))
        else:
            sn = str(parent.get("source_no") or "")
            match = re.search(r"(\d+)", sn)
            if match:
                source_numbers.append((int(match.group(1)), parent["key"], parent["key"]))
    if source_numbers:
        source_numbers.sort(key=lambda x: x[0])
        gaps = []
        for i in range(1, len(source_numbers)):
            expected = source_numbers[i - 1][0] + 1
            actual = source_numbers[i][0]
            if actual > expected:
                gaps.append(f"{expected}-{actual - 1}")
        if gaps:
            log.warning("题号连续性校验：检测到可能漏题，缺失题号 %s", ", ".join(gaps))
    return out


def exam_scope_parse(exam_pdf, api_url, api_key, model,
                     answer_pdf=None, mode="split",
                     max_tokens=32768, pages=None, usage_hook=None):
    """从考试 PDF 中识别题目层级，返回 (questions, error)。

    参数：
        exam_pdf:    试卷 PDF 路径（分开模式必传；一体模式这里就是那份一体 PDF）
        answer_pdf:  答案 PDF 路径（仅分开模式可传，一体模式忽略）
        mode:        "split"（分开上传）或 "combined"（一体上传）
        pages:       要发送的页码（1 起）；None 表示整份文件

    每个母题依次编号 1、2……；有小问时用 1.1、1.2…… 生成独立 scope 项。
    返回 questions 结构：
        [{"key":"q0","no":"1","source_no":"原卷号","hint":"考查点","stem":"母题干",
          "subquestions":[{"key":"q0.1","no":"1.1","source_no":"(1)",
                           "hint":"...","stem":"...",
                           "parent_key":"q0","parent_no":"1"}]}]
    """
    # 1. 选 prompt
    if mode == "combined":
        prompt = EXAM_SCOPE_COMBINED_PROMPT
    else:
        prompt = EXAM_SCOPE_SPLIT_PROMPT

    # 2. 渲染试卷 PDF
    parts, err = _file_parts(exam_pdf, "考试试卷", pages)
    if err:
        return None, err

    # 3. 一体模式：只发试卷（那份一体 PDF）
    #    分开模式：如果传了 answer_pdf，也附上答案页让 AI 知道题号位置（不依赖答案内容）
    content = [{"type": "text", "text": prompt},
               {"type": "text", "text": f"考试试卷，共 {len(parts)} 页："}]
    page_numbers = sorted(set(pages)) if pages and len(set(pages)) == len(parts) else list(range(1, len(parts) + 1))
    for page_no, part in zip(page_numbers, parts):
        content += [{"type": "text", "text": f"【考试试卷原 PDF 第 {page_no} 页】"}, part]

    if mode == "split" and answer_pdf:
        answer_parts, aerr = _file_parts(answer_pdf, "教师版答案")
        if not aerr:
            content.append({"type": "text", "text": f"\n教师版答案（仅用于辅助定位题号，不要把答案文字塞进题干），共 {len(answer_parts)} 页："})
            for page_no, part in enumerate(answer_parts, 1):
                content += [{"type": "text", "text": f"【教师版答案原 PDF 第 {page_no} 页】"}, part]

    # 4. 调 AI
    page_count = len(parts)
    reply, finish, err = llm.chat(api_url, api_key, model, content,
                                  max_tokens=max_tokens, timeout=120, retries=1,
                                  usage_hook=usage_hook, stage=f"exam_scope_text:{page_count}p")
    if err:
        return None, f"AI 分析失败：{err}"
    if finish == "length":
        return None, "AI 题目识别输出被截断，请减少范围后重试。"

    # 5. 解析 JSON
    data = llm.extract_json(reply)
    raw = data.get("questions") if isinstance(data, dict) else None
    if not raw:
        if finish == "length":
            return None, "AI 输出被截断（题目数太多），请减少范围后重试。"
        return None, "AI 没有识别出题目清单，请重试；也可先确认试卷 PDF 是否清晰。"

    # 6. 标准化 scope 项（复用作业 analyzer 的扁平结构）
    out = normalise_scope_items(raw)
    if not out:
        return None, "AI 没有识别出题目"
    return out, ""


def _text_chunks(text, limit=TEXT_CHUNK_CHARS):
    """按空行分段并打包成不超过 limit 字符的文本块。"""
    text = (text or "").strip()
    if not text:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, buffer, size = [], [], 0
    for paragraph in paragraphs:
        while len(paragraph) > limit:
            head, paragraph = paragraph[:limit], paragraph[limit:]
            if buffer:
                chunks.append("\n\n".join(buffer))
                buffer, size = [], 0
            chunks.append(head)
        if buffer and size + len(paragraph) + 2 > limit:
            chunks.append("\n\n".join(buffer))
            buffer, size = [], 0
        buffer.append(paragraph)
        size += len(paragraph) + 2
    if buffer:
        chunks.append("\n\n".join(buffer))
    return chunks


def _merge_scope_chunks(collected, items):
    """按 source_no 合并分段识别结果，重复题保留文字更完整的版本。"""
    parent_index = {}
    for pos, item in enumerate(collected):
        source_no = str(item.get("source_no") or "").strip()
        if source_no and source_no not in parent_index:
            parent_index[source_no] = pos
    for item in items or []:
        source_no = str(item.get("source_no") or "").strip()
        pos = parent_index.get(source_no) if source_no else None
        if pos is None:
            if source_no:
                parent_index[source_no] = len(collected)
            collected.append(item)
            continue
        base = collected[pos]
        if len(item.get("stem") or "") > len(base.get("stem") or ""):
            base["stem"] = item["stem"]
            base["stem_confidence"] = item.get("stem_confidence")
        if not base.get("hint") and item.get("hint"):
            base["hint"] = item["hint"]
        if item.get("needs_image"):
            base["needs_image"] = True
        subs = base.setdefault("subquestions", [])
        sub_index = {str(s.get("source_no") or "").strip(): i
                     for i, s in enumerate(subs) if str(s.get("source_no") or "").strip()}
        for sub in item.get("subquestions") or []:
            sub_no = str(sub.get("source_no") or "").strip()
            sub_pos = sub_index.get(sub_no) if sub_no else None
            if sub_pos is None:
                if sub_no:
                    sub_index[sub_no] = len(subs)
                subs.append(sub)
                continue
            existing = subs[sub_pos]
            if len(sub.get("stem") or "") > len(existing.get("stem") or ""):
                existing["stem"] = sub["stem"]
                existing["stem_confidence"] = sub.get("stem_confidence")
            if not existing.get("hint") and sub.get("hint"):
                existing["hint"] = sub["hint"]
            if sub.get("needs_image"):
                existing["needs_image"] = True
    return collected


def _rekey_scope(questions):
    """合并后重新生成连续 key/no，保证小问与母题编号一致。"""
    for parent_index, parent in enumerate(questions, 1):
        parent_key = f"q{parent_index - 1}"
        parent["key"] = parent_key
        parent["no"] = str(parent_index)
        parent.pop("parent_key", None)
        parent.pop("parent_no", None)
        subs = parent.get("subquestions") or []
        for sub_index, sub in enumerate(subs, 1):
            sub["key"] = f"{parent_key}.{sub_index}"
            sub["no"] = f"{parent_index}.{sub_index}"
            sub["parent_key"] = parent_key
            sub["parent_no"] = str(parent_index)
    return questions


def exam_scope_parse_text(text, api_url, api_key, model, mode="split",
                          max_tokens=32768, usage_hook=None):
    """从 DOCX 提取的纯文字识别题目结构，返回 (questions, error)。

    长文档按 TEXT_CHUNK_CHARS 分段调用，再按 source_no 合并去重。
    """
    chunks = _text_chunks(text)
    if not chunks:
        return None, "DOCX 中没有可解析的文字"

    prompt = EXAM_SCOPE_TEXT_PROMPT
    collected = []
    for index, chunk in enumerate(chunks, 1):
        content = [
            {"type": "text", "text": prompt},
            {"type": "text", "text": f"试卷文字，第 {index}/{len(chunks)} 段："},
            {"type": "text", "text": chunk},
        ]
        reply, finish, err = llm.chat(api_url, api_key, model, content,
                                      max_tokens=max_tokens, timeout=120, retries=1,
                                      usage_hook=usage_hook,
                                      stage=f"exam_scope_text:{len(chunks)}s")
        if err:
            return None, f"AI 分析失败：{err}"
        if finish == "length":
            return None, "AI 题目识别输出被截断，请减少范围后重试。"
        data = llm.extract_json(reply)
        raw = data.get("questions") if isinstance(data, dict) else None
        if not raw:
            continue
        _merge_scope_chunks(collected, normalise_scope_items(raw))

    if not collected:
        return None, "AI 没有识别出题目清单，请确认 DOCX 是否只有文字版试题。"
    return _rekey_scope(collected), ""



# ---------------------------------------------------------------------------
# 答案文字提取；完整教学分析在附图完成后单独进行
# ---------------------------------------------------------------------------

EXAM_ANSWER_EXTRACT_PROMPT = get_prompt_text("exam.deconstruct.answer_pdf")


EXAM_ANSWER_TEXT_PROMPT = (
    "你是阅卷助理。输入是从教师版答案 DOCX 中提取的全部文字；随后给出已识别的题目结构（JSON）。\n"
    + EXAM_ANSWER_EXTRACT_PROMPT.split("\n", 1)[1]
).replace("答案 PDF", "答案文字")


def _answer_keys(questions):
    """把题目结构压平成需要提取答案的 key 列表。"""
    keys_to_extract = []
    for q in questions or []:
        subs = q.get("subquestions") or []
        if subs:
            for sub in subs:
                keys_to_extract.append({
                    "key": sub["key"],
                    "no": sub.get("no", ""),
                    "source_no": sub.get("source_no", ""),
                    "parent_source_no": q.get("source_no", q.get("no", "")),
                    "parent_stem": q.get("stem", "")[:MAX_STEM_CHARS],
                    "stem": sub.get("stem", "")[:MAX_STEM_CHARS]
                })
        else:
            keys_to_extract.append({
                "key": q["key"],
                "no": q.get("no", ""),
                "source_no": q.get("source_no", ""),
                "stem": q.get("stem", "")[:MAX_STEM_CHARS]
            })
    return keys_to_extract


def exam_answer_extract(answer_pdf, questions, api_url, api_key, model,
                        max_tokens=32768, pages=None, usage_hook=None):
    """从答案 PDF 中提取标准答案并匹配到题目，返回 (answers_dict, error)。

    参数：
        answer_pdf:  答案 PDF 路径
        questions:   已识别的题目结构（exam_scope_parse 返回的 questions）
        其他参数同 exam_scope_parse

    返回 answers_dict 结构：
        {"q0.1": {"answer": "...", "answer_confidence": 95,
                   "answer_needs_image": False, "answer_image_type": ""}, ...}
    """
    import json as _json

    if not answer_pdf:
        return None, "未提供答案 PDF"

    # 1. 渲染答案 PDF
    parts, err = _file_parts(answer_pdf, "教师版答案", pages)
    if err:
        return None, err

    # 2. 构建 prompt
    # 只提取需要答案的 key（小问或无小问的母题）
    keys_to_extract = _answer_keys(questions)

    questions_json = _json.dumps(keys_to_extract, ensure_ascii=False, indent=2)

    content = [
        {"type": "text", "text": EXAM_ANSWER_EXTRACT_PROMPT},
        {"type": "text", "text": f"教师版答案，共 {len(parts)} 页："}
    ]
    for page_no, part in enumerate(parts, 1):
        content += [{"type": "text", "text": f"【教师版答案本次输入第 {page_no} 页】"}, part]
    content.append({"type": "text", "text": f"\n已识别的题目结构（请按 key 匹配）：\n{questions_json}"})

    # 3. 调 AI
    page_count = len(parts)
    reply, finish, err = llm.chat(api_url, api_key, model, content,
                                  max_tokens=max_tokens, timeout=120, retries=1,
                                  usage_hook=usage_hook, stage=f"exam_answer_extract:{page_count}p")
    if err:
        return None, f"AI 分析失败：{err}"
    if finish == "length":
        return None, "AI 答案文字输出被截断，请减少题目数量后重试。"

    # 4. 解析 JSON
    data = llm.extract_json(reply)
    raw = data.get("answers") if isinstance(data, dict) else None
    if not raw:
        if finish == "length":
            return None, "AI 输出被截断，请减少题目数量后重试。"
        return None, "AI 没有识别出答案，请确认答案 PDF 是否清晰。"
    return _parse_answers(raw), ""


def _parse_answers(raw):
    """把 AI 返回的 answers 列表转换成按 key 索引的答案字典。"""
    answers_dict = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        if not key:
            continue

        # 提取信心指数
        answer_confidence = confidence(item.get("answer_confidence"))

        # 提取图片需求
        needs_image = item.get("answer_needs_image") is True
        image_type = str(item.get("answer_image_type", "")).strip() if needs_image else ""

        answers_dict[key] = {
            "answer": str(item.get("answer", "")).strip(),
            "answer_confidence": answer_confidence,
            "confidence": answer_confidence,
            "answer_needs_image": needs_image,
            "answer_image_type": image_type,
            "full_score": _parse_full_score(item.get("full_score")),
            "scoring_points": _parse_scoring_points(item.get("scoring_points")),
            "grading_rules": _parse_grading_rules(item.get("grading_rules")),
            "ai_generated": True,  # 标记为 AI 生成
        }
    return answers_dict


def exam_answer_extract_text(answer_text, questions, api_url, api_key, model,
                             max_tokens=32768, usage_hook=None):
    """从教师版答案 DOCX 的纯文字中提取答案，返回 (answers_dict, error)。"""
    import json as _json

    chunks = _text_chunks(answer_text)
    if not chunks:
        return None, "答案 DOCX 中没有可解析的文字"

    keys_to_extract = _answer_keys(questions)
    questions_json = _json.dumps(keys_to_extract, ensure_ascii=False, indent=2)
    collected = {}
    for index, chunk in enumerate(chunks, 1):
        content = [
            {"type": "text", "text": EXAM_ANSWER_TEXT_PROMPT},
            {"type": "text", "text": f"教师版答案文字，第 {index}/{len(chunks)} 段："},
            {"type": "text", "text": chunk},
            {"type": "text", "text": f"\n已识别的题目结构（请按 key 匹配）：\n{questions_json}"},
        ]
        reply, finish, err = llm.chat(api_url, api_key, model, content,
                                      max_tokens=max_tokens, timeout=120, retries=1,
                                      usage_hook=usage_hook,
                                      stage=f"exam_answer_text:{len(chunks)}s")
        if err:
            return None, f"AI 分析失败：{err}"
        if finish == "length":
            return None, "AI 答案文字输出被截断，请减少题目数量后重试。"
        data = llm.extract_json(reply)
        raw = data.get("answers") if isinstance(data, dict) else None
        if not raw:
            continue
        for key, value in _parse_answers(raw).items():
            existing = collected.get(key)
            if not existing or len(value.get("answer") or "") > len(existing.get("answer") or ""):
                collected[key] = value
    if not collected:
        return None, "AI 没有识别出答案，请确认答案 DOCX 是否包含答案文字。"
    return collected, ""



def _parse_full_score(value):
    """解析满分分值，返回有效数值或 None。"""
    if value is None:
        return None
    try:
        score = float(value)
        if math.isfinite(score) and 0 < score <= 100:
            return round(score, 1) if score != int(score) else int(score)
    except (TypeError, ValueError):
        pass
    return None


def _parse_scoring_points(points):
    """解析评分点列表，确保格式规范。"""
    if not isinstance(points, list):
        return []
    result = []
    for item in points:
        if not isinstance(item, dict):
            continue
        point = str(item.get("point", "")).strip()
        if not point:
            continue
        try:
            score = float(item.get("score", 0))
            if not math.isfinite(score) or score < 0:
                score = 0
            score = round(score, 1) if score != int(score) else int(score)
        except (TypeError, ValueError):
            score = 0
        keywords = []
        raw_keywords = item.get("keywords")
        if isinstance(raw_keywords, list):
            for kw in raw_keywords:
                if isinstance(kw, str) and kw.strip():
                    keywords.append(kw.strip()[:100])
        result.append({
            "point": point[:500],
            "score": score,
            "keywords": keywords[:20]
        })
    return result[:15]  # 最多 15 个评分点


def _parse_grading_rules(rules):
    """解析批改规则，确保格式规范。"""
    if not isinstance(rules, dict):
        return {}
    result = {}
    
    # 部分给分原则
    partial = rules.get("partial_credit")
    if isinstance(partial, str) and partial.strip():
        result["partial_credit"] = partial.strip()[:500]
    
    # 常见错误
    common_errors = rules.get("common_errors")
    if isinstance(common_errors, list):
        errors = []
        for err in common_errors:
            if isinstance(err, str) and err.strip():
                errors.append(err.strip()[:200])
        if errors:
            result["common_errors"] = errors[:10]
    
    # 等价答案
    equivalents = rules.get("equivalent_answers")
    if isinstance(equivalents, list):
        eq_list = []
        for eq in equivalents:
            if isinstance(eq, str) and eq.strip():
                eq_list.append(eq.strip()[:200])
        if eq_list:
            result["equivalent_answers"] = eq_list[:10]
    
    return result


def merge_answers_to_questions(questions, answers_dict):
    """将提取的答案合并到题目结构中。

    返回更新后的 questions（原地修改）。
    """
    for q in questions:
        subs = q.get("subquestions") or []
        if subs:
            for sub in subs:
                key = sub.get("key", "")
                if key in answers_dict:
                    sub.update(answers_dict[key])
        else:
            key = q.get("key", "")
            if key in answers_dict:
                q.update(answers_dict[key])
    return questions


def build_source_no_map(questions):
    """从 scope_candidates 构建「小分表题号 → scope key」的一一映射。

    小分表的题号列通常是 1,2,3,...67 的连续数字，对应每道小题的 source_no 字段。
    此函数遍历 scope 中的所有母题和子题，把 source_no（题号）→ key 的映射关系
    整理成扁平字典，供后续小分表导入时直接查表。

    Args:
        questions: exam_scope_parse 返回的 scope_candidates 列表

    Returns:
        dict: {题号(int): {"key": str, "parent_no": str, "parent_hint": str,
                           "sub_hint": str, "needs_image": bool, "is_listening": bool}}
    """
    import json as _json

    def _is_listening(parent_hint, parent_stem=""):
        text = f"{parent_hint} {parent_stem}"
        return "听" in text or "listen" in text.lower() or "listening" in text.lower()

    mapping = {}
    for parent in questions or []:
        p_no = str(parent.get("no", ""))
        p_hint = parent.get("hint", "")
        p_stem = parent.get("stem", "")
        listening = _is_listening(p_hint, p_stem)

        subs = parent.get("subquestions") or []
        if subs:
            for sub in subs:
                sn = sub.get("source_no")
                if sn and str(sn).isdigit():
                    mapping[int(sn)] = {
                        "key": sub["key"],
                        "parent_no": p_no,
                        "parent_hint": p_hint,
                        "sub_hint": sub.get("hint", ""),
                        "needs_image": bool(sub.get("needs_image", False)),
                        "is_listening": listening,
                    }
        else:
            sn = parent.get("source_no")
            if sn and str(sn).isdigit():
                mapping[int(sn)] = {
                    "key": parent["key"],
                    "parent_no": p_no,
                    "parent_hint": p_hint,
                    "sub_hint": "(独立题)",
                    "needs_image": bool(parent.get("needs_image", False)),
                    "is_listening": listening,
                }
    return mapping


# ---------------------------------------------------------------------------
# 单题重新生成元数据 prompt
# ---------------------------------------------------------------------------

REGENERATE_METADATA_PROMPT = (
    "你是阅卷助理。请根据以下题目信息，重新生成难度、知识点标签和解题步骤。\n\n"
    "题目信息：\n"
    "- 题干：{stem}\n"
    "- 标准答案：{answer}\n\n"
    "请只输出 JSON，不要输出解释或代码块标记：\n"
    '{{"difficulty":1-5的整数（1=简单，5=很难）,'
    '"tags":["知识点1","知识点2"],'
    '"solution":"解题思路和步骤（逐步说明）",'
    '"confidence":0-100的整数（你对结果的信心）}}\n\n'
    "规则：\n"
    "1. difficulty 评估标准：1=直接套公式，2=单步变换，3=两三步推理，4=多步综合，5=竞赛/压轴难度\n"
    "2. tags 是具体知识点，如「欧姆定律」「摩擦起电」「二次函数」，不要写「物理」「数学」这类大类\n"
    "3. solution 要简洁但完整，包含关键公式和步骤，不要重复题干\n"
    "4. confidence 表示你对生成结果的信心，考虑题干清晰度、答案完整度等因素"
)


def regenerate_question_metadata(question, api_url, api_key, model, usage_hook=None):
    """单独重新生成一道题的难度、知识点、解题步骤。

    Args:
        question: 题目字典（含 stem、answer 等）
        api_url, api_key, model: AI 配置
        usage_hook: 可选的用量记录回调

    Returns:
        (result_dict, error_string)
        result_dict 包含: difficulty, tags, solution, confidence
    """
    stem = question.get("stem", "").strip()
    answer = question.get("answer", "").strip()
    
    if not stem:
        return None, "题干为空"
    
    prompt = REGENERATE_METADATA_PROMPT.format(stem=stem, answer=answer or "（未提供答案）")
    
    content = [{"type": "text", "text": prompt}]
    
    reply, finish, err = llm.chat(api_url, api_key, model, content,
                                  max_tokens=2000, timeout=60, retries=1,
                                  usage_hook=usage_hook)
    if err:
        return None, f"AI 请求失败：{err}"
    
    data = llm.extract_json(reply)
    if not isinstance(data, dict):
        return None, "AI 返回格式错误"
    
    # 解析结果
    difficulty = data.get("difficulty", 3)
    if not isinstance(difficulty, int) or difficulty < 1 or difficulty > 5:
        difficulty = 3
    
    tags = data.get("tags", [])
    if not isinstance(tags, list):
        tags = []
    tags = [str(t).strip() for t in tags if t][:5]  # 最多 5 个标签
    
    solution = str(data.get("solution", "")).strip()
    
    confidence = data.get("confidence", 80)
    if not isinstance(confidence, (int, float)) or confidence < 0 or confidence > 100:
        confidence = 80
    
    return {
        "difficulty": difficulty,
        "tags": tags,
        "solution": solution,
        "confidence": int(confidence),
    }, ""
