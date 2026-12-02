# -*- coding: utf-8 -*-
"""按学科注册的提示词特定补丁。

化学变体的每个字符串都从原始 pdfgrade.py 逐字提取而来，确保 builder 拼装后与
DEFAULT_GRADE_PROMPT 等常量零差异。
物理变体为 Phase 1 预置，供后续课程绑定 subject 时启用。
"""

from .prompts_generic import LATEX_FORMATTING_RULE_GENERIC


# ---------------------------------------------------------------------------
# 化学变体 —— 从原始 pdfgrade.py 逐字提取
# ---------------------------------------------------------------------------

_CHEM_GRADE_RULE_3 = '3. 化学方程式/离子方程式必须查配平、条件、状态符号、可逆号；数值题查有效数字与单位。\n'
_CHEM_GRADE_RULE_9 = '9. 化学式、离子式、数学式请用轻量 LaTeX 写法，用一对 $ 包裹，例如碳酸根写 $\\mathrm{CO_3^{2-}}$、硫酸根写 $\\mathrm{SO_4^{2-}}$、电子转移数写 $2e^-$、pH 计算写 $\\mathrm{pH}=-\\lg[\\mathrm{H^+}]$；化学方程式可写 $\\mathrm{2H_2+O_2\\xrightarrow{\\text{点燃}}2H_2O}$。纯文字描述不要加 $。\n'
_CHEM_GRADE_RULE_10 = '10. 化学计算题：先核对学生的计算过程与最终数值。若最终数值与标准答案的相对误差在合理范围内（默认 2%，以补充要求给出的比例为准），判「对」，comment 写“误差在合理范围内”，不得写成“与标准答案一致”；若超出该范围，判「错」或「半对」，并尽量回溯学生手写计算过程，指出从哪一步开始出现数值偏差（如某一步的物质的量、浓度或质量计算），把偏差位置写入 comment。'
_CHEM_REPORT_LATEX = '化学式、离子式、数学式请用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{CO_3^{2-}}$、$\\mathrm{SO_4^{2-}}$、$2e^-$；纯文字不要加 $。'
_CHEM_QUICK_NOTE_ROLE = '化学老师'
_CHEM_QUICK_NOTE_LATEX = '5. 化学式、公式和符号一律用 LaTeX 并以 $...$ 包裹，例如 $\\mathrm{Na_2CO_3}$、$\\Delta$。'
_CHEM_SCOPE_LATEX = '6. 化学式、离子式、数学式用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{Fe^{3+}}$、$\\mathrm{H_2SO_4}$、$\\Delta H<0$；纯文字不要加 $。\n'
_CHEM_SUMMARY_LATEX = '化学式、离子式、数学式请用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{CO_3^{2-}}$、$\\mathrm{SO_4^{2-}}$、$2e^-$；纯文字不要加 $。'


# ---------------------------------------------------------------------------
# 初中物理变体 —— 手工编写，不含中文双引号嵌套
# ---------------------------------------------------------------------------

_PHYS_GRADE_RULE_3 = (
    "3. 物理公式计算题必须检查：原始公式是否写出、代入数据是否带单位、"
    "计算过程是否展示、最终结果是否带单位及单位换算是否正确；"
    "作图题（受力图、电路图、光路图、杠杆图等）检查完整性、规范性、方向/角度标注；"
    "实验题检查实验原理、器材选择依据、操作步骤、数据处理方法与误差分析。\n"
)

_PHYS_GRADE_RULE_9 = (
    "9. 物理量、公式、单位请用轻量 LaTeX 写法，用一对 $ 包裹，"
    "例如牛顿第二定律写 $F=ma$、电功率写 $P=UI$、密度写 $\\rho=\\frac{m}{V}$、"
    "光速写 $c=3\\times10^8\\,\\mathrm{m/s}$；"
    "电路符号（如电阻 $R$、电压 $U$、电流 $I$）直接写字母即可。纯文字描述不要加 $。\n"
)

_PHYS_GRADE_RULE_10 = (
    "10. 物理数值计算题：先核对学生的计算过程与最终数值。若最终数值与标准答案的相对误差在合理范围内"
    "（默认 2%，以补充要求给出的比例为准），判「对」，comment 写\u201c误差在合理范围内\u201d，"
    "不得写成\u201c与标准答案一致\u201d；若超出该范围，判「错」或「半对」，并尽量回溯学生手写计算过程，"
    "指出从哪一步开始出现数值偏差（如某一步的中间量计算、单位换算或公式应用），把偏差位置写入 comment。"
)

_PHYS_REPORT_LATEX = (
    "物理量符号、公式和单位请用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$；纯文字不要加 $。"
)

_PHYS_QUICK_NOTE_ROLE = "物理老师"

_PHYS_QUICK_NOTE_LATEX = (
    "5. 物理量符号、公式和单位一律用 LaTeX 并以 $...$ 包裹，例如 $F=ma$、$P=UI$、$\\rho$。"
)

_PHYS_SCOPE_LATEX = (
    "6. 物理量符号、公式和单位用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$；纯文字不要加 $。\n"
)

_PHYS_SUMMARY_LATEX = (
    "物理量符号、公式和单位请用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$；纯文字不要加 $。"
)


# ---------------------------------------------------------------------------
# 学科注册表
# ---------------------------------------------------------------------------

SUBJECT_VARIANTS = {
    "化学": {
        "grade_rule_3": _CHEM_GRADE_RULE_3,
        "grade_rule_9": _CHEM_GRADE_RULE_9,
        "grade_rule_10": _CHEM_GRADE_RULE_10,
        "report_latex_rule": _CHEM_REPORT_LATEX,
        "quick_note_role": _CHEM_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _CHEM_QUICK_NOTE_LATEX,
        "scope_latex_rule": _CHEM_SCOPE_LATEX,
        "summary_latex_rule": _CHEM_SUMMARY_LATEX,
        "grade_tolerance_prefix": "化学计算题：",
    },
    "初中物理": {
        "grade_rule_3": _PHYS_GRADE_RULE_3,
        "grade_rule_9": _PHYS_GRADE_RULE_9,
        "grade_rule_10": _PHYS_GRADE_RULE_10,
        "report_latex_rule": _PHYS_REPORT_LATEX,
        "quick_note_role": _PHYS_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _PHYS_QUICK_NOTE_LATEX,
        "scope_latex_rule": _PHYS_SCOPE_LATEX,
        "summary_latex_rule": _PHYS_SUMMARY_LATEX,
        "grade_tolerance_prefix": "物理计算题：",
    },
}

# 默认学科（当 subject 参数缺失或未注册时回退到此）
DEFAULT_SUBJECT = "化学"


def get_subject_variant(subject):
    """返回指定学科的变体字典；未注册则回退 DEFAULT_SUBJECT。"""
    if subject and subject in SUBJECT_VARIANTS:
        return SUBJECT_VARIANTS[subject]
    return SUBJECT_VARIANTS[DEFAULT_SUBJECT]


def supported_subjects():
    """返回所有已注册学科的名称列表。"""
    return list(SUBJECT_VARIANTS.keys())
