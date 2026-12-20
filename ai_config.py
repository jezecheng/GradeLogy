# -*- coding: utf-8 -*-
"""全系统 AI 配置解析：环境变量与管理员统一配置。

Web 页面（app.get_setting）与命令行/MCP（llm.resolve_config）都走这里，
避免同一套优先级在两处各写一遍后逐渐漂移。
"""
import os
import sqlite3

import config

# 环境变量优先于数据库：容器部署时把 Key 放在环境里，库里就不必留明文
ENV_AI_SETTINGS = {
    "ai_api_url": config.AI_API_URL,
    "ai_api_key": config.AI_API_KEY,
    "ai_model": config.AI_MODEL,
}

AI_SETTING_KEYS = ("ai_api_url", "ai_api_key", "ai_model")

# 各 AI 场景的输出上限（max_tokens）：管理员在统一「AI 配置」页调整；
# 未设置时回落到 default。default 与 utilities 里的函数默认值保持一致。
MAX_TOKENS_SETTINGS = {
    "max_tokens_answer_pdf": {"label": "作业范围分析", "default": 32768,
                              "hint": "识别教师版答案中的题目清单与分值"},
    "max_tokens_tagging": {"label": "知识点标注", "default": 32768,
                           "hint": "为每道题生成知识点标签"},
    "max_tokens_grading": {"label": "作业批阅", "default": 32768,
                           "hint": "逐题判定、OCR、标准答案与评语"},
    "max_tokens_summary": {"label": "作业汇总", "default": 32768,
                           "hint": "每题要点 + 整体总结"},
    "max_tokens_horizontal": {"label": "横向知识点分析", "default": 32768,
                              "hint": "全班共性薄弱知识点"},
    "max_tokens_vertical": {"label": "纵向知识点分析", "default": 32768,
                            "hint": "单个学生跨作业薄弱点"},
    "max_tokens_kg_build": {"label": "知识图谱构建", "default": 32768,
                            "hint": "从资料抽取概念与关系"},
    "max_tokens_kg_audit": {"label": "知识图谱体检", "default": 32768,
                            "hint": "审校图谱并给出治理建议"},
    "max_tokens_kg_category": {"label": "知识图谱分类重构", "default": 32768,
                               "hint": "把自由分类重映射为分层学科树"},
    "max_tokens_kg_dedup": {"label": "知识图谱智能去重", "default": 32768,
                            "hint": "召回疑似重复概念并判定合并簇"},
    "max_tokens_report": {"label": "报告评语", "default": 8192,
                          "hint": "生成总评和逐题图谱评语；输出被截断时可调大"},
    "max_tokens_paper_blueprint": {"label": "英语智能出题·命题蓝图", "default": 65536,
                                   "hint": "拆解参考试卷，输出题型结构、考查范围与风格蓝图；推理型模型需留足输出空间"},
    "max_tokens_paper_generate": {"label": "英语智能出题·试卷生成", "default": 65536,
                                  "hint": "生成完整 Markdown 试卷与逐题红色批注；输出截断时调大"},
    "max_tokens_paper_structure": {"label": "英语智能出题·结构化题目", "default": 65536,
                                   "hint": "把生成的试卷整理成草稿包可编辑的结构化题目；按段请求，留足输出余量"},
    "max_tokens_exam_analysis": {"label": "试卷·单题资料生成", "default": 32768,
                                 "hint": "按答案生成难度、知识点、详细解题步骤与方法论；单题输出被截断时调大"},
}
MAX_TOKENS_KEYS = tuple(MAX_TOKENS_SETTINGS.keys())
# 可选的图片题干识别（视觉）模型：配置后图片解题走「视觉识别 → 文本解题」两阶段，
# 未配置时完全回退到单一模型链路，不影响现有部署。
OCR_AI_SETTING_KEYS = ("ai_ocr_api_url", "ai_ocr_api_key", "ai_ocr_model")
OCR_ENV_SETTINGS = {
    "ai_ocr_api_url": "OCR_AI_API_URL",
    "ai_ocr_api_key": "OCR_AI_API_KEY",
    "ai_ocr_model": "OCR_AI_MODEL",
}
# 难题终审模型（可选）：综合题两路独立解答结论不一致时，由它再独立判定一次。
# 三项与主连接分开保存，便于把终审交给另一家供应商的强推理模型；
# 只填模型即可沿用主连接的地址与密钥。
REVIEW_AI_SETTING_KEYS = ("ai_review_api_url", "ai_review_api_key", "ai_review_model")
REVIEW_ENV_SETTINGS = {
    "ai_review_api_url": "REVIEW_AI_API_URL",
    "ai_review_api_key": "REVIEW_AI_API_KEY",
    "ai_review_model": "REVIEW_AI_MODEL",
}
SYSTEM_AI_SETTING_KEYS = frozenset((*AI_SETTING_KEYS, *OCR_AI_SETTING_KEYS,
                                   *REVIEW_AI_SETTING_KEYS, *MAX_TOKENS_KEYS,
                                   "ai_demo", "ai_offpeak_only", "ai_auto_grade_attempts", "ai_prompt"))


