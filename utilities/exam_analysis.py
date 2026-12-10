"""Analyze complete exam questions after OCR and figure attachment.

Readiness, model calls and optimistic result merging are separate. Unknown OCR
confidence or unresolved figures never count as high confidence. Teacher-confirmed
inputs can complete the gate, but generated suggestions never confirm themselves.
"""
import hashlib
import io
import json
import math
import os
import re

from PIL import Image

import config
from .prompt_registry import get_prompt_text
from . import llm
from .exam_images import image_paths, question_index
from .pdfgrade import MAX_FILE_MB, _image_part

ANALYSIS_FIELDS = ("difficulty", "difficulty_reason", "solution", "tags", "method", "method_tags")
GRADING_FIELDS = ("full_score", "scoring_points", "grading_rules")


# ---------------------------------------------------------------------------
# Tag 参考库（ground truth 风格，从 system_bank_questions 汇总）
# 同时用于 prompt 注入 + AI 输出归一化
# ---------------------------------------------------------------------------
REFERENCE_TAG_LIBRARY = {
    # 技能/场景类
    "skills": [
        "听力理解", "阅读理解", "完形填空", "选词填空", "首字母填空", "任务型阅读",
        "写作意图", "写作能力", "口头表达", "听说技能", "阅读技能", "写作技能",
    ],
    # 词性类
    "pos": [
        "冠词", "零冠词", "冠词辨析", "代词", "物主代词", "名词性物主代词",
        "名词", "可数名词", "不可数名词", "名词所有格",
        "形容词", "形容词比较级", "形容词最高级",
        "副词", "副词比较级", "副词最高级",
        "介词", "介词辨析", "连词", "情态动词",
    ],
    # 语法点类
    "grammar": [
        "时态", "一般现在时", "一般过去时", "一般将来时", "现在进行时",
        "现在完成时", "过去完成时", "过去进行时", "过去将来时",
        "被动语态", "语态",
        "非谓语动词", "动词不定式", "动名词", "分词",
        "名词性从句", "定语从句", "状语从句",
        "宾语从句", "主语从句", "表语从句", "同位语从句",
        "疑问句", "特殊疑问句", "一般疑问句", "选择疑问句", "反意疑问句",
        "感叹句", "祈使句", "省略句", "倒装句", "强调句",
        "主谓一致", "虚拟语气", "直接引语", "间接引语",
    ],
    # 句式/用法类
    "usage": [
        "句型转换", "疑问词组", "固定搭配", "固定短语", "习惯用法",
        "词性转换", "名词转动词", "动词转名词", "形容词转副词", "副词转形容词",
        "信息提取", "主旨大意", "细节理解", "推理判断", "词义猜测",
        "语法分析", "语篇分析", "逻辑推理",
    ],
    # method_tags 参考
    "method": [
        "信息提取", "语法分析", "逻辑推理", "语篇分析", "语境推断",
        "词义猜测", "主旨概括", "细节查找",
    ],
}


def _flatten_reference_tags():
    """把参考库展平成一个集合 + method_tags 单独集合。"""
    all_tags = set()
    for v in REFERENCE_TAG_LIBRARY.values():
        all_tags.update(v)
    method_tags = set(REFERENCE_TAG_LIBRARY.get("method", []))
    return all_tags, method_tags


