# -*- coding: utf-8 -*-
"""学生自主模拟考试数据库迁移。

新建 student_exam_sessions（考试会话）和 student_exam_answers（逐题作答）两张表。
幂等设计：使用 CREATE TABLE IF NOT EXISTS，多次调用安全。
"""
import logging

log = logging.getLogger("gradelogy.system")

EXAM_SESSION_TABLE = """
CREATE TABLE IF NOT EXISTS student_exam_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  paper_source TEXT NOT NULL
    CHECK(paper_source IN ('system_bank','school_exam')),
  paper_id INTEGER NOT NULL,
  paper_title TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '',
  source_hash TEXT NOT NULL DEFAULT '',
  total_questions INTEGER NOT NULL DEFAULT 0,
  time_limit_seconds INTEGER NOT NULL DEFAULT 0,
  time_used_seconds INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK(status IN ('draft','active','paused','submitted','abandoned')),
  started_at TEXT,
  last_resumed_at TEXT,
  submitted_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  UNIQUE(id));
"""

EXAM_SESSION_INDEXES = [
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_session_student ON student_exam_sessions(student_id)",
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_session_status ON student_exam_sessions(status)",
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_session_paper ON student_exam_sessions(paper_source, paper_id)",
]

EXAM_ANSWER_TABLE = """
CREATE TABLE IF NOT EXISTS student_exam_answers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES student_exam_sessions(id) ON DELETE CASCADE,
  question_index INTEGER NOT NULL,
  source_key TEXT NOT NULL DEFAULT '',
  question_no TEXT NOT NULL DEFAULT '',
  snapshot_json TEXT NOT NULL DEFAULT '{}',
  answer_text TEXT DEFAULT '',
  answer_images_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'unanswered'
    CHECK(status IN ('unanswered','answered','reviewed','uncertain')),
  time_spent_seconds INTEGER NOT NULL DEFAULT 0,
  answered_at TEXT,
  marked_at TEXT,
  updated_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(session_id, question_index));
"""

EXAM_ANSWER_INDEXES = [
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_answer_session ON student_exam_answers(session_id)",
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_answer_status ON student_exam_answers(session_id, status)",
]

EXAM_GRADING_TABLE = """
CREATE TABLE IF NOT EXISTS student_exam_gradings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES student_exam_sessions(id) ON DELETE CASCADE,
  question_index INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK(status IN ('pending','grading','done','failed','skipped')),
  verdict TEXT,
  score REAL,
  max_score REAL,
  confidence REAL,
  feedback TEXT,
  matched_points_json TEXT NOT NULL DEFAULT '[]',
  missed_points_json TEXT NOT NULL DEFAULT '[]',
  possible_error TEXT,
  tags_json TEXT NOT NULL DEFAULT '[]',
  model_used TEXT,
  image_used INTEGER NOT NULL DEFAULT 0,
  graded_at TEXT,
  error TEXT,
  UNIQUE(session_id, question_index));
"""

EXAM_GRADING_INDEXES = [
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_grading_session ON student_exam_gradings(session_id)",
  "CREATE INDEX IF NOT EXISTS idx_stu_exam_grading_status ON student_exam_gradings(session_id, status)",
]


def apply_migrations(db):
    """在传入的 sqlite3 连接上执行所有迁移。"""
    try:
        db.execute(EXAM_SESSION_TABLE)
        for stmt in EXAM_SESSION_INDEXES:
            db.execute(stmt)
        db.execute(EXAM_ANSWER_TABLE)
        for stmt in EXAM_ANSWER_INDEXES:
            db.execute(stmt)
        db.execute(EXAM_GRADING_TABLE)
        for stmt in EXAM_GRADING_INDEXES:
            db.execute(stmt)
        db.commit()
        log.info("student_exam 相关表迁移完成")
    except Exception:
        db.rollback()
        raise
