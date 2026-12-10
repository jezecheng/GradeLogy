from .prompt_registry import get_prompt_text
# -*- coding: utf-8 -*-
"""英语智能出题提示词。

两步式生成：
1. 先拆解教师勾选的参考试卷，形成题型结构、考查范围、词汇范围与风格蓝图；
2. 再依据蓝图与互联网检索到的近期文章线索，生成带红色答案/思路/题眼/陷阱的 Markdown 试卷。

红色标记统一使用 ``==...==``，由报告渲染器转换为红色文字，避免在提示词中输出 HTML。
"""

GRADE_OPTIONS = ("六年级", "七年级", "八年级", "九年级", "高一", "高二", "高三")


BLUEPRINT_PROMPT = get_prompt_text("legacy.prompts_paper.blueprint_prompt")


GENERATION_PROMPT = get_prompt_text("legacy.prompts_paper.generation_prompt")


SECTION_PROMPT = get_prompt_text("legacy.prompts_paper.section_prompt")


STRUCTURE_PROMPT = get_prompt_text("legacy.prompts_paper.structure_prompt")


def _clean(text, keep=0):
    text = str(text or "").strip()
    if keep and len(text) > keep:
        return text[:keep].rstrip() + "…"
    return text


def build_blueprint_prompt(*, reference, extra="", grade="九年级"):
    prompt = BLUEPRINT_PROMPT.replace("{{REFERENCE}}", reference or "（无）")
    prompt = prompt.replace("{{EXTRA}}", _clean(extra, 2000) or "（无）")
    if grade:
        prompt = f"本次目标年级为{grade}，请据此判断考查范围与词汇难度。\n\n" + prompt
    return prompt


def build_generation_prompt(*, blueprint, articles, reference, extra="", grade="九年级"):
    prompt = GENERATION_PROMPT.replace("{{GRADE}}", grade or "九年级")
    prompt = prompt.replace("{{BLUEPRINT}}", blueprint or "（蓝图缺失，请按参考试卷风格出题）")
    prompt = prompt.replace("{{ARTICLES}}", articles or "（本次联网检索无可用结果，请基于蓝图主题原创改编）")
    prompt = prompt.replace("{{REFERENCE}}", reference or "（无）")
    prompt = prompt.replace("{{EXTRA}}", _clean(extra, 2000) or "（无）")
    return prompt


def build_section_prompt(*, blueprint, section, other_sections, start_no,
                         articles, reference, extra="", grade="九年级"):
    """分节生成提示词：只出某一个大题，避免整卷一次输出被截断。"""
    prompt = SECTION_PROMPT.replace("{{GRADE}}", grade or "九年级")
    prompt = prompt.replace("{{BLUEPRINT}}", blueprint or "（蓝图缺失，请按参考试卷风格出题）")
    prompt = prompt.replace("{{SECTION}}", section or "（未指定，请按蓝图生成一个大题）")
    prompt = prompt.replace("{{OTHER_SECTIONS}}", other_sections or "（无）")
    prompt = prompt.replace("{{START_NO}}", str(start_no or 1))
    prompt = prompt.replace("{{ARTICLES}}", articles or "（本次联网检索无可用结果，请基于蓝图主题原创改编）")
    prompt = prompt.replace("{{REFERENCE}}", reference or "（无）")
    prompt = prompt.replace("{{EXTRA}}", _clean(extra, 2000) or "（无）")
    return prompt


def build_structure_prompt(*, markdown, full_score="", grade="九年级"):
    prompt = STRUCTURE_PROMPT.replace("{{MARKDOWN}}", markdown or "（无）")
    prompt = prompt.replace("{{FULL_SCORE}}", str(full_score or "未标注"))
    if grade:
        prompt = f"本次试卷面向{grade}学生。\n\n" + prompt
    return prompt


def catalog_texts():
    """返回「我的提示词」页面展示用文本（保留占位符，便于教师理解提示词结构）。"""
    return (
        ("paper_blueprint_prompt", "英语智能出题·命题蓝图提示词",
         "拆解教师勾选的参考试卷，输出题型结构、考查范围、词汇范围与命题风格蓝图，不直接出题。",
         BLUEPRINT_PROMPT),
        ("paper_generate_prompt", "英语智能出题·试卷生成提示词",
         "依据命题蓝图与互联网文章线索生成完整 Markdown 英语试卷，逐题用红色标注答案、思路、题眼与易错陷阱。",
         GENERATION_PROMPT),
        ("paper_structure_prompt", "英语智能出题·结构化题目提示词",
         "把生成的 Markdown 试卷整理成草稿包可直接展示与编辑的结构化题目 JSON。",
         STRUCTURE_PROMPT),
    )
