from .prompt_registry import get_prompt_text
# -*- coding: utf-8 -*-
"""跨学科共享的通用提示词规则块与输出契约。

学科特定的补丁（如化学方程式检查、物理作图题规则）放在 prompts_subjects.py；
运行时拼装由 prompts_builder.py 负责。

这里的每段文本都应该是「任何学科都能用」的。所有字符串从原始 pdfgrade.py
逐字复制而来，确保引号编码完全一致。
"""

# ---------------------------------------------------------------------------
# 批改提示词（grade）通用部分 —— 红线规则 1、2、4、5、6、7、8
# ---------------------------------------------------------------------------

GRADE_HEADER = get_prompt_text("legacy.prompts_generic.grade_header")

GRADE_RULE_1_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_1_generic")

GRADE_RULE_2_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_2_generic")

GRADE_RULE_4_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_4_generic")

GRADE_RULE_5_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_5_generic")

GRADE_RULE_6_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_6_generic")

GRADE_RULE_7_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_7_generic")

GRADE_RULE_8_GENERIC = get_prompt_text("legacy.prompts_generic.grade_rule_8_generic")

# ---------------------------------------------------------------------------
# LaTeX 格式规则的泛化版本（新学科可选用，也可被学科变体替换）
# ---------------------------------------------------------------------------

LATEX_FORMATTING_RULE_GENERIC = get_prompt_text("legacy.prompts_generic.latex_formatting_rule_generic")

# ---------------------------------------------------------------------------
# TAG 规则 —— 直接从 pdfgrade 导入（学科无关，含原始引号编码）
# ---------------------------------------------------------------------------

# TAG_PROMPT 和 TAG_RULES 本身就是学科无关的通用指令，builder 不需要改它们
# 直接从 pdfgrade 导出即可（见 prompts_builder.build_tag_prompt / build_tag_rules）

# ---------------------------------------------------------------------------
# 输出契约层（学科无关，必须原样保持）
# ---------------------------------------------------------------------------

GRADE_OUTPUT_CONTRACT = (
    "输出格式（必须严格遵守）：只输出 JSON，不要输出解释或代码块标记：\n"
    '{"questions":[{"no":"题号","ocr":"学生实际作答内容","standard_answer":"标准答案要点",'
    '"verdict":"对|半对|错|无法判定","confidence":0.0,"score":0,"max_score":0,"comment":"给分/扣分说明",'
    '"student_page":1,"page_match":"confirmed|uncertain|not_found","answer_page":1,'
    '"student_box":[0,0,1,1],"answer_box":[0,0,1,1]}],'
    '"weak_points":[{"no":"题号","type":"失分类型","detail":"具体说明"}],'
    '"evaluation":"整份作业总评（不超过 100 字）","total_score":"如 12/20，没有分值就留空"}\n'
    "题目编号说明：范围若列出母题与多个独立小问，只输出所选的小问编号（如 1.1、1.2），"
    "每个编号必须独立给出 OCR、标准答案、判定和评语；不得把整道母题合并成一行。"
    "题干对照时把母题公共条件与该小问题干合起来理解，但 no 始终使用范围提供的标准编号。\n"
    "页码与裁剪框说明：\n"
    "1. student_page：确认后填学生答卷中的全局页码（1 起；多份文件按发送顺序连续编号）；未确认必须填 0。"
    "只有完成题干比对后 page_match 才能填 confirmed。\n"
    "2. answer_page：该题标准答案出现在「标准答案」图片中的第几页（1 起，仅针对发送的页码），看不清填 1。\n"
    "3. 页码确认规则：必须将学生页上题号及题干/关键条件与本讲范围给出的参考题干比对；"
    "不能仅凭答案相似或题号推断。题干缺失、冲突或不能确认时，student_page=0，"
    "page_match=uncertain 或 not_found，verdict=无法判定，并在 comment 提醒人工核对原卷。\n"
    "4. student_box / answer_box：裁剪框 [x, y, w, h]，均为 0~1 的比例（左上角为原点），"
    "大致圈住该题的学生答案/标准答案区域；不确定就用 [0,0,1,1] 表示整页。\n"
    "5. confidence：你对本题批阅判定可靠性的自评，0~1 小数；依据学生作答是否清晰、题页是否确认、"
    "与标准答案是否匹配及判定是否有充分依据综合估计。证据充分时接近 1，含糊或需猜测时接近 0；"
    "page_match 未确认或 verdict=无法判定时应给低值（通常不高于 0.35）。这不是正确率，禁止一律填写高值。\n"
    "公式格式：ocr、standard_answer、comment、weak_points.detail 里的化学式、公式和符号"
    "必须用 LaTeX 并以 $...$ 包裹，不要写成纯文本形式。"
)

REPORT_OUTPUT_CONTRACT = (
    "评语分析规则：difficulty 为题目本身难度星数（1~5 星、半星递增），不是学生表现；"
    "结合难度评价学生作答，区分高难题挑战与基础题失分；没有难度时不得推断。\n"
    "输出格式（必须严格遵守）：只输出 JSON，不要解释或代码块标记：\n"
    '{"good":"做得好的地方（80~160 字，要具体点出哪几题做得好）",'
    '"improve":["需要改的第 1 处","第 2 处","第 3 处"],'
    '"next":"下一步建议（60~120 字）"}'
)

REPORT_KG_QUESTION_CONTRACT = (
    "\n当提供了逐题知识图谱诊断时，还必须输出 question_comments 数组，逐题一条："
    '"question_comments":[{"no":"题号","comment":"本题单独评语"}]。'
    "评语须结合该题学生实际作答、标准答案、已有复核评语和本题指示标签，指出具体掌握情况或差距；"
    "每题 1~3 句、尽量不超过 100 字；不得照抄同一段泛化评语，不得编造作答内容。"
    "题目判为无法判定时，只说明证据不足及需要核对之处。"
    "若未提供逐题图谱诊断，则 question_comments 可省略。"
)
