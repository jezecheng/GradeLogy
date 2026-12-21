# -*- coding: utf-8 -*-
"""全系统 AI 配置解析：环境变量与管理员统一配置。

Web 页面（app.get_setting）与命令行/MCP（llm.resolve_config）都走这里，
避免同一套优先级在两处各写一遍后逐渐漂移。

配置分两层：
- 密钥库（ai_keys）：一套「接口地址 + API Key + 模型」，管理员可保存多套；
- 场景绑定（system_ai_settings 的 ai_binding_*）：把某个密钥指派给
  通用连接 / 图片题干识别 / 终审。配置密钥与使用密钥互不影响。
"""
import os
import re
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
# 密钥库与三个连接槽位：槽位只存密钥 id，'' 表示未绑定（该场景不调用模型）。
KEY_SLOTS = ("main", "ocr", "review")
BINDING_SETTING_KEYS = {
    "main": "ai_binding_main",
    "ocr": "ai_binding_ocr",
    "review": "ai_binding_review",
}
_KEY_FIELD = {"ai_api_url": "api_url", "ai_api_key": "api_key", "ai_model": "model"}
SYSTEM_AI_SETTING_KEYS = frozenset((*AI_SETTING_KEYS, *OCR_AI_SETTING_KEYS,
                                   *REVIEW_AI_SETTING_KEYS, *MAX_TOKENS_KEYS,
                                   *BINDING_SETTING_KEYS.values(),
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


def _key_row(row):
    return {"id": row[0], "name": row[1], "api_url": row[2],
            "api_key": row[3], "model": row[4]}


def list_keys(db):
    """列出密钥库；含明文 Key，仅供服务端解析与测试使用，页面不得回显。"""
    try:
        rows = db.execute("SELECT id,name,api_url,api_key,model FROM ai_keys "
                          "ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return []
    return [_key_row(row) for row in rows]


def get_key(db, key_id):
    try:
        row = db.execute("SELECT id,name,api_url,api_key,model FROM ai_keys WHERE id=?",
                         (key_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return _key_row(row) if row is not None else None


def save_key(db, *, key_id=None, name, api_url, api_key, model):
    """新增或修改密钥；编辑时 Key 留空表示保留原值。返回密钥 id。"""
    name = (name or "").strip()
    api_url = (api_url or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    model = (model or "").strip()
    if not name:
        raise ValueError("请填写密钥名称")
    if not re.fullmatch(r"https?://[^\s]{3,500}", api_url):
        raise ValueError("接口地址需以 http:// 或 https:// 开头")
    if not re.fullmatch(r"[A-Za-z0-9._/\-:]{1,120}", model):
        raise ValueError("模型 ID 只能包含字母、数字和 . _ / - :")
    try:
        if key_id is None:
            if not api_key:
                raise ValueError("请填写 API Key")
            return db.execute("INSERT INTO ai_keys(name,api_url,api_key,model) "
                              "VALUES(?,?,?,?)", (name, api_url, api_key, model)).lastrowid
        existing = get_key(db, key_id)
        if existing is None:
            raise ValueError("要修改的密钥不存在")
        db.execute("UPDATE ai_keys SET name=?,api_url=?,api_key=?,model=?,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (name, api_url, api_key or existing["api_key"], model, key_id))
        return key_id
    except sqlite3.IntegrityError as exc:
        raise ValueError("密钥名称已存在") from exc


def binding_key_id(db, slot):
    """读取某场景绑定的密钥 id；'' 或非法值视为未绑定。"""
    raw = (get_system_setting(db, BINDING_SETTING_KEYS[slot]) or "").strip()
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


def delete_key(db, key_id):
    """删除密钥，并清空引用它的场景绑定。"""
    db.execute("DELETE FROM ai_keys WHERE id=?", (key_id,))
    for slot, setting_key in BINDING_SETTING_KEYS.items():
        if binding_key_id(db, slot) == key_id:
            save_system_setting(db, setting_key, "")


def save_bindings(db, bindings, *, updated_by=None):
    """bindings: {槽位: 密钥 id 或 ''}；只写入传入的槽位，未传的保持不变。"""
    for slot, value in bindings.items():
        if slot not in BINDING_SETTING_KEYS:
            raise ValueError("未知的连接场景")
        raw = str(value or "").strip()
        if raw:
            try:
                key_id = int(raw)
            except (TypeError, ValueError):
                raise ValueError("场景绑定只能选择密钥库中的密钥")
            if get_key(db, key_id) is None:
                raise ValueError("所选密钥不存在，请刷新页面后重试")
            raw = str(key_id)
        save_system_setting(db, BINDING_SETTING_KEYS[slot], raw, updated_by=updated_by)


def _connect():
    con = sqlite3.connect(config.get("DB_PATH"), timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _binding_connection(db, slot):
    key_id = binding_key_id(db, slot)
    if key_id is None:
        return None
    row = get_key(db, key_id)
    if row is None or not (row["api_url"] and row["api_key"] and row["model"]):
        return None
    return {"api_url": row["api_url"].rstrip("/"), "api_key": row["api_key"],
            "model": row["model"]}


def _legacy_main(db):
    return {
        "api_url": (get_system_setting(db, "ai_api_url")
                    or ENV_AI_SETTINGS.get("ai_api_url") or "").rstrip("/"),
        "api_key": (get_system_setting(db, "ai_api_key")
                    or ENV_AI_SETTINGS.get("ai_api_key") or ""),
        "model": (get_system_setting(db, "ai_model")
                  or ENV_AI_SETTINGS.get("ai_model") or ""),
    }


def main_connection(db):
    """通用连接：环境变量整套接管 → 绑定的密钥 → 旧版单连接字段。"""
    if ENV_AI_SETTINGS.get("ai_api_key"):
        # 环境密钥接管整套配置；缺项留空并由调用方报错，不借用数据库凭据。
        return {"api_url": (ENV_AI_SETTINGS.get("ai_api_url") or "").rstrip("/"),
                "api_key": ENV_AI_SETTINGS.get("ai_api_key") or "",
                "model": ENV_AI_SETTINGS.get("ai_model") or ""}
    return _binding_connection(db, "main") or _legacy_main(db)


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

    field = _KEY_FIELD[key]
    value = main_connection(db)[field] or default
    return value.rstrip("/") if field == "api_url" else value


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
    """解析图片题干识别模型：环境变量 → 场景绑定 → 旧版字段。

    任一路径三项未配齐时返回 None（不启用两阶段识别）。
    """
    if db is None:
        if not os.path.exists(config.get("DB_PATH")):
            return None
        con = _connect()
        try:
            return resolve_ocr(db=con)
        finally:
            con.close()
    env_values = {key: (os.environ.get(env) or "").strip()
                  for key, env in OCR_ENV_SETTINGS.items()}
    if env_values["ai_ocr_api_key"]:
        if not all(env_values.values()):
            return None
        values = env_values
    else:
        bound = _binding_connection(db, "ocr")
        if bound:
            return bound
        values = {key: get_system_setting(db, key) for key in OCR_AI_SETTING_KEYS}
        if not all(values.values()):
            return None
    return {
        "api_url": values["ai_ocr_api_url"].rstrip("/"),
        "api_key": values["ai_ocr_api_key"],
        "model": values["ai_ocr_model"],
    }


def resolve_review(db=None):
    """解析终审模型：环境变量 → 场景绑定 → 旧版字段。

    未启用时返回 None。旧版字段只填模型时沿用主连接的地址与密钥，
    填了独立地址或密钥则按项覆盖，这样终审可以是另一家供应商。
    """
    if db is None:
        if not os.path.exists(config.get("DB_PATH")):
            return None
        con = _connect()
        try:
            return resolve_review(db=con)
        finally:
            con.close()
    env_values = {key: (os.environ.get(env) or "").strip()
                  for key, env in REVIEW_ENV_SETTINGS.items()}
    if not any(env_values.values()):
        bound = _binding_connection(db, "review")
        if bound:
            return bound
    # 旧版三项各自判断：环境变量优先，缺项回落到数据库，避免只配一项时整套被忽略。
    values = {key: env_values[key] or get_system_setting(db, key)
              for key in REVIEW_AI_SETTING_KEYS}
    model = (values.get("ai_review_model") or "").strip()
    if not model:
        return None
    base = main_connection(db)
    return {
        "api_url": (values.get("ai_review_api_url") or base["api_url"]).rstrip("/"),
        "api_key": values.get("ai_review_api_key") or base["api_key"],
        "model": model,
    }
