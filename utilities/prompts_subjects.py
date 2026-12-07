# -*- coding: utf-8 -*-
"""按学科注册的提示词特定补丁。

每个学科都有独立的提示词变体，用于批改、报告、考试分析等场景。
初中物理学科已完成调教，其他学科使用通用模板，后续逐步调整。
"""

from .prompts_generic import LATEX_FORMATTING_RULE_GENERIC


# ---------------------------------------------------------------------------
# 通用模板（文科类、尚未调教的学科先用此模板）
# ---------------------------------------------------------------------------

def _generic_variant(subject_name, role_name, latex_rule="", grade_rule_3="", 
                     exam_rules="", grading_rules=""):
    """生成学科通用变体（尚未精调的学科使用）。"""
    return {
        "grade_rule_3": grade_rule_3 or f"3. {subject_name}作答必须检查：要点是否完整、表述是否准确、逻辑是否清晰。\n",
        "grade_rule_9": latex_rule or LATEX_FORMATTING_RULE_GENERIC,
        "grade_rule_10": f"10. {subject_name}主观题：先核对学生的答案要点。若要点完整、表述准确，判「对」；若部分正确，判「半对」并指出缺失或错误的部分；若完全错误，判「错」并说明正确答案。",
        "report_latex_rule": latex_rule.replace("9. ", "").replace("\n", "") if latex_rule else "数学式请用轻量 LaTeX，用一对 $ 包裹；纯文字不要加 $。",
        "quick_note_role": role_name,
        "quick_note_latex_rule": f"5. 专业术语和符号保持准确，必要时用 LaTeX 表示数学式。",
        "scope_latex_rule": f"6. {subject_name}专业术语保持准确，数学式用 $ 包裹。\n",
        "summary_latex_rule": "数学式请用轻量 LaTeX，用一对 $ 包裹；纯文字不要加 $。",
        "grade_tolerance_prefix": f"{subject_name}计算题：",
        "exam_analysis_rules": exam_rules or "",
        "exam_grading_rules": grading_rules or "",
    }


# ---------------------------------------------------------------------------
# 初中化学变体 —— 从原始 pdfgrade.py 逐字提取
# ---------------------------------------------------------------------------

_CHEM_GRADE_RULE_3 = '3. 化学方程式/离子方程式必须查配平、条件、状态符号、可逆号；数值题查有效数字与单位。\n'
_CHEM_GRADE_RULE_9 = '9. 化学式、离子式、数学式请用轻量 LaTeX 写法，用一对 $ 包裹，例如碳酸根写 $\\mathrm{CO_3^{2-}}$、硫酸根写 $\\mathrm{SO_4^{2-}}$、电子转移数写 $2e^-$、pH 计算写 $\\mathrm{pH}=-\\lg[\\mathrm{H^+}]$；化学方程式可写 $\\mathrm{2H_2+O_2\\xrightarrow{\\text{点燃}}2H_2O}$。纯文字描述不要加 $。\n'
_CHEM_GRADE_RULE_10 = '10. 化学计算题：先核对学生的计算过程与最终数值。若最终数值与标准答案的相对误差在合理范围内（默认 2%，以补充要求给出的比例为准），判「对」，comment 写"误差在合理范围内"，不得写成"与标准答案一致"；若超出该范围，判「错」或「半对」，并尽量回溯学生手写计算过程，指出从哪一步开始出现数值偏差（如某一步的物质的量、浓度或质量计算），把偏差位置写入 comment。'
_CHEM_REPORT_LATEX = '化学式、离子式、数学式请用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{CO_3^{2-}}$、$\\mathrm{SO_4^{2-}}$、$2e^-$；纯文字不要加 $。'
_CHEM_QUICK_NOTE_ROLE = '化学老师'
_CHEM_QUICK_NOTE_LATEX = '5. 化学式、公式和符号一律用 LaTeX 并以 $...$ 包裹，例如 $\\mathrm{Na_2CO_3}$、$\\Delta$。'
_CHEM_SCOPE_LATEX = '6. 化学式、离子式、数学式用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{Fe^{3+}}$、$\\mathrm{H_2SO_4}$、$\\Delta H<0$；纯文字不要加 $。\n'
_CHEM_SUMMARY_LATEX = '化学式、离子式、数学式请用轻量 LaTeX，用一对 $ 包裹，例如 $\\mathrm{CO_3^{2-}}$、$\\mathrm{SO_4^{2-}}$、$2e^-$；纯文字不要加 $。'