def _char_overlap(a, b):
    """字符级 Jaccard 相似度。"""
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def normalize_tags_against_reference(ai_tags, ai_method_tags, log_prefix=""):
    """把 AI 返回的 tags/method_tags 和参考库对齐。
    
    规则：
    1. 精确匹配 → 用参考库版本
    2. 包含匹配（AI 含参考 / 参考含 AI，长度差≤3）→ 用参考库版本
    3. 字符集重叠≥0.6 → 用参考库版本
    4. 完全新的 → 保留（不丢弃，可能是合理的新 tag）
    
    Returns:
        (normalized_tags, normalized_method_tags, replacements_log)
        replacements_log: [(ai_tag, ref_tag, match_type), ...]
    """
    all_ref, method_ref = _flatten_reference_tags()
    replacements = []
    
    def _norm_one(ai_tag, ref_set, is_method=False):
        """对单个 tag 做归一化，返回 (归一化后的tag, 是否替换了)。"""
        if not ai_tag:
            return ai_tag, False
        t = str(ai_tag).strip()
        
        # 精确匹配
        if t in ref_set:
            return t, False  # 已经是对的，不算替换
        
        # 包含匹配：短的那个被包含在长的里
        for ref in sorted(ref_set, key=len):
            if t in ref or ref in t:
                if abs(len(ref) - len(t)) <= 3:
                    replacements.append((ai_tag, ref, "contains"))
                    return ref, True
        
        # 字符集重叠匹配
        best_match, best_score = None, 0.0
        for ref in ref_set:
            score = _char_overlap(t, ref)
            if score > best_score:
                best_score, best_match = score, ref
        if best_match and best_score >= 0.6 and abs(len(best_match) - len(t)) <= 2:
            replacements.append((ai_tag, best_match, f"overlap={best_score:.1f}"))
            return best_match, True
        
        # 完全新的，保留
        return t, False
    
    normalized_tags = []
    seen = set()
    for raw in (ai_tags or []):
        # 兼容 [{'category': '', 'tag': 'xxx'}] 和 ['xxx'] 两种格式
        if isinstance(raw, dict):
            tag_text = raw.get("tag") or raw.get("text") or ""
            normalized, _ = _norm_one(tag_text, all_ref)
            entry = {**raw, "tag": normalized}
            key = entry.get("category", "") + "|" + normalized
            if key not in seen:
                seen.add(key)
                normalized_tags.append(entry)
        else:
            normalized, _ = _norm_one(str(raw), all_ref)
            if normalized not in seen:
                seen.add(normalized)
                normalized_tags.append(normalized)
    
    normalized_method = []
    seen_m = set()
    for raw in (ai_method_tags or []):
        normalized, _ = _norm_one(str(raw), method_ref, is_method=True)
        if normalized not in seen_m:
            seen_m.add(normalized)
            normalized_method.append(normalized)
    
    if replacements and log_prefix:
        import logging as _log
        _log.getLogger(__name__).info("%s tag 归一化替换 %d 处: %s",
                                      log_prefix, len(replacements),
                                      [(a, b, m) for a, b, m in replacements[:10]])
        if len(replacements) > 10:
            _log.getLogger(__name__).info("%s ...另有 %d 处替换", log_prefix, len(replacements) - 10)
    
    return normalized_tags, normalized_method, replacements

# 单题分析 prompt
ANALYSIS_PROMPT = get_prompt_text("exam.generation.analysis_reference_v2")

# ---------------------------------------------------------------------------
# auto_answer 模式专用 prompt（没有标准答案，AI 独立生成完整答案）
# ---------------------------------------------------------------------------

ANALYSIS_PROMPT_AUTO_ANSWER = get_prompt_text("exam.generation.analysis_without_reference_v2")

# 批量分析 prompt（一次分析母题下所有小题）
BATCH_ANALYSIS_PROMPT = get_prompt_text("exam.generation.batch_analysis")

BATCH_ANALYSIS_PROMPT_AUTO_ANSWER = get_prompt_text("exam.generation.batch_analysis_without_reference")


def _analysis_prompt(subject="", *, batch=False, auto_answer=False):
    """按学科选择考试 Prompt，并统一附加答案权威与考点标签规则。"""
    prompt = ""
    if "语文" in str(subject or ""):
        from . import prompts_chinese
        if batch:
            prompt = (prompts_chinese.CHINESE_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_chinese.CHINESE_BATCH_ANALYSIS_PROMPT)
        else:
            prompt = (prompts_chinese.CHINESE_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_chinese.CHINESE_ANALYSIS_PROMPT)
    _subject = str(subject or "")
    if not prompt and ("道法" in _subject or "道德与法治" in _subject):
        from . import prompts_daofa
        if batch:
            prompt = (prompts_daofa.DAOFA_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_daofa.DAOFA_BATCH_ANALYSIS_PROMPT)
        else:
            prompt = (prompts_daofa.DAOFA_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_daofa.DAOFA_ANALYSIS_PROMPT)
    if not prompt and "跨学科" in _subject:
        from . import prompts_cross
        if batch:
            prompt = (prompts_cross.CROSS_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_cross.CROSS_BATCH_ANALYSIS_PROMPT)
        else:
            prompt = (prompts_cross.CROSS_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer
                      else prompts_cross.CROSS_ANALYSIS_PROMPT)
    if not prompt and batch:
        prompt = BATCH_ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer else BATCH_ANALYSIS_PROMPT
    if not prompt:
        prompt = ANALYSIS_PROMPT_AUTO_ANSWER if auto_answer else ANALYSIS_PROMPT
    if not auto_answer:
        prompt += "\n\n" + get_prompt_text("exam.generation.answer_reference_policy")
    prompt += "\n\n" + get_prompt_text("exam.generation.knowledge_tag_guidance")
    return prompt


