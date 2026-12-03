"""AI 批改功能模块。

提供答卷批改的核心功能：
1. 图像预处理（消除批改痕迹、增强手写对比度）
2. 移除原有批改痕迹（检测 + 图像预处理）
3. 识别答卷中各题作答区域
4. 与标准答案对比评分
5. 生成每道题的详细点评
6. 生成完整批改报告
"""

import io
import json
import os
import hashlib
from PIL import Image, ImageFilter, ImageEnhance

from utilities import llm


# —— 图像预处理：消除批改痕迹 ——

def remove_colored_marks_pil(images):
    """消除批改痕迹（彩色像素 → 浅黄覆盖），同时增强手写对比度。

    学生答卷的手写**默认只可能是黑笔**；其他任何颜色（红、粉、蓝、绿、紫）
    都是批改痕迹（勾叉、分数、圈画、评语）或干扰色。

    新方案对比原白色覆盖：
    - 原方案：直接用白色覆盖 → 红笔消除了，但覆盖区域边缘可能丢失部分字迹
    - 新方案：彩色区域 → 浅黄混合覆盖（保留底层纹理）+ 全图对比度增强 + 锐化
    - 效果：红笔变浅黄（VLM 不容易被吸引），黑笔字迹更清晰

    Args:
        images: PIL Image 列表（RGB）

    Returns:
        list: 处理后的 PIL Image 列表（彩色痕迹弱化成浅黄，对比度提升）
    """
    result = []
    for img in images:
        # 1. 识别彩色像素（HSV 饱和度 S >= 25）
        hsv = img.convert("HSV")
        _h, s, _v = hsv.split()
        colored_mask = s.point(lambda x: 255 if x >= 25 else 0)
        colored_mask = colored_mask.filter(ImageFilter.MaxFilter(3))

        # 2. 彩色区域 → 浅黄混合覆盖（保留底层纹理 70% + 浅黄 30%）
        light_yellow = Image.new("RGB", img.size, (255, 248, 200))
        dimmed = Image.blend(img, light_yellow, 0.3)
        out = Image.composite(dimmed, img, colored_mask)

        # 3. 全图对比度增强 + 锐化（让铅笔/黑笔字迹更清晰）
        out = ImageEnhance.Contrast(out).enhance(1.5)
        out = out.filter(ImageFilter.SHARPEN)

        result.append(out)

    return result


def enhance_handwriting(images):
    """增强手写对比度：灰度化 + 自适应对比度 + 轻模糊去噪。
    
    Args:
        images: PIL Image 列表
    
    Returns:
        list: 增强后的 PIL Image 列表
    """
    result = []
    for img in images:
        # 对比度增强
        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(1.35)  # +35% 对比度
        
        # 轻度锐化让字迹更清晰
        img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=2))
        
        result.append(img)
    
    return result


# —— Prompt ——

# 移除批改痕迹的 prompt（辅助确认）
REMOVE_MARKS_PROMPT = """你是一个答卷分析助手。请快速扫描这张答卷，判断是否存在老师批改痕迹。

批改痕迹包括（红色/粉色/绿色/紫色墨水）：
- 勾(√)、叉(×)、圈画
- 分数标注（如 "-2"、"+3"、"5/10"）
- 老师的批注或评语
- 评分符号或等级标记

请返回 JSON：
{{
  "has_marks": true/false,
  "marks_summary": "一句话描述，如 '多处红笔勾叉和分数标注' 或 '未发现明显批改痕迹'",
  "writing_legibility": "清晰/一般/较差 —— 学生字迹是否容易辨认"
}}"""