_CHEM_EXAM_ANALYSIS_RULES = (
    "9. 化学式、离子式、反应方程式使用 $ 包裹的轻量 LaTeX。"
    "例如 $\\mathrm{CO_3^{2-}}$、$\\mathrm{H_2SO_4}$、"
    "$\\mathrm{2H_2+O_2\\xrightarrow{点燃}2H_2O}$。"
    "化学方程式必须检查配平、反应条件、状态符号。\n"
    "10. 化学计算题：分析时关注物质的量、浓度、质量等的计算步骤，"
    "数值计算按有效数字处理，注意单位换算和化学计量关系。\n"
    "11. 化学实验题：关注实验目的、原理、操作规范、现象描述、结论推导，"
    "特别注意安全操作和仪器使用规范。"
)

_CHEM_EXAM_GRADING_RULES = (
    "化学专项检查：\n"
    "- 化学方程式：配平系数、反应条件（加热△、催化剂、点燃等）、状态符号（↑↓）、可逆号\n"
    "- 离子方程式：电荷守恒、原子守恒、拆分规则\n"
    "- 化学式书写：元素符号大小写、化合价、结构式\n"
    "- 计算题：物质的量、浓度、质量计算，有效数字和单位"
)


# ---------------------------------------------------------------------------
# 初中物理变体 —— 已完成调教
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

_PHYS_EXAM_ANALYSIS_RULES = (
    "9. 物理量、公式、单位使用 $ 包裹的轻量 LaTeX。"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$、$v=\\frac{s}{t}$。"
    "物理公式必须检查：原始公式是否正确、单位是否统一、数值是否合理。\n"
    "10. 物理计算题：分析时关注物理量的转换、公式的选用、"
    "代入数据的正确性、单位换算和最终结果的物理意义。\n"
    "11. 物理实验题：关注实验原理、控制变量、数据处理方法、误差分析，"
    "作图题检查完整性（箭头方向、标注、比例）。\n"
    "12. 物理概念题：关注物理量的定义、单位、物理意义，"
    "区分标量与矢量、状态量与过程量。"
)

_PHYS_EXAM_GRADING_RULES = (
    "物理专项检查：\n"
    "- 计算题：公式选用、单位统一、代入数据、计算过程、最终结果及单位\n"
    "- 作图题：受力图（力的作用点、方向、大小比例）、电路图（元件符号、连接方式）、"
    "光路图（入射角、反射角、法线）、杠杆图（力臂、支点）\n"
    "- 实验题：原理阐述、操作步骤、数据处理、误差分析、结论表述\n"
    "- 概念题：物理量定义、单位、物理意义"
)


# ---------------------------------------------------------------------------
# 初中数学变体
# ---------------------------------------------------------------------------

_MATH_GRADE_RULE_3 = (
    "3. 数学计算题必须检查：解题步骤是否完整、计算是否正确、答案是否化简；"
    "证明题检查逻辑是否严谨、每一步是否有依据；"
    "作图题检查准确性、规范性（尺规作图需保留作图痕迹）。\n"
)

_MATH_GRADE_RULE_9 = (
    "9. 数学式请用轻量 LaTeX 写法，用一对 $ 包裹，"
    "例如分式写 $\\frac{a}{b}$、根号写 $\\sqrt{x}$、指数写 $x^2$、"
    "角度写 $\\angle ABC$、全等写 $\\triangle ABC \\cong \\triangle DEF$。"
    "纯文字描述不要加 $。\n"
)

_MATH_GRADE_RULE_10 = (
    "10. 数学计算题：先核对学生的计算过程与最终结果。若结果正确且步骤合理，判「对」；"
    "若结果正确但步骤有误或跳步严重，酌情判「半对」并指出问题；"
    "若结果错误，回溯计算过程，指出从哪一步开始出现错误，把错误位置写入 comment。"
)

_MATH_REPORT_LATEX = (
    "数学式请用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $\\frac{a}{b}$、$\\sqrt{x}$、$x^2$；纯文字不要加 $。"
)

_MATH_QUICK_NOTE_ROLE = "数学老师"

_MATH_QUICK_NOTE_LATEX = (
    "5. 数学式一律用 LaTeX 并以 $...$ 包裹，例如 $\\frac{1}{2}$、$\\sqrt{3}$、$x^2+y^2$。"
)

_MATH_SCOPE_LATEX = (
    "6. 数学式用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $\\frac{a}{b}$、$\\sqrt{x}$、$\\angle A$；纯文字不要加 $。\n"
)

_MATH_SUMMARY_LATEX = (
    "数学式请用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $\\frac{a}{b}$、$\\sqrt{x}$、$x^2$；纯文字不要加 $。"
)

