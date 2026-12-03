# -*- coding: utf-8 -*-
"""考试试卷导出为 Markdown 和 PNG 长图。

支持：
- 生成格式化的 Markdown 文件（含题干、答案、解题步骤、知识点标签等）
- 一键导出为 PNG 长图
- 可见性控制（本班学生/教师/管理员）
"""

import hashlib
import io
import json
import os
import re
from datetime import datetime

# 学科特定的格式化配置
SUBJECT_FORMATS = {
    "物理": {
        "answer_label": "解答",
        "solution_label": "解题步骤",
        "method_label": "核心方法",
        "tags_label": "知识点",
        "difficulty_label": "难度",
    },
    "数学": {
        "answer_label": "解",
        "solution_label": "解题过程",
        "method_label": "解题方法",
        "tags_label": "考点",
        "difficulty_label": "难度",
    },
    "化学": {
        "answer_label": "答案",
        "solution_label": "解析",
        "method_label": "解题思路",
        "tags_label": "知识点",
        "difficulty_label": "难度",
    },
    "生物": {
        "answer_label": "答案",
        "solution_label": "解析",
        "method_label": "分析方法",
        "tags_label": "考点",
        "difficulty_label": "难度",
    },
    "语文": {
        "answer_label": "参考答案",
        "solution_label": "答题要点",
        "method_label": "答题思路",
        "tags_label": "考查能力",
        "difficulty_label": "难度",
    },
    "英语": {
        "answer_label": "Answer",
        "solution_label": "解析",
        "method_label": "解题技巧",
        "tags_label": "考点",
        "difficulty_label": "难度",
    },
    "default": {
        "answer_label": "答案",
        "solution_label": "解题步骤",
        "method_label": "核心方法",
        "tags_label": "知识点",
        "difficulty_label": "难度",
    },
}

DIFFICULTY_LABELS = {1: "★☆☆☆☆ 基础", 2: "★★☆☆☆ 简单", 3: "★★★☆☆ 中等",
                     4: "★★★★☆ 较难", 5: "★★★★★ 困难"}


def get_subject_format(subject):
    """获取学科特定的格式化配置。"""
    if not subject:
        return SUBJECT_FORMATS["default"]
    for key in SUBJECT_FORMATS:
        if key in subject:
            return SUBJECT_FORMATS[key]
    return SUBJECT_FORMATS["default"]


def _escape_md(text):
    """转义 Markdown 特殊字符，但保留 LaTeX 公式。"""
    if not text:
        return ""
    # 保护 LaTeX 公式
    latex_blocks = []
    def save_latex(m):
        latex_blocks.append(m.group(0))
        return f"__LATEX_{len(latex_blocks) - 1}__"
    text = re.sub(r'\$\$.*?\$\$|\$[^$]+\$', save_latex, text, flags=re.DOTALL)
    # 转义 Markdown 特殊字符
    for char in ['\\', '`', '*', '_', '{', '}', '[', ']', '(', ')', '#', '+', '-', '.', '!', '|']:
        if char == '\\':
            continue  # 保留反斜杠用于 LaTeX
        text = text.replace(char, '\\' + char)
    # 恢复 LaTeX 公式
    for i, latex in enumerate(latex_blocks):
        text = text.replace(f"__LATEX_{i}__", latex)
    return text


def _format_tags(tags, label, as_bold=True):
    """格式化标签列表。"""
    if not tags:
        return ""
    if isinstance(tags, str):
        tags = [tags]  # 兼容字符串格式
    try:
        tag_str = "、".join(str(t) for t in tags)
    except (TypeError, ValueError):
        tag_str = str(tags)
    if as_bold:
        return f"**【{label}】{tag_str}**"
    return f"【{label}】{tag_str}"


def _format_difficulty(difficulty, label, as_bold=True):
    """格式化难度标签。"""
    diff_text = DIFFICULTY_LABELS.get(difficulty, "")
    if not diff_text:
        return ""
    if as_bold:
        return f"**【{label}】{diff_text}**"
    return f"【{label}】{diff_text}"


def _image_to_md(image_path, base_url=""):
    """将图片路径转换为 Markdown 图片语法。"""
    if not image_path:
        return ""
    if base_url:
        url = f"{base_url.rstrip('/')}/files/{image_path}"
    else:
        url = f"/files/{image_path}"
    return f"\n![附图]({url})\n"