# 题目区域识别 prompt —— 红线强化：只提取学生书写、宁空不编
IDENTIFY_REGIONS_PROMPT = """你是答卷手写文字识别专家。你的唯一任务是：从答卷页面图像中找到学生**手写**的作答内容，转写成文字。

═══════════════════════════════════════════════════════════════
【三条铁律 —— 违反任何一条即判定失败】
═══════════════════════════════════════════════════════════════

铁律 1 —— 印刷体 ≠ 学生答案：
  答卷上同时存在【印刷体题干/选项/提示语】和【学生手写作答】。
  印刷体（试卷本身印好的文字）**绝对不是**学生答案，一律忽略！
  只有黑色的、手写的（字迹有起伏、有潦草感）才是学生写的。
  反例：题干印着"同种电荷相互排斥" → 这是印刷体，不是学生答案。

铁律 2 —— 宁空不编：
  如果某道题在答卷上**找不到明确的黑色手写内容**，
  返回 student_answer: ""（空字符串），completeness: "空白"。
  **绝对禁止**：
  ✗ 根据题干内容脑补学生可能写了什么
  ✗ 从标准答案里抄知识点当作学生答案
  ✗ 从相邻题目的印刷体选项里摘出字母当作学生选择
  ✗ 把批改痕迹的勾叉当作学生答案

铁律 3 —— 彩色 = 干扰，一律忽略：
  答卷上所有非黑色的痕迹（红/粉/蓝/绿/紫）都是批改痕迹或干扰，
  全部忽略，不要识别为学生书写。

═══════════════════════════════════════════════════════════════

已知本次考试的题目结构：
{questions}

请逐个定位每道题（含每一个小问）的**黑色手写**作答区域，返回 JSON：
{{
  "regions": [
    {{
      "question_key": "题目key，如 q0.1 或 q7_1",
      "question_no": "题号，如 1(1)",
      "found": true/false,
      "student_answer": "学生黑色手写的实际内容，转文字。找不到则留空字符串",
      "answer_type": "文字/公式/图形/混合/空白",
      "completeness": "完整/部分/空白",
      "notes": "识别备注，如 '字迹模糊'、'答案在装订线旁'、'未找到手写'、'疑似摘抄印刷体已忽略'"
    }}
  ],
  "marks_detected": true/false,
  "overall_notes": "整体识别备注（20字以内）"
}}

【常见题型定位提示】
- 选择题：学生在选项括号/横线处手写的 A/B/C/D 字母（黑色手写）
- 填空题：学生在横线上填写的黑色手写内容
- 计算题：学生写的公式、代入数据、计算过程、最终结果
- 作图题：学生画的电路图/光路图/受力图（黑色手绘线条）"""

# 单题批改 prompt
GRADE_QUESTION_PROMPT = """你是考试批改老师。请对照标准答案，批改学生的作答。

题目信息：
- 题号：{question_no}
- 题干：{stem}
- 标准答案：{standard_answer}
- 满分：{full_score}
{scoring_points}

学生作答：
{student_answer}

请进行批改并返回 JSON：
{{
  "score": 得分（数字，0 到满分之间），
  "max_score": 满分,
  "is_correct": true/false（是否完全正确）,
  "is_partial": true/false（是否部分正确）,
  "scoring_details": [
    {{
      "point": "得分点描述",
      "max_score": 该点满分,
      "earned": 该点得分,
      "reason": "给分/扣分原因"
    }}
  ],
  "comment": "详细点评（包含：正确的地方、错误分析、改进建议，2-4句话）",
  "error_type": "错误类型（如：计算错误/概念错误/步骤遗漏/表达不清/完全正确/空白）",
  "key_feedback": "一句话核心反馈（给学生看的）"
}}

批改原则：
1. 客观公正，按评分点逐项评分
2. 对部分正确的答案合理给分
3. 点评要具体，指出错在哪里、为什么错
4. 鼓励学生，指出值得肯定的地方
5. 空白或无关作答给 0 分
"""