def confidence(value):
    """Missing, malformed and non-finite values stay unknown, not a guessed 80%."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0 <= number <= 100:
        return None
    if 0 < number <= 1 and (isinstance(value, float) or "." in str(value)):
        number *= 100
    return round(number)


def threshold():
    return max(1, min(100, int(config.get("EXAM_ANALYSIS_AUTO_CONFIDENCE", 90))))


def attachments(question, parent=None):
    """A child inherits common stem figures, never a sibling's answer figures."""
    stem = image_paths(parent or {}, "stem_image") + image_paths(question, "stem_image")
    return {"stem": list(dict.fromkeys(stem)), "answer": image_paths(question, "answer_image")}


def _image_path(relative, storage_dir):
    if not isinstance(relative, str) or not relative or os.path.isabs(relative):
        raise ValueError("附图路径无效")
    root = os.path.realpath(storage_dir)
    path = os.path.realpath(os.path.join(root, relative))
    if os.path.commonpath((root, path)) != root or not os.path.isfile(path):
        raise ValueError("附图不存在或路径无效")
    if os.path.getsize(path) > MAX_FILE_MB * 1024 * 1024:
        raise ValueError("附图文件过大")
    with Image.open(path) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("附图分辨率过大，请裁剪或缩小后再分析")
        image.verify()
    return path


def input_signature(question, parent=None, storage_dir=None):
    """Exclude generated metadata so saving a solution does not retrigger itself."""
    fields = ("key", "no", "source_no", "stem", "answer", "stem_confidence", "answer_confidence",
              "needs_image", "answer_needs_image", "stem_image", "stem_images",
              "answer_image", "answer_images", "stem_image_source", "answer_image_source",
              "stem_image_meta", "answer_image_meta")
    data = {"question": {key: question.get(key) for key in fields},
            "parent": {key: (parent or {}).get(key) for key in fields if not key.startswith("answer")}}
    if storage_dir:
        digests = []
        for side, paths in attachments(question, parent).items():
            for relative in paths:
                try:
                    with open(_image_path(relative, storage_dir), "rb") as source:
                        digest = hashlib.sha256(source.read()).hexdigest()
                except (OSError, ValueError, Image.DecompressionBombError):
                    digest = "missing"
                digests.append([side, relative, digest])
        data["image_digests"] = digests
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def readiness(question, parent=None, storage_dir=None, auto_answer=False):
    """检查题目是否就绪进入分析流水线。

    规则：
    1. 题干必须存在；答案文字默认必须存在，auto_answer=True 时允许由 AI 生成。
    2. 信心值必须有效且 ≥ threshold()，可被 inputs_confirmed 豁免；
       auto_answer=True 且答案缺失时跳过答案信心检查。
    3. 所有引用的配图文件必须真实存在且路径安全（不可跳过）。
    4. 若题目标记 needs_image=True，母题信心也需满足条件（可被 inputs_confirmed 豁免）。
    """
    # 1. 基本文字存在性（不可跳过）
    if not str(question.get("stem") or "").strip():
        return False, "题干文字缺失"
    has_answer = bool(str(question.get("answer") or "").strip())
    if not has_answer and not auto_answer:
        return False, "标准答案文字缺失"

    manual_ok = bool(question.get("inputs_confirmed"))

    # 2. 信心值（可被 inputs_confirmed 豁免）
    limit = threshold()
    if not manual_ok:
        stem_conf = confidence(question.get("stem_confidence"))
        if stem_conf is None or stem_conf < limit:
            return False, f"题干识别信心 {stem_conf}% < {limit}%"
        if has_answer and not auto_answer:
            answer_conf = confidence(question.get("answer_confidence"))
            if answer_conf is None or answer_conf < limit:
                return False, f"答案识别信心 {answer_conf}% < {limit}%"

    # 3. 配图文件路径安全 + 实际存在（不可跳过）
    if storage_dir:
        for side, relative_list in attachments(question, parent).items():
            for relative in relative_list:
                try:
                    _image_path(relative, storage_dir)
                except (ValueError, OSError, Image.DecompressionBombError) as exc:
                    return False, f"{side} 附图 {relative}: {exc}"

    # 4. 母题信心（当子题需要母题配图且未手动确认时）
    if question.get("needs_image") and not manual_ok and parent:
        p_stem = str(parent.get("stem") or "").strip()
        if p_stem:
            parent_conf = confidence(parent.get("stem_confidence"))
            if parent_conf is None or parent_conf < limit:
                return False, f"母题识别信心 {parent_conf}% < {limit}%"

    return True, ""