def _images_to_md(images, base_url=""):
    """将多个图片路径转换为 Markdown 图片语法。"""
    if not images:
        return ""
    if isinstance(images, str):
        images = [images]
    result = []
    for img in images:
        if img:
            result.append(_image_to_md(img, base_url))
    return "".join(result)


def question_completeness(question):
    """检查题目信息是否完整，返回 (is_complete, missing_fields)。"""
    missing = []
    if not question.get("stem"):
        missing.append("题干")
    if not question.get("answer"):
        missing.append("答案")
    # 以下字段可选但建议有
    warnings = []
    if not question.get("tags"):
        warnings.append("知识点标签")
    if not question.get("difficulty"):
        warnings.append("难度")
    if not question.get("solution"):
        warnings.append("解题步骤")
    return len(missing) == 0, missing, warnings


def exam_completeness(questions):
    """检查整套试卷的完整性。"""
    total = 0
    complete = 0
    missing_items = []
    for q in questions:
        subs = q.get("subquestions") or []
        if subs:
            for sub in subs:
                total += 1
                is_complete, missing, _ = question_completeness(sub)
                if is_complete:
                    complete += 1
                else:
                    missing_items.append((sub.get("key", ""), missing))
        else:
            total += 1
            is_complete, missing, _ = question_completeness(q)
            if is_complete:
                complete += 1
            else:
                missing_items.append((q.get("key", ""), missing))
    return complete == total, complete, total, missing_items


def generate_exam_markdown(exam, questions, subject="", base_url="", include_answers=True,
                           include_solutions=True, include_scoring=False):
    """生成考试试卷的 Markdown 文本。
    
    Args:
        exam: 考试信息字典
        questions: 题目列表
        subject: 学科名称（用于格式化）
        base_url: 图片基础 URL
        include_answers: 是否包含答案
        include_solutions: 是否包含解题步骤
        include_scoring: 是否包含评分信息
    
    Returns:
        Markdown 文本字符串
    """
    fmt = get_subject_format(subject)
    lines = []
    
    # 标题区域
    lines.append(f"<div align=\"center\">\n")
    lines.append(f"# **{exam.get('title', '考试')}**\n")
    if exam.get("exam_date"):
        lines.append(f"**{exam['exam_date']}**\n")
    lines.append(f"</div>\n")
    lines.append("")
    
    # 基本信息
    info_parts = []
    if exam.get("full_score"):
        info_parts.append(f"满分：{exam['full_score']}分")
    info_parts.append(f"生成日期：{datetime.now().strftime('%Y年%m月%d日')}")
    if info_parts:
        lines.append(f"<div align=\"center\">{' | '.join(info_parts)}</div>\n")
        lines.append("")
    
    lines.append("---\n")
    lines.append("")
    
    # 题目部分
    lines.append("## 试题\n")
    lines.append("")
    
    for idx, q in enumerate(questions, 1):
        lines.extend(_render_question_stem(q, idx, fmt, base_url))
    
    # 答案部分
    if include_answers:
        lines.append("\n---\n")
        lines.append(f"\n## {fmt['answer_label']}\n")
        lines.append("")
        
        for idx, q in enumerate(questions, 1):
            lines.extend(_render_question_answer(q, idx, fmt, base_url, 
                                                  include_solutions, include_scoring))
    
    return "\n".join(lines)


def _render_question_stem(question, number, fmt, base_url):
    """渲染单道题目的题干部分。"""
    lines = []
    subs = question.get("subquestions") or []
    stem = question.get("stem", "")
    
    # 母题题干
    if subs:
        lines.append(f"**{number}.** {stem}")
    else:
        # 独立题目，包含标签
        tags_str = _format_tags(question.get("tags"), fmt["tags_label"])
        diff_str = _format_difficulty(question.get("difficulty"), fmt["difficulty_label"])
        meta = f" {tags_str} {diff_str}".strip() if tags_str or diff_str else ""
        lines.append(f"**{number}.** {stem}{meta}")
    
    # 题干图片
    stem_images = question.get("stem_images") or question.get("stem_image")
    if stem_images:
        lines.append(_images_to_md(stem_images, base_url))
    
    # 小问
    if subs:
        lines.append("")
        for sub_idx, sub in enumerate(subs, 1):
            sub_no = sub.get("source_no") or sub.get("no") or str(sub_idx)
            # 只有纯数字才加括号，已有括号的保持原样
            sub_no = str(sub_no).strip()
            if sub_no.isdigit():
                sub_no = f"({sub_no})"
            sub_stem = sub.get("stem", "")
            tags_str = _format_tags(sub.get("tags"), fmt["tags_label"])
            diff_str = _format_difficulty(sub.get("difficulty"), fmt["difficulty_label"])
            meta = f" {tags_str} {diff_str}".strip() if tags_str or diff_str else ""
            lines.append(f"　　{sub_no} {sub_stem}{meta}")
            
            # 小问图片
            sub_images = sub.get("stem_images") or sub.get("stem_image")
            if sub_images:
                lines.append(_images_to_md(sub_images, base_url))
    
    lines.append("")
    return lines


