# -*- coding: utf-8 -*-
"""考试 OCR 与题目解析模块。

与讲次（lecture）完全独立的链路，核心函数 exam_scope_parse() 支持两种上传模式：

- mode='split'  分开上传：exam_pdf 是纯试卷（题干完整），answer_pdf 是单独答案页
- mode='combined' 一体上传：一份 PDF 同时含题干和答案（prompt 会指示 AI 只提取题干，忽略答案）

设计：
- 复用 pdfgrade.py 的 _file_parts / MAX_STEM_CHARS / llm.chat / llm.extract_json
- 不碰讲次的 analyze_answer_pdf，是独立的 exam_scope_parse
- scope 输出结构与讲次一致（key/no/stem/hint/subquestions），方便后续复用知识点标签等能力
"""

import logging

from . import llm
from .pdfgrade import _file_parts, MAX_STEM_CHARS

log = logging.getLogger("gradelogy.exam_parse")


# ---------------------------------------------------------------------------
# 考试专用 scope prompt —— 区分一体 / 分开两种场景
# ---------------------------------------------------------------------------

EXAM_SCOPE_SPLIT_PROMPT = (
    "你是阅卷助理。附件 1 是考试试卷的整页扫描图（含完整题干）；"
    "附件 2（如有）是教师版标准答案的整页扫描图。"
    "请只依据试卷页面识别题目，不要依赖答案页面的推断。\n"
    "请只输出 JSON，不要输出解释或代码块标记：\n"
    '{"questions":[{"no":"原卷大题号","hint":"这题考查什么（不超过 20 字）",'
    '"stem":"母题题干（不含各小问正文）","subquestions":['
    '{"no":"原卷小问题号","hint":"小问考查什么（不超过 20 字）",'
    '"stem":"该小问题干"}]}]}\n'
    "规则：\n"
    "1. 按试卷的大题顺序列出题目；模型须区分母题公共题干和每个独立小问。\n"
    "2. 没有小问的大题留空 subquestions，整道题作为一个独立批改项。\n"
    "3. 有小问的大题把每问单独放在 subquestions 中，不能把多个小问合并；母题本身不作为额外批改项。\n"
    "4. no 仅用于保留原卷题号作识别参考，系统会重新连续编号；看不清的原题号不要编造。\n"
    "5. stem 逐字保留试卷上的文字：母题 stem 含公共条件、数据、选项；小问 stem 只含本问内容。"
    "不要改写、不要给解答、不要写「略」或省略号。\n"
    "6. 如果试卷 PDF 同时包含题干和答案区，只提取题干文字，答案/解答/解析一律跳过。\n"
    "7. 化学式、离子式、数学式用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$、$\\mathrm{CO_3^{2-}}$；纯文字不要加 $。\n"
    "8. 每个 stem 控制在 600 字以内；超长时压缩重复描述，但条件、数据及各小问正文不得省略。"
)

EXAM_SCOPE_COMBINED_PROMPT = (
    "你是阅卷助理。附件是一份同时包含试卷题干和教师版答案/解析的 PDF 扫描图。\n"
    "请**只提取题干**，从每道题的题干开始到该题的答案/解答/解析区域之前为止。"
    "忽略答案区的任何文字（包括「答案：」「解答：」「解析：」「参考答案」等标识后的内容）。\n"
    "请只输出 JSON，不要输出解释或代码块标记：\n"
    '{"questions":[{"no":"原卷大题号","hint":"这题考查什么（不超过 20 字）",'
    '"stem":"母题题干（不含各小问正文）","subquestions":['
    '{"no":"原卷小问题号","hint":"小问考查什么（不超过 20 字）",'
    '"stem":"该小问题干"}]}]}\n'
    "规则：\n"
    "1. 按试卷的大题顺序列出题目；模型须区分母题公共题干和每个独立小问。\n"
    "2. 没有小问的大题留空 subquestions，整道题作为一个独立批改项。\n"
    "3. 有小问的大题把每问单独放在 subquestions 中，不能把多个小问合并；母题本身不作为额外批改项。\n"
    "4. no 仅用于保留原卷题号作识别参考，系统会重新连续编号；看不清的原题号不要编造。\n"
    "5. stem 逐字保留试卷上的文字：母题 stem 含公共条件、数据、选项；小问 stem 只含本问内容。"
    "不要改写、不要写「略」或省略号。\n"
    "6. **红线**：遇到「答案」「解答」「解析」「参考答案」「正确答案」「A.」后面跟着标准答案等"
    "明显属于答案区的内容时，停止提取本题题干。选择题的选项（A/B/C/D 后面跟着试题选项内容）属于题干的一部分，保留；"
    "但如果 A/B/C/D 后面跟着的是标准答案（如「答案：C」或「A. 正确答案是……」），这是答案区，跳过。\n"
    "7. 化学式、离子式、数学式用轻量 LaTeX，用一对 $ 包裹，"
    "例如 $F=ma$、$P=UI$、$\\rho=\\frac{m}{V}$、$\\mathrm{CO_3^{2-}}$；纯文字不要加 $。\n"
    "8. 每个 stem 控制在 600 字以内；超长时压缩重复描述，但条件、数据及各小问正文不得省略。"
)


def _as_num(val, default=0.0):
    """安全转浮点数。"""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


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
    content += parts

    if mode == "split" and answer_pdf:
        answer_parts, aerr = _file_parts(answer_pdf, "教师版答案")
        if not aerr:
            content.append({"type": "text", "text": f"\n教师版答案（仅用于辅助定位题号，不要把答案文字塞进题干），共 {len(answer_parts)} 页："})
            content += answer_parts

    # 4. 调 AI
    reply, finish, err = llm.chat(api_url, api_key, model, content,
                                  max_tokens=max_tokens, timeout=120, retries=1,
                                  usage_hook=usage_hook)
    if err:
        return None, f"AI 分析失败：{err}"

    # 5. 解析 JSON
    data = llm.extract_json(reply)
    raw = data.get("questions") if isinstance(data, dict) else None
    if not raw:
        if finish == "length":
            return None, "AI 输出被截断（题目数太多），请减少范围后重试。"
        return None, "AI 没有识别出题目清单，请重试；也可先确认试卷 PDF 是否清晰。"

    # 6. 标准化 scope 项（复用讲次 analyzer 的扁平结构）
    out = []
    for q in raw:
        if not isinstance(q, dict):
            continue
        parent_index = len(out) + 1
        parent_key = f"q{len(out)}"
        source_no = str(q.get("no", "")).strip()
        raw_parts = q.get("subquestions") or []
        subs = []
        if isinstance(raw_parts, list):
            for part_index, part in enumerate(raw_parts, 1):
                if not isinstance(part, dict):
                    continue
                subs.append({
                    "key": f"{parent_key}.{len(subs) + 1}",
                    "no": f"{parent_index}.{len(subs) + 1}",
                    "source_no": str(part.get("no", "")).strip(),
                    "parent_key": parent_key,
                    "parent_no": str(parent_index),
                    "hint": str(part.get("hint", "")).strip(),
                    "stem": str(part.get("stem", "")).strip()[:MAX_STEM_CHARS],
                })
        out.append({
            "key": parent_key,
            "no": str(parent_index),
            "source_no": source_no,
            "max": _as_num(q.get("max"), 0.0),
            "hint": str(q.get("hint", "")).strip(),
            "stem": str(q.get("stem", "")).strip()[:MAX_STEM_CHARS],
            "subquestions": subs,
        })

    if not out:
        return None, "AI 没有识别出题目"

    return out, ""