_MATH_EXAM_ANALYSIS_RULES = (
    "9. 数学式使用 $ 包裹的轻量 LaTeX。"
    "例如 $\\frac{a}{b}$、$\\sqrt{x}$、$x^2$、$\\angle ABC$。\n"
    "10. 数学计算题：分析时关注解题思路、公式应用、运算过程，"
    "特别注意符号处理、分类讨论和特殊值验证。\n"
    "11. 数学证明题：关注逻辑链条、定理引用、充分必要性，"
    "每一步推导都需要有明确依据。\n"
    "12. 数学作图题：关注作图准确性、辅助线的选取、图形关系的标注。"
)

_MATH_EXAM_GRADING_RULES = (
    "数学专项检查：\n"
    "- 计算题：解题步骤、运算正确性、结果化简\n"
    "- 证明题：逻辑严谨性、定理引用、推导完整性\n"
    "- 作图题：准确性、规范性、辅助线标注\n"
    "- 应用题：建模正确性、单位、答案完整性"
)


# ---------------------------------------------------------------------------
# 初中语文变体
# ---------------------------------------------------------------------------

_CHINESE_GRADE_RULE_3 = (
    "3. 语文作答必须检查：字词是否正确、语句是否通顺、要点是否完整；"
    "阅读理解检查答案是否扣题、论据是否充分；"
    "作文检查结构、内容、语言、书写。\n"
)

_CHINESE_GRADE_RULE_9 = (
    "9. 语文答案中引用原文时用引号标注，书名用书名号《》，篇名用双引号。"
    "古诗文注意繁简字、通假字的正确使用。纯文字作答不需要特殊格式。\n"
)

_CHINESE_GRADE_RULE_10 = (
    "10. 语文主观题：先核对学生的答案要点。若要点完整、表述准确、有理有据，判「对」；"
    "若部分正确或表述不够准确，判「半对」并指出问题；"
    "若完全偏题或要点缺失严重，判「错」并说明正确答案要点。"
)

_CHINESE_REPORT_LATEX = "语文答案中引用原文用引号标注，书名用书名号。"

_CHINESE_QUICK_NOTE_ROLE = "语文老师"

_CHINESE_QUICK_NOTE_LATEX = "5. 引用原文用引号，书名用书名号《》，篇名用双引号。"

_CHINESE_SCOPE_LATEX = "6. 语文题目中引用原文用引号，书名用书名号《》。\n"

_CHINESE_SUMMARY_LATEX = "引用原文用引号标注，书名用书名号《》。"

_CHINESE_EXAM_ANALYSIS_RULES = (
    "9. 语文答案中引用原文用引号，书名用书名号《》，篇名用双引号。\n"
    "10. 阅读理解题：分析时关注答案是否扣题、论点是否明确、论据是否充分，"
    "答题技巧如概括、赏析、比较等方法的运用。\n"
    "11. 古诗文题：关注字词翻译准确性、句式特点、文学常识、情感把握。\n"
    "12. 作文题：关注审题立意、结构安排、素材选择、语言表达。"
)

_CHINESE_EXAM_GRADING_RULES = (
    "语文专项检查：\n"
    "- 字词题：字形、字音、字义的准确性\n"
    "- 阅读理解：扣题程度、要点完整性、表述准确性\n"
    "- 古诗文：翻译准确性、文意理解、手法分析\n"
    "- 作文：立意、结构、内容、语言、书写"
)


# ---------------------------------------------------------------------------
# 初中英语变体
# ---------------------------------------------------------------------------

_ENGLISH_GRADE_RULE_3 = (
    "3. 英语作答必须检查：拼写是否正确、语法是否准确、时态是否一致；"
    "阅读理解检查答案是否对应原文证据；完形填空检查上下文逻辑和词义辨析；"
    "写作检查四项评分：Task Achievement（任务完成）、Coherence（连贯）、"
    "Lexical Resource（词汇资源）、Grammar Accuracy（语法准确）。\n"
)

_ENGLISH_GRADE_RULE_9 = (
    "9. 英语答案保持原文格式。专有名词（如 APEC, ABT, UNESCO）、人名（如 Audrey Hepburn, Misty Copeland）、"
    "书名号（如 《 》）、缩写、大小写保持原样；从句/引述/例句使用引号或缩进清晰标识。"
    "语法术语可用中文解释，例句保持英文原貌。\n"
)

_ENGLISH_GRADE_RULE_10 = (
    "10. 英语主观题批改细则：\n"
    "   - 选择题/完形：选对给满分，选错 0 分，无部分分。\n"
    "   - 语法/选词填空：拼写正确且符合语境给满分；拼写小错（1-2 字母）不影响意思给半分；"
    "     词性错误或完全不对给 0 分。\n"
    "   - 阅读回答问题：答对要点给分；要点齐全、表述准确给满分；要点不全但有关键证据给半分。\n"
    "   - 写作/续写：按四项评分（Task Achievement / Coherence / Lexical Resource / Grammar Accuracy）"
    "     分项给分，总分 20 分制（5+5+5+5）；拼写错误每 2 个扣 0.5 分，同一错误不重复扣。"
)