def needs_review(question, parent=None):
    """检查题目是否需要人工复核（低信心或缺少配图）。
    
    返回 (needs_review: bool, reasons: list[str])
    """
    limit = threshold()
    reasons = []
    manual_ok = bool(question.get("inputs_confirmed"))

    # 信心值检查（教师人工确认后不再提示）
    if not manual_ok:
        stem_conf = confidence(question.get("stem_confidence")) or 0
        answer_conf = confidence(question.get("answer_confidence")) or 0

        if stem_conf < limit:
            reasons.append(f"题干识别信心 {stem_conf}% < {limit}%")
        if answer_conf < limit:
            reasons.append(f"答案识别信心 {answer_conf}% < {limit}%")

        # 母题信心检查
        if parent and str(parent.get("stem") or "").strip():
            parent_conf = confidence(parent.get("stem_confidence")) or 0
            if parent_conf < limit and parent_conf > 0:
                reasons.append(f"母题信心 {parent_conf}% < {limit}%")
    
    # 配图需求检查（标记需要但未提供的配图）
    if question.get("needs_image") and not image_paths(question, "stem_image"):
        reasons.append("题干需要配图但未提供")
    if question.get("answer_needs_image") and not image_paths(question, "answer_image"):
        reasons.append("答案需要配图但未提供")
    
    # 母题配图检查
    if parent and parent.get("needs_image") and not image_paths(parent, "stem_image"):
        reasons.append("母题需要配图但未提供")
    
    return len(reasons) > 0, reasons


def pending_questions(questions, storage_dir, force_keys=(), auto_answer=False):
    ready, waiting = [], {}
    forced = set(force_keys)
    for key, (question, parent) in question_index(questions).items():
        if question.get("subquestions"):
            continue
        ok, reason = readiness(question, parent, storage_dir, auto_answer=auto_answer)
        if not ok:
            waiting[key] = reason
            continue
        signature = input_signature(question, parent, storage_dir)
        if key not in forced and question.get("analysis_input_signature") == signature and question.get(
                "analysis_status") in ("done", "needs_review", "failed"):
            continue
        ready.append((key, question, parent, signature))
    return ready, waiting


def _tags(value, limit):
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item.strip()[:80] for item in value if isinstance(item, str) and item.strip()))[:limit]