def _render_question_answer(question, number, fmt, base_url, include_solutions, include_scoring):
    """渲染单道题目的答案部分。"""
    lines = []
    subs = question.get("subquestions") or []
    
    lines.append(f"**{number}.**")
    
    if subs:
        # 有小问的题目
        for sub_idx, sub in enumerate(subs, 1):
            sub_no = sub.get("source_no") or sub.get("no") or str(sub_idx)
            sub_no = str(sub_no).strip()
            if sub_no.isdigit():
                sub_no = f"({sub_no})"
            lines.extend(_render_single_answer(sub, sub_no, fmt, base_url, 
                                                include_solutions, include_scoring, indent="　　"))
    else:
        # 独立题目
        lines.extend(_render_single_answer(question, "", fmt, base_url,
                                            include_solutions, include_scoring, indent=""))
    
    lines.append("")
    return lines


def _render_single_answer(question, prefix, fmt, base_url, include_solutions, include_scoring, indent=""):
    """渲染单个答案项。"""
    lines = []
    answer = question.get("answer", "—")
    
    # 答案（用方框框起来）
    if prefix:
        lines.append(f"{indent}{prefix}")
    lines.append(f"{indent}> **📋 {answer}**")
    
    # 答案图片
    answer_images = question.get("answer_images") or question.get("answer_image")
    if answer_images:
        lines.append(_images_to_md(answer_images, base_url))
    
    # 解题步骤
    if include_solutions and question.get("solution"):
        lines.append("")
        lines.append(f"{indent}**【{fmt['solution_label']}】**")
        solution = question.get("solution", "")
        for line in solution.split("\n"):
            lines.append(f"{indent}{line}")
    
    # 核心方法
    if include_solutions and question.get("method"):
        lines.append("")
        lines.append(f"{indent}**【{fmt['method_label']}】** {question['method']}")
    
    # 方法论标签
    if include_solutions and question.get("method_tags"):
        method_tags = "、".join(question["method_tags"])
        lines.append(f"{indent}**【方法论】** {method_tags}")
    
    # 评分信息
    if include_scoring:
        scoring = question.get("scoring_points")
        if scoring:
            lines.append("")
            lines.append(f"{indent}**【评分标准】**")
            for sp in scoring:
                lines.append(f"{indent}- {sp.get('point', '')}（{sp.get('score', 0)}分）")
        
        rules = question.get("grading_rules") or {}
        if rules.get("common_errors"):
            lines.append(f"{indent}**【常见错误】**")
            for err in rules["common_errors"]:
                lines.append(f"{indent}- {err}")
    
    lines.append("")
    return lines


