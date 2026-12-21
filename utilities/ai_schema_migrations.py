"""Forward-only additive migrations for AI operation/usage diagnostics."""

import sqlite3

AI_KEYS_DDL = (
    "CREATE TABLE IF NOT EXISTS ai_keys("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "name TEXT NOT NULL UNIQUE,"
    "api_url TEXT NOT NULL,"
    "api_key TEXT NOT NULL,"
    "model TEXT NOT NULL,"
    "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")

# 旧版把连接直接写在 system_ai_settings 的三组字段里；升级时搬进密钥库，
# 场景绑定指向对应密钥，随后清空旧字段，避免解绑后旧连接又"复活"。
LEGACY_IMPORTS = (
    ("默认连接", "ai", "ai_binding_main"),
    ("图片题干识别", "ai_ocr", "ai_binding_ocr"),
    ("终审", "ai_review", "ai_binding_review"),
)


def _legacy_setting(db, key):
    try:
        row = db.execute("SELECT value FROM system_ai_settings WHERE key=?",
                         (key,)).fetchone()
    except sqlite3.OperationalError:
        return ""
    return (row[0] or "").strip() if row is not None else ""


def create_ai_keys_and_import_legacy(db):
    """建密钥库表，并把旧版单连接配置幂等搬迁为密钥与场景绑定。

    只在旧字段确实存在连接时导入；导入后清空旧字段，因此重复执行不会重复建密钥，
    管理员删除密钥后重启也不会把它恢复出来。
    """
    db.execute(AI_KEYS_DDL)
    main_url, main_key = (_legacy_setting(db, "ai_api_url"),
                          _legacy_setting(db, "ai_api_key"))
    for name, prefix, binding in LEGACY_IMPORTS:
        api_url = _legacy_setting(db, f"{prefix}_api_url")
        api_key = _legacy_setting(db, f"{prefix}_api_key")
        model = _legacy_setting(db, f"{prefix}_model")
        if prefix == "ai_review" and model and not (api_url or api_key):
            # 终审只填模型时沿用主连接：导入成一条独立密钥，解析结果保持一致。
            api_url, api_key = main_url, main_key
        if not (api_url and api_key and model):
            continue
        existing = db.execute("SELECT id FROM ai_keys WHERE name=?", (name,)).fetchone()
        if existing is None:
            key_id = db.execute(
                "INSERT INTO ai_keys(name,api_url,api_key,model) VALUES(?,?,?,?)",
                (name, api_url, api_key, model)).lastrowid
        else:
            key_id = existing[0]
        db.execute("INSERT INTO system_ai_settings(key,value) VALUES(?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                   "updated_at=CURRENT_TIMESTAMP", (binding, str(key_id)))
        for column in ("api_url", "api_key", "model"):
            db.execute("INSERT INTO system_ai_settings(key,value) VALUES(?,'') "
                       "ON CONFLICT(key) DO UPDATE SET value='',"
                       "updated_at=CURRENT_TIMESTAMP", (f"{prefix}_{column}",))


def add_operation_usage_columns(db):
    operation_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(ai_operations)")}
    for column, ddl in (
            ("result_json", "TEXT DEFAULT ''"),
            ("debug_error", "TEXT DEFAULT ''"),
            ("progress_log", "TEXT DEFAULT ''"),
            ("metadata_json", "TEXT DEFAULT ''"),
            ("exam_id", "INTEGER")):
        if column not in operation_columns:
            db.execute(f"ALTER TABLE ai_operations ADD COLUMN {column} {ddl}")
            operation_columns.add(column)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_operations_exam "
               "ON ai_operations(exam_id)")

    usage_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(ai_usage_events)")}
    for column, ddl in (
            ("request_kind", "TEXT DEFAULT ''"), ("stage", "TEXT DEFAULT ''"),
            ("call_index", "INTEGER"), ("http_status", "INTEGER"),
            ("request_path", "TEXT DEFAULT ''"), ("response_path", "TEXT DEFAULT ''"),
            ("request_size", "INTEGER"), ("response_size", "INTEGER"),
            ("request_sha256", "TEXT DEFAULT ''"),
            ("response_sha256", "TEXT DEFAULT ''"),
            ("debug_json", "TEXT DEFAULT ''"), ("debug_error", "TEXT DEFAULT ''")):
        if column not in usage_columns:
            db.execute(f"ALTER TABLE ai_usage_events ADD COLUMN {column} {ddl}")
            usage_columns.add(column)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_call "
               "ON ai_usage_events(operation_id,call_index,attempt)")