def analyze_question(key, question, parent, api_url, api_key, model, storage_dir, *, subject="", usage_hook=None, auto_answer=False):
    ok, reason = readiness(question, parent, storage_dir, auto_answer=auto_answer)
    if not ok:
        return None, reason
    data = {"key": key, "subject": subject, "source_no": question.get("source_no") or question.get("no"),
            "parent_stem": (parent or {}).get("stem", ""), "stem": question.get("stem", ""),
            "answer": question.get("answer", "")}
    if not auto_answer and str(question.get("answer") or "").strip():
        data["teacher_reference_answer"] = question.get("answer", "")
        data["answer_source"] = question.get("answer_source") or "teacher_reference"
    # auto_answer 模式：显式告诉 AI 没有标准答案，减少误导
    if auto_answer:
        data["answer_note"] = "（无教师标准答案，你需要独立推导完整答案 verified_answer）"
    if question.get("full_score"):
        data["full_score"] = question["full_score"]
    if question.get("scoring_points") and not auto_answer:
        data["scoring_points"] = question["scoring_points"]
    if question.get("grading_rules") and not auto_answer:
        data["grading_rules"] = question["grading_rules"]

    prompt = _analysis_prompt(subject, auto_answer=auto_answer)
    content = [{"type": "text", "text": prompt},
               {"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
    # 尝试加载配图，但配图缺失不阻塞分析
    missing_images = []
    for side, paths in attachments(question, parent).items():
        label = "题干（含母题共用图）" if side == "stem" else "标准答案"
        for number, relative in enumerate(paths, 1):
            try:
                path = _image_path(relative, storage_dir)
                with Image.open(path) as image:
                    image.load()
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="JPEG", quality=90)
                content += [{"type": "text", "text": f"{label}附图 {number}："},
                            _image_part("image/jpeg", output.getvalue())]
            except (OSError, ValueError, Image.DecompressionBombError):
                missing_images.append(f"{label}附图 {number}")
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=16384,
                                  usage_hook=usage_hook, stage=f"exam_analysis.question:{key}")
    if error:
        return None, f"题目分析失败：{error}"
    if finish == "length":
        return None, "题目分析输出被截断，未保存不完整步骤"
    result = llm.extract_json(reply)
    if not isinstance(result, dict) or result.get("key") != key:
        return None, "题目分析返回格式或题目 key 不正确"
    difficulty = result.get("difficulty")
    score = confidence(result.get("confidence"))
    tags, methods = _tags(result.get("tags"), 6), _tags(result.get("method_tags"), 5)
    text = {field: result[field].strip() if isinstance(result.get(field), str) else ""
            for field in ("solution", "difficulty_reason", "method")}
    if (type(difficulty) is not int or not 1 <= difficulty <= 5 or score is None or not tags or not methods or
            not all(text.values()) or type(result.get("answer_consistent")) is not bool):
        return None, "题目分析缺少有效难度、完整步骤、知识点或方法论标签"
    output = {**text, "difficulty": difficulty, "tags": tags, "method_tags": methods,
              "confidence": score, "answer_consistent": result["answer_consistent"],
              "issues": _tags(result.get("issues"), 6)}
    # 记录缺失的配图
    if missing_images:
        output["missing_images"] = missing_images
        output["issues"] = output["issues"] + [f"配图缺失：{', '.join(missing_images)}"]
    # 处理答案审视结果
    if auto_answer:
        # auto_answer：AI 独立生成 verified_answer，包装成 answer_review 等价结构
        va = (result.get("verified_answer") or "").strip()
        if not va:
            return None, "auto_answer 模式下 AI 未生成 verified_answer（必填）"
        output["answer_review"] = {
            "status": "correct",
            "verified_answer": va,
            "discrepancy": "",
            "reasoning": "auto_answer 模式独立推导，无教师标准答案对比",
            "suggestion": "",
        }
        output["verified_answer"] = va
        # AI 直接给的评分信息（不是 refined），同时写 refined 和非 refined 字段保证下游兼容
        sp = result.get("scoring_points")
        gr = result.get("grading_rules")
        if sp:
            output["scoring_points"] = sp
            output["scoring_points_refined"] = sp
        if gr:
            output["grading_rules"] = gr
            output["grading_rules_refined"] = gr
    else:
        answer_review = _parse_answer_review(result.get("answer_review"))
        if answer_review:
            output["answer_review"] = answer_review
            # 如果答案存疑，自动添加到 issues 并降低一致性标记
            if answer_review["status"] in ("suspicious", "likely_wrong", "wrong"):
                if not output["answer_consistent"]:
                    pass  # 已经标记为不一致
                elif answer_review["status"] in ("likely_wrong", "wrong"):
                    output["answer_consistent"] = False
                if answer_review.get("discrepancy") and answer_review["discrepancy"] not in output["issues"]:
                    output["issues"] = output["issues"] + [f"答案存疑：{answer_review['discrepancy']}"]
    # 处理评分信息优化建议
    refined_points = result.get("scoring_points_refined")
    if isinstance(refined_points, list) and refined_points:
        output["scoring_points_refined"] = _parse_scoring_points(refined_points)
    refined_rules = result.get("grading_rules_refined")
    if isinstance(refined_rules, dict) and refined_rules:
        output["grading_rules_refined"] = _parse_grading_rules(refined_rules)
    return output, ""


