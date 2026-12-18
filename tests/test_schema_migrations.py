"""Versioned SQLite migration registry tests using isolated in-memory databases."""

import json
import sqlite3

import pytest

import db as db_module
from db import SCHEMA
from utilities.schema_migrations import (
    MIGRATIONS, Migration, apply_before_schema, apply_pending)


def test_registry_adopts_legacy_review_table_and_is_idempotent():
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE student_question_reviews (id INTEGER PRIMARY KEY, "
        "student_id INTEGER, question_id INTEGER, updated_at TEXT, "
        "UNIQUE(student_id,question_id))")
    db.execute(
        "INSERT INTO student_question_reviews VALUES(1,3,40,'2026-01-01')")

    assert apply_pending(db, (MIGRATIONS[0],)) == [1]
    row = db.execute(
        "SELECT student_id,question_id,updated_at,status,dismissed,mastered_at "
        "FROM student_question_reviews WHERE id=1").fetchone()
    assert row == (3, 40, "2026-01-01", "open", 0, None)
    assert apply_pending(db, (MIGRATIONS[0],)) == []
    assert db.execute("SELECT version,name FROM schema_migrations").fetchall() == [
        (1, "student-question-review-state")]
    db.close()


def test_system_bank_additive_migration_preserves_rows_and_is_idempotent():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE student_question_reviews(
            id INTEGER PRIMARY KEY,student_id INTEGER,question_id INTEGER);
        INSERT INTO student_question_reviews VALUES(1,3,40);
        CREATE TABLE exam_publications(id INTEGER PRIMARY KEY);
        CREATE TABLE student_bank_question_reviews(id INTEGER PRIMARY KEY);
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY,source_type TEXT,content_hash TEXT,created_at TEXT);
        INSERT INTO system_bank_papers VALUES(5,'zip','abc','created');
        CREATE TABLE system_bank_questions(id INTEGER PRIMARY KEY,created_at TEXT);
        INSERT INTO system_bank_questions VALUES(8,'question-created');
        CREATE TABLE ai_operations(id INTEGER PRIMARY KEY,material_id INTEGER);
        INSERT INTO ai_operations VALUES(12,7);
        CREATE TABLE ai_usage_events(id INTEGER PRIMARY KEY,operation_id INTEGER,
            attempt INTEGER,chunk_id INTEGER);
        INSERT INTO ai_usage_events VALUES(13,12,1,9);
        CREATE TABLE exams(id INTEGER PRIMARY KEY);
        INSERT INTO exams VALUES(50);
        CREATE TABLE questions(id INTEGER PRIMARY KEY);
        INSERT INTO questions VALUES(70);
        CREATE TABLE submissions(id INTEGER PRIMARY KEY);
        INSERT INTO submissions VALUES(80);
        CREATE TABLE exam_scores(id INTEGER PRIMARY KEY,score TEXT,comment TEXT);
        INSERT INTO exam_scores VALUES(90,'88','');
        INSERT INTO exam_scores VALUES(91,'','');
    """)

    assert apply_pending(db, schema=SCHEMA, migrations=MIGRATIONS[:8]) == [1, 2, 3, 4, 5, 6, 7, 8]
    paper = db.execute(
        "SELECT source_content_hash,workflow_status,updated_at,ai_marks "
        "FROM system_bank_papers WHERE id=5").fetchone()
    question = db.execute(
        "SELECT updated_at,ai_marks FROM system_bank_questions WHERE id=8").fetchone()
    operation = db.execute(
        "SELECT material_id,result_json,progress_log,exam_id FROM ai_operations WHERE id=12"
    ).fetchone()
    usage = db.execute(
        "SELECT operation_id,attempt,chunk_id,request_kind,call_index "
        "FROM ai_usage_events WHERE id=13").fetchone()
    score_statuses = [row[0] for row in db.execute(
        "SELECT status FROM exam_scores ORDER BY id")]
    question_defaults = db.execute(
        "SELECT page_no,max_score,ai_comment,calc_in_range FROM questions WHERE id=70"
    ).fetchone()
    assert db.execute("SELECT source_no_map FROM exams WHERE id=50").fetchone()[0] == ""
    assert db.execute("SELECT ai_marks FROM submissions WHERE id=80").fetchone()[0] == "[]"
    assert paper == ("abc", "ready", "created", "[]")
    assert question == ("question-created", "[]")
    assert operation == (7, "", "", None)
    assert usage == (12, 1, 9, "", None)
    assert score_statuses == ["recorded", "pending"]
    assert question_defaults == (1, 0, "", 0)
    assert apply_pending(db, schema=SCHEMA, migrations=MIGRATIONS[:8]) == []
    assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 8
    assert db.execute(
        "SELECT student_id,question_id,status,dismissed FROM student_question_reviews"
    ).fetchone() == (3, 40, "open", 0)
    # A recorded additive migration also repairs a missing column on next startup.
    db.execute("DROP INDEX idx_system_bank_source_hash")
    db.execute("ALTER TABLE system_bank_papers DROP COLUMN source_content_hash")
    assert apply_pending(db, schema=SCHEMA, migrations=MIGRATIONS[:8]) == []
    assert "source_content_hash" in {
        row[1] for row in db.execute("PRAGMA table_info(system_bank_papers)")}
    assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 8
    db.close()


def test_exam_review_check_rebuild_is_versioned_and_preserves_trigger_and_row():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE exams(id INTEGER PRIMARY KEY);
        CREATE TABLE exam_publications(id INTEGER PRIMARY KEY);
        INSERT INTO users VALUES(3);
        INSERT INTO exams VALUES(50);
        INSERT INTO exam_publications VALUES(60);
        CREATE TABLE student_exam_question_reviews(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
            publication_id INTEGER NOT NULL REFERENCES exam_publications(id) ON DELETE CASCADE,
            source_key TEXT NOT NULL,selected_parts TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed')),
            revision INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(student_id,exam_id,source_key));
        CREATE INDEX idx_student_exam_review ON student_exam_question_reviews(student_id,status);
        CREATE TRIGGER student_exam_review_exam_deleted AFTER DELETE ON exams
          BEGIN DELETE FROM student_exam_question_reviews WHERE exam_id=OLD.id; END;
        INSERT INTO student_exam_question_reviews(id,student_id,exam_id,publication_id,
            source_key,selected_parts,status,revision) VALUES(77,3,50,60,'q1','["q1.1"]','reviewed',4);
    """)
    migration = MIGRATIONS[3]

    assert apply_pending(db, (migration,)) == [4]
    sql = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='student_exam_question_reviews'").fetchone()[0]
    row = db.execute(
        "SELECT id,student_id,exam_id,publication_id,source_key,selected_parts,status,revision "
        "FROM student_exam_question_reviews").fetchone()
    trigger = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' "
        "AND name='student_exam_review_exam_deleted'").fetchone()
    assert "mastered" in sql
    assert row == (77, 3, 50, 60, "q1", '["q1.1"]', "reviewed", 4)
    assert trigger
    db.close()


