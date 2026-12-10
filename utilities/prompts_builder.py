# -*- coding: utf-8 -*-
"""提示词运行时拼装器。

将通用规则块与学科特定补丁按编号顺序拼接，生成完整的提示词常量。
核心约束：subject="化学" 下的输出必须与原 DEFAULT_GRADE_PROMPT 等常量
逐字一致，确保零回归。

不依赖 pdfgrade.py —— 通用主体字符串在本模块中硬编码（从原始值提取而来）。
"""

from .prompt_registry import get_prompt_text
import re

from .prompts_generic import (
    GRADE_HEADER, GRADE_RULE_1_GENERIC, GRADE_RULE_2_GENERIC,
    GRADE_RULE_4_GENERIC, GRADE_RULE_5_GENERIC, GRADE_RULE_6_GENERIC,
    GRADE_RULE_7_GENERIC, GRADE_RULE_8_GENERIC,
)
from .prompts_subjects import get_subject_variant


# ---------------------------------------------------------------------------
# 各提示词的通用主体（从原始 pdfgrade.py 提取，学科无关）
# ---------------------------------------------------------------------------

# DEFAULT_REPORT_PROMPT 去掉最后一行 LaTeX 格式段
REPORT_BODY_GENERIC = get_prompt_text("legacy.prompts_builder.report_body_generic")

# QUICK_NOTE_PROMPT: 角色前缀为 {role} 占位，末尾去掉 LaTeX 格式段
QUICK_BODY_GENERIC_TEMPLATE = get_prompt_text("legacy.prompts_builder.quick_body_generic_template")

# SCOPE_PROMPT: 规则 6（LaTeX）替换为 {SCOPE_LATEX} 占位
SCOPE_BODY_TEMPLATE = get_prompt_text("legacy.prompts_builder.scope_body_template")

# LECTURE_SUMMARY_PROMPT 去掉最后一行 LaTeX 格式段
SUMMARY_BODY_GENERIC = get_prompt_text("legacy.prompts_builder.summary_body_generic")


# ---------------------------------------------------------------------------
# DEFAULT_GRADE_PROMPT 构造
# ---------------------------------------------------------------------------

def build_grade_prompt(subject="化学"):
    """拼装 DEFAULT_GRADE_PROMPT —— 红线规则 1~10 按编号排列。"""
    v = get_subject_variant(subject)
    parts = [
        GRADE_HEADER,
        GRADE_RULE_1_GENERIC,
        GRADE_RULE_2_GENERIC,
        v["grade_rule_3"],
        GRADE_RULE_4_GENERIC,
        GRADE_RULE_5_GENERIC,
        GRADE_RULE_6_GENERIC,
        GRADE_RULE_7_GENERIC,
        GRADE_RULE_8_GENERIC,
        v["grade_rule_9"],
        v["grade_rule_10"],
    ]
    return "".join(parts)


# ---------------------------------------------------------------------------
# DEFAULT_REPORT_PROMPT 构造
# ---------------------------------------------------------------------------

def build_report_prompt(subject="化学"):
    v = get_subject_variant(subject)
    return REPORT_BODY_GENERIC + v["report_latex_rule"]


# ---------------------------------------------------------------------------
# QUICK_NOTE_PROMPT 构造
# ---------------------------------------------------------------------------

def build_quick_note_prompt(subject="化学"):
    v = get_subject_variant(subject)
    role = v.get("quick_note_role", "老师")
    body = QUICK_BODY_GENERIC_TEMPLATE.replace("{role}", role)
    return body + v["quick_note_latex_rule"]


# ---------------------------------------------------------------------------
# SCOPE_PROMPT 构造
# ---------------------------------------------------------------------------

def build_scope_prompt(subject="化学"):
    v = get_subject_variant(subject)
    return SCOPE_BODY_TEMPLATE.replace(
        "{SCOPE_LATEX}", v["scope_latex_rule"].rstrip("\n")
    )


# ---------------------------------------------------------------------------
# LECTURE_SUMMARY_PROMPT 构造
# ---------------------------------------------------------------------------

def build_lecture_summary_prompt(subject="化学"):
    v = get_subject_variant(subject)
    return SUMMARY_BODY_GENERIC + v["summary_latex_rule"]


# ---------------------------------------------------------------------------
# TAG 规则（直接返回原始值，TAG 本身学科无关）
# ---------------------------------------------------------------------------

def build_tag_prompt(subject="化学"):
    from . import pdfgrade as _pdf
    return _pdf.TAG_PROMPT


def build_tag_rules(subject="化学"):
    from . import pdfgrade as _pdf
    return _pdf.TAG_RULES


# ---------------------------------------------------------------------------
# 计算题误差说明（运行时注入）
# ---------------------------------------------------------------------------

def build_tolerance_instruction(subject="化学", tolerance_pct=None):
    if not tolerance_pct or tolerance_pct <= 0:
        return ""
    from .prompt_registry import render_prompt_text
    v = get_subject_variant(subject)
    return render_prompt_text("homework.tolerance_instruction", prefix=v.get("grade_tolerance_prefix", "数值计算题："),
                              tolerance_pct=f"{tolerance_pct:g}")


def build_quick_note_tolerance_sentence(subject="化学", tolerance_pct=None):
    if not tolerance_pct or tolerance_pct <= 0:
        return ""
    from .prompt_registry import render_prompt_text
    v = get_subject_variant(subject)
    return render_prompt_text("homework.quick_note_tolerance", prefix=v.get("grade_tolerance_prefix", "本题数值计算"),
                              tolerance_pct=f"{tolerance_pct:g}")