# 批量批改 prompt（一次处理多题）
BATCH_GRADE_PROMPT = """你是考试批改老师。请对照标准答案，批改学生的多道题目作答。

考试题目和学生作答：
{questions_and_answers}

请对每道题进行批改并返回 JSON：
{{
  "results": [
    {{
      "question_key": "题目key",
      "score": 得分,
      "max_score": 满分,
      "is_correct": true/false,
      "is_partial": true/false,
      "scoring_details": [
        {{"point": "得分点", "max_score": 分值, "earned": 得分, "reason": "原因"}}
      ],
      "comment": "详细点评（2-4句话）",
      "error_type": "错误类型",
      "key_feedback": "一句话核心反馈"
    }}
  ],
  "total_score": 总得分,
  "total_max": 总满分,
  "overall_comment": "整体评价（3-5句话，包含优点、主要问题、改进方向）"
}}

批改原则：
1. 客观公正，按评分点逐项评分
2. 对部分正确的答案合理给分
3. 点评要具体，指出错在哪里、为什么错
4. 鼓励学生，指出值得肯定的地方
5. 空白或无关作答给 0 分
"""


def _image_part(mime, data):
    """Create image content part for VLM."""
    import base64
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def load_answer_sheet(path):
    """加载答卷图像，返回 PIL Image 列表（PDF 转为多页图像）。
    
    使用系统已有的 pdfium 库处理 PDF。
    """
    from .pdfgrade import pdf_page_count, render_page_jpeg
    
    images = []
    if path.lower().endswith('.pdf'):
        # 使用 pdfium 渲染 PDF
        page_count = pdf_page_count(path)
        if not page_count:
            raise ValueError("无法读取 PDF 文件或文件为空")
        
        for page_no in range(1, page_count + 1):
            jpeg_data = render_page_jpeg(path, page_no, scale=1.5, quality=90)
            if jpeg_data:
                img = Image.open(io.BytesIO(jpeg_data))
                images.append(img)
            else:
                raise ValueError(f"无法渲染 PDF 第 {page_no} 页")
    else:
        # 直接加载图片
        img = Image.open(path)
        img.load()
        images.append(img)
    
    return images


def detect_grading_marks(images, api_url, api_key, model, usage_hook=None):
    """检测答卷上的批改痕迹。
    
    Returns:
        dict: {"has_marks": bool, "marks": [...], "student_writing_analysis": str}
    """
    content = [{"type": "text", "text": REMOVE_MARKS_PROMPT}]
    
    for i, img in enumerate(images[:3]):  # 最多检查前3页
        output = io.BytesIO()
        img.convert("RGB").save(output, format="JPEG", quality=85)
        content.append({"type": "text", "text": f"答卷第 {i+1} 页："})
        content.append(_image_part("image/jpeg", output.getvalue()))
    
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=4096,
                                    usage_hook=usage_hook, stage="grading.detect_marks")
    
    if error:
        return {"has_marks": False, "marks": [], "error": error}
    
    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"has_marks": False, "marks": [], "error": "解析失败"}
    
    return result


def identify_answer_regions(images, questions, api_url, api_key, model, usage_hook=None):
    """识别答卷中各题的作答区域和内容。
    
    Args:
        images: PIL Image 列表
        questions: 题目结构列表（从 scope_candidates 解析）
        
    Returns:
        dict: {"regions": [...], "overall_notes": str}
    """
    # 构建题目结构描述
    question_list = []
    for q in questions:
        q_key = q.get("key") or q.get("no")
        q_no = q.get("source_no") or q.get("no")
        parts = q.get("subquestions") or []
        if parts:
            for i, p in enumerate(parts):
                p_key = p.get("key") or f"{q_key}.{i+1}"
                p_no = p.get("source_no") or p.get("no") or f"{q_no}({i+1})"
                question_list.append({
                    "key": p_key,
                    "no": p_no,
                    "stem_preview": (p.get("stem") or "")[:100],
                    "full_score": p.get("full_score") or 0
                })
        else:
            question_list.append({
                "key": q_key,
                "no": q_no,
                "stem_preview": (q.get("stem") or "")[:100],
                "full_score": q.get("full_score") or 0
            })
    
    prompt = IDENTIFY_REGIONS_PROMPT.format(questions=json.dumps(question_list, ensure_ascii=False, indent=2))
    content = [{"type": "text", "text": prompt}]
    
    for i, img in enumerate(images):
        output = io.BytesIO()
        img.convert("RGB").save(output, format="JPEG", quality=85)
        content.append({"type": "text", "text": f"答卷第 {i+1} 页："})
        content.append(_image_part("image/jpeg", output.getvalue()))
    
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=16384,
                                    usage_hook=usage_hook, stage="grading.identify_regions")
    
    if error:
        return {"regions": [], "error": error}
    
    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"regions": [], "error": "解析失败"}
    
    return result