def get_system_setting(db, key, default=""):
    try:
        row = db.execute("SELECT value FROM system_ai_settings WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        # Old DBs must not silently fall back to a teacher's private credentials.
        return default
    return row[0] if row is not None and row[0] is not None else default


def save_system_setting(db, key, value, *, updated_by=None):
    if key not in SYSTEM_AI_SETTING_KEYS:
        raise ValueError("不支持的系统 AI 配置项")
    db.execute("INSERT INTO system_ai_settings(key,value,updated_by) VALUES(?,?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_by=excluded.updated_by,"
               "updated_at=CURRENT_TIMESTAMP", (key, value, updated_by))


def _connect():
    con = sqlite3.connect(config.get("DB_PATH"), timeout=10)
    con.row_factory = sqlite3.Row
    return con


def get_ai_setting(teacher_id, key, default="", db=None):
    """取单个 AI 配置项；db 传 Flask 请求连接，缺省时临时建连。"""
    if key not in AI_SETTING_KEYS:
        raise ValueError(f"不支持的 AI 配置项：{key}")
    if db is None:
        con = _connect()
        try:
            return get_ai_setting(teacher_id, key, default, db=con)
        finally:
            con.close()

    # 环境变量接管 Key 时，管理员保存的连接整体让位，避免半套配置混用。
    if ENV_AI_SETTINGS.get("ai_api_key"):
        # 环境密钥接管整套配置；缺项留空并由调用方报错，不借用数据库凭据。
        value = ENV_AI_SETTINGS.get(key) or ""
        return value.rstrip("/") if key == "ai_api_url" else value
    value = get_system_setting(db, key) or ENV_AI_SETTINGS.get(key) or default
    return value.rstrip("/") if key == "ai_api_url" else value


def resolve(teacher_id=None, db=None):
    """解析完整的 AI 配置，返回 {api_url, api_key, model, extra}。

    teacher_id 仅保留调用兼容性，不参与连接选择；命令行也读取统一配置。
    """
    if db is None:
        if not os.path.exists(config.get("DB_PATH")):
            return {"api_url": config.AI_API_URL.rstrip("/"), "api_key": config.AI_API_KEY,
                    "model": config.AI_MODEL, "extra": ""}
        con = _connect()
        try:
            return resolve(teacher_id, db=con)
        finally:
            con.close()

    return {
        "api_url": get_ai_setting(teacher_id, "ai_api_url", db=db).rstrip("/"),
        "api_key": get_ai_setting(teacher_id, "ai_api_key", db=db),
        "model": get_ai_setting(teacher_id, "ai_model", db=db),
        "extra": (get_system_setting(db, "ai_prompt") or "").strip(),
    }


def resolve_ocr(db=None):
    """解析可选的图片题干识别模型；三项未配齐时返回 None。

    环境变量优先于数据库，便于容器部署时不把视觉模型密钥写进库。
    """
    values = {key: (os.environ.get(env) or "").strip()
              for key, env in OCR_ENV_SETTINGS.items()}
    if not values["ai_ocr_api_key"]:
        if db is None:
            return None
        values = {key: get_system_setting(db, key) for key in OCR_AI_SETTING_KEYS}
    if not all(values.get(key) for key in OCR_AI_SETTING_KEYS):
        return None
    return {
        "api_url": values["ai_ocr_api_url"].rstrip("/"),
        "api_key": values["ai_ocr_api_key"],
        "model": values["ai_ocr_model"],
    }


def resolve_review(db=None):
    """解析可选的终审模型；未填写模型时返回 None（不启用终审）。

    只填模型时沿用主连接的地址与密钥；填了独立地址或密钥则按项覆盖，
    这样终审可以是与主连接完全不同的一家供应商。
    """
    if db is None:
        if not os.path.exists(config.get("DB_PATH")):
            return None
        con = _connect()
        try:
            return resolve_review(db=con)
        finally:
            con.close()
    # 三项各自判断：环境变量优先，缺项回落到数据库，避免只配一项时整套被忽略。
    values = {key: ((os.environ.get(env) or "").strip() or get_system_setting(db, key))
              for key, env in REVIEW_ENV_SETTINGS.items()}
    model = (values.get("ai_review_model") or "").strip()
    if not model:
        return None
    base = resolve(None, db=db)
    return {
        "api_url": (values.get("ai_review_api_url") or base["api_url"]).rstrip("/"),
        "api_key": values.get("ai_review_api_key") or base["api_key"],
        "model": model,
    }
