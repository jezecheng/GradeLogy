# -*- coding: utf-8 -*-
"""提示词目录：收集系统所有提示词，供管理界面展示。

每个提示词条目包含：
- key: 唯一标识
- name: 中文名称
- description: 用途说明
- category: 分类（批改、报告、考试、知识图谱、助手）
- has_subject_variant: 是否有学科特定版本
- builder: 生成函数（接受 subject 参数）或静态字符串
"""

from . import prompts_builder
from .prompts_subjects import supported_subjects, DEFAULT_SUBJECT


def _static(value):
    """包装静态字符串为可调用函数。"""
    return lambda subject=None: value


# ---------------------------------------------------------------------------
# 惰性导入辅助函数（避免循环导入）- 必须在 PROMPT_CATALOG 之前定义
# ---------------------------------------------------------------------------

def _get_exam_prompt(name):
    """从 exam_parse.py 或 exam_analysis.py 获取提示词。"""
    try:
        if name in ("ANALYSIS_PROMPT", "BATCH_ANALYSIS_PROMPT", "ANALYSIS_PROMPT_AUTO_ANSWER"):
            from . import exam_analysis
            return getattr(exam_analysis, name, f"[{name} 未找到]")
        if name == "IMAGE_MATCH_PROMPT":
            from . import exam_images
            return getattr(exam_images, name, f"[{name} 未找到]")
        from . import exam_parse
        return getattr(exam_parse, name, f"[{name} 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_kg_prompt(name):
    """从 knowledge_graph.py 获取提示词。"""
    try:
        from . import knowledge_graph
        return getattr(knowledge_graph, name, f"[{name} 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_dedup_prompt():
    """从 kg_dedup.py 获取提示词。"""
    try:
        from . import kg_dedup
        return getattr(kg_dedup, "DEDUP_PROMPT", "[DEDUP_PROMPT 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_paper_prompt(key):
    """从 prompts_paper.py 获取智能出题提示词。"""
    try:
        from . import prompts_paper
        return dict(
            (item[0], item[3]) for item in prompts_paper.catalog_texts()
        ).get(key, f"[{key} 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_relevance_prompt(subject=None):
    """从 kg_relevance.py 获取提示词（包含学科占位符）。"""
    try:
        from . import kg_relevance
        prompt = getattr(kg_relevance, "RELEVANCE_PROMPT", "[RELEVANCE_PROMPT 未找到]")
        return prompt.format(subject=subject or "未指定")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_assistant_prompt(role):
    """从 assistant.py 获取系统提示词。"""
    try:
        from . import assistant
        prompts = getattr(assistant, "SYSTEM_PROMPTS", {})
        return prompts.get(role, f"[{role} 提示词未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_tag_prompt():
    """从 pdfgrade.py 获取标签提示词。"""
    try:
        from . import pdfgrade
        return getattr(pdfgrade, "TAG_PROMPT", "[TAG_PROMPT 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_pdfgrade_prompt(name):
    """从 pdfgrade.py 获取提示词。"""
    from . import pdfgrade
    return getattr(pdfgrade, name, f"[{name} 未找到]")


def _get_grading_prompt(name):
    """从 exam_grading.py 获取提示词。"""
    try:
        from . import exam_grading
        return getattr(exam_grading, name, f"[{name} 未找到]")
    except ImportError as e:
        return f"[提示词加载失败: {e}]"


def _get_exam_prompt_with_subject(name, subject=None):
    """获取考试提示词，附加学科特定规则；语文使用专用提示词。"""
    try:
        from .prompts_subjects import get_subject_variant, DEFAULT_SUBJECT
        actual_subject = subject or DEFAULT_SUBJECT

        # 语文的解析/答案生成使用独立提示词，不再在通用提示词上拼接规则
        if "语文" in actual_subject:
            from . import prompts_chinese
            chinese_prompts = {
                "ANALYSIS_PROMPT": prompts_chinese.CHINESE_ANALYSIS_PROMPT,
                "ANALYSIS_PROMPT_AUTO_ANSWER": prompts_chinese.CHINESE_ANALYSIS_PROMPT_AUTO_ANSWER,
                "BATCH_ANALYSIS_PROMPT": prompts_chinese.CHINESE_BATCH_ANALYSIS_PROMPT,
                "BATCH_ANALYSIS_PROMPT_AUTO_ANSWER": prompts_chinese.CHINESE_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER,
            }
            if name in chinese_prompts:
                return chinese_prompts[name]

        # 道法（道德与法治）的解析/答案生成使用独立提示词，依据沪教版六至九年级教材
        if "道法" in actual_subject or "道德与法治" in actual_subject:
            from . import prompts_daofa
            daofa_prompts = {
                "ANALYSIS_PROMPT": prompts_daofa.DAOFA_ANALYSIS_PROMPT,
                "ANALYSIS_PROMPT_AUTO_ANSWER": prompts_daofa.DAOFA_ANALYSIS_PROMPT_AUTO_ANSWER,
                "BATCH_ANALYSIS_PROMPT": prompts_daofa.DAOFA_BATCH_ANALYSIS_PROMPT,
                "BATCH_ANALYSIS_PROMPT_AUTO_ANSWER": prompts_daofa.DAOFA_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER,
            }
            if name in daofa_prompts:
                return daofa_prompts[name]

        # 跨学科案例分析的解析/答案生成使用独立提示词
        if "跨学科" in actual_subject:
            from . import prompts_cross
            cross_prompts = {
                "ANALYSIS_PROMPT": prompts_cross.CROSS_ANALYSIS_PROMPT,
                "ANALYSIS_PROMPT_AUTO_ANSWER": prompts_cross.CROSS_ANALYSIS_PROMPT_AUTO_ANSWER,
                "BATCH_ANALYSIS_PROMPT": prompts_cross.CROSS_BATCH_ANALYSIS_PROMPT,
                "BATCH_ANALYSIS_PROMPT_AUTO_ANSWER": prompts_cross.CROSS_BATCH_ANALYSIS_PROMPT_AUTO_ANSWER,
            }
            if name in cross_prompts:
                return cross_prompts[name]

        # 通用学科的批量答案生成复用单题答案生成提示词
        if name == "BATCH_ANALYSIS_PROMPT_AUTO_ANSWER":
            name = "ANALYSIS_PROMPT_AUTO_ANSWER"

        # 获取基础提示词
        base_prompt = _get_exam_prompt(name)
        if base_prompt.startswith("["):
            return base_prompt  # 加载失败

        # 获取学科特定规则
        variant = get_subject_variant(actual_subject)

        # 附加学科规则（如果有）
        exam_rules = variant.get("exam_analysis_rules", "")
        if exam_rules and name in ("ANALYSIS_PROMPT", "BATCH_ANALYSIS_PROMPT"):
            # 在规则 8 之前插入学科规则
            if "8. 数学式" in base_prompt:
                base_prompt = base_prompt.replace(
                    "8. 数学式",
                    f"{exam_rules}\n\n8. 数学式"
                )
            elif "数学式、化学式使用" in base_prompt:
                base_prompt = base_prompt.replace(
                    "数学式、化学式使用",
                    f"{exam_rules}\n\n数学式、化学式使用"
                )
        
        return base_prompt
    except Exception as e:
        return f"[提示词加载失败: {e}]"


def _get_grading_prompt_with_subject(name, subject=None):
    """获取考试批改提示词，附加学科特定规则。"""
    try:
        base_prompt = _get_grading_prompt(name)
        if base_prompt.startswith("["):
            return base_prompt  # 加载失败
        
        # 获取学科特定规则
        from .prompts_subjects import get_subject_variant, DEFAULT_SUBJECT
        actual_subject = subject or DEFAULT_SUBJECT
        variant = get_subject_variant(actual_subject)
        
        # 附加学科规则（如果有）
        grading_rules = variant.get("exam_grading_rules", "")
        if grading_rules and name in ("GRADE_QUESTION_PROMPT", "BATCH_GRADE_PROMPT"):
            # 在提示词末尾添加学科专项检查
            base_prompt = base_prompt.rstrip() + f"\n\n{grading_rules}"
        
        return base_prompt
    except Exception as e:
        return f"[提示词加载失败: {e}]"


# ---------------------------------------------------------------------------
# 提示词目录定义
# ---------------------------------------------------------------------------

PROMPT_CATALOG = [
    # 批改相关
    {
        "key": "grade_prompt",
        "name": "作业批改提示词",
        "description": "AI 逐题批阅学生作业时使用的核心提示词，包含判定规则、评语要求、公式格式等",
        "category": "批改",
        "has_subject_variant": True,
        "builder": prompts_builder.build_grade_prompt,
    },
    {
        "key": "scope_prompt",
        "name": "作业范围识别提示词",
        "description": "从标准答案 PDF 中识别题目结构（大题、小问）时使用的提示词",
        "category": "批改",
        "has_subject_variant": True,
        "builder": prompts_builder.build_scope_prompt,
    },
    {
        "key": "quick_note_prompt",
        "name": "快速评语重写提示词",
        "description": "教师复核时，AI 根据判定结果重写单题评语的提示词",
        "category": "批改",
        "has_subject_variant": True,
        "builder": prompts_builder.build_quick_note_prompt,
    },
    {
        "key": "report_prompt",
        "name": "学生报告生成提示词",
        "description": "生成单个学生的作业批改评语和建议时使用的提示词",
        "category": "报告",
        "has_subject_variant": True,
        "builder": prompts_builder.build_report_prompt,
    },
    {
        "key": "lecture_summary_prompt",
        "name": "全班讲评总结提示词",
        "description": "生成全班作业整体情况分析和教学建议时使用的提示词",
        "category": "报告",
        "has_subject_variant": True,
        "builder": prompts_builder.build_lecture_summary_prompt,
    },
    # 考试相关（从 exam_parse.py 和 exam_analysis.py 导入）
    {
        "key": "exam_scope_split_prompt",
        "name": "考试题目识别提示词（分离式）",
        "description": "从试卷 PDF 识别题目结构，答案 PDF 分开处理时使用",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_exam_prompt("EXAM_SCOPE_SPLIT_PROMPT"),
    },
    {
        "key": "exam_scope_combined_prompt",
        "name": "考试题目识别提示词（合并式）",
        "description": "从试卷 PDF 识别题目结构，答案在同一 PDF 时使用",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_exam_prompt("EXAM_SCOPE_COMBINED_PROMPT"),
    },
    {
        "key": "exam_answer_extract_prompt",
        "name": "答案提取提示词",
        "description": "从答案 PDF 提取标准答案、评分点、批改规则时使用",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_exam_prompt("EXAM_ANSWER_EXTRACT_PROMPT"),
    },
    {
        "key": "exam_analysis_prompt",
        "name": "题目分析提示词",
        "description": "分析题目难度、生成解题步骤、知识点标签、审视标准答案时使用",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_exam_prompt_with_subject("ANALYSIS_PROMPT", subject),
    },
    {
        "key": "exam_auto_answer_prompt",
        "name": "答案生成提示词（无标准答案）",
        "description": "无教师标准答案时，AI 独立生成参考答案、评分要点与解题思路；语文含阅读语料回扣与作文审题分层，道法依据沪教版六至九年级教材，跨学科含材料证据链与三维度评分",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_exam_prompt_with_subject("ANALYSIS_PROMPT_AUTO_ANSWER", subject),
    },
    {
        "key": "image_match_prompt",
        "name": "试卷配图匹配提示词",
        "description": "将 PDF 中的图片与题目进行关联匹配时使用",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_exam_prompt("IMAGE_MATCH_PROMPT"),
    },
    {
        "key": "regenerate_metadata_prompt",
        "name": "元数据重生成提示词",
        "description": "根据题干和答案重新生成难度、标签等元数据时使用",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_exam_prompt("REGENERATE_METADATA_PROMPT"),
    },
    # 知识图谱相关
    {
        "key": "kg_build_prompt",
        "name": "知识图谱构建提示词",
        "description": "从学科资料中抽取概念及关系，构建知识图谱时使用",
        "category": "知识图谱",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_kg_prompt("KG_BUILD_PROMPT"),
    },
    {
        "key": "kg_audit_prompt",
        "name": "知识图谱审核提示词",
        "description": "检查知识图谱中的概念与关系，指出需要修正的问题",
        "category": "知识图谱",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_kg_prompt("AUDIT_PROMPT"),
    },
    {
        "key": "kg_cycle_prompt",
        "name": "知识图谱环路检测提示词",
        "description": "检测并处理知识图谱中的前置关系成环问题",
        "category": "知识图谱",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_kg_prompt("CYCLE_PROMPT"),
    },
    {
        "key": "kg_category_prompt",
        "name": "知识图谱分类治理提示词",
        "description": "整理和规范化知识图谱中的分类标签",
        "category": "知识图谱",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_kg_prompt("CATEGORY_PROMPT"),
    },
    {
        "key": "kg_dedup_prompt",
        "name": "知识图谱去重提示词",
        "description": "识别和合并知识图谱中重复的概念",
        "category": "知识图谱",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_dedup_prompt(),
    },
    {
        "key": "kg_relevance_prompt",
        "name": "知识图谱相关性判断提示词",
        "description": "判断候选概念是否与学科相关",
        "category": "知识图谱",
        "has_subject_variant": True,
        "builder": _get_relevance_prompt,
    },
    # 助手相关
    {
        "key": "assistant_teacher_prompt",
        "name": "教师助手系统提示词",
        "description": "教师角色使用 AI 助手时的系统提示词",
        "category": "助手",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_assistant_prompt("teacher"),
    },
    {
        "key": "assistant_student_prompt",
        "name": "学生助手系统提示词",
        "description": "学生角色使用 AI 助手时的系统提示词",
        "category": "助手",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_assistant_prompt("student"),
    },
    {
        "key": "assistant_admin_prompt",
        "name": "管理员助手系统提示词",
        "description": "管理员角色使用 AI 助手时的系统提示词",
        "category": "助手",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_assistant_prompt("admin"),
    },
    # 标签相关
    {
        "key": "tag_prompt",
        "name": "标签生成提示词",
        "description": "为题目生成知识点标签时使用的提示词",
        "category": "批改",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_tag_prompt(),
    },
    {
        "key": "tag_horizontal_prompt",
        "name": "横向标签分析提示词",
        "description": "横向分析多道题目的标签关联时使用",
        "category": "批改",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_pdfgrade_prompt("TAG_HORIZONTAL_PROMPT"),
    },
    {
        "key": "tag_vertical_prompt",
        "name": "纵向标签分析提示词",
        "description": "纵向分析单道题目的标签层次时使用",
        "category": "批改",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_pdfgrade_prompt("TAG_VERTICAL_PROMPT"),
    },
    # 考试批改相关（从 exam_grading.py 导入）
    {
        "key": "exam_grading_detect_marks",
        "name": "批改痕迹检测提示词",
        "description": "检测答卷上已有的批改痕迹（勾、叉、分数标注等）",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_grading_prompt("REMOVE_MARKS_PROMPT"),
    },
    {
        "key": "exam_grading_identify_regions",
        "name": "答卷区域识别提示词",
        "description": "识别学生答卷中各题的作答区域和内容",
        "category": "考试",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_grading_prompt("IDENTIFY_REGIONS_PROMPT"),
    },
    {
        "key": "exam_grading_grade_question",
        "name": "单题批改提示词",
        "description": "对照标准答案批改单道题目并生成详细点评",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_grading_prompt_with_subject("GRADE_QUESTION_PROMPT", subject),
    },
    {
        "key": "exam_grading_batch_grade",
        "name": "批量批改提示词",
        "description": "一次批改多道题目，生成评分和整体评价",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_grading_prompt_with_subject("BATCH_GRADE_PROMPT", subject),
    },
    # 考试分析（批量版本）
    {
        "key": "exam_batch_analysis_prompt",
        "name": "批量分析提示词",
        "description": "一次分析母题下所有小题的难度、解题步骤和知识点",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_exam_prompt_with_subject("BATCH_ANALYSIS_PROMPT", subject),
    },
    {
        "key": "exam_batch_auto_answer_prompt",
        "name": "批量答案生成提示词（无标准答案）",
        "description": "无教师标准答案时，按母题材料批量生成各小问的参考答案、评分要点与解题思路；语文、道法、跨学科使用专用批量版本",
        "category": "考试",
        "has_subject_variant": True,
        "builder": lambda subject=None: _get_exam_prompt_with_subject("BATCH_ANALYSIS_PROMPT_AUTO_ANSWER", subject),
    },
    # 智能出题（当前仅英语）
    {
        "key": "paper_blueprint_prompt",
        "name": "英语智能出题·命题蓝图提示词",
        "description": "拆解教师勾选的参考试卷，输出题型结构、考查范围、词汇范围与命题风格蓝图",
        "category": "出题",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_paper_prompt("paper_blueprint_prompt"),
    },
    {
        "key": "paper_generate_prompt",
        "name": "英语智能出题·试卷生成提示词",
        "description": "依据命题蓝图与互联网文章线索生成完整 Markdown 英语试卷，逐题红色标注答案、思路、题眼与易错陷阱",
        "category": "出题",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_paper_prompt("paper_generate_prompt"),
    },
    {
        "key": "paper_structure_prompt",
        "name": "英语智能出题·结构化题目提示词",
        "description": "把生成的 Markdown 试卷整理成草稿包可直接展示与编辑的结构化题目 JSON",
        "category": "出题",
        "has_subject_variant": False,
        "builder": lambda subject=None: _get_paper_prompt("paper_structure_prompt"),
    },
]


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------

def _item_for_display(item):
    """返回适合显示的提示词条目（排除 builder 函数）。"""
    return {
        "key": item["key"],
        "name": item["name"],
        "description": item["description"],
        "category": item["category"],
        "has_subject_variant": item["has_subject_variant"],
    }


def get_all_prompts():
    """返回所有提示词的元数据列表（排除 builder 函数）。"""
    return [_item_for_display(item) for item in PROMPT_CATALOG]


def get_prompt_by_key(key):
    """根据 key 获取单个提示词条目。"""
    for item in PROMPT_CATALOG:
        if item["key"] == key:
            return item
    return None


def get_prompt_content(key, subject=None):
    """获取指定提示词的完整内容。"""
    item = get_prompt_by_key(key)
    if not item:
        return None
    builder = item["builder"]
    if callable(builder):
        try:
            return builder(subject or DEFAULT_SUBJECT)
        except Exception as e:
            return f"[生成提示词时出错: {e}]"
    return str(builder)


def get_categories():
    """返回所有提示词分类。"""
    return sorted(set(item["category"] for item in PROMPT_CATALOG))


def get_prompts_by_category(category):
    """返回指定分类的所有提示词（排除 builder 函数）。"""
    return [_item_for_display(item) for item in PROMPT_CATALOG if item["category"] == category]


def get_available_subjects():
    """返回所有可用的学科。"""
    return supported_subjects()
