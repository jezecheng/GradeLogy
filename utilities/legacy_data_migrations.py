"""One-time imports of data from legacy settings and course ownership."""


def import_legacy_teacher_memberships_and_ai_keys(db):
    db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) "
               "SELECT id,teacher_id FROM courses")
    legacy = db.execute(
        "SELECT teacher_id, "
        "MAX(CASE WHEN key='ai_api_url' THEN value END), "
        "MAX(CASE WHEN key='ai_api_key' THEN value END) "
        "FROM settings WHERE key IN ('ai_api_url','ai_api_key') GROUP BY teacher_id").fetchall()
    for teacher_id, base_url, api_key in legacy:
        if not (api_key or "").strip():
            continue
        if db.execute("SELECT 1 FROM ai_api_keys WHERE teacher_id=? LIMIT 1",
                      (teacher_id,)).fetchone():
            continue
        model_row = db.execute(
            "SELECT value FROM settings WHERE teacher_id=? AND key='ai_model'",
            (teacher_id,)).fetchone()
        db.execute(
            "INSERT INTO ai_api_keys(teacher_id,name,base_url,api_key,model,is_active) "
            "VALUES(?,?,?,?,?,1)",
            (teacher_id, "默认配置", base_url or "", api_key,
             model_row[0] if model_row else ""))