def analyze_question_batch(parent, children, api_url, api_key, model, storage_dir, *, subject="", usage_hook=None, auto_answer=False):
    """批量分析母题下的所有小题，一次 API 调用返回所有结果。
    
    Args:
        parent: 母题数据（含 stem, stem_image 等）
        children: [(key, question), ...] 小题列表
        auto_answer: 无标准答案模式，AI 独立推导
        其他参数同 analyze_question
    
    Returns:
        dict: {key: (result, error), ...} 每个小题的分析结果
    """
    if not children:
        return {}
    
    # 构建批量请求数据
    questions_data = []
    for key, question in children:
        # 检查基本条件
        if not str(question.get("stem") or "").strip():
            continue
        # auto_answer 模式下 answer 本来就是空，跳过这个检查
        if not auto_answer and not str(question.get("answer") or "").strip():
            continue
        q_data = {
            "key": key,
            "source_no": question.get("source_no") or question.get("no"),
            "stem": question.get("stem", ""),
            "answer": question.get("answer", ""),
        }
        if not auto_answer and str(question.get("answer") or "").strip():
            q_data["teacher_reference_answer"] = question.get("answer", "")
            q_data["answer_source"] = question.get("answer_source") or "teacher_reference"
        if auto_answer:
            q_data["answer_note"] = "（无教师标准答案，你需要独立推导完整答案 verified_answer）"
        if question.get("full_score"):
            q_data["full_score"] = question["full_score"]
        questions_data.append(q_data)
    
    if not questions_data:
        return {}
    
    data = {
        "subject": subject,
        "parent_stem": parent.get("stem", "") if parent else "",
        "parent_no": parent.get("no", "") if parent else "",
        "questions": questions_data,
    }
    
    # auto_answer 模式用专用 prompt；语文使用阅读语料 + 小问的批量版本
    batch_prompt_src = _analysis_prompt(subject, batch=True, auto_answer=auto_answer)
    content = [{"type": "text", "text": batch_prompt_src},
               {"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
    
    # 加载母题共用图片
    if parent:
        for relative in image_paths(parent, "stem_image"):
            try:
                path = _image_path(relative, storage_dir)
                with Image.open(path) as image:
                    image.load()
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="JPEG", quality=90)
                content += [{"type": "text", "text": "母题共用图："},
                            _image_part("image/jpeg", output.getvalue())]
            except (OSError, ValueError, Image.DecompressionBombError):
                pass
    
    # 加载每个小题的图片
    for key, question in children:
        for side in ("stem_image", "answer_image"):
            for number, relative in enumerate(image_paths(question, side), 1):
                try:
                    path = _image_path(relative, storage_dir)
                    with Image.open(path) as image:
                        image.load()
                        output = io.BytesIO()
                        image.convert("RGB").save(output, format="JPEG", quality=90)
                    label = f"小问 {key} {'题干' if side == 'stem_image' else '答案'}图 {number}"
                    content += [{"type": "text", "text": f"{label}："},
                                _image_part("image/jpeg", output.getvalue())]
                except (OSError, ValueError, Image.DecompressionBombError):
                    pass
    
    # 调用 API
    keys = [q["key"] for q in questions_data]
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=32768,
                                    usage_hook=usage_hook, stage=f"exam_analysis.batch:{len(keys)}q")
    
    results = {}
    if error:
        for key, _ in children:
            results[key] = (None, f"批量分析失败：{error}")
        return results
    
    if finish == "length":
        for key, _ in children:
            results[key] = (None, "批量分析输出被截断")
        return results
    
    # 解析结果
    parsed = llm.extract_json(reply)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        for key, _ in children:
            results[key] = (None, "批量分析返回格式不正确")
        return results
    
    # 将结果映射到每个小题
    result_map = {r.get("key"): r for r in parsed["results"] if isinstance(r, dict)}
    
    for key, question in children:
        if key not in result_map:
            results[key] = (None, f"批量分析未返回小问 {key} 的结果")
            continue
        
        result = result_map[key]
        difficulty = result.get("difficulty")
        score = confidence(result.get("confidence"))
        tags, methods = _tags(result.get("tags"), 6), _tags(result.get("method_tags"), 5)
        text = {field: result[field].strip() if isinstance(result.get(field), str) else ""
                for field in ("solution", "difficulty_reason", "method")}
        
        if (type(difficulty) is not int or not 1 <= difficulty <= 5 or score is None or not tags or not methods or
                not all(text.values()) or type(result.get("answer_consistent")) is not bool):
            results[key] = (None, f"小问 {key} 分析结果不完整")
            continue
        
        output = {**text, "difficulty": difficulty, "tags": tags, "method_tags": methods,
                  "confidence": score, "answer_consistent": result["answer_consistent"],
                  "issues": _tags(result.get("issues"), 6)}
        
        # 处理答案审视结果
        if auto_answer:
            va = (result.get("verified_answer") or "").strip()
            if not va:
                results[key] = (None, f"小问 {key} auto_answer 模式未生成 verified_answer")
                continue
            output["answer_review"] = {
                "status": "correct", "verified_answer": va,
                "discrepancy": "", "reasoning": "auto_answer 独立推导", "suggestion": "",
            }
            output["verified_answer"] = va
            sp = result.get("scoring_points")
            gr = result.get("grading_rules")
            if sp:
                output["scoring_points"] = sp
                output["scoring_points_refined"] = sp
            if gr:
                output["grading_rules"] = gr
                output["grading_rules_refined"] = gr
        else:
            answer_review = _parse_answer_review(result.get("answer_review"))
            if answer_review:
                output["answer_review"] = answer_review
                if answer_review["status"] in ("suspicious", "likely_wrong", "wrong"):
                    if answer_review["status"] in ("likely_wrong", "wrong"):
                        output["answer_consistent"] = False
                    if answer_review.get("discrepancy"):
                        output["issues"] = output["issues"] + [f"答案存疑：{answer_review['discrepancy']}"]
        
        results[key] = (output, "")
    
    return results