_ENGLISH_REPORT_LATEX = (
    "英语单词拼写需准确，注意大小写、标点和专有名词格式（APEC, ABT 等保持原样）。"
    "方法标签优先使用：证据定位、同义替换、词义辨析、时态一致、上下文推断、"
    "固定搭配识记、篇章理解、指代消解。"
)

_ENGLISH_QUICK_NOTE_ROLE = "英语老师"

_ENGLISH_QUICK_NOTE_LATEX = (
    "5. 英语单词和例句保持原文格式，注意大小写、标点和专有名词。"
    "方法标签优先使用：证据定位、同义替换、词义辨析、时态一致、上下文推断。"
)

_ENGLISH_SCOPE_LATEX = (
    "6. 英语题目中单词和例句保持原文格式，注意大小写、专有名词和缩写。\n"
    "   专有名词如 APEC, ABT, UNESCO, 人名 Audrey Hepburn, Misty Copeland 保持原样。"
)

_ENGLISH_SUMMARY_LATEX = (
    "英语单词拼写需准确，注意大小写和标点。"
    "方法标签优先使用：证据定位、同义替换、词义辨析、时态一致、上下文推断、固定搭配识记。"
)

_ENGLISH_EXAM_ANALYSIS_RULES = (
    "9. 英语答案保持原文格式，单词拼写需准确，注意大小写。"
    "专有名词（APEC, ABT）、人名保持原样，不做任何格式转换。\n"
    "10. 阅读理解题：分析时关注答案在原文中的定位（行号/段落）、同义替换、推理判断、指代消解。\n"
    "11. 完形填空：**必须看到全文**才能判断每个空的上下文逻辑（转折/因果/递进），"
    "词义辨析（近义但适用语境不同），固定搭配和时态语态。method_tags 候选："
    "上下文推断、词义辨析、固定搭配识记、时态一致、指代消解。\n"
    "12. 语法/选词填空：关注词性转换、时态变化、介词搭配、从句引导词。"
    "method_tags 候选：固定搭配识记、时态一致、词性转换、介词搭配。\n"
    "13. 写作/续写：关注审题（覆盖要点）、结构（三段式/首中尾）、语法正确性、"
    "词汇丰富度、连贯性（连接词使用）。method_tags 候选：审题列要点、三段式写作、"
    "主题句支撑句、连接词衔接、检查修改。\n"
    "14. 方法标签优先从下列候选中挑选：证据定位、同义替换、词义辨析、时态一致、"
    "上下文推断、固定搭配识记、篇章理解、指代消解、词性转换、介词搭配、"
    "审题列要点、三段式写作、连接词衔接、检查修改。"
)

_ENGLISH_EXAM_GRADING_RULES = (
    "英语专项检查（按题型）：\n"
    "\n"
    "【完形填空】\n"
    "- 上下文逻辑：转折 but/however/yet 还是因果 because/so 还是递进 moreover\n"
    "- 词义辨析：近义动词/形容词在不同语境下的适用（exhausted vs relaxed vs excited）\n"
    "- 固定搭配：provide sb with sth, struggle with sth, key role in\n"
    "- 时态语态：全文时态一致性、被动语态、情态动词选用\n"
    "\n"
    "【阅读理解】\n"
    "- 证据定位：答案必须能在原文中找到直接或间接支撑\n"
    "- 同义替换：原文词汇与选项词汇的替换关系（如 restlessness → unable to relax）\n"
    "- 指代消解：代词 it/they/that 指代上文哪个名词\n"
    "- 推理判断：推断题不能选原文直接陈述的选项\n"
    "\n"
    "【语法/选词填空】\n"
    "- 词性转换：名词→形容词、动词→名词等\n"
    "- 时态：根据时间标志（every day/yesterday）判定\n"
    "- 固定搭配：be proud of, struggle with, provide with\n"
    "- 拼写：注意双写、不发音字母、大小写\n"
    "\n"
    "【写作/续写（四项评分）】\n"
    "- Task Achievement（5分）：覆盖所有要点 → 5；缺要点 → 3；跑题 → 1\n"
    "- Coherence（5分）：逻辑清晰、连接词恰当 → 5；缺少衔接 → 3；混乱 → 1\n"
    "- Lexical Resource（5分）：词汇丰富、拼写准确 → 5；有少量错误 → 3；大量错误 → 1\n"
    "- Grammar Accuracy（5分）：语法准确、句式多样 → 5；有小错 → 3；严重错误 → 1\n"
    "- 扣分项：拼写错误每 2 个扣 0.5 分（同词不重复扣），未达词数下限扣 1-2 分"
)