def generate_exam_html(exam, questions, subject="", base_url="", include_answers=True,
                       include_solutions=True, include_scoring=False):
    """生成考试试卷的 HTML（用于 PNG 导出）。"""
    fmt = get_subject_format(subject)
    
    html_parts = ["""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<!-- KaTeX for LaTeX rendering -->
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/contrib/auto-render.min.js"
    onload="renderMathInElement(document.body, {
        delimiters: [
            {left: '$$', right: '$$', display: true},
            {left: '$', right: '$', display: false},
            {left: '\\\\[', right: '\\\\]', display: true},
            {left: '\\\\(', right: '\\\\)', display: false}
        ],
        throwOnError: false
    });"></script>
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { 
    font-family: "PingFang SC", "Microsoft YaHei", "Hiragino Sans GB", sans-serif;
    font-size: 14px; line-height: 1.8; padding: 40px; max-width: 900px; margin: 0 auto;
    background: #fff; color: #333;
}
.title { text-align: center; margin-bottom: 20px; }
.title h1 { font-size: 24px; font-weight: bold; margin-bottom: 8px; }
.title .meta { font-size: 13px; color: #666; }
.info-bar { text-align: center; font-size: 13px; color: #666; margin-bottom: 20px; padding: 10px; border-bottom: 2px solid #333; }
.section-title { font-size: 18px; font-weight: bold; margin: 30px 0 20px; padding-bottom: 8px; border-bottom: 1px solid #ddd; }
.question { margin-bottom: 24px; }
.question-no { font-weight: bold; }
.question-stem { margin-left: 0; }
.sub-question { margin-left: 2em; margin-top: 8px; }
.sub-no { font-weight: normal; color: #666; }
.tag { display: inline-block; font-size: 12px; font-weight: bold; color: #1456f0; margin-left: 8px; }
.tag-method { color: #9a3412; }
.difficulty { display: inline-block; font-size: 12px; font-weight: bold; color: #047857; margin-left: 8px; }
.question-image { max-width: 100%; margin: 10px 0; border: 1px solid #eee; border-radius: 4px; }

/* 答案区新布局 */
.answer-item { margin-top: 16px; margin-bottom: 8px; }
.difficulty-row { font-size: 13px; color: #047857; font-weight: 500; margin-bottom: 4px; }
.tags-row { font-size: 13px; color: #1456f0; font-weight: 500; margin-bottom: 8px; }

/* 双栏布局 */
.answer-columns { display: flex; gap: 12px; align-items: stretch; margin-top: 8px; }
.answer-col { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.answer-box-label { font-size: 11px; color: #666; margin-bottom: 4px; font-weight: 500; }

/* 蓝色标准答案框 */
.answer-standard { 
    background: #eff6ff; border: 2px solid #3b82f6; border-radius: 6px; 
    padding: 12px 16px; font-weight: 600; font-size: 15px; color: #1e40af;
    flex: 1;
}

/* 绿色AI验证框 */
.answer-ai { 
    background: #f0fdf4; border: 2px solid #22c55e; border-radius: 6px; 
    padding: 12px 16px; font-size: 13px; color: #166534;
    flex: 1;
}
.ai-section { margin-bottom: 8px; }
.ai-section:last-child { margin-bottom: 0; }
.ai-section strong { color: #15803d; }

/* 旧样式保留兼容 */
.answer-box { 
    background: #f0f7ff; border: 2px solid #1456f0; border-radius: 6px; 
    padding: 10px 16px; margin: 8px 0; font-weight: bold; font-size: 15px;
}
.solution-section { margin-top: 12px; padding-left: 1em; border-left: 3px solid #e5e7eb; }
.solution-label { font-weight: bold; font-size: 13px; color: #374151; margin-bottom: 4px; }
.solution-content { font-size: 13px; white-space: pre-wrap; }
.method-box { background: #fff7ed; padding: 8px 12px; border-radius: 4px; margin-top: 8px; font-size: 13px; }
.method-label { font-weight: bold; color: #9a3412; }
.scoring-section { margin-top: 12px; padding: 10px; background: #f9fafb; border-radius: 4px; font-size: 12px; }
.scoring-label { font-weight: bold; color: #374151; margin-bottom: 4px; }
.scoring-item { margin-left: 1em; }
.error-item { color: #dc2626; margin-left: 1em; }
hr { border: none; border-top: 2px solid #333; margin: 30px 0; }

@media (max-width: 600px) {
    .answer-columns { flex-direction: column; }
}
</style>
</head>
<body>
"""]
    
    # 标题
    html_parts.append(f"""<div class="title">
<h1>{_escape_html(exam.get('title', '考试'))}</h1>
<div class="meta">{_escape_html(exam.get('exam_date', ''))}</div>
</div>""")
    
    # 信息栏
    info_parts = []
    if exam.get("full_score"):
        info_parts.append(f"满分：{exam['full_score']}分")
    info_parts.append(f"生成日期：{datetime.now().strftime('%Y年%m月%d日')}")
    html_parts.append(f'<div class="info-bar">{" | ".join(info_parts)}</div>')
    
    # 试题部分
    html_parts.append('<div class="section-title">试 题</div>')
    
    for idx, q in enumerate(questions, 1):
        html_parts.append(_render_question_stem_html(q, idx, fmt, base_url))
    
    # 答案部分
    if include_answers:
        html_parts.append('<hr>')
        html_parts.append(f'<div class="section-title">{fmt["answer_label"]}</div>')
        
        for idx, q in enumerate(questions, 1):
            html_parts.append(_render_question_answer_html(q, idx, fmt, base_url,
                                                            include_solutions, include_scoring))
    
    html_parts.append("</body></html>")
    return "\n".join(html_parts)