def test_failed_migration_rolls_back_ddl_and_does_not_record_version():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")

    def fail_after_ddl(connection):
        connection.execute("ALTER TABLE sample ADD COLUMN added TEXT DEFAULT ''")
        raise RuntimeError("synthetic migration failure")

    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        apply_pending(db, (Migration(7, "synthetic-failure", fail_after_ddl),))
    columns = {row[1] for row in db.execute("PRAGMA table_info(sample)")}
    assert "added" not in columns
    assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0
    db.close()


def test_recorded_version_cannot_be_reused_for_a_different_migration_name():
    db = sqlite3.connect(":memory:")
    migration = Migration(4, "stable-name", lambda _db: None)
    assert apply_pending(db, (migration,)) == [4]
    with pytest.raises(RuntimeError, match="名称不匹配"):
        apply_pending(db, (Migration(4, "different-name", lambda _db: None),))
    db.close()


def test_student_manual_question_migration_makes_course_optional_and_preserves_rows():
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE courses(id INTEGER PRIMARY KEY);
        CREATE TABLE knowledge_graphs(id INTEGER PRIMARY KEY);
        CREATE TABLE kg_nodes(id INTEGER PRIMARY KEY,graph_id INTEGER);
        INSERT INTO users VALUES(3);
        INSERT INTO courses VALUES(10);
        INSERT INTO knowledge_graphs VALUES(90);
        INSERT INTO kg_nodes VALUES(901,90);
        CREATE TABLE student_manual_wrong_questions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
            subject TEXT NOT NULL,source_no TEXT NOT NULL DEFAULT '',stem TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '',solution TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
            dismissed INTEGER NOT NULL DEFAULT 0,mastered_at TEXT DEFAULT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE student_manual_question_nodes(
            question_id INTEGER NOT NULL REFERENCES student_manual_wrong_questions(id) ON DELETE CASCADE,
            graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id) ON DELETE CASCADE,
            node_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
            relevance REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(question_id,graph_id,node_id));
        INSERT INTO student_manual_wrong_questions(
            id,student_id,course_id,subject,source_no,stem,answer,solution,image_path,status)
        VALUES(44,3,10,'物理','1','旧题干','旧答案','旧解析','manual_questions/student_3/old.png','reviewed');
        INSERT INTO student_manual_question_nodes(question_id,graph_id,node_id,relevance)
        VALUES(44,90,901,0.88);
    """)

    migration = next(item for item in MIGRATIONS if item.version == 30)
    assert migration.version == 30
    assert apply_pending(db, (migration,)) == [30]
    columns = {row[1]: row for row in db.execute(
        "PRAGMA table_info(student_manual_wrong_questions)")}
    assert columns["course_id"][3] == 0
    row = db.execute(
        "SELECT id,student_id,course_id,subject,stem,answer,solution,image_path,status "
        "FROM student_manual_wrong_questions WHERE id=44").fetchone()
    assert row == (44, 3, 10, "物理", "旧题干", "旧答案", "旧解析",
                   "manual_questions/student_3/old.png", "reviewed")
    assert db.execute(
        "SELECT graph_id,node_id,relevance FROM student_manual_question_nodes "
        "WHERE question_id=44").fetchone() == (90, 901, 0.88)

    db.execute(
        "INSERT INTO student_manual_wrong_questions"
        "(student_id,course_id,subject,stem,knowledge_tags_json,method_tags_json,image_analysis_id) "
        "VALUES(3,NULL,'数学','新题干','[\"函数\"]','[\"分类讨论\"]','analysis-unique')")
    assert db.execute(
        "SELECT course_id,knowledge_tags_json,method_tags_json "
        "FROM student_manual_wrong_questions WHERE image_analysis_id='analysis-unique'"
    ).fetchone() == (None, '["函数"]', '["分类讨论"]')
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO student_manual_wrong_questions"
            "(student_id,course_id,subject,stem,image_analysis_id) "
            "VALUES(3,NULL,'数学','重复题','analysis-unique')")
    assert apply_pending(db, (migration,)) == []
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    db.close()


def test_graph_build_recovery_columns_and_eta_table_migrate_idempotently():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE ai_operations(id INTEGER PRIMARY KEY,operation_type TEXT);
        INSERT INTO ai_operations VALUES(12,'kg_build');
        CREATE TABLE ai_usage_events(id INTEGER PRIMARY KEY,operation_id INTEGER);
        INSERT INTO ai_usage_events VALUES(13,12);
        CREATE TABLE kg_materials(id INTEGER PRIMARY KEY,filename TEXT,
            status TEXT NOT NULL DEFAULT '待建图');
        INSERT INTO kg_materials(id,filename) VALUES(20,'book.pdf');
        CREATE TABLE kg_chunks(id INTEGER PRIMARY KEY,material_id INTEGER);
        INSERT INTO kg_chunks VALUES(30,20);
        CREATE TABLE kg_audits(id INTEGER PRIMARY KEY,status TEXT);
        CREATE TABLE kg_dedup_runs(id INTEGER PRIMARY KEY,status TEXT);
    """)

    migration = MIGRATIONS[11]
    assert apply_pending(db, (migration,)) == [12]
    assert db.execute(
        "SELECT operation_type,material_id,resource_key FROM ai_operations WHERE id=12"
    ).fetchone() == ("kg_build", None, "")
    assert db.execute(
        "SELECT operation_id,chunk_id FROM ai_usage_events WHERE id=13"
    ).fetchone() == (12, None)
    assert db.execute(
        "SELECT filename,status,archived_at FROM kg_materials WHERE id=20"
    ).fetchone() == ("book.pdf", "待建图", "")
    assert db.execute(
        "SELECT material_id,status,error FROM kg_chunks WHERE id=30"
    ).fetchone() == (20, "pending", "")
    assert {row[1] for row in db.execute("PRAGMA table_info(kg_dedup_runs)")} >= {
        "plan", "progress", "graph_sig", "started_at", "finished_at"}
    assert db.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='ai_task_eta'"
    ).fetchone()[0] == 1
    assert apply_pending(db, (migration,)) == []
    assert db.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=12").fetchone()[0] == 1
    db.close()