def grade_questions_batch(questions, student_answers, api_url, api_key, model, usage_hook=None):
    """批量批改多道题目。
    
    Args:
        questions: [{key, no, stem, answer, full_score, scoring_points}, ...]
        student_answers: {question_key: student_answer_text, ...}
        
    Returns:
        dict: {"results": [...], "total_score": N, "total_max": N, "overall_comment": str}
    """
    # 构建批改输入
    qa_list = []
    for q in questions:
        key = q.get("key")
        qa_list.append({
            "question_key": key,
            "question_no": q.get("no") or q.get("source_no"),
            "stem": q.get("stem", ""),
            "standard_answer": q.get("answer", ""),
            "full_score": q.get("full_score") or 0,
            "scoring_points": q.get("scoring_points") or [],
            "student_answer": student_answers.get(key, "（未作答）")
        })
    
    prompt = BATCH_GRADE_PROMPT.format(
        questions_and_answers=json.dumps(qa_list, ensure_ascii=False, indent=2)
    )
    
    content = [{"type": "text", "text": prompt}]
    
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=32768,
                                    usage_hook=usage_hook, stage="grading.batch_grade")
    
    if error:
        return {"results": [], "error": error}
    
    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"results": [], "error": "解析失败"}
    
    return result


def generate_grading_report(exam, student, questions, grading_result, regions_result):
    """生成完整的批改报告。
    
    Returns:
        dict: 批改报告数据
    """
    results = grading_result.get("results") or []
    regions = regions_result.get("regions") or []
    
    # 构建题目批改详情
    question_details = []
    result_map = {r.get("question_key"): r for r in results}
    region_map = {r.get("question_key"): r for r in regions}
    
    for q in questions:
        q_key = q.get("key")
        parts = q.get("subquestions") or []
        
        if parts:
            # 母题
            parent_detail = {
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem"),
                "is_parent": True,
                "subquestions": []
            }
            for i, p in enumerate(parts):
                p_key = p.get("key") or f"{q_key}.{i+1}"
                result = result_map.get(p_key, {})
                region = region_map.get(p_key, {})
                parent_detail["subquestions"].append({
                    "key": p_key,
                    "no": p.get("source_no") or p.get("no") or f"({i+1})",
                    "stem": p.get("stem"),
                    "standard_answer": p.get("answer"),
                    "full_score": p.get("full_score") or 0,
                    "student_answer": region.get("student_answer", ""),
                    "score": result.get("score", 0),
                    "is_correct": result.get("is_correct", False),
                    "is_partial": result.get("is_partial", False),
                    "comment": result.get("comment", ""),
                    "key_feedback": result.get("key_feedback", ""),
                    "error_type": result.get("error_type", ""),
                    "scoring_details": result.get("scoring_details", [])
                })
            question_details.append(parent_detail)
        else:
            # 独立题目
            result = result_map.get(q_key, {})
            region = region_map.get(q_key, {})
            question_details.append({
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem"),
                "standard_answer": q.get("answer"),
                "full_score": q.get("full_score") or 0,
                "student_answer": region.get("student_answer", ""),
                "score": result.get("score", 0),
                "is_correct": result.get("is_correct", False),
                "is_partial": result.get("is_partial", False),
                "comment": result.get("comment", ""),
                "key_feedback": result.get("key_feedback", ""),
                "error_type": result.get("error_type", ""),
                "scoring_details": result.get("scoring_details", []),
                "is_parent": False
            })
    
    # 统计信息
    total_score = grading_result.get("total_score", 0)
    total_max = grading_result.get("total_max", 0)
    correct_count = sum(1 for r in results if r.get("is_correct"))
    partial_count = sum(1 for r in results if r.get("is_partial") and not r.get("is_correct"))
    wrong_count = len(results) - correct_count - partial_count
    
    return {
        "exam_id": exam["id"],
        "exam_name": exam.get("name", ""),
        "student_id": student["id"],
        "student_name": student.get("display_name", ""),
        "total_score": total_score,
        "total_max": total_max,
        "score_percentage": round(total_score / total_max * 100, 1) if total_max > 0 else 0,
        "correct_count": correct_count,
        "partial_count": partial_count,
        "wrong_count": wrong_count,
        "total_questions": len(results),
        "overall_comment": grading_result.get("overall_comment", ""),
        "question_details": question_details,
        "regions_notes": regions_result.get("overall_notes", ""),
        "created_at": None  # 由调用方设置
    }