# ---------------------------------------------------------------------------
# 初中道法（道德与法治）变体
# ---------------------------------------------------------------------------

_POLITICS_GRADE_RULE_3 = (
    "3. 道法作答必须检查：观点是否正确、论述是否完整、是否联系实际；"
    "材料分析题检查是否结合材料、是否运用所学知识。\n"
)

_POLITICS_GRADE_RULE_9 = (
    "9. 道法答案使用规范的政治术语，观点表述要准确、完整。"
    "引用法律条文或政策文件时注明出处。\n"
)

_POLITICS_GRADE_RULE_10 = (
    "10. 道法主观题：先核对学生的答案要点。若观点正确、论述完整、联系实际恰当，判「对」；"
    "若观点基本正确但论述不够充分或有遗漏，判「半对」并指出不足；"
    "若观点错误或严重偏题，判「错」并给出正确答案要点。"
)

_POLITICS_REPORT_LATEX = "道法答案使用规范政治术语，观点表述要准确完整。"

_POLITICS_QUICK_NOTE_ROLE = "道德与法治老师"

_POLITICS_QUICK_NOTE_LATEX = "5. 使用规范政治术语，观点表述准确完整。"

_POLITICS_SCOPE_LATEX = "6. 道法题目使用规范政治术语，观点表述要准确。\n"

_POLITICS_SUMMARY_LATEX = "使用规范政治术语，观点表述要准确完整。"

_POLITICS_EXAM_ANALYSIS_RULES = (
    "9. 道法答案使用规范政治术语，观点表述要准确完整。\n"
    "10. 选择题：分析时关注概念理解、时政热点、易混淆选项。\n"
    "11. 材料分析题：关注材料信息提取、知识点运用、观点论述。\n"
    "12. 探究题：关注问题分析、建议措施、价值取向。"
)

_POLITICS_EXAM_GRADING_RULES = (
    "道法专项检查：\n"
    "- 选择题：概念准确性、时政关联\n"
    "- 材料题：材料结合度、知识运用、论述完整性\n"
    "- 探究题：分析深度、建议可行性、价值正确性"
)


# ---------------------------------------------------------------------------
# 初中历史变体
# ---------------------------------------------------------------------------

_HISTORY_GRADE_RULE_3 = (
    "3. 历史作答必须检查：史实是否准确、时间是否正确、因果关系是否清晰；"
    "材料分析题检查是否结合材料、是否运用历史唯物主义观点。\n"
)

_HISTORY_GRADE_RULE_9 = (
    "9. 历史答案中年代、人名、事件名称必须准确。"
    "引用史料时注明出处，评价历史事件要客观公正。\n"
)

_HISTORY_GRADE_RULE_10 = (
    "10. 历史主观题：先核对学生的答案要点。若史实准确、分析合理、论述完整，判「对」；"
    "若史实基本正确但分析不够深入或有遗漏，判「半对」并指出不足；"
    "若史实错误或分析完全偏离，判「错」并给出正确答案。"
)

_HISTORY_REPORT_LATEX = "历史答案中年代、人名、事件名称必须准确。"

_HISTORY_QUICK_NOTE_ROLE = "历史老师"

_HISTORY_QUICK_NOTE_LATEX = "5. 年代、人名、事件名称必须准确，评价客观公正。"

_HISTORY_SCOPE_LATEX = "6. 历史题目中年代、人名、事件名称必须准确。\n"

_HISTORY_SUMMARY_LATEX = "年代、人名、事件名称必须准确，评价要客观公正。"

_HISTORY_EXAM_ANALYSIS_RULES = (
    "9. 历史答案中年代、人名、事件名称必须准确。\n"
    "10. 选择题：分析时关注时间限定、概念辨析、因果关系。\n"
    "11. 材料分析题：关注材料信息提取、史论结合、多角度分析。\n"
    "12. 论述题：关注论点明确、论据充分、逻辑清晰。"
)

_HISTORY_EXAM_GRADING_RULES = (
    "历史专项检查：\n"
    "- 选择题：时间准确性、概念理解、因果判断\n"
    "- 材料题：信息提取、史论结合、分析深度\n"
    "- 论述题：论点、论据、论证的完整性"
)


# ---------------------------------------------------------------------------
# 初中地理变体
# ---------------------------------------------------------------------------

_GEO_GRADE_RULE_3 = (
    "3. 地理作答必须检查：地名是否正确、方位是否准确、数据是否合理；"
    "读图题检查图例识别、比例尺运用、空间定位。\n"
)