def test_restored_legacy_database_copy_migrates_without_mutating_backup(
        isolated_app, tmp_path):
    source_path = str(tmp_path / "legacy-backup.sqlite")
    restored_path = str(tmp_path / "restored-copy.sqlite")
    source = sqlite3.connect(source_path)
    source.executescript(SCHEMA)
    source.execute("INSERT INTO courses(id,name,teacher_id) VALUES(10,'课程',1)")
    source.execute("INSERT INTO lectures(id,course_id,title) VALUES(55,10,'旧作业')")
    source.execute(
        "INSERT INTO submissions(id,lecture_id,student_id,file_path) "
        "VALUES(77,55,99,'legacy.pdf')")
    source.execute("INSERT INTO prompts(id,teacher_id,kind,name,content) "
                    "VALUES(8,1,'report','旧报告','保留提示')")
    source.execute("ALTER TABLE prompts RENAME TO prompts_unconstrained")
    source.execute("""CREATE TABLE prompts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,teacher_id INTEGER NOT NULL DEFAULT 0,
        kind TEXT NOT NULL CHECK(kind IN ('grade','report')),name TEXT NOT NULL,
        content TEXT DEFAULT '',is_default INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    source.execute("INSERT INTO prompts SELECT * FROM prompts_unconstrained")
    source.execute("DROP TABLE prompts_unconstrained")
    source.execute("ALTER TABLE lectures RENAME TO homeworks")
    source.execute("ALTER TABLE submissions RENAME COLUMN lecture_id TO homework_id")
    source.commit()
    restored = sqlite3.connect(restored_path)
    source.backup(restored)
    restored.close()
    source.close()

    isolated_app.config["DB_PATH"] = restored_path
    with isolated_app.app_context():
        db_module.init_db()
        db_module.init_db()
    restored = sqlite3.connect(restored_path)
    lecture = restored.execute("SELECT id,title FROM lectures WHERE id=55").fetchone()
    submission = restored.execute(
        "SELECT id,lecture_id,file_path FROM submissions WHERE id=77").fetchone()
    prompt = restored.execute("SELECT id,kind,name,content FROM prompts WHERE id=8").fetchone()
    names = {row[0] for row in restored.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    applied_versions = [row[0] for row in restored.execute(
        "SELECT version FROM schema_migrations ORDER BY version")]
    restored.close()

    backup = sqlite3.connect(source_path)
    backup_names = {row[0] for row in backup.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    backup_prompt_sql = backup.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='prompts'").fetchone()[0]
    backup.close()
    assert tuple(lecture) == (55, "旧作业")
    assert tuple(submission) == (77, 55, "legacy.pdf")
    assert prompt == (8, "report", "旧报告", "保留提示")
    assert "homeworks" not in names and "schema_migrations" in names
    assert applied_versions == list(range(1, len(MIGRATIONS) + 1))
    assert "homeworks" in backup_names and "schema_migrations" not in backup_names
    assert "CHECK" in backup_prompt_sql.upper()


def test_pre_schema_legacy_normalizer_is_atomic_and_does_not_record_out_of_order():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE homeworks(id INTEGER PRIMARY KEY)")
    apply_before_schema(db)
    assert db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='lectures'").fetchone()
    assert db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone() is None
    db.close()


def test_pre_schema_migration_failure_rolls_back_its_ddl():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")

    def fail_after_ddl(connection):
        connection.execute("ALTER TABLE sample ADD COLUMN transient TEXT")
        raise RuntimeError("pre-schema failure")

    migration = Migration(99, "pre-schema-failure", fail_after_ddl, before_schema=True)
    with pytest.raises(RuntimeError, match="pre-schema failure"):
        apply_before_schema(db, (migration,))
    assert {row[1] for row in db.execute("PRAGMA table_info(sample)")} == {"id"}
    assert db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone() is None
    db.close()


def test_core_legacy_additive_columns_and_weak_point_backfill_are_versioned():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE submissions(id INTEGER PRIMARY KEY,lecture_id INTEGER);
        INSERT INTO submissions VALUES(7,44);
        CREATE TABLE lectures(id INTEGER PRIMARY KEY,title TEXT);
        INSERT INTO lectures VALUES(44,'旧讲次');
        CREATE TABLE courses(id INTEGER PRIMARY KEY,title TEXT);
        INSERT INTO courses VALUES(10,'旧课程');
        CREATE TABLE student_weak_points(
            id INTEGER PRIMARY KEY,source_submission_id INTEGER,status TEXT);
        INSERT INTO student_weak_points VALUES(91,7,'weak');
        CREATE TABLE users(id INTEGER PRIMARY KEY,username TEXT);
        INSERT INTO users VALUES(3,'student');
        CREATE TABLE ai_api_keys(id INTEGER PRIMARY KEY,api_key TEXT);
        INSERT INTO ai_api_keys VALUES(12,'keep-secret');
    """)
    migration = MIGRATIONS[13]

    assert apply_pending(db, (migration,)) == [14]
    assert db.execute(
        "SELECT id,report_md,prior_attempts FROM submissions WHERE id=7"
    ).fetchone() == (7, "", 0)
    assert db.execute(
        "SELECT id,title,subject,workspace_owner_id FROM courses WHERE id=10"
    ).fetchone() == (10, "旧课程", "物理", 0)
    assert db.execute(
        "SELECT id,status_lecture_id,right_streak FROM student_weak_points WHERE id=91"
    ).fetchone() == (91, 44, 0)
    assert db.execute(
        "SELECT id,username,active,must_change_password FROM users WHERE id=3"
    ).fetchone() == (3, "student", 1, 0)
    assert db.execute("SELECT api_key,model FROM ai_api_keys WHERE id=12").fetchone() == (
        "keep-secret", "")
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_student_assistant_conversation_version_migration_preserves_existing_rows():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE student_assistant_conversations(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL,
            title TEXT NOT NULL, messages_json TEXT NOT NULL,
            created_at TEXT, updated_at TEXT);
        INSERT INTO student_assistant_conversations VALUES
            (7,3,'existing','[{"role":"user","content":"保留我"}]','created','updated');
    """)
    migration = next(item for item in MIGRATIONS if item.version == 31)

    assert apply_pending(db, (migration,)) == [31]
    row = db.execute(
        "SELECT student_id,title,messages_json,version FROM student_assistant_conversations "
        "WHERE id=7").fetchone()
    assert row == (3, "existing", '[{"role":"user","content":"保留我"}]', 1)
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_exam_workspace_migration_preserves_scope_json_and_backfills_nested_marks():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE exams(id INTEGER PRIMARY KEY,scope_candidates TEXT)")
    db.execute(
        "INSERT INTO exams VALUES(5,?)",
        ('[{"key":"q1","stem":"题干","custom":7,'
         '"subquestions":[{"key":"q1.1","answer":"A"}]}]',))
    migration = MIGRATIONS[14]

    assert apply_pending(db, (migration,)) == [15]
    scope = json.loads(db.execute(
        "SELECT scope_candidates FROM exams WHERE id=5").fetchone()[0])
    assert scope == [{
        "key": "q1", "stem": "题干", "custom": 7, "ai_marks": [],
        "subquestions": [{"key": "q1.1", "answer": "A", "ai_marks": []}],
    }]
    assert db.execute(
        "SELECT workspace_stage,workspace_mode,ai_marks FROM exams WHERE id=5"
    ).fetchone() == ("legacy", "", "[]")
    db.execute("UPDATE exams SET ai_marks='[1]'")
    assert apply_pending(db, (migration,)) == []
    assert db.execute("SELECT ai_marks FROM exams WHERE id=5").fetchone()[0] == "[1]"
    db.close()


def test_prompt_check_rebuild_preserves_rows_indexes_triggers_and_sequence():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE prompt_audit(prompt_id INTEGER, content TEXT);
        CREATE TABLE prompts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,teacher_id INTEGER NOT NULL DEFAULT 0,
            kind TEXT NOT NULL CHECK(kind IN ('grade','report')),name TEXT NOT NULL,
            content TEXT DEFAULT '',is_default INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX idx_prompt_teacher_kind ON prompts(teacher_id,kind);
        CREATE TRIGGER prompt_audit_update AFTER UPDATE OF content ON prompts
          BEGIN INSERT INTO prompt_audit VALUES(NEW.id,NEW.content); END;
        INSERT INTO prompts(id,teacher_id,kind,name,content) VALUES(90,3,'grade','旧提示','原文');
        DELETE FROM prompts WHERE id=90;
        INSERT INTO prompts(id,teacher_id,kind,name,content) VALUES(4,3,'report','报告','保留');
    """)
    migration = MIGRATIONS[15]

    assert apply_pending(db, (migration,)) == [16]
    sql = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='prompts'").fetchone()[0]
    assert "CHECK" not in sql.upper()
    assert db.execute("SELECT id,teacher_id,kind,name,content FROM prompts").fetchone() == (
        4, 3, "report", "报告", "保留")
    assert db.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_prompt_teacher_kind'"
    ).fetchone()
    assert db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name='prompt_audit_update'"
    ).fetchone()
    db.execute("INSERT INTO prompts(kind,name) VALUES('knowledge','新类型')")
    db.execute("UPDATE prompts SET content='updated' WHERE id=4")
    assert db.execute("SELECT id FROM prompts WHERE kind='knowledge'").fetchone()[0] > 90
    assert db.execute("SELECT prompt_id,content FROM prompt_audit").fetchone() == (4, "updated")
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_tag_schema_migration_preserves_legacy_links_and_repairs_indexes():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE question_tags(id INTEGER PRIMARY KEY,lecture_id INTEGER,
            question_no TEXT,tag TEXT);
        INSERT INTO question_tags VALUES(5,2,'1','math');
        CREATE TABLE system_bank_question_tags(id INTEGER PRIMARY KEY,question_id INTEGER,tag TEXT);
        INSERT INTO system_bank_question_tags VALUES(8,7,'math');
    """)
    migration = MIGRATIONS[16]

    assert apply_pending(db, (migration,)) == [17]
    assert db.execute("SELECT id,lecture_id,tag,exam_id,tag_id FROM question_tags").fetchone() == (
        5, 2, "math", 0, 0)
    assert db.execute(
        "SELECT id,question_id,tag,tag_id FROM system_bank_question_tags").fetchone() == (
        8, 7, "math", 0)
    for name in ("idx_tags_refcount", "idx_tag_alias_lookup",
                 "idx_tag_cooccurrence_a", "idx_tag_cooccurrence_b",
                 "idx_question_tags_exam", "idx_question_tags_tag_id",
                 "idx_system_bank_tags_tag_id"):
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
    db.execute("DROP INDEX idx_question_tags_exam")
    assert apply_pending(db, (migration,)) == []
    assert db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_question_tags_exam'"
    ).fetchone()
    db.close()


def test_legacy_settings_and_course_teacher_import_are_one_time():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE courses(id INTEGER PRIMARY KEY,teacher_id INTEGER);
        INSERT INTO courses VALUES(10,3);
        CREATE TABLE course_teachers(course_id INTEGER,teacher_id INTEGER,
            PRIMARY KEY(course_id,teacher_id));
        CREATE TABLE settings(teacher_id INTEGER,key TEXT,value TEXT);
        INSERT INTO settings VALUES(3,'ai_api_url','https://legacy.example/v1');
        INSERT INTO settings VALUES(3,'ai_api_key','keep-me');
        INSERT INTO settings VALUES(3,'ai_model','old-model');
        CREATE TABLE ai_api_keys(id INTEGER PRIMARY KEY,teacher_id INTEGER,
            name TEXT,base_url TEXT,api_key TEXT,model TEXT,is_active INTEGER);
    """)
    migration = MIGRATIONS[17]

    assert apply_pending(db, (migration,)) == [18]
    assert db.execute("SELECT course_id,teacher_id FROM course_teachers").fetchall() == [(10, 3)]
    assert db.execute(
        "SELECT base_url,api_key,model,is_active FROM ai_api_keys WHERE teacher_id=3"
    ).fetchone() == ("https://legacy.example/v1", "keep-me", "old-model", 1)
    db.execute("DELETE FROM ai_api_keys WHERE teacher_id=3")
    assert apply_pending(db, (migration,)) == []
    assert db.execute("SELECT COUNT(*) FROM ai_api_keys").fetchone()[0] == 0
    db.close()


