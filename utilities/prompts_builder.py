# -*- coding: utf-8 -*-
"""提示词运行时拼装器。

将通用规则块与学科特定补丁按编号顺序拼接，生成完整的提示词常量。
核心约束：subject="化学" 下的输出必须与原 DEFAULT_GRADE_PROMPT 等常量
逐字一致，确保零回归。

不依赖 pdfgrade.py —— 通用主体字符串在本模块中硬编码（从原始值提取而来）。
"""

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
REPORT_BODY_GENERIC = (
    "你是阅卷老师。下面给出某位学生一次作业的逐题判定、题目难度星数、失分点与总评。\n"
    "请为学生写一段批改评语。\n"
    "要求：只依据给定的判定，不要编造学生没写的内容；语气客观、以鼓励为主；"
    "结合题目难度解释表现，区分高难题挑战与低难度基础题失分；难度缺失时不要推断。"
    "improve 最多 3 条，按严重程度排序；没有失分点就给空数组。\n"
)

# QUICK_NOTE_PROMPT: 角色前缀为 {role} 占位，末尾去掉 LaTeX 格式段
QUICK_BODY_GENERIC_TEMPLATE = (
    "你是{role}，正在人工复核一道题的评语。请根据题干、学生作答、标准答案、"
    "老师给出的本题判定，以及老师是否接受「计算答案在合理范围内」，重写这条本题评语。\n"
    "规则（按优先级从高到低）：\n"
    "1. 结论必须与老师的判定一致，判定优先级最高：\n"
    "   判定为「对」时只说明正确之处，不得出现失分点、扣分理由或\u201c超出范围\u201d等否定表述；"
    "即使未勾选\u201c合理范围\u201d，也不得把正确结论改写成错误。\n"
    "   判定为「半对」时指出已得部分与仍缺要点；判定为「错」时指出关键错误与正确做法。\n"
    "2. 判定为「无法判定」时说明需要人工核对什么。\n"
    "3. 仅在判定不是「对」时，才根据\u201c是否接受合理范围\u201d说明数值偏差："
    "接受时，有效数字、四舍五入等偏差不视为错误，并写作\u201c误差在合理范围内（约 x%）\u201d，"
    "不得写成\u201c与标准答案一致\u201d；不接受时，指出数值超出合理范围，并尽量回溯学生手写计算过程，"
    "指出从哪一步开始出现数值偏差。\n"
    "4. 只输出评语正文，不要标题、不要 JSON、不要列表，控制在 120 字以内，语气直接、具体。\n"
)

# SCOPE_PROMPT: 规则 6（LaTeX）替换为 {SCOPE_LATEX} 占位
SCOPE_BODY_TEMPLATE = (
    "你是阅卷助理。附件是教师版标准答案的整页扫描图。\n"
    "请只输出 JSON，不要输出解释或代码块标记：\n"
    '{"questions":[{"no":"原卷大题号","hint":"这题考查什么（不超过 20 字）",'
    '"stem":"母题题干（不含各小问正文）","subquestions":['
    '{"no":"原卷小问题号","hint":"小问考查什么（不超过 20 字）",'
    '"stem":"该小问题干"}]}]}\n'
    "规则：\n"
    "1. 按标准答案的大题顺序列出题目；模型须区分母题公共题干和每个独立小问。\n"
    "2. 没有小问的大题留空 subquestions，整道题作为一个独立批改项。\n"
    "3. 有小问的大题把每问单独放在 subquestions 中，不能把多个小问合并；母题本身不作为额外批改项。\n"
    "4. no 仅用于保留原卷题号作识别参考，系统会重新连续编号；看不清的原题号不要编造。\n"
    "5. stem 逐字保留文字：母题 stem 含公共条件、数据、选项；小问 stem 只含本问内容。"
    "不要改写、不要给解答、不要写「略」或省略号。\n"
    "{SCOPE_LATEX}\n"
    "7. 每个 stem 控制在 600 字以内；超长时压缩重复描述，但条件、数据及各小问正文不得省略。"
)

# LECTURE_SUMMARY_PROMPT 去掉最后一行 LaTeX 格式段
SUMMARY_BODY_GENERIC = (
    "你是教研组组长。下面给出一次作业中全班学生的逐题判定统计，"
    "每题难度星数，以及每道题的代表性评语（取多份作业的 ai_comment）。\n"
    "请输出两段内容：\n"
    "1) 每题要点（每题一行短句，5~25 字）：这道题全班主要的错在哪里、或者大家普遍做得好的地方。\n"
    "2) 整体总结（3~6 句，150~300 字）：这次作业全班整体情况、最普遍的几类问题、值得肯定的地方、对下次教学的建议。\n"
    "只输出 JSON：\n"
    '{"per_question":{"题号":"要点",...},'
    '"overall":"整体总结内容"}\n'
    "要求：只依据给定数据，不要编造；分析错误率时结合题目难度，区分高难题挑战与基础题失分；"
    "难度缺失时不猜测。每题要点简洁，整体总结客观、有教学参考价值。"
    "若提供了知识图谱前置依赖，整体总结中应指出全班共性失分的底层前置知识漏洞，"
    "并建议讲评课先补对应前置基础；若未提供，则仅依据题目统计总结。\n"
)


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
    v = get_subject_variant(subject)
    prefix = v.get("grade_tolerance_prefix", "数值计算题：")
    return (
        prefix + "先核对学生的计算过程与最终数值。"
        f"若最终数值与标准答案的相对误差 ≤{tolerance_pct:g}% 视为「在合理范围内」。"
        "学生结果与该范围一致时判「对」，评语写作「误差在合理范围内（约 x%）」，"
        "不得写成「与标准答案一致」；超出该范围时判「错」或「半对」，"
        "并尽量回溯学生手写计算过程，指出从哪一步开始出现数值偏差，把偏差位置写入本题评语。"
    )


def build_quick_note_tolerance_sentence(subject="化学", tolerance_pct=None):
    if not tolerance_pct or tolerance_pct <= 0:
        return ""
    v = get_subject_variant(subject)
    prefix = v.get("grade_tolerance_prefix", "本题数值计算")
    return f"\n本题{prefix}的合理误差按相对误差 ≤{tolerance_pct:g}% 判定。"