_GEO_GRADE_RULE_9 = (
    "9. 地理答案中经纬度用度数表示，方位用东西南北。"
    "数据需带单位（如面积用 km²，温度用 ℃）。\n"
)

_GEO_GRADE_RULE_10 = (
    "10. 地理主观题：先核对学生的答案要点。若地名、方位、数据准确，分析合理，判「对」；"
    "若基本正确但表述不够准确或有遗漏，判「半对」并指出问题；"
    "若地名错误或分析完全错误，判「错」并给出正确答案。"
)

_GEO_REPORT_LATEX = "地理答案中经纬度用度数表示，数据需带单位。"

_GEO_QUICK_NOTE_ROLE = "地理老师"

_GEO_QUICK_NOTE_LATEX = "5. 地名、方位、数据必须准确，注意单位。"

_GEO_SCOPE_LATEX = "6. 地理题目中经纬度用度数表示，数据需带单位。\n"

_GEO_SUMMARY_LATEX = "经纬度用度数表示，数据需带单位（km²、℃等）。"

_GEO_EXAM_ANALYSIS_RULES = (
    "9. 地理答案中经纬度用度数表示，数据需带单位。\n"
    "10. 选择题：分析时关注空间定位、图表信息、地理规律。\n"
    "11. 读图题：关注图例识别、比例尺运用、空间分布特征。\n"
    "12. 综合题：关注区域特征、人地关系、可持续发展。"
)

_GEO_EXAM_GRADING_RULES = (
    "地理专项检查：\n"
    "- 选择题：空间定位、图表判读、规律运用\n"
    "- 读图题：图例识别、方位判断、特征描述\n"
    "- 综合题：区域分析、因果关系、表述完整性"
)


# ---------------------------------------------------------------------------
# 初中生物变体
# ---------------------------------------------------------------------------

_BIO_GRADE_RULE_3 = (
    "3. 生物作答必须检查：专业术语是否准确、生物学概念是否正确、实验步骤是否规范；"
    "识图题检查结构名称、功能描述。\n"
)

_BIO_GRADE_RULE_9 = (
    "9. 生物答案使用规范的生物学术语。"
    "物种名称用中文或拉丁学名，基因型用大小写字母表示（如 Aa、BB）。\n"
)

_BIO_GRADE_RULE_10 = (
    "10. 生物主观题：先核对学生的答案要点。若术语准确、概念正确、描述完整，判「对」；"
    "若基本正确但术语使用不够规范或有遗漏，判「半对」并指出问题；"
    "若概念错误或描述完全错误，判「错」并给出正确答案。"
)

_BIO_REPORT_LATEX = "生物答案使用规范术语，基因型用大小写字母（如 Aa）。"

_BIO_QUICK_NOTE_ROLE = "生物老师"

_BIO_QUICK_NOTE_LATEX = "5. 使用规范生物学术语，基因型用大小写字母表示。"

_BIO_SCOPE_LATEX = "6. 生物题目使用规范术语，基因型用大小写字母表示。\n"

_BIO_SUMMARY_LATEX = "使用规范生物学术语，基因型用大小写字母（如 Aa）。"

_BIO_EXAM_ANALYSIS_RULES = (
    "9. 生物答案使用规范术语，基因型用大小写字母表示。\n"
    "10. 选择题：分析时关注概念辨析、图表信息、生物学规律。\n"
    "11. 识图题：关注结构识别、功能描述、相互关系。\n"
    "12. 实验题：关注实验原理、变量控制、现象分析、结论推导。"
)

_BIO_EXAM_GRADING_RULES = (
    "生物专项检查：\n"
    "- 选择题：概念准确性、图表判读、规律运用\n"
    "- 识图题：结构名称、功能描述、关系判断\n"
    "- 实验题：原理理解、变量控制、现象描述、结论准确性"
)


# ---------------------------------------------------------------------------
# 跨学科变体（上海中考跨学科案例分析：地理 + 生物/物理/化学等）
# ---------------------------------------------------------------------------

_CROSS_GRADE_RULE_3 = (
    "3. 跨学科作答必须检查：材料信息提取是否完整、学科知识调用是否准确、"
    "跨学科关联是否合理、结论是否有材料支撑；地名、生物名称、数据、单位须准确。\n"
)

_CROSS_GRADE_RULE_9 = (
    "9. 跨学科答案中地名、生物名称、数据、单位保持准确；"
    "涉及计算时写出必要过程，数据带单位。\n"
)

_CROSS_GRADE_RULE_10 = (
    "10. 跨学科主观题：先核对学生的答案要点。若学科术语准确、多角度完整、"
    "关联逻辑合理且结论有材料支撑，判「对」；若基本正确但缺少某一学科角度或表述不完整，"
    "判「半对」并指出问题；若学科概念错误或结论与材料矛盾，判「错」并给出正确答案。"
)