def test_student_variant_metadata_migration_preserves_existing_generated_rows():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE student_variant_questions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL,
            source_type TEXT NOT NULL, source_record_id INTEGER NOT NULL,
            subject TEXT NOT NULL DEFAULT '英语', title TEXT NOT NULL DEFAULT '',
            stem TEXT NOT NULL, answer TEXT NOT NULL, solution TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '', generated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            saved_at TEXT NOT NULL DEFAULT '');
        INSERT INTO student_variant_questions
            (student_id,source_type,source_record_id,subject,title,stem,answer,solution,model)
        VALUES(3,'bank',17,'英语','旧变式','题干','答案','解析','model-v1');
    """)
    migration = next(item for item in MIGRATIONS if item.version == 19)

    assert apply_pending(db, (migration,)) == [19]
    assert db.execute(
        "SELECT question_type,tested_concepts_json,source_parts_json,stem,answer,solution "
        "FROM student_variant_questions WHERE id=1"
    ).fetchone() == ("", "[]", "[]", "题干", "答案", "解析")
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_manual_question_subquestions_migration_adds_column_and_keeps_rows():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE student_manual_wrong_questions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL,
            course_id INTEGER, subject TEXT NOT NULL DEFAULT '',
            source_no TEXT NOT NULL DEFAULT '', stem TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '', solution TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '', difficulty TEXT NOT NULL DEFAULT '',
            knowledge_tags_json TEXT NOT NULL DEFAULT '[]',
            method_tags_json TEXT NOT NULL DEFAULT '[]',
            core_method TEXT NOT NULL DEFAULT '', student_work TEXT NOT NULL DEFAULT '',
            work_assessment TEXT NOT NULL DEFAULT '', assessment_note TEXT NOT NULL DEFAULT '',
            image_analysis_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open', dismissed INTEGER NOT NULL DEFAULT 0,
            mastered_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,stem,answer)
        VALUES(3,10,'数学','旧题干','旧答案');
    """)
    migration = next(item for item in MIGRATIONS if item.version == 32)

    assert apply_pending(db, (migration,)) == [32]
    assert db.execute(
        "SELECT stem,answer,subquestions_json FROM student_manual_wrong_questions WHERE id=1"
    ).fetchone() == ("旧题干", "旧答案", "[]")
    assert apply_pending(db, (migration,)) == []
    db.close()