def _escape_html(text):
    """转义 HTML 特殊字符，保留 LaTeX 公式。"""
    if not text:
        return ""
    # 先转义基本 HTML 字符
    text = (text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;"))
    # 保留换行（转为 <br>）
    text = text.replace("\n", "<br>\n")
    return text


def _render_question_stem_html(question, number, fmt, base_url):
    """渲染题目题干的 HTML。"""
    subs = question.get("subquestions") or []
    stem = _escape_html(question.get("stem", ""))
    
    html = f'<div class="question">'
    
    if subs:
        html += f'<span class="question-no">{number}.</span> <span class="question-stem">{stem}</span>'
    else:
        tags_html = _render_tags_html(question.get("tags"), fmt["tags_label"])
        diff_html = _render_difficulty_html(question.get("difficulty"), fmt["difficulty_label"])
        html += f'<span class="question-no">{number}.</span> <span class="question-stem">{stem}</span>{tags_html}{diff_html}'
    
    # 题干图片
    stem_images = question.get("stem_images") or question.get("stem_image")
    if stem_images:
        html += _render_images_html(stem_images, base_url)
    
    # 小问
    if subs:
        for sub_idx, sub in enumerate(subs, 1):
            sub_no = sub.get("source_no") or sub.get("no") or str(sub_idx)
            sub_no = str(sub_no).strip()
            if sub_no.isdigit():
                sub_no = f"({sub_no})"
            sub_stem = _escape_html(sub.get("stem", ""))
            tags_html = _render_tags_html(sub.get("tags"), fmt["tags_label"])
            diff_html = _render_difficulty_html(sub.get("difficulty"), fmt["difficulty_label"])
            
            html += f'<div class="sub-question"><span class="sub-no">{sub_no}</span> {sub_stem}{tags_html}{diff_html}'
            
            sub_images = sub.get("stem_images") or sub.get("stem_image")
            if sub_images:
                html += _render_images_html(sub_images, base_url)
            html += '</div>'
    
    html += '</div>'
    return html


def _render_tags_html(tags, label):
    """渲染标签的 HTML。"""
    if not tags:
        return ""
    if isinstance(tags, str):
        tags = [tags]  # 兼容字符串格式
    try:
        tag_text = "、".join(str(t) for t in tags)
    except (TypeError, ValueError):
        tag_text = str(tags)
    return f'<span class="tag">【{label}】{_escape_html(tag_text)}</span>'


def _render_difficulty_html(difficulty, label):
    """渲染难度的 HTML。"""
    diff_text = DIFFICULTY_LABELS.get(difficulty, "")
    if not diff_text:
        return ""
    return f'<span class="difficulty">【{label}】{diff_text}</span>'


def _render_images_html(images, base_url):
    """渲染图片的 HTML。"""
    if not images:
        return ""
    if isinstance(images, str):
        images = [images]
    html = ""
    for img in images:
        if img:
            url = f"{base_url.rstrip('/')}/files/{img}" if base_url else f"/files/{img}"
            html += f'<div><img src="{url}" class="question-image" alt="附图"></div>'
    return html


def _render_question_answer_html(question, number, fmt, base_url, include_solutions, include_scoring):
    """渲染题目答案的 HTML。"""
    subs = question.get("subquestions") or []
    
    html = f'<div class="question"><span class="question-no">{number}.</span>'
    
    if subs:
        for sub_idx, sub in enumerate(subs, 1):
            sub_no = sub.get("source_no") or sub.get("no") or str(sub_idx)
            sub_no = str(sub_no).strip()
            if sub_no.isdigit():
                sub_no = f"({sub_no})"
            html += _render_single_answer_html(sub, sub_no, fmt, base_url,
                                                include_solutions, include_scoring)
    else:
        html += _render_single_answer_html(question, "", fmt, base_url,
                                            include_solutions, include_scoring)
    
    html += '</div>'
    return html


def _render_single_answer_html(question, prefix, fmt, base_url, include_solutions, include_scoring):
    """渲染单个答案的 HTML - 新布局：难度 → 知识点 → 蓝色标准答案框 | 绿色AI验证框。"""
    answer = _escape_html(question.get("answer", "—"))
    
    html = ""
    if prefix:
        html += f'<div class="answer-item"><span class="sub-no">{prefix}</span></div>'
    
    # 第一行：难度星级
    difficulty = question.get("difficulty")
    if difficulty:
        diff_text = DIFFICULTY_LABELS.get(difficulty, "")
        if diff_text:
            html += f'<div class="difficulty-row">{diff_text}</div>'
    
    # 第二行：知识点标签（蓝色）
    tags = question.get("tags")
    if tags:
        if isinstance(tags, str):
            tags = [tags]
        try:
            tag_text = "、".join(str(t) for t in tags)
        except (TypeError, ValueError):
            tag_text = str(tags)
        html += f'<div class="tags-row">{_escape_html(tag_text)}</div>'
    
    # 答案图片（放在答案框上方）
    answer_images = question.get("answer_images") or question.get("answer_image")
    if answer_images:
        html += _render_images_html(answer_images, base_url)
    
    # 双栏布局：蓝色标准答案框 | 绿色AI验证框
    html += '<div class="answer-columns">'
    
    # 左侧：蓝色标准答案框
    html += f'<div class="answer-col answer-col-standard">'
    html += f'<div class="answer-box-label">标准答案</div>'
    html += f'<div class="answer-box answer-standard">📋 {answer}</div>'
    html += '</div>'
    
    # 右侧：绿色AI验证框（解题步骤 + 核心方法）
    has_ai_content = include_solutions and (question.get("solution") or question.get("method"))
    if has_ai_content:
        html += f'<div class="answer-col answer-col-ai">'
        html += f'<div class="answer-box-label">AI 解析验证</div>'
        html += f'<div class="answer-box answer-ai">'
        
        # 解题步骤
        if question.get("solution"):
            solution = _escape_html(question.get("solution", ""))
            html += f'<div class="ai-section"><strong>【{fmt["solution_label"]}】</strong><br>{solution}</div>'
        
        # 核心方法
        if question.get("method"):
            method = _escape_html(question["method"])
            html += f'<div class="ai-section"><strong>【{fmt["method_label"]}】</strong> {method}</div>'
        
        # 方法论标签
        if question.get("method_tags"):
            if isinstance(question["method_tags"], list):
                method_tags = _escape_html("、".join(str(t) for t in question["method_tags"]))
            else:
                method_tags = _escape_html(str(question["method_tags"]))
            html += f'<div class="ai-section"><strong>【方法论】</strong> {method_tags}</div>'
        
        html += '</div></div>'
    
    html += '</div>'  # end answer-columns
    
    # 评分信息（放在双栏下方）
    if include_scoring:
        scoring = question.get("scoring_points")
        rules = question.get("grading_rules") or {}
        if scoring or rules:
            html += '<div class="scoring-section">'
            if scoring:
                html += '<div class="scoring-label">【评分标准】</div>'
                for sp in scoring:
                    html += f'<div class="scoring-item">• {_escape_html(sp.get("point", ""))}（{sp.get("score", 0)}分）</div>'
            if rules.get("common_errors"):
                html += '<div class="scoring-label" style="margin-top:8px;">【常见错误】</div>'
                for err in rules["common_errors"]:
                    html += f'<div class="error-item">• {_escape_html(err)}</div>'
            html += '</div>'
    
    return html


def save_exam_publication(db, exam_id, teacher_id, md_content, html_content,
                          visibility="teacher", include_answers=True, include_solutions=True):
    """保存考试发布记录。
    
    Args:
        db: 数据库连接
        exam_id: 考试 ID
        teacher_id: 教师 ID
        md_content: Markdown 内容
        html_content: HTML 内容
        visibility: 可见性 ('students', 'teacher', 'admin')
        include_answers: 是否包含答案
        include_solutions: 是否包含解题步骤
    
    Returns:
        publication_id
    """
    content_hash = hashlib.sha256(md_content.encode()).hexdigest()[:16]
    
    db.execute("""
        INSERT INTO exam_publications(exam_id, teacher_id, md_content, html_content,
                                       content_hash, visibility, include_answers, include_solutions,
                                       created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, datetime('now', '+8 hours'))
    """, (exam_id, teacher_id, md_content, html_content, content_hash, visibility,
          1 if include_answers else 0, 1 if include_solutions else 0))
    return db.execute("SELECT last_insert_rowid()").fetchone()[0]