_CROSS_REPORT_LATEX = "跨学科答案中地名、生物名称、数据、单位必须准确，计算题写出必要过程。"

_CROSS_QUICK_NOTE_ROLE = "跨学科老师"

_CROSS_QUICK_NOTE_LATEX = "5. 地名、生物名称、数据和单位保持准确，计算题写出必要过程。"

_CROSS_SCOPE_LATEX = "6. 跨学科题目中地名、生物名称、数据、单位保持准确，计算题写出必要过程。\n"

_CROSS_SUMMARY_LATEX = "地名、生物名称、数据、单位必须准确，计算题写出必要过程。"

_CROSS_EXAM_ANALYSIS_RULES = (
    "9. 跨学科案例分析：先提取材料中的关键信息，再调用地理、生物、物理、化学等学科知识，"
    "建立“现象—原理—结论”的关联。\n"
    "10. 答案分点作答：每点写清“材料依据 + 学科原理 + 结论”，结论必须有材料支撑。\n"
    "11. 多学科角度题：逐一列出各学科角度，避免只从一个学科作答。\n"
    "12. 数据、地名、生物名称、单位保持准确；涉及计算时写出必要过程。"
)

_CROSS_EXAM_GRADING_RULES = (
    "跨学科专项检查：\n"
    "- 材料信息提取：关键信息是否完整、准确\n"
    "- 学科知识调用：术语、原理是否正确\n"
    "- 跨学科关联：多学科角度是否齐全、逻辑是否合理\n"
    "- 结论与表达：结论是否有材料支撑、分点是否清晰、数据单位是否准确"
)


# ---------------------------------------------------------------------------
# 学科注册表
# ---------------------------------------------------------------------------