def _parse_answer_review(review):
    """解析答案审视结果，确保格式规范。"""
    if not isinstance(review, dict):
        return None
    status = review.get("status", "")
    if status not in ("correct", "likely_correct", "suspicious", "likely_wrong", "wrong"):
        return None
    return {
        "status": status,
        "verified_answer": str(review.get("verified_answer", "")).strip()[:500],
        "discrepancy": str(review.get("discrepancy", "")).strip()[:300],
        "reasoning": str(review.get("reasoning", "")).strip()[:500],
        "suggestion": str(review.get("suggestion", "")).strip()[:300],
    }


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
    return result[:15]


def _parse_grading_rules(rules):
    """解析批改规则，确保格式规范。"""
    if not isinstance(rules, dict):
        return {}
    result = {}
    partial = rules.get("partial_credit")
    if isinstance(partial, str) and partial.strip():
        result["partial_credit"] = partial.strip()[:500]
    common_errors = rules.get("common_errors")
    if isinstance(common_errors, list):
        errors = [err.strip()[:200] for err in common_errors if isinstance(err, str) and err.strip()]
        if errors:
            result["common_errors"] = errors[:10]
    equivalents = rules.get("equivalent_answers")
    if isinstance(equivalents, list):
        eq_list = [eq.strip()[:200] for eq in equivalents if isinstance(eq, str) and eq.strip()]
        if eq_list:
            result["equivalent_answers"] = eq_list[:10]
    return result