def run_grading_pipeline(exam, student, questions, answer_sheet_path, api_url, api_key, model, usage_hook=None):
    """执行完整的批改流程。
    
    Args:
        exam: 考试记录
        student: 学生记录
        questions: 题目结构列表
        answer_sheet_path: 答卷文件路径
        
    Returns:
        tuple: (report_dict, error_message)
    """
    # 1. 加载答卷
    try:
        images = load_answer_sheet(answer_sheet_path)
    except Exception as e:
        return None, f"加载答卷失败：{e}"
    
    if not images:
        return None, "答卷文件为空"
    
    # 2. 检测批改痕迹（用原图检测，用于记录是否需要消除）
    marks_result = detect_grading_marks(images, api_url, api_key, model, usage_hook=usage_hook)
    
    # 3. 图像预处理：消除红笔批改痕迹 + 增强手写对比度
    #    detect_grading_marks 用原图检测（看有没有批改），
    #    identify_answer_regions 用干净图识别（避免批改痕迹干扰）
    has_marks = marks_result.get("has_marks", False) if isinstance(marks_result, dict) else False
    processed_images = images
    if has_marks:
        processed_images = remove_colored_marks_pil(images)
    processed_images = enhance_handwriting(processed_images)
    
    # 4. 识别作答区域（用预处理后的干净图像）
    regions_result = identify_answer_regions(processed_images, questions, api_url, api_key, model, usage_hook=usage_hook)
    if regions_result.get("error"):
        return None, f"识别作答区域失败：{regions_result['error']}"
    
    # 4. 构建题目列表和学生作答映射
    flat_questions = []
    student_answers = {}
    
    for q in questions:
        q_key = q.get("key") or q.get("no")
        parts = q.get("subquestions") or []
        if parts:
            for i, p in enumerate(parts):
                p_key = p.get("key") or f"{q_key}.{i+1}"
                flat_questions.append({
                    "key": p_key,
                    "no": p.get("source_no") or p.get("no") or f"{q.get('source_no', q_key)}({i+1})",
                    "stem": f"{q.get('stem', '')}\n\n{p.get('stem', '')}".strip(),
                    "answer": p.get("answer", ""),
                    "full_score": p.get("full_score") or 0,
                    "scoring_points": p.get("scoring_points") or []
                })
        else:
            flat_questions.append({
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem", ""),
                "answer": q.get("answer", ""),
                "full_score": q.get("full_score") or 0,
                "scoring_points": q.get("scoring_points") or []
            })
    
    # 从识别结果中提取学生作答
    for region in regions_result.get("regions", []):
        key = region.get("question_key")
        if key and region.get("found"):
            student_answers[key] = region.get("student_answer", "")
    
    # 5. 批量批改
    grading_result = grade_questions_batch(flat_questions, student_answers, api_url, api_key, model, usage_hook=usage_hook)
    if grading_result.get("error"):
        return None, f"批改失败：{grading_result['error']}"
    
    # 6. 生成报告
    report = generate_grading_report(exam, student, questions, grading_result, regions_result)
    report["marks_detected"] = marks_result.get("has_marks", False)
    report["marks_info"] = marks_result.get("marks", [])
    
    return report, None