SUBJECT_VARIANTS = {
    # 已完成调教的学科
    "物理": {
        "grade_rule_3": _PHYS_GRADE_RULE_3,
        "grade_rule_9": _PHYS_GRADE_RULE_9,
        "grade_rule_10": _PHYS_GRADE_RULE_10,
        "report_latex_rule": _PHYS_REPORT_LATEX,
        "quick_note_role": _PHYS_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _PHYS_QUICK_NOTE_LATEX,
        "scope_latex_rule": _PHYS_SCOPE_LATEX,
        "summary_latex_rule": _PHYS_SUMMARY_LATEX,
        "grade_tolerance_prefix": "物理计算题：",
        "exam_analysis_rules": _PHYS_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _PHYS_EXAM_GRADING_RULES,
    },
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
        "exam_analysis_rules": _CHEM_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _CHEM_EXAM_GRADING_RULES,
    },
    # 理科类（使用各自的变体）
    "数学": {
        "grade_rule_3": _MATH_GRADE_RULE_3,
        "grade_rule_9": _MATH_GRADE_RULE_9,
        "grade_rule_10": _MATH_GRADE_RULE_10,
        "report_latex_rule": _MATH_REPORT_LATEX,
        "quick_note_role": _MATH_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _MATH_QUICK_NOTE_LATEX,
        "scope_latex_rule": _MATH_SCOPE_LATEX,
        "summary_latex_rule": _MATH_SUMMARY_LATEX,
        "grade_tolerance_prefix": "数学计算题：",
        "exam_analysis_rules": _MATH_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _MATH_EXAM_GRADING_RULES,
    },
    "生物": {
        "grade_rule_3": _BIO_GRADE_RULE_3,
        "grade_rule_9": _BIO_GRADE_RULE_9,
        "grade_rule_10": _BIO_GRADE_RULE_10,
        "report_latex_rule": _BIO_REPORT_LATEX,
        "quick_note_role": _BIO_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _BIO_QUICK_NOTE_LATEX,
        "scope_latex_rule": _BIO_SCOPE_LATEX,
        "summary_latex_rule": _BIO_SUMMARY_LATEX,
        "grade_tolerance_prefix": "生物计算题：",
        "exam_analysis_rules": _BIO_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _BIO_EXAM_GRADING_RULES,
    },
    # 文科类（使用各自的变体）
    "语文": {
        "grade_rule_3": _CHINESE_GRADE_RULE_3,
        "grade_rule_9": _CHINESE_GRADE_RULE_9,
        "grade_rule_10": _CHINESE_GRADE_RULE_10,
        "report_latex_rule": _CHINESE_REPORT_LATEX,
        "quick_note_role": _CHINESE_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _CHINESE_QUICK_NOTE_LATEX,
        "scope_latex_rule": _CHINESE_SCOPE_LATEX,
        "summary_latex_rule": _CHINESE_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _CHINESE_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _CHINESE_EXAM_GRADING_RULES,
    },
    "英语": {
        "grade_rule_3": _ENGLISH_GRADE_RULE_3,
        "grade_rule_9": _ENGLISH_GRADE_RULE_9,
        "grade_rule_10": _ENGLISH_GRADE_RULE_10,
        "report_latex_rule": _ENGLISH_REPORT_LATEX,
        "quick_note_role": _ENGLISH_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _ENGLISH_QUICK_NOTE_LATEX,
        "scope_latex_rule": _ENGLISH_SCOPE_LATEX,
        "summary_latex_rule": _ENGLISH_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _ENGLISH_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _ENGLISH_EXAM_GRADING_RULES,
    },
    "道法": {
        "grade_rule_3": _POLITICS_GRADE_RULE_3,
        "grade_rule_9": _POLITICS_GRADE_RULE_9,
        "grade_rule_10": _POLITICS_GRADE_RULE_10,
        "report_latex_rule": _POLITICS_REPORT_LATEX,
        "quick_note_role": _POLITICS_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _POLITICS_QUICK_NOTE_LATEX,
        "scope_latex_rule": _POLITICS_SCOPE_LATEX,
        "summary_latex_rule": _POLITICS_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _POLITICS_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _POLITICS_EXAM_GRADING_RULES,
    },
    "历史": {
        "grade_rule_3": _HISTORY_GRADE_RULE_3,
        "grade_rule_9": _HISTORY_GRADE_RULE_9,
        "grade_rule_10": _HISTORY_GRADE_RULE_10,
        "report_latex_rule": _HISTORY_REPORT_LATEX,
        "quick_note_role": _HISTORY_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _HISTORY_QUICK_NOTE_LATEX,
        "scope_latex_rule": _HISTORY_SCOPE_LATEX,
        "summary_latex_rule": _HISTORY_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _HISTORY_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _HISTORY_EXAM_GRADING_RULES,
    },
    "地理": {
        "grade_rule_3": _GEO_GRADE_RULE_3,
        "grade_rule_9": _GEO_GRADE_RULE_9,
        "grade_rule_10": _GEO_GRADE_RULE_10,
        "report_latex_rule": _GEO_REPORT_LATEX,
        "quick_note_role": _GEO_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _GEO_QUICK_NOTE_LATEX,
        "scope_latex_rule": _GEO_SCOPE_LATEX,
        "summary_latex_rule": _GEO_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _GEO_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _GEO_EXAM_GRADING_RULES,
    },
    "跨学科": {
        "grade_rule_3": _CROSS_GRADE_RULE_3,
        "grade_rule_9": _CROSS_GRADE_RULE_9,
        "grade_rule_10": _CROSS_GRADE_RULE_10,
        "report_latex_rule": _CROSS_REPORT_LATEX,
        "quick_note_role": _CROSS_QUICK_NOTE_ROLE,
        "quick_note_latex_rule": _CROSS_QUICK_NOTE_LATEX,
        "scope_latex_rule": _CROSS_SCOPE_LATEX,
        "summary_latex_rule": _CROSS_SUMMARY_LATEX,
        "grade_tolerance_prefix": "",
        "exam_analysis_rules": _CROSS_EXAM_ANALYSIS_RULES,
        "exam_grading_rules": _CROSS_EXAM_GRADING_RULES,
    },
}

# 兼容旧数据：初中化学 -> 化学
SUBJECT_VARIANTS["初中化学"] = SUBJECT_VARIANTS["化学"]
SUBJECT_VARIANTS["初中物理"] = SUBJECT_VARIANTS["物理"]
SUBJECT_VARIANTS["初中跨学科"] = SUBJECT_VARIANTS["跨学科"]
SUBJECT_VARIANTS["跨学科案例分析"] = SUBJECT_VARIANTS["跨学科"]
SUBJECT_VARIANTS["道德与法治"] = SUBJECT_VARIANTS["道法"]

# 默认学科（当 subject 参数缺失或未注册时回退到此）
DEFAULT_SUBJECT = "物理"


def get_subject_variant(subject):
    """返回指定学科的变体字典；未注册则回退 DEFAULT_SUBJECT。"""
    if subject and subject in SUBJECT_VARIANTS:
        return SUBJECT_VARIANTS[subject]
    return SUBJECT_VARIANTS[DEFAULT_SUBJECT]


def supported_subjects():
    """返回所有已注册学科的名称列表（排除兼容别名）。"""
    # 返回正式学科名，排除兼容别名
    exclude = {"初中化学", "初中物理", "初中跨学科", "跨学科案例分析", "道德与法治"}
    return [s for s in SUBJECT_VARIANTS.keys() if s not in exclude]