def apply_analysis(questions, key, reference, signature, result, error, storage_dir):
    indexed = question_index(questions)
    if key not in indexed:
        return "stale"
    question, parent = indexed[key]
    if input_signature(question, parent, storage_dir) != signature:
        return "stale"
    if question.get("confirmed") is True:
        question["inputs_confirmed"] = True  # Preserve a real legacy teacher confirmation.
    question["analysis_input_signature"] = signature
    if error:
        question.update(analysis_status="failed", analysis_reason=str(error)[:300])
        return "failed"
    question["analysis_confidence"] = result["confidence"]
    # Knowledge/method aliases are resolved by the candidate-constrained tag
    # library service before this merge; do not run the old character-overlap
    # heuristic here, since it can collapse related but non-equivalent concepts.
    result["tags"] = _tags(result.get("tags"), 6)
    result["method_tags"] = _tags(result.get("method_tags"), 5)
    # 保存答案审视结果
    if result.get("answer_review"):
        question["answer_review"] = result["answer_review"]
        # auto_answer 模式下 scope 里没 answer，把 AI 独立推导的 verified_answer 写回
        if not question.get("answer") and result["answer_review"].get("verified_answer"):
            question["answer"] = result["answer_review"]["verified_answer"].strip()
            question["answer_source"] = "ai_generated"
            # 答案已变化，更新输入签名，避免下一轮把它当成新输入重复分析。
            question["analysis_input_signature"] = input_signature(question, parent, storage_dir)
        elif question.get("answer"):
            question.setdefault("answer_source", "teacher_reference")
    # 判断是否需要人工复核
    needs_review = result["confidence"] < threshold() or not result["answer_consistent"]
    # 答案存疑时也需要复核
    review_status = (result.get("answer_review") or {}).get("status", "correct")
    if review_status in ("suspicious", "likely_wrong", "wrong"):
        needs_review = True
    # 答案存疑或信心不足时也照常生成标签、难度与解题步骤，只把状态标成待复核，
    # 避免整题元数据被跳过；教师手改字段或分析后又被修改的字段保持不动。
    manual = question.get("manual_metadata_fields") or []
    if result.get("tag_resolution"):
        question["tag_resolution"] = result["tag_resolution"]
    for field in ANALYSIS_FIELDS:
        if field not in manual and question.get(field) == reference.get(field):
            question[field] = result[field]
    if needs_review:
        reason_parts = result["issues"][:]
        if not result["answer_consistent"]:
            reason_parts.insert(0, "标准答案可能存在问题")
        question.update(analysis_status="needs_review", confirmed=False, ai_generated=True,
                        analysis_reason="；".join(reason_parts) or "生成建议信心不足或标准答案存在矛盾，请人工核对")
        question.pop("analysis_suggestion", None)
        return "needs_review"
    # 答案无误时才合并评分信息优化建议，存疑答案的评分点不落地
    _merge_grading_refinements(question, result, manual)
    question.update(analysis_status="done", analysis_reason="", ai_generated=True, confirmed=False)
    question.pop("analysis_suggestion", None)
    return "done"


def _merge_grading_refinements(question, result, manual):
    """将 AI 返回的评分信息优化建议合并到题目中。
    
    规则：
    - 如果教师已手动编辑评分信息（在 manual 中），则不覆盖
    - 如果原本没有评分信息，直接采用 AI 建议
    - 如果已有评分信息，将 AI 建议存为 _refined 供教师参考
    """
    # 评分点
    if "scoring_points" not in manual:
        refined_points = result.get("scoring_points_refined")
        if refined_points:
            existing = question.get("scoring_points")
            if not existing:
                # 原本没有评分点，直接采用
                question["scoring_points"] = refined_points
            else:
                # 已有评分点，存为建议供参考
                question["scoring_points_suggestion"] = refined_points
    
    # 批改规则
    if "grading_rules" not in manual:
        refined_rules = result.get("grading_rules_refined")
        if refined_rules:
            existing = question.get("grading_rules")
            if not existing:
                # 原本没有批改规则，直接采用
                question["grading_rules"] = refined_rules
            else:
                # 已有规则，合并补充
                merged = dict(existing)
                for key, value in refined_rules.items():
                    if key not in merged or not merged[key]:
                        merged[key] = value
                    elif key in ("common_errors", "equivalent_answers") and isinstance(value, list):
                        # 列表类型：合并去重
                        existing_items = set(merged.get(key) or [])
                        for item in value:
                            if item not in existing_items:
                                merged.setdefault(key, []).append(item)
                question["grading_rules"] = merged


def mark_edited(question, field, value=None):
    """Teacher edits invalidate input confidence; generated values cannot count as OCR."""
    if field in ANALYSIS_FIELDS or field in GRADING_FIELDS:
        manual = question.get("manual_metadata_fields") or []
        question["manual_metadata_fields"] = list(dict.fromkeys([*manual, field]))
    if field in ("stem", "answer", "stem_image", "answer_image"):
        question.update(confirmed=False, inputs_confirmed=False, analysis_status="waiting",
                        analysis_reason="资料已修改，请核对文字与附图后确认")
        if field in ("stem", "answer"):
            question.pop(field + "_confidence", None)
            text = str(question.get(field) or "") if value is None else str(value)
            pattern = r"如图|见图|图中|图示|图象|图像|画出|作图|绘制" if field == "stem" else r"画出|作图|绘制|答案见图|解答如图"
            if re.search(pattern, text):
                question["needs_image" if field == "stem" else "answer_needs_image"] = True
        else:
            question[field + "_source"] = "manual"
            question.pop(field + "s", None)
            question[field + "_meta"] = {"status": "manual"}
