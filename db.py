# -*- coding: utf-8 -*-
"""数据库边界：连接、Schema 与迁移都收敛在这里。

app.py 只通过 get_db() 取连接，不再自己持有建表语句；
后续引入仓储层或切换数据库时，只需改这一个模块。
"""
import hashlib
import json
import logging
import os
import re
import sqlite3
import time

from werkzeug.security import generate_password_hash

import config as cfg

DB_PATH = cfg.DB_PATH

_log = logging.getLogger("gradelogy")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','teacher','student')),
  student_no TEXT DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  last_login_at TEXT DEFAULT '',
  must_change_password INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS auth_sessions(
  session_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  last_activity_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
CREATE TABLE IF NOT EXISTS courses(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '物理',
  description TEXT DEFAULT '',
  teacher_id INTEGER NOT NULL REFERENCES users(id),
  grade_prompt_id INTEGER DEFAULT 0,
  report_prompt_id INTEGER DEFAULT 0,
  tag_horizontal_prompt_id INTEGER DEFAULT 0,
  tag_vertical_prompt_id INTEGER DEFAULT 0,
  calc_tolerance REAL DEFAULT 0,
  workspace_owner_id INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS enrollments(
  course_id INTEGER NOT NULL REFERENCES courses(id),
  student_id INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(course_id, student_id));
CREATE TABLE IF NOT EXISTS course_teachers(
  course_id INTEGER NOT NULL REFERENCES courses(id),
  teacher_id INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(course_id, teacher_id));
CREATE TABLE IF NOT EXISTS lectures(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  course_id INTEGER NOT NULL REFERENCES courses(id),
  title TEXT NOT NULL,
  description TEXT DEFAULT '',
  deadline TEXT DEFAULT '',
  answer_pdf TEXT DEFAULT '',
  answer_pages TEXT DEFAULT '',
  student_pdf TEXT DEFAULT '',
  scope_candidates TEXT DEFAULT '',
  scope_selected TEXT DEFAULT '',
  tags_generated_scope TEXT DEFAULT '',
  calc_tolerance REAL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS exams(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  course_id INTEGER NOT NULL REFERENCES courses(id),
  title TEXT NOT NULL,
  description TEXT DEFAULT '',
  exam_date TEXT DEFAULT '',
  full_score REAL DEFAULT 100,
  ai_marks TEXT NOT NULL DEFAULT '[]',
  student_self_select INTEGER NOT NULL DEFAULT 0,
  pushed_at TEXT NOT NULL DEFAULT '',
  pushed_kind TEXT NOT NULL DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS exam_scores(
  exam_id INTEGER NOT NULL REFERENCES exams(id),
  student_id INTEGER NOT NULL REFERENCES users(id),
  score TEXT DEFAULT '',
  comment TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(exam_id, student_id));
CREATE TABLE IF NOT EXISTS exam_publications(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER NOT NULL REFERENCES exams(id),
  teacher_id INTEGER NOT NULL REFERENCES users(id),
  md_content TEXT NOT NULL,
  html_content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  visibility TEXT NOT NULL DEFAULT 'teacher',
  include_answers INTEGER NOT NULL DEFAULT 1,
  include_solutions INTEGER NOT NULL DEFAULT 1,
  questions_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_exam_publications_exam ON exam_publications(exam_id);
CREATE TABLE IF NOT EXISTS student_exam_question_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  publication_id INTEGER NOT NULL REFERENCES exam_publications(id) ON DELETE CASCADE,
  source_key TEXT NOT NULL,
  selected_parts TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
  revision INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id,exam_id,source_key));
CREATE INDEX IF NOT EXISTS idx_student_exam_review ON student_exam_question_reviews(student_id,status);
CREATE TRIGGER IF NOT EXISTS student_exam_review_exam_deleted AFTER DELETE ON exams
BEGIN DELETE FROM student_exam_question_reviews WHERE exam_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS student_exam_review_publication_deleted AFTER DELETE ON exam_publications
BEGIN DELETE FROM student_exam_question_reviews WHERE publication_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS student_exam_review_user_deleted AFTER DELETE ON users
BEGIN DELETE FROM student_exam_question_reviews WHERE student_id=OLD.id; END;
-- 系统题库独立于课程考试；支持 ZIP 和有人工停留点的单试卷 PDF 导入。
CREATE TABLE IF NOT EXISTS system_bank_papers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  subject TEXT NOT NULL,
  year INTEGER NOT NULL CHECK(year BETWEEN 1900 AND 2100),
  exam_type TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  exam_date TEXT NOT NULL DEFAULT '',
  full_score REAL NOT NULL DEFAULT 100 CHECK(full_score >= 0),
  question_count INTEGER NOT NULL CHECK(question_count >= 0),
  source_type TEXT NOT NULL DEFAULT 'zip' CHECK(source_type IN ('zip','pdf')),
  storage_key TEXT NOT NULL UNIQUE,
  exam_pdf TEXT NOT NULL DEFAULT '',
  answer_pdf TEXT NOT NULL DEFAULT '',
  assets_json TEXT NOT NULL DEFAULT '[]',
  package_name TEXT NOT NULL,
  package_sha256 TEXT NOT NULL UNIQUE,
  content_hash TEXT NOT NULL UNIQUE,
  source_content_hash TEXT NOT NULL DEFAULT '',
  workflow_status TEXT NOT NULL DEFAULT 'ready',
  workflow_token TEXT NOT NULL DEFAULT '',
  workflow_error TEXT NOT NULL DEFAULT '',
  workflow_operation_id INTEGER NOT NULL DEFAULT 0,
  workflow_selected TEXT NOT NULL DEFAULT '[]',
  generation_started INTEGER NOT NULL DEFAULT 0,
  pdf_pages INTEGER NOT NULL DEFAULT 0,
  ai_marks TEXT NOT NULL DEFAULT '[]',
  imported_by INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_system_bank_tree ON system_bank_papers(subject, year, exam_type);
-- 一个索引记录对应一个母题；小问及其答案/配图完整保存在 question_json 内。
CREATE TABLE IF NOT EXISTS system_bank_questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id INTEGER NOT NULL REFERENCES system_bank_papers(id) ON DELETE CASCADE,
  source_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  question_no TEXT NOT NULL,
  stem TEXT NOT NULL DEFAULT '',
  answer TEXT NOT NULL DEFAULT '',
  question_json TEXT NOT NULL,
  difficulty REAL CHECK(difficulty BETWEEN 1 AND 5),
  difficulty_source TEXT NOT NULL DEFAULT 'unknown'
    CHECK(difficulty_source IN ('package','subquestions','unknown')),
  search_text TEXT NOT NULL DEFAULT '',
  ai_marks TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(paper_id, source_key),
  UNIQUE(paper_id, ordinal));
CREATE INDEX IF NOT EXISTS idx_system_bank_difficulty ON system_bank_questions(difficulty, paper_id);
-- 标签检索返回母题，但保留标签来自哪个小问，避免丢失知识点来源。
CREATE TABLE IF NOT EXISTS system_bank_question_tags(
  question_id INTEGER NOT NULL REFERENCES system_bank_questions(id) ON DELETE CASCADE,
  part_key TEXT NOT NULL,
  tag TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(question_id, part_key, tag));
CREATE INDEX IF NOT EXISTS idx_system_bank_tag ON system_bank_question_tags(tag, question_id);
-- 外部 AI 核对答案的审阅记录；applied=1 表示已把建议答案写回题库。
CREATE TABLE IF NOT EXISTS system_bank_answer_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  question_id INTEGER NOT NULL REFERENCES system_bank_questions(id) ON DELETE CASCADE,
  part_key TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK(verdict IN ('correct','wrong','missing','uncertain')),
  previous_answer TEXT NOT NULL DEFAULT '',
  reviewed_answer TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  reviewer_id INTEGER REFERENCES users(id),
  reviewer TEXT NOT NULL DEFAULT '',
  applied INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_system_bank_answer_review ON system_bank_answer_reviews(question_id, id);
-- 学生主动收录按母题归组，selected_parts 保存明确勾选的小问 key。
CREATE TABLE IF NOT EXISTS student_bank_question_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  question_id INTEGER NOT NULL REFERENCES system_bank_questions(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
  selected_parts TEXT NOT NULL DEFAULT '[]',
  revision INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id, question_id));
CREATE INDEX IF NOT EXISTS idx_student_bank_review ON student_bank_question_reviews(student_id, status);
-- 公共 Anki 资源不归属学生；仅订阅与学习状态按学生隔离。
CREATE TABLE IF NOT EXISTS anki_decks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '道德与法治',
  grade_term TEXT NOT NULL DEFAULT '',
  chapter_path TEXT NOT NULL DEFAULT '',
  kg_graph_id INTEGER REFERENCES knowledge_graphs(id) ON DELETE SET NULL,
  ai_provider TEXT NOT NULL DEFAULT 'manual',
  ai_model TEXT NOT NULL DEFAULT '',
  is_published INTEGER NOT NULL DEFAULT 1 CHECK(is_published IN (0,1)),
  created_by INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_anki_decks_catalog ON anki_decks(subject,grade_term,is_published);
CREATE TABLE IF NOT EXISTS anki_cards(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  deck_id INTEGER NOT NULL REFERENCES anki_decks(id) ON DELETE CASCADE,
  card_type TEXT NOT NULL DEFAULT 'concept_location'
    CHECK(card_type IN ('concept_location','dimension_list','misconception_diff','material_mapping',
                       'methodology_template','thematic_synthesis','cross_coupling')),
  chapter_path TEXT NOT NULL DEFAULT '',
  front_html TEXT NOT NULL,
  back_html TEXT NOT NULL,
  normalized_front_hash TEXT NOT NULL,
  normalized_front_text TEXT NOT NULL,
  keywords_json TEXT NOT NULL DEFAULT '[]',
  easy_mistake_tip TEXT NOT NULL DEFAULT '',
  kg_node_id INTEGER REFERENCES kg_nodes(id) ON DELETE SET NULL,
  ai_provider TEXT NOT NULL DEFAULT 'manual',
  ai_model TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_anki_front_hash ON anki_cards(normalized_front_hash);
CREATE INDEX IF NOT EXISTS idx_anki_cards_deck ON anki_cards(deck_id,sort_order,id);
CREATE TABLE IF NOT EXISTS student_anki_subscriptions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  deck_id INTEGER NOT NULL REFERENCES anki_decks(id) ON DELETE CASCADE,
  subscribed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id,deck_id));
CREATE TABLE IF NOT EXISTS student_anki_progress(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  card_id INTEGER NOT NULL REFERENCES anki_cards(id) ON DELETE CASCADE,
  deck_id INTEGER NOT NULL REFERENCES anki_decks(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','learning','mastered')),
  review_count INTEGER NOT NULL DEFAULT 0 CHECK(review_count >= 0),
  last_reviewed_at TEXT,
  next_review_at TEXT,
  UNIQUE(student_id,card_id));
CREATE INDEX IF NOT EXISTS idx_student_anki_deck ON student_anki_progress(student_id,deck_id,status);
-- 兼容未启用 foreign_keys 的旧连接。
CREATE TRIGGER IF NOT EXISTS anki_deck_deleted AFTER DELETE ON anki_decks
BEGIN
  DELETE FROM anki_cards WHERE deck_id=OLD.id;
  DELETE FROM student_anki_subscriptions WHERE deck_id=OLD.id;
  DELETE FROM student_anki_progress WHERE deck_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS anki_card_deleted AFTER DELETE ON anki_cards
BEGIN DELETE FROM student_anki_progress WHERE card_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS anki_user_deleted AFTER DELETE ON users
BEGIN
  DELETE FROM student_anki_subscriptions WHERE student_id=OLD.id;
  DELETE FROM student_anki_progress WHERE student_id=OLD.id;
END;
-- Aggregate audit of an explicit administrator-requested public deck deletion.
-- No student identifiers or card contents are retained in this audit row.
CREATE TABLE IF NOT EXISTS anki_deck_deletion_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_deck_id INTEGER NOT NULL,
  deck_title TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  deleted_by INTEGER NOT NULL,
  deleted_at TEXT NOT NULL,
  card_count INTEGER NOT NULL DEFAULT 0,
  subscriber_count INTEGER NOT NULL DEFAULT 0,
  progress_count INTEGER NOT NULL DEFAULT 0,
  snapshot_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS system_bank_feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  question_id INTEGER REFERENCES system_bank_questions(id) ON DELETE SET NULL,
  part_key TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('question','answer')),
  content TEXT NOT NULL,
  source_snapshot TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','checking','resolved')),
  resolution TEXT NOT NULL DEFAULT '',
  handled_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  revision INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_bank_feedback_status ON system_bank_feedback(status,id);
CREATE INDEX IF NOT EXISTS idx_bank_feedback_student ON system_bank_feedback(student_id,id);
-- 现有连接未强制启用外键；删除后仍保留可核实的来源快照，不留悬空引用。
CREATE TRIGGER IF NOT EXISTS bank_feedback_question_deleted AFTER DELETE ON system_bank_questions
BEGIN UPDATE system_bank_feedback SET question_id=NULL WHERE question_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS bank_feedback_user_deleted AFTER DELETE ON users
BEGIN
  UPDATE system_bank_feedback SET student_id=NULL WHERE student_id=OLD.id;
  UPDATE system_bank_feedback SET handled_by=NULL WHERE handled_by=OLD.id;
END;
CREATE TABLE IF NOT EXISTS submissions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lecture_id INTEGER NOT NULL REFERENCES lectures(id),
  student_id INTEGER NOT NULL REFERENCES users(id),
  file_path TEXT NOT NULL,
  status TEXT DEFAULT '已提交',
  score TEXT DEFAULT '',
  feedback TEXT DEFAULT '',
  grader TEXT DEFAULT '',
  ai_summary TEXT DEFAULT '',
  report_md TEXT DEFAULT '',
  report_detail TEXT DEFAULT '',
  report_published INTEGER DEFAULT 0,
  review_skipped INTEGER DEFAULT 0,
  prior_attempts INTEGER NOT NULL DEFAULT 0,
  ai_marks TEXT NOT NULL DEFAULT '[]',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  submission_id INTEGER NOT NULL REFERENCES submissions(id),
  no TEXT DEFAULT '',
  page_no INTEGER DEFAULT 1,
  image_path TEXT DEFAULT '',
  ocr_text TEXT DEFAULT '',
  standard_answer TEXT DEFAULT '',
  score TEXT DEFAULT '',
  note TEXT DEFAULT '',
  max_score REAL DEFAULT 0,
  verdict TEXT DEFAULT '',
  ai_comment TEXT DEFAULT '',
  confidence REAL DEFAULT NULL,
  reviewed INTEGER DEFAULT 0,
  calc_in_range INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS lesson_plans(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  course_id INTEGER NOT NULL REFERENCES courses(id),
  title TEXT NOT NULL,
  content TEXT DEFAULT '',
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS prompts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  teacher_id INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  content TEXT DEFAULT '',
  is_default INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings(
  teacher_id INTEGER NOT NULL,
  key TEXT NOT NULL,
  value TEXT DEFAULT '',
  PRIMARY KEY(teacher_id, key));
-- 管理员统一 AI 配置；旧教师 settings / ai_api_keys 保留但不自动作为系统配置。
CREATE TABLE IF NOT EXISTS system_ai_settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  updated_by INTEGER,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
-- 老师可保存多个 AI API Key，is_active=1 的那条会被写入 settings 的 ai_api_url/ai_api_key，
-- 这样批改、同步模型、测试连接等既有调用链不需要感知多 Key。
CREATE TABLE IF NOT EXISTS ai_api_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  teacher_id INTEGER NOT NULL,
  name TEXT DEFAULT '',
  base_url TEXT NOT NULL DEFAULT '',
  api_key TEXT NOT NULL,
  model TEXT DEFAULT '',
  is_active INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_ai_api_keys_teacher ON ai_api_keys(teacher_id, is_active);
CREATE TABLE IF NOT EXISTS ai_operations(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  teacher_id INTEGER NOT NULL REFERENCES users(id),
  operation_type TEXT NOT NULL,
  course_id INTEGER,
  lecture_id INTEGER,
  submission_id INTEGER,
  material_id INTEGER,
  resource_key TEXT DEFAULT '',
  model TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'running',
  started_at TEXT NOT NULL,
  finished_at TEXT,
  error TEXT DEFAULT '',
  result_json TEXT DEFAULT '',
  debug_error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS ai_usage_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id INTEGER NOT NULL REFERENCES ai_operations(id),
  chunk_id INTEGER,
  attempt INTEGER NOT NULL,
  request_kind TEXT DEFAULT '',
  stage TEXT DEFAULT '',
  call_index INTEGER,
  http_status INTEGER,
  request_path TEXT DEFAULT '',
  response_path TEXT DEFAULT '',
  request_size INTEGER,
  response_size INTEGER,
  request_sha256 TEXT DEFAULT '',
  response_sha256 TEXT DEFAULT '',
  debug_json TEXT DEFAULT '',
  debug_error TEXT DEFAULT '',
  provider_request_id TEXT,
  model TEXT DEFAULT '',
  prompt_tokens INTEGER,
  completion_tokens INTEGER,
  total_tokens INTEGER,
  cached_tokens INTEGER,
  reasoning_tokens INTEGER,
  latency_ms INTEGER,
  finish_reason TEXT DEFAULT '',
  estimated_cost REAL,
  pricing_json TEXT DEFAULT '',
  usage_json TEXT DEFAULT '',
  status TEXT NOT NULL,
  error TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_ai_operations_started ON ai_operations(started_at, id);
CREATE INDEX IF NOT EXISTS idx_ai_operations_teacher ON ai_operations(teacher_id, id);
CREATE INDEX IF NOT EXISTS idx_ai_operations_lecture ON ai_operations(lecture_id, id);
CREATE INDEX IF NOT EXISTS idx_ai_operations_submission ON ai_operations(submission_id, id);
CREATE INDEX IF NOT EXISTS idx_ai_usage_operation ON ai_usage_events(operation_id, attempt);
-- 每个老师、每个入口最近一次从 /v1/models 拉到的可用模型
CREATE TABLE IF NOT EXISTS model_sync(
  teacher_id INTEGER NOT NULL,
  base_url TEXT NOT NULL,
  model_id TEXT NOT NULL,
  display_name TEXT DEFAULT '',
  status TEXT DEFAULT '',
  fetched_at TEXT NOT NULL,
  PRIMARY KEY(teacher_id, base_url, model_id));
CREATE TABLE IF NOT EXISTS model_sync_state(
  teacher_id INTEGER NOT NULL,
  base_url TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  model_count INTEGER DEFAULT 0,
  error TEXT DEFAULT '',
  PRIMARY KEY(teacher_id, base_url));
-- 每讲每道题的知识点标签：设置作业范围时由 AI 生成，供横向/纵向薄弱点分析使用
CREATE TABLE IF NOT EXISTS question_tags(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lecture_id INTEGER NOT NULL REFERENCES lectures(id),
  question_key TEXT DEFAULT '',
  question_no TEXT NOT NULL,
  tag TEXT NOT NULL,
  category TEXT DEFAULT '',
  source TEXT NOT NULL DEFAULT 'ai',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_question_tags_lecture ON question_tags(lecture_id, question_no);
CREATE INDEX IF NOT EXISTS idx_question_tags_tag ON question_tags(tag);
-- 每道独立题目的难度；AI 估值与老师手动覆盖分开保存，避免一题多个标签重复存难度。
CREATE TABLE IF NOT EXISTS question_assessments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lecture_id INTEGER NOT NULL REFERENCES lectures(id),
  question_key TEXT NOT NULL,
  question_no TEXT NOT NULL,
  difficulty REAL,
  manual_difficulty REAL,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(lecture_id, question_key));
CREATE INDEX IF NOT EXISTS idx_question_assessments_lecture
  ON question_assessments(lecture_id, question_no);
-- 知识点分析结果：horizontal=同一讲的全班共性问题，vertical=同一学生跨作业的薄弱点
CREATE TABLE IF NOT EXISTS tag_analyses(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  teacher_id INTEGER NOT NULL,
  course_id INTEGER NOT NULL,
  lecture_id INTEGER DEFAULT 0,
  student_id INTEGER DEFAULT 0,
  kind TEXT NOT NULL,
  content_md TEXT DEFAULT '',
  stats_json TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_tag_analyses_lecture ON tag_analyses(kind, lecture_id, id);
CREATE INDEX IF NOT EXISTS idx_tag_analyses_student ON tag_analyses(kind, student_id, id);
-- 学生个人薄弱点：由每次人工复核后聚合 questions.verdict + question_tags 派生
-- 关联课程 KG 节点；status 由学生自主维护（weak/reviewed/mastered），复核仅刷计数
CREATE TABLE IF NOT EXISTS student_weak_points(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL,
  course_id INTEGER NOT NULL,
  graph_id INTEGER DEFAULT 0,
  node_id INTEGER DEFAULT 0,
  tag TEXT NOT NULL,
  node_name TEXT DEFAULT '',
  definition TEXT DEFAULT '',
  source_submission_id INTEGER DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'weak',
  status_lecture_id INTEGER DEFAULT 0,
  wrong_count INTEGER DEFAULT 0,
  partial_count INTEGER DEFAULT 0,
  right_count INTEGER DEFAULT 0,
  total_count INTEGER DEFAULT 0,
  right_streak INTEGER DEFAULT 0,
  last_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
  student_note TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id, course_id, tag));
CREATE INDEX IF NOT EXISTS idx_swp_student_course ON student_weak_points(student_id, course_id);
CREATE INDEX IF NOT EXISTS idx_swp_student_status ON student_weak_points(student_id, status);
-- ============ 薄弱点针对性练习（主动学习流水线）============
CREATE TABLE IF NOT EXISTS student_practice_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  weak_point_group TEXT NOT NULL,
  weak_point_title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
    CHECK(status IN ('active','paused','done','abandoned')),
  total_count INTEGER NOT NULL DEFAULT 0,
  right_count INTEGER NOT NULL DEFAULT 0,
  partial_count INTEGER NOT NULL DEFAULT 0,
  wrong_count INTEGER NOT NULL DEFAULT 0,
  skipped_count INTEGER NOT NULL DEFAULT 0,
  answered_count INTEGER NOT NULL DEFAULT 0,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(id));
CREATE TABLE IF NOT EXISTS student_practice_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES student_practice_sessions(id) ON DELETE CASCADE,
  item_index INTEGER NOT NULL,
  source TEXT NOT NULL
    CHECK(source IN ('bank','school','variant')),
  source_id INTEGER,
  source_json TEXT NOT NULL,
  my_answer TEXT,
  my_judge TEXT
    CHECK(my_judge IN ('right','partial','wrong','skip',NULL)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(session_id, item_index));
CREATE TABLE IF NOT EXISTS student_practice_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  weak_point_group TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_practice_sessions_student ON student_practice_sessions(student_id);
CREATE INDEX IF NOT EXISTS idx_practice_sessions_course ON student_practice_sessions(course_id);
CREATE INDEX IF NOT EXISTS idx_practice_sessions_wp ON student_practice_sessions(weak_point_group);
CREATE INDEX IF NOT EXISTS idx_practice_items_session ON student_practice_items(session_id);
CREATE INDEX IF NOT EXISTS idx_practice_requests_student_time ON student_practice_requests(student_id, created_at);
-- 考试逐题标签判定：按考试/学生/题号追踪来源，重复导入替换而不是累加。
CREATE TABLE IF NOT EXISTS exam_tag_results(
  exam_id INTEGER NOT NULL REFERENCES exams(id),
  student_id INTEGER NOT NULL REFERENCES users(id),
  course_id INTEGER NOT NULL REFERENCES courses(id),
  question_no TEXT NOT NULL,
  question_key TEXT NOT NULL,
  tag TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK(verdict IN ('对','半对','错')),
  PRIMARY KEY(exam_id, student_id, question_no, tag));
CREATE INDEX IF NOT EXISTS idx_exam_tag_student_course ON exam_tag_results(student_id, course_id);
-- 老师手动把课程知识点标签绑定到图谱节点；命中后优先于自动匹配
CREATE TABLE IF NOT EXISTS tag_node_links(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  course_id INTEGER NOT NULL,
  tag TEXT NOT NULL,
  graph_id INTEGER NOT NULL,
  node_id INTEGER NOT NULL,
  created_by INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(course_id, tag));
-- 学生错题本的复习标记：按题记录是否已复习，与批改结果分开保存
CREATE TABLE IF NOT EXISTS student_question_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL,
  question_id INTEGER NOT NULL REFERENCES questions(id),
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
  dismissed INTEGER NOT NULL DEFAULT 0,
  mastered_at TEXT DEFAULT NULL,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id, question_id));
CREATE INDEX IF NOT EXISTS idx_sqr_student_status
  ON student_question_reviews(student_id, status);
-- 学生自建记忆卡片（Anki 式翻转卡）：支持 TSV 批量导入，正面/背面为已消毒的 HTML。
CREATE TABLE IF NOT EXISTS student_flashcards(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  subject TEXT NOT NULL DEFAULT '',
  front_html TEXT NOT NULL,
  back_html TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'new'
    CHECK(state IN ('new','learning','relearning','review')),
  step INTEGER NOT NULL DEFAULT 0,
  interval_days REAL NOT NULL DEFAULT 0,
  ease REAL NOT NULL DEFAULT 2.5,
  due_at INTEGER DEFAULT NULL,
  reps INTEGER NOT NULL DEFAULT 0,
  lapses INTEGER NOT NULL DEFAULT 0,
  suspended INTEGER NOT NULL DEFAULT 0,
  last_reviewed_at TEXT DEFAULT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_sfc_student_subject
  ON student_flashcards(student_id, subject);
-- 每次评分的复习日志：今日统计、正确率与后续标签维度分析都从这里汇总。
CREATE TABLE IF NOT EXISTS student_flashcard_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_id INTEGER NOT NULL REFERENCES student_flashcards(id) ON DELETE CASCADE,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rating TEXT NOT NULL CHECK(rating IN ('again','hard','good','easy')),
  prev_state TEXT NOT NULL DEFAULT '',
  next_state TEXT NOT NULL DEFAULT '',
  prev_interval_days REAL NOT NULL DEFAULT 0,
  next_interval_days REAL NOT NULL DEFAULT 0,
  ease_before REAL NOT NULL DEFAULT 0,
  ease_after REAL NOT NULL DEFAULT 0,
  reviewed_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sfcr_student_time
  ON student_flashcard_reviews(student_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_sfcr_card
  ON student_flashcard_reviews(card_id, reviewed_at);
-- 卡片卡组：内容与个人调度状态分离后的最外层容器。
-- scope='system' 为管理员维护的系统卡组；scope='personal' 为学生自建卡组。
-- 不做「学段→学科→课程」物理嵌套，学段/学科/课程只作为筛选属性；
-- 系统卡组以 status/version 管理发布生命周期，软下架用 archived。
CREATE TABLE IF NOT EXISTS flashcard_decks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL DEFAULT 'personal' CHECK(scope IN ('system','personal')),
  owner_id INTEGER DEFAULT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_by INTEGER DEFAULT NULL REFERENCES users(id) ON DELETE SET NULL,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL DEFAULT '',
  grade_term TEXT NOT NULL DEFAULT '',
  chapter_path TEXT NOT NULL DEFAULT '',
  kg_graph_id INTEGER REFERENCES knowledge_graphs(id) ON DELETE SET NULL,
  ai_provider TEXT NOT NULL DEFAULT 'manual',
  ai_model TEXT NOT NULL DEFAULT '',
  source_anki_deck_id INTEGER DEFAULT NULL,
  source_anki_snapshot_hash TEXT NOT NULL DEFAULT '',
  course_id INTEGER DEFAULT NULL REFERENCES courses(id) ON DELETE SET NULL,
  status TEXT NOT NULL DEFAULT 'published'
    CHECK(status IN ('draft','published','archived')),
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fd_personal_name
  ON flashcard_decks(owner_id, name) WHERE scope='personal';
CREATE INDEX IF NOT EXISTS idx_fd_scope_status
  ON flashcard_decks(scope, status, stage, subject);
CREATE INDEX IF NOT EXISTS idx_fd_course
  ON flashcard_decks(course_id);
-- 笔记（Note）：一个知识点；卡片（Card）是它的具体问法。
-- 现在只有 basic 模板，保留 template 字段以便后续 cloze / 反向卡扩展。
CREATE TABLE IF NOT EXISTS flashcard_notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  deck_id INTEGER NOT NULL REFERENCES flashcard_decks(id) ON DELETE CASCADE,
  front_html TEXT NOT NULL,
  back_html TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'manual'
    CHECK(source IN ('manual','import','system')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_fn_deck ON flashcard_notes(deck_id);
CREATE TABLE IF NOT EXISTS flashcards(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  note_id INTEGER NOT NULL REFERENCES flashcard_notes(id) ON DELETE CASCADE,
  deck_id INTEGER NOT NULL REFERENCES flashcard_decks(id) ON DELETE CASCADE,
  template TEXT NOT NULL DEFAULT 'basic',
  front_html TEXT NOT NULL,
  back_html TEXT NOT NULL,
  content_hash TEXT NOT NULL DEFAULT '',
  uid TEXT NOT NULL UNIQUE,
  card_type TEXT NOT NULL DEFAULT 'basic',
  chapter_path TEXT NOT NULL DEFAULT '',
  keywords_json TEXT NOT NULL DEFAULT '[]',
  easy_mistake_tip TEXT NOT NULL DEFAULT '',
  kg_node_id INTEGER REFERENCES kg_nodes(id) ON DELETE SET NULL,
  ai_provider TEXT NOT NULL DEFAULT 'manual',
  ai_model TEXT NOT NULL DEFAULT '',
  normalized_front_hash TEXT NOT NULL DEFAULT '',
  normalized_front_text TEXT NOT NULL DEFAULT '',
  source_anki_card_id INTEGER DEFAULT NULL,
  source_anki_snapshot_hash TEXT NOT NULL DEFAULT '',
  position INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_fc_deck ON flashcards(deck_id, position);
CREATE INDEX IF NOT EXISTS idx_fc_note ON flashcards(note_id);
CREATE INDEX IF NOT EXISTS idx_fc_hash ON flashcards(deck_id, content_hash);
-- 每个学生对每张卡的调度状态。系统卡组更新内容时保留这里的个人进度。
CREATE TABLE IF NOT EXISTS student_flashcard_states(
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  card_id INTEGER NOT NULL REFERENCES flashcards(id) ON DELETE CASCADE,
  state TEXT NOT NULL DEFAULT 'new'
    CHECK(state IN ('new','learning','relearning','review')),
  step INTEGER NOT NULL DEFAULT 0,
  interval_days REAL NOT NULL DEFAULT 0,
  ease REAL NOT NULL DEFAULT 2.5,
  due_at INTEGER DEFAULT NULL,
  reps INTEGER NOT NULL DEFAULT 0,
  lapses INTEGER NOT NULL DEFAULT 0,
  suspended INTEGER NOT NULL DEFAULT 0,
  last_reviewed_at TEXT DEFAULT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(student_id, card_id));
CREATE INDEX IF NOT EXISTS idx_sfs_due
  ON student_flashcard_states(student_id, state, due_at);
-- 学生加入的系统卡组；课程卡组在打开页面时自动加入。
CREATE TABLE IF NOT EXISTS student_deck_subscriptions(
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  deck_id INTEGER NOT NULL REFERENCES flashcard_decks(id) ON DELETE CASCADE,
  added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(student_id, deck_id));
-- 一次性数据迁移标记，保证旧的 student_flashcards 只搬一次。
CREATE TABLE IF NOT EXISTS flashcard_migrations(
  name TEXT PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
-- 活动收录物理删除后的短时撤销快照，不属于学生的活动错题记录。
CREATE TABLE IF NOT EXISTS student_wrong_question_undo(
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('bank','school')),
  original_id INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(student_id,source_type,original_id));
CREATE INDEX IF NOT EXISTS idx_student_wrong_question_undo_created
  ON student_wrong_question_undo(created_at);
-- 学生自主录入错题与图谱匹配，不写入教师批改 questions。
CREATE TABLE IF NOT EXISTS student_manual_wrong_questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  subject TEXT NOT NULL,
  source_no TEXT NOT NULL DEFAULT '',
  stem TEXT NOT NULL,
  answer TEXT NOT NULL DEFAULT '',
  solution TEXT NOT NULL DEFAULT '',
  image_path TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
  dismissed INTEGER NOT NULL DEFAULT 0,
  mastered_at TEXT DEFAULT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_student_manual_wrong_student
  ON student_manual_wrong_questions(student_id,dismissed,created_at);
CREATE TABLE IF NOT EXISTS student_manual_question_nodes(
  question_id INTEGER NOT NULL REFERENCES student_manual_wrong_questions(id) ON DELETE CASCADE,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id) ON DELETE CASCADE,
  node_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
  relevance REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(question_id,graph_id,node_id));
CREATE INDEX IF NOT EXISTS idx_student_manual_question_node
  ON student_manual_question_nodes(graph_id,node_id,question_id);
CREATE TABLE IF NOT EXISTS student_manual_question_attempts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_student_manual_question_attempts
  ON student_manual_question_attempts(student_id,created_at);
CREATE TABLE IF NOT EXISTS student_variant_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('homework','bank','school','manual')),
  record_id INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_student_variant_requests_limit
  ON student_variant_requests(student_id,source_type,record_id,created_at);
CREATE TABLE IF NOT EXISTS student_variant_questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('homework','bank','school','manual')),
  source_record_id INTEGER NOT NULL,
  subject TEXT NOT NULL DEFAULT '英语',
  title TEXT NOT NULL DEFAULT '',
  stem TEXT NOT NULL,
  answer TEXT NOT NULL,
  solution TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  generated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  saved_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_student_variant_bank
  ON student_variant_questions(student_id,saved_at,generated_at);
-- 学生错题答案补录：记录作答原文/照片、回忆状态与图形复杂度，供错因分析与后续卡片生成使用。
CREATE TABLE IF NOT EXISTS student_wrong_question_notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('homework','bank','school','manual')),
  source_key TEXT NOT NULL,
  student_answer TEXT NOT NULL DEFAULT '',
  answer_image_path TEXT NOT NULL DEFAULT '',
  recall_status TEXT NOT NULL DEFAULT 'remembered'
    CHECK(recall_status IN ('remembered','unsure','blank')),
  figure_complexity TEXT NOT NULL DEFAULT 'unknown'
    CHECK(figure_complexity IN ('unknown','none','simple','complex')),
  error_reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id,source_type,source_key));
CREATE INDEX IF NOT EXISTS idx_student_wrong_notes_student
  ON student_wrong_question_notes(student_id,source_type,source_key);
-- 学生建卡建议请求：限制 AI 建卡建议频率；建议本身不落库，采用后才写入个人卡组。
CREATE TABLE IF NOT EXISTS student_card_suggestion_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('homework','bank','school','manual')),
  record_id INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_student_card_suggestion_limit
  ON student_card_suggestion_requests(student_id,source_type,record_id,created_at);
-- 两步 AI 查重的短期 stage：只存候选 ID/判定，不存学生原答案或题干。
CREATE TABLE IF NOT EXISTS student_card_suggestion_stages(
  token_hash TEXT PRIMARY KEY,
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK(source_type IN ('homework','bank','school','manual')),
  record_id INTEGER NOT NULL,
  input_hash TEXT NOT NULL,
  candidate_hash TEXT NOT NULL,
  decisions_json TEXT NOT NULL DEFAULT '[]',
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_card_suggestion_stage_expiry
  ON student_card_suggestion_stages(expires_at);
-- 错题订正记录：学生对错题的文字/图片订正，可多次提交
CREATE TABLE IF NOT EXISTS question_corrections (
    id INTEGER PRIMARY KEY,
    question_id INTEGER NOT NULL,
    student_id INTEGER NOT NULL,
    content TEXT,
    image_path TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (question_id) REFERENCES questions(id),
    FOREIGN KEY (student_id) REFERENCES users(id));
CREATE INDEX IF NOT EXISTS idx_qc_question ON question_corrections(question_id);
CREATE INDEX IF NOT EXISTS idx_qc_student ON question_corrections(student_id);
-- 学生操作日志：记录页面访问、写操作与数字助手真实调用（模型/工具/Token/耗时）。
-- 仅追加不更新，用于分析真实使用路径，为后续改进 MCP 工具提供依据。
CREATE TABLE IF NOT EXISTS student_activity_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES users(id),
  action TEXT NOT NULL,
  action_label TEXT DEFAULT '',
  method TEXT DEFAULT '',
  path TEXT DEFAULT '',
  status_code INTEGER DEFAULT 0,
  success INTEGER NOT NULL DEFAULT 1,
  target_type TEXT DEFAULT '',
  target_id INTEGER DEFAULT 0,
  course_id INTEGER DEFAULT 0,
  lecture_id INTEGER DEFAULT 0,
  exam_id INTEGER DEFAULT 0,
  submission_id INTEGER DEFAULT 0,
  question_id INTEGER DEFAULT 0,
  duration_ms INTEGER DEFAULT 0,
  detail_json TEXT DEFAULT '{}',
  ip TEXT DEFAULT '',
  user_agent TEXT DEFAULT '',
  referer TEXT DEFAULT '',
  model TEXT DEFAULT '',
  tool_calls_json TEXT DEFAULT '[]',
  round_count INTEGER DEFAULT 0,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  total_tokens INTEGER DEFAULT 0,
  error TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_student_activity_student
  ON student_activity_logs(student_id, id);
CREATE INDEX IF NOT EXISTS idx_student_activity_action
  ON student_activity_logs(action, id);
CREATE INDEX IF NOT EXISTS idx_student_activity_created
  ON student_activity_logs(created_at);
-- 学科知识图谱：图本身、原始资料、切块文本、概念节点与前置/包含/相关边
-- 全部驻留 data.sqlite；资料文件位于 uploads/kg/<graph_id>/，随备份包一起迁移
CREATE TABLE IF NOT EXISTS knowledge_graphs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  subject TEXT NOT NULL,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  grade_level TEXT DEFAULT '',
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_knowledge_graphs_subject ON knowledge_graphs(subject);
-- 课程与图谱多对多关联：一个课程可参考多个图谱，一张图谱也可被多门课程使用
CREATE TABLE IF NOT EXISTS course_knowledge_graphs(
  course_id INTEGER NOT NULL REFERENCES courses(id),
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(course_id, graph_id));
CREATE INDEX IF NOT EXISTS idx_course_kg_graph ON course_knowledge_graphs(graph_id);
CREATE TABLE IF NOT EXISTS kg_materials(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  filename TEXT NOT NULL,
  stored_name TEXT NOT NULL,
  mime TEXT DEFAULT '',
  size INTEGER DEFAULT 0,
  sha256 TEXT NOT NULL,
  page_count INTEGER DEFAULT 0,
  char_count INTEGER DEFAULT 0,
  status TEXT NOT NULL DEFAULT '待建图',
  error TEXT DEFAULT '',
  uploaded_by INTEGER NOT NULL DEFAULT 0,
  started_at TEXT,
  finished_at TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  archived_at TEXT DEFAULT '',
  UNIQUE(graph_id, sha256));
CREATE INDEX IF NOT EXISTS idx_kg_materials_graph ON kg_materials(graph_id, id);
CREATE TABLE IF NOT EXISTS kg_chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL,
  material_id INTEGER NOT NULL REFERENCES kg_materials(id),
  page_no INTEGER DEFAULT 0,
  chunk_no INTEGER DEFAULT 0,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  error TEXT DEFAULT '',
  extraction_json TEXT DEFAULT '',
  started_at TEXT,
  finished_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_chunks_material ON kg_chunks(material_id, chunk_no);
CREATE TABLE IF NOT EXISTS kg_nodes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  name TEXT NOT NULL,
  normalized TEXT NOT NULL,
  category TEXT DEFAULT '',
  definition TEXT DEFAULT '',
  aliases TEXT DEFAULT '',
  source_materials TEXT DEFAULT '',
  confidence REAL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(graph_id, normalized));
CREATE INDEX IF NOT EXISTS idx_kg_nodes_graph ON kg_nodes(graph_id, name);
CREATE TABLE IF NOT EXISTS kg_edges(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  src_id INTEGER NOT NULL REFERENCES kg_nodes(id),
  dst_id INTEGER NOT NULL REFERENCES kg_nodes(id),
  relation TEXT NOT NULL DEFAULT 'prerequisite',
  evidence TEXT DEFAULT '',
  source_materials TEXT DEFAULT '',
  confidence REAL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(graph_id, src_id, dst_id, relation));
CREATE INDEX IF NOT EXISTS idx_kg_edges_graph ON kg_edges(graph_id, src_id);
CREATE INDEX IF NOT EXISTS idx_kg_edges_dst ON kg_edges(graph_id, dst_id);
-- 图谱体检：LLM 只产出结构化建议，校验后待人工确认，应用前保存快照
CREATE TABLE IF NOT EXISTS kg_audits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  status TEXT NOT NULL DEFAULT '待确认',
  model TEXT DEFAULT '',
  error TEXT DEFAULT '',
  suggestions TEXT DEFAULT '',
  rejected TEXT DEFAULT '',
  snapshot TEXT DEFAULT '',
  operation_id INTEGER,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  applied_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_audits_graph ON kg_audits(graph_id, id);
-- 分类重构：AI 把自由文本分类重映射为 2~3 层学科树，先预览后应用，应用后可回滚
CREATE TABLE IF NOT EXISTS kg_category_maps(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  status TEXT NOT NULL DEFAULT '待确认',
  model TEXT DEFAULT '',
  error TEXT DEFAULT '',
  mappings TEXT DEFAULT '',
  rejected TEXT DEFAULT '',
  snapshot TEXT DEFAULT '',
  operation_id INTEGER,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  applied_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_category_maps_graph
  ON kg_category_maps(graph_id, id);
-- 智能去重：AI 对疑似同义概念输出合并簇，校验后待人工确认，应用前保存快照
CREATE TABLE IF NOT EXISTS kg_dedup_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  status TEXT NOT NULL DEFAULT '待确认',
  model TEXT DEFAULT '',
  error TEXT DEFAULT '',
  groups TEXT DEFAULT '[]',
  suggestions TEXT DEFAULT '[]',
  rejected TEXT DEFAULT '[]',
  snapshot TEXT DEFAULT '',
  operation_id INTEGER,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  applied_at TEXT,
  plan TEXT DEFAULT '[]',
  progress TEXT DEFAULT '{}',
  graph_sig TEXT DEFAULT '',
  started_at TEXT,
  finished_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_dedup_runs_graph ON kg_dedup_runs(graph_id, id);
-- 去重候选组：逐组持久化判定状态，支持并发执行、进度展示与断点续跑
CREATE TABLE IF NOT EXISTS kg_dedup_groups(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES kg_dedup_runs(id),
  group_index INTEGER NOT NULL,
  fingerprint TEXT DEFAULT '',
  node_ids TEXT DEFAULT '[]',
  member_names TEXT DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'pending',
  clusters TEXT DEFAULT '[]',
  error TEXT DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  started_at TEXT,
  finished_at TEXT,
  UNIQUE(run_id, group_index));
CREATE INDEX IF NOT EXISTS idx_kg_dedup_groups_run ON kg_dedup_groups(run_id, status);
-- 无关性分析：AI 分批识别与学科无关的概念，确认后摘除（含关系），应用前保存快照
CREATE TABLE IF NOT EXISTS kg_relevance_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  status TEXT NOT NULL DEFAULT '待确认',
  model TEXT DEFAULT '',
  error TEXT DEFAULT '',
  suggestions TEXT DEFAULT '[]',
  rejected TEXT DEFAULT '[]',
  snapshot TEXT DEFAULT '',
  operation_id INTEGER,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  applied_at TEXT,
  plan TEXT DEFAULT '[]',
  progress TEXT DEFAULT '{}',
  graph_sig TEXT DEFAULT '',
  started_at TEXT,
  finished_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_relevance_runs_graph
  ON kg_relevance_runs(graph_id, id);
-- 成环修复：AI 针对前置关系成环给出反向/删除建议，逐条确认后应用，应用前保存快照
CREATE TABLE IF NOT EXISTS kg_cycle_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  status TEXT NOT NULL DEFAULT '待确认',
  model TEXT DEFAULT '',
  error TEXT DEFAULT '',
  suggestions TEXT DEFAULT '[]',
  rejected TEXT DEFAULT '[]',
  snapshot TEXT DEFAULT '',
  operation_id INTEGER,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  applied_at TEXT);
CREATE INDEX IF NOT EXISTS idx_kg_cycle_runs_graph
  ON kg_cycle_runs(graph_id, id);
-- 图谱协作：manage 可改名/删除/管理成员，edit 可加语料与改关系，use 可在自己的课程中引入
CREATE TABLE IF NOT EXISTS kg_members(
  graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  role TEXT NOT NULL DEFAULT 'use',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(graph_id, user_id));
CREATE INDEX IF NOT EXISTS idx_kg_members_user ON kg_members(user_id, graph_id);
-- 价目表：静态清单之外的覆盖值（目前由价目截图识别后确认写入），按模型 ID 全局生效
CREATE TABLE IF NOT EXISTS model_prices(
  model TEXT PRIMARY KEY,
  price_in REAL,
  price_out REAL,
  unit TEXT DEFAULT '元/百万 token',
  source TEXT DEFAULT '',
  updated_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS anki_node_deleted AFTER DELETE ON kg_nodes
BEGIN UPDATE anki_cards SET kg_node_id=NULL WHERE kg_node_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS anki_graph_deleted AFTER DELETE ON knowledge_graphs
BEGIN UPDATE anki_decks SET kg_graph_id=NULL WHERE kg_graph_id=OLD.id; END;
"""


def get_db():
    """Flask 请求上下文内的连接；同一请求复用，请求结束由 close_db 关闭。"""
    from flask import current_app, g
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config.get("DB_PATH", DB_PATH), timeout=10)
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(_=None):
    from flask import g
    db = g.pop("db", None)
    if db is not None:
        db.close()


def database_path():
    from flask import current_app, has_app_context
    return current_app.config.get("DB_PATH", DB_PATH) if has_app_context() else DB_PATH


def _migrate_bank_pdf_schema(con):
    """放宽旧 ZIP-only CHECK；同名父表、原 ID 与所有子表引用保持不变。"""
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='system_bank_papers'").fetchone()[0]
    compact = re.sub(r"\s+", "", sql).lower()
    if "check(source_type='zip')" not in compact and "check(question_count>0)" not in compact:
        return
    ddl = re.search(r"CREATE TABLE IF NOT EXISTS system_bank_papers\((.*?)\);", SCHEMA, re.S).group(1)
    old_cols = [row[1] for row in con.execute("PRAGMA table_info(system_bank_papers)")]
    known = set(re.findall(r"^\s+(\w+)\s+", ddl, re.M))
    if set(old_cols) - known:
        raise RuntimeError("系统题库包含未知字段，已保留原表；请先核对数据库迁移")
    con.execute("SAVEPOINT bank_pdf_schema")
    try:
        con.execute(f"CREATE TABLE system_bank_papers_pdf_migration({ddl})")
        columns = ",".join(f'"{name}"' for name in old_cols)
        con.execute(f"INSERT INTO system_bank_papers_pdf_migration({columns}) SELECT {columns} FROM system_bank_papers")
        con.execute("DROP TABLE system_bank_papers")
        con.execute("ALTER TABLE system_bank_papers_pdf_migration RENAME TO system_bank_papers")
        con.execute("CREATE INDEX idx_system_bank_tree ON system_bank_papers(subject,year,exam_type)")
        con.execute("RELEASE bank_pdf_schema")
    except BaseException:
        con.execute("ROLLBACK TO bank_pdf_schema")
        con.execute("RELEASE bank_pdf_schema")
        raise


def _backfill_exam_ai_marks(con):
    """给课程考试已有母题与小问补空 ai_marks 字段，保留其他 JSON 内容不变。"""
    for row in con.execute("SELECT id, scope_candidates FROM exams").fetchall():
        try:
            candidates = json.loads(row[1] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(candidates, list):
            continue
        changed = False

        def fill(item):
            nonlocal changed
            if not isinstance(item, dict):
                return
            if "ai_marks" not in item:
                item["ai_marks"] = []
                changed = True
            for part in item.get("subquestions") or []:
                fill(part)

        for candidate in candidates:
            fill(candidate)
        if changed:
            con.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
                        (json.dumps(candidates, ensure_ascii=False), row[0]))


def migrate_student_reviews_schema(db):
    """为作业错题复习记录增加可逆移出及掌握时间字段。"""
    columns = {row[1] for row in db.execute("PRAGMA table_info(student_question_reviews)")}
    if "status" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
    if "dismissed" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0")
    if "mastered_at" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN mastered_at TEXT DEFAULT NULL")


def _migrate_student_exam_review_status(con):
    """扩展校内考试错题状态约束，保留旧收录 ID、状态和外键关系。"""
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                      "AND name='student_exam_question_reviews'").fetchone()
    if not row or "mastered" in (row[0] or "").lower():
        return
    con.execute("SAVEPOINT student_exam_review_status")
    try:
        con.execute("""CREATE TABLE student_exam_question_reviews_migration(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
          publication_id INTEGER NOT NULL REFERENCES exam_publications(id) ON DELETE CASCADE,
          source_key TEXT NOT NULL,
          selected_parts TEXT NOT NULL DEFAULT '[]',
          status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
          revision INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(student_id,exam_id,source_key))""")
        con.execute("INSERT INTO student_exam_question_reviews_migration "
                    "SELECT id,student_id,exam_id,publication_id,source_key,selected_parts,status,revision,created_at,updated_at "
                    "FROM student_exam_question_reviews")
        for trigger in ("student_exam_review_exam_deleted", "student_exam_review_publication_deleted",
                        "student_exam_review_user_deleted"):
            con.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        con.execute("DROP TABLE student_exam_question_reviews")
        con.execute("ALTER TABLE student_exam_question_reviews_migration "
                    "RENAME TO student_exam_question_reviews")
        con.execute("CREATE INDEX idx_student_exam_review "
                    "ON student_exam_question_reviews(student_id,status)")
        con.execute("CREATE TRIGGER student_exam_review_exam_deleted AFTER DELETE ON exams "
                    "BEGIN DELETE FROM student_exam_question_reviews WHERE exam_id=OLD.id; END")
        con.execute("CREATE TRIGGER student_exam_review_publication_deleted AFTER DELETE ON exam_publications "
                    "BEGIN DELETE FROM student_exam_question_reviews WHERE publication_id=OLD.id; END")
        con.execute("CREATE TRIGGER student_exam_review_user_deleted AFTER DELETE ON users "
                    "BEGIN DELETE FROM student_exam_question_reviews WHERE student_id=OLD.id; END")
        con.execute("RELEASE student_exam_review_status")
    except BaseException:
        con.execute("ROLLBACK TO student_exam_review_status")
        con.execute("RELEASE student_exam_review_status")
        raise


def _migrate_anki_card_types(con):
    """扩展旧卡型 CHECK；保留原字段、ID、复习记录、索引和触发器。"""
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='anki_cards'").fetchone()
    if not row:
        return
    sql = row[0]
    pattern = r"CHECK\s*\(\s*card_type\s+IN\s*\(([^)]*)\)\s*\)"
    constraint = re.search(pattern, sql, re.I)
    if not constraint:  # 无该 CHECK 的旧表已经允许新卡型。
        return
    expected = re.findall(r"'([^']+)'", re.search(pattern, SCHEMA, re.I).group(1))
    existing = set(re.findall(r"'([^']+)'", constraint.group(1)))
    missing = [name for name in expected if name not in existing]
    if not missing:
        return
    # init_db 的专用连接默认关闭外键。不能在请求连接上 DROP 父表，
    # 否则 ON DELETE CASCADE 会清掉 student_anki_progress。
    if con.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("Anki 卡型迁移须使用关闭外键的初始化连接，以保留复习记录")
    sql = (sql[:constraint.end(1)] + "," + ",".join(f"'{name}'" for name in missing) +
           sql[constraint.end(1):])
    objects = con.execute("SELECT sql FROM sqlite_master WHERE tbl_name='anki_cards' "
                          "AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
    sequence = con.execute("SELECT seq FROM sqlite_sequence WHERE name='anki_cards'").fetchone()
    columns = ",".join('"' + r[1].replace('"', '""') + '"'
                       for r in con.execute("PRAGMA table_info(anki_cards)"))
    legacy_alter = con.execute("PRAGMA legacy_alter_table").fetchone()[0]
    con.execute("SAVEPOINT anki_card_types")
    try:
        # 外部触发器/视图在 DROP 与 RENAME 之间暂时引用原表名；保留这些
        # 引用，不让 SQLite 改写为临时表名或因暂时缺表而拒绝 RENAME。
        con.execute("PRAGMA legacy_alter_table=ON")
        con.execute("CREATE TABLE anki_cards_type_migration" + sql[sql.index("("):])
        con.execute(f"INSERT INTO anki_cards_type_migration({columns}) SELECT {columns} FROM anki_cards")
        con.execute("DROP TABLE anki_cards")
        con.execute("ALTER TABLE anki_cards_type_migration RENAME TO anki_cards")
        for obj in objects:
            con.execute(obj[0])
        if sequence:
            con.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='anki_cards'", (sequence[0],))
        con.execute("RELEASE anki_card_types")
    except BaseException:
        con.execute("ROLLBACK TO anki_card_types")
        con.execute("RELEASE anki_card_types")
        raise
    finally:
        con.execute(f"PRAGMA legacy_alter_table={legacy_alter}")


def _migrate_flashcard_schema(con):
    """旧版卡片只有 mastery；补齐 Anki 式状态字段并迁移既有进度。"""
    cols = {row[1] for row in con.execute("PRAGMA table_info(student_flashcards)")}
    if not cols:
        return
    for column, ddl in (("state", "TEXT NOT NULL DEFAULT 'new'"),
                        ("step", "INTEGER NOT NULL DEFAULT 0"),
                        ("interval_days", "REAL NOT NULL DEFAULT 0"),
                        ("ease", "REAL NOT NULL DEFAULT 2.5"),
                        ("due_at", "INTEGER DEFAULT NULL"),
                        ("suspended", "INTEGER NOT NULL DEFAULT 0")):
        if column not in cols:
            con.execute(f"ALTER TABLE student_flashcards ADD COLUMN {column} {ddl}")
    if "mastery" in cols:
        now = int(time.time())
        con.execute("UPDATE student_flashcards SET state=CASE mastery "
                    "WHEN 2 THEN 'review' WHEN 1 THEN 'learning' ELSE 'new' END "
                    "WHERE state='new'")
        con.execute("UPDATE student_flashcards SET interval_days=21 "
                    "WHERE state='review' AND interval_days=0")
        con.execute("UPDATE student_flashcards SET due_at=? "
                    "WHERE due_at IS NULL AND state='learning'", (now,))
        con.execute("UPDATE student_flashcards SET due_at=? "
                    "WHERE due_at IS NULL AND state='review'", (now + 21 * 86400,))


def _flashcard_content_hash(front_html, back_html, template="basic"):
    """与 utilities.flashcards.content_hash 保持一致的稳定内容指纹。"""
    text = re.sub(r"<[^>]+>", " ", f"{template} {front_html or ''} {back_html or ''}")
    import html as _html
    text = " ".join(_html.unescape(text).split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _migrate_flashcards_to_decks(con):
    """把旧 student_flashcards 搬入卡组/笔记/卡片/状态四表，只执行一次。

    旧表的 id 原样保留到 flashcards.id，使 student_flashcard_reviews.card_id
    的复习日志与统计不断线；旧表本身保留只读，便于回滚。
    """
    applied = con.execute(
        "SELECT 1 FROM flashcard_migrations WHERE name='legacy_v1'").fetchone()
    if applied:
        return
    legacy = con.execute("SELECT * FROM student_flashcards ORDER BY student_id, id").fetchall()
    deck_cache = {}
    for row in legacy:
        student_id = row["student_id"]
        subject = (row["subject"] or "").strip()
        key = (student_id, subject)
        deck_id = deck_cache.get(key)
        if not deck_id:
            name = subject or "我的导入"
            found = con.execute(
                "SELECT id FROM flashcard_decks WHERE scope='personal' AND owner_id=? AND name=?",
                (student_id, name)).fetchone()
            if found:
                deck_id = found["id"]
            else:
                cur = con.execute(
                    "INSERT INTO flashcard_decks(scope,owner_id,name,description,subject,stage,status) "
                    "VALUES('personal',?,?,'',?,'','published')",
                    (student_id, name, subject))
                deck_id = cur.lastrowid
            deck_cache[key] = deck_id
        if con.execute("SELECT 1 FROM flashcards WHERE id=?", (row["id"],)).fetchone():
            continue
        note = con.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
            "VALUES(?,?,?,?,'import')",
            (deck_id, row["front_html"], row["back_html"], row["tags"] or ""))
        con.execute(
            "INSERT INTO flashcards(id,note_id,deck_id,template,front_html,back_html,"
            "content_hash,uid,position) VALUES(?,?,?,'basic',?,?,?,?,?)",
            (row["id"], note.lastrowid, deck_id, row["front_html"], row["back_html"],
             _flashcard_content_hash(row["front_html"], row["back_html"]),
             f"legacy-{row['id']}", row["id"]))
        con.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,step,interval_days,"
            "ease,due_at,reps,lapses,suspended,last_reviewed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (student_id, row["id"], row["state"] or "new", row["step"] or 0,
             row["interval_days"] or 0, row["ease"] or 2.5, row["due_at"],
             row["reps"] or 0, row["lapses"] or 0, row["suspended"] or 0,
             row["last_reviewed_at"]))
    con.execute("INSERT INTO flashcard_migrations(name) VALUES('legacy_v1')")


def _migrate_card_library_columns(con):
    """Add the shared catalog metadata/source keys without changing existing cards."""
    additions = {
        "flashcard_decks": (
            ("created_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
            ("grade_term", "TEXT NOT NULL DEFAULT ''"),
            ("chapter_path", "TEXT NOT NULL DEFAULT ''"),
            ("kg_graph_id", "INTEGER REFERENCES knowledge_graphs(id) ON DELETE SET NULL"),
            ("ai_provider", "TEXT NOT NULL DEFAULT 'manual'"),
            ("ai_model", "TEXT NOT NULL DEFAULT ''"),
            ("source_anki_deck_id", "INTEGER DEFAULT NULL"),
            ("source_anki_snapshot_hash", "TEXT NOT NULL DEFAULT ''"),
        ),
        "flashcards": (
            ("card_type", "TEXT NOT NULL DEFAULT 'basic'"),
            ("chapter_path", "TEXT NOT NULL DEFAULT ''"),
            ("keywords_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("easy_mistake_tip", "TEXT NOT NULL DEFAULT ''"),
            ("kg_node_id", "INTEGER REFERENCES kg_nodes(id) ON DELETE SET NULL"),
            ("ai_provider", "TEXT NOT NULL DEFAULT 'manual'"),
            ("ai_model", "TEXT NOT NULL DEFAULT ''"),
            ("normalized_front_hash", "TEXT NOT NULL DEFAULT ''"),
            ("normalized_front_text", "TEXT NOT NULL DEFAULT ''"),
            ("source_anki_card_id", "INTEGER DEFAULT NULL"),
            ("source_anki_snapshot_hash", "TEXT NOT NULL DEFAULT ''"),
        ),
    }
    for table, columns in additions.items():
        existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                existing.add(name)
    con.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flashcard_decks_anki_source "
        "ON flashcard_decks(source_anki_deck_id) WHERE source_anki_deck_id IS NOT NULL")
    con.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flashcards_anki_source "
        "ON flashcards(source_anki_card_id) WHERE source_anki_card_id IS NOT NULL")


def init_db(upload_migrator=None, default_prompts=(), default_passwords=(), recover_interrupted=False):
    """建表 + 轻量迁移。

    upload_migrator: 附件目录迁移由调用方注入，避免 db 层依赖上传目录布局。
    default_prompts: 系统内置提示词 (kind, name, content)，同样由调用方提供。
    default_passwords: 兼容旧调用保留；系统初始密码不再自动标记为必须修改。
    """
    # 旧版（无账号体系）数据库与本版不兼容，备份后重建；旧库当时仅有测试数据
    path = database_path()
    con = sqlite3.connect(path)
    # WAL 允许读写并发（长批改占线程时页面仍可访问），busy_timeout 避免瞬时锁直接报错
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=5000")
    cols = {r[1] for r in con.execute("PRAGMA table_info(homeworks)")}
    if "token" in cols:
        con.close()
        os.replace(path, path + ".v1.bak")
        con = sqlite3.connect(path)
    # 课程下的「作业」更名为「作业」：一次作业即一讲，旧数据直接改名沿用
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "homeworks" in tables and "lectures" not in tables:
        con.execute("ALTER TABLE homeworks RENAME TO lectures")
    if "submissions" in tables:
        scols_now = {r[1] for r in con.execute("PRAGMA table_info(submissions)")}
        if "homework_id" in scols_now and "lecture_id" not in scols_now:
            con.execute("ALTER TABLE submissions RENAME COLUMN homework_id TO lecture_id")
    con.executescript(SCHEMA)
    _migrate_anki_card_types(con)
    _migrate_card_library_columns(con)
    migrate_student_reviews_schema(con)
    _migrate_student_exam_review_status(con)
    _migrate_flashcard_schema(con)
    _migrate_flashcards_to_decks(con)
    # 作业批阅的 AI 厂商/模型标记：JSON 列表，允许多个模型先后批阅同一份作业。
    sub_cols = {r[1] for r in con.execute("PRAGMA table_info(submissions)")}
    if "ai_marks" not in sub_cols:
        con.execute("ALTER TABLE submissions ADD COLUMN ai_marks TEXT NOT NULL DEFAULT '[]'")
    _migrate_bank_pdf_schema(con)
    publication_cols = {r[1] for r in con.execute("PRAGMA table_info(exam_publications)")}
    if "questions_json" not in publication_cols:
        # 不用教师当前草稿补旧快照，以免泄露未发布题目 / 答案。
        con.execute("ALTER TABLE exam_publications ADD COLUMN questions_json TEXT NOT NULL DEFAULT '[]'")
    review_cols = {r[1] for r in con.execute("PRAGMA table_info(student_bank_question_reviews)")}
    if "selected_parts" not in review_cols:
        con.execute("ALTER TABLE student_bank_question_reviews ADD COLUMN selected_parts TEXT NOT NULL DEFAULT '[]'")
    if "revision" not in review_cols:
        con.execute("ALTER TABLE student_bank_question_reviews ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
    # 旧收录没有小问粒度，继续解释为整道母题；不重置已有复习状态。
    from utilities.student_bank import DEFAULT_SIMILARITY_POLICY, SIMILARITY_SETTING
    con.execute("INSERT OR IGNORE INTO settings(teacher_id,key,value) VALUES(0,?,?)",
                (SIMILARITY_SETTING, json.dumps(DEFAULT_SIMILARITY_POLICY, ensure_ascii=False)))
    # 系统题库可编辑后，原始导入摘要与当前版本分开；旧索引与学生收录不重建。
    bank_cols = {r[1] for r in con.execute("PRAGMA table_info(system_bank_papers)")}
    if "source_content_hash" not in bank_cols:
        con.execute("ALTER TABLE system_bank_papers ADD COLUMN source_content_hash TEXT NOT NULL DEFAULT ''")
    con.execute("UPDATE system_bank_papers SET source_content_hash=content_hash WHERE source_content_hash='' AND source_type='zip'")
    for column, ddl in (("workflow_status", "TEXT NOT NULL DEFAULT 'ready'"),
                        ("workflow_token", "TEXT NOT NULL DEFAULT ''"),
                        ("workflow_error", "TEXT NOT NULL DEFAULT ''"),
                        ("workflow_operation_id", "INTEGER NOT NULL DEFAULT 0"),
                        ("workflow_selected", "TEXT NOT NULL DEFAULT '[]'"),
                        ("generation_started", "INTEGER NOT NULL DEFAULT 0"),
                        ("pdf_pages", "INTEGER NOT NULL DEFAULT 0")):
        if column not in {row[1] for row in con.execute("PRAGMA table_info(system_bank_papers)")}:
            con.execute(f"ALTER TABLE system_bank_papers ADD COLUMN {column} {ddl}")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_system_bank_source_hash "
                "ON system_bank_papers(source_content_hash) WHERE source_content_hash<>''")
    for table in ("system_bank_papers", "system_bank_questions"):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if "updated_at" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        # AI 厂商/模型校验标记：JSON 列表，允许多个模型同时标记同一份试卷或母题。
        if "ai_marks" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN ai_marks TEXT NOT NULL DEFAULT '[]'")
        con.execute(f"UPDATE {table} SET updated_at=created_at WHERE updated_at=''")
    # 轻量迁移：AI 调试日志只保存原始载荷索引，历史记录不回填虚假载荷。
    operation_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_operations)")}
    for col in ("result_json", "debug_error"):
        if col not in operation_cols:
            con.execute(f"ALTER TABLE ai_operations ADD COLUMN {col} TEXT DEFAULT ''")
    usage_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_usage_events)")}
    for col, ddl in (
            ("request_kind", "TEXT DEFAULT ''"), ("stage", "TEXT DEFAULT ''"),
            ("call_index", "INTEGER"), ("http_status", "INTEGER"),
            ("request_path", "TEXT DEFAULT ''"), ("response_path", "TEXT DEFAULT ''"),
            ("request_size", "INTEGER"), ("response_size", "INTEGER"),
            ("request_sha256", "TEXT DEFAULT ''"), ("response_sha256", "TEXT DEFAULT ''"),
            ("debug_json", "TEXT DEFAULT ''"), ("debug_error", "TEXT DEFAULT ''")):
        if col not in usage_cols:
            con.execute(f"ALTER TABLE ai_usage_events ADD COLUMN {col} {ddl}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_call "
                "ON ai_usage_events(operation_id,call_index,attempt)")
    # 轻量迁移：考试分数明确区分待录入、缺考与已录入。
    # 历史分数/评语保留原有即时可见性；空行与无记录均为待录入，不推断缺考。
    exam_score_cols = {r[1] for r in con.execute("PRAGMA table_info(exam_scores)")}
    if "status" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
        con.execute(
            "UPDATE exam_scores SET status=CASE "
            "WHEN TRIM(COALESCE(score,''))<>'' OR TRIM(COALESCE(comment,''))<>'' "
            "THEN 'recorded' ELSE 'pending' END")
    # 轻量迁移：学生答卷上传与 AI 批改
    if "answer_sheet" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN answer_sheet TEXT DEFAULT ''")
    if "grading_report" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN grading_report TEXT DEFAULT ''")
    if "grading_status" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN grading_status TEXT DEFAULT ''")
    # 轻量迁移：考试题目 scope 结构里的题号映射（source_no → key），用于小分表导入
    exam_cols = {r[1] for r in con.execute("PRAGMA table_info(exams)")}
    if "source_no_map" not in exam_cols:
        con.execute("ALTER TABLE exams ADD COLUMN source_no_map TEXT DEFAULT ''")
    # 轻量迁移：考试级逐题小分（小分表导入后写入，JSON：{"total":134, "per":{"1":1, "2":1, ...}}）
    if "per_question_scores" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN per_question_scores TEXT DEFAULT ''")
    # 轻量迁移：小分表文件名，记录这次导入的来源，方便追溯
    if "scorecard_file" not in exam_score_cols:
        con.execute("ALTER TABLE exam_scores ADD COLUMN scorecard_file TEXT DEFAULT ''")
    # 轻量迁移：早期版本没有 page_no 列
    qcols = {r[1] for r in con.execute("PRAGMA table_info(questions)")}
    if "page_no" not in qcols:
        con.execute("ALTER TABLE questions ADD COLUMN page_no INTEGER DEFAULT 1")
    # 轻量迁移：接入逐题 AI 批改后新增的字段
    for col, ddl in (("max_score", "REAL DEFAULT 0"),
                     ("verdict", "TEXT DEFAULT ''"),
                     ("ai_comment", "TEXT DEFAULT ''"),
                     ("confidence", "REAL DEFAULT NULL"),
                     ("reviewed", "INTEGER DEFAULT 0"),
                     # 人工复核：计算类答案落在合理误差内视为可接受
                     ("calc_in_range", "INTEGER NOT NULL DEFAULT 0")):
        if col not in qcols:
            con.execute(f"ALTER TABLE questions ADD COLUMN {col} {ddl}")
    # 轻量迁移：逐题图片锚点（学生答案页/标准答案页 + 可选裁剪区域）
    for col, ddl in (("answer_page", "INTEGER DEFAULT 0"),
                     ("page_match", "TEXT DEFAULT ''"),
                     ("student_box", "TEXT DEFAULT ''"),
                     ("answer_box", "TEXT DEFAULT ''")):
        if col not in qcols:
            con.execute(f"ALTER TABLE questions ADD COLUMN {col} {ddl}")
    scols = {r[1] for r in con.execute("PRAGMA table_info(submissions)")}
    if "ai_summary" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN ai_summary TEXT DEFAULT ''")
    # 轻量迁移：批改报告（Markdown）与发布状态
    if "report_md" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN report_md TEXT DEFAULT ''")
    if "report_detail" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN report_detail TEXT DEFAULT ''")
    if "report_published" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN report_published INTEGER DEFAULT 0")
    if "review_skipped" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN review_skipped INTEGER DEFAULT 0")
    if "prior_attempts" not in scols:
        con.execute("ALTER TABLE submissions ADD COLUMN prior_attempts INTEGER NOT NULL DEFAULT 0")
    # 轻量迁移：作业新增「学生版」讲义 PDF，与「教师版」标准答案并存
    lcols = {r[1] for r in con.execute("PRAGMA table_info(lectures)")}
    if "student_pdf" not in lcols:
        con.execute("ALTER TABLE lectures ADD COLUMN student_pdf TEXT DEFAULT ''")
    # 轻量迁移：作业范围（AI 识别的题目清单 + 老师勾选的批阅范围）
    for col in ("scope_candidates", "scope_selected", "tags_generated_scope"):
        if col not in lcols:
            con.execute(f"ALTER TABLE lectures ADD COLUMN {col} TEXT DEFAULT ''")
    # 轻量迁移：教师版 PDF 只发送指定页码（逗号分隔的 1 起页码）
    if "answer_pages" not in lcols:
        con.execute("ALTER TABLE lectures ADD COLUMN answer_pages TEXT DEFAULT ''")
    # 轻量迁移：本讲化学计算题的合理误差百分比（0 表示沿用课程默认或系统默认 2%）
    if "calc_tolerance" not in lcols:
        con.execute("ALTER TABLE lectures ADD COLUMN calc_tolerance REAL DEFAULT 0")
    # 轻量迁移：作业级别的整体统计 summary（每题 AI 评语汇总 + 整体 summary）
    for col in ("summary_md", "summary_at"):
        if col not in lcols:
            con.execute(f"ALTER TABLE lectures ADD COLUMN {col} TEXT DEFAULT ''")
    # 轻量迁移：课程级提示词配置（0 表示使用系统内置默认提示词）
    ccols = {r[1] for r in con.execute("PRAGMA table_info(courses)")}
    for col in ("grade_prompt_id", "report_prompt_id",
                "tag_horizontal_prompt_id", "tag_vertical_prompt_id"):
        if col not in ccols:
            con.execute(f"ALTER TABLE courses ADD COLUMN {col} INTEGER DEFAULT 0")
    # 轻量迁移：课程默认的化学计算题合理误差百分比（0 表示使用系统默认 2%）
    if "calc_tolerance" not in ccols:
        con.execute("ALTER TABLE courses ADD COLUMN calc_tolerance REAL DEFAULT 0")
    # 轻量迁移：课程必须指定学科，默认为物理（向后兼容）
    if "subject" not in ccols:
        con.execute("ALTER TABLE courses ADD COLUMN subject TEXT NOT NULL DEFAULT '物理'")
    # 轻量迁移：考试包工作台的隐藏课程（0 表示普通课程）
    if "workspace_owner_id" not in ccols:
        con.execute("ALTER TABLE courses ADD COLUMN workspace_owner_id INTEGER NOT NULL DEFAULT 0")
    # 轻量迁移：薄弱点记录「状态设定时所在的作业」，用于区分同一讲重批与后续新作业
    wcols = {r[1] for r in con.execute("PRAGMA table_info(student_weak_points)")}
    if wcols and "status_lecture_id" not in wcols:
        con.execute("ALTER TABLE student_weak_points "
                    "ADD COLUMN status_lecture_id INTEGER DEFAULT 0")
        con.execute(
            "UPDATE student_weak_points SET status_lecture_id=COALESCE("
            "(SELECT lecture_id FROM submissions WHERE id=source_submission_id), 0)")
    # 轻量迁移：连续全对次数，用于「薄弱 -> 已复习」自动收敛
    wcols = {r[1] for r in con.execute("PRAGMA table_info(student_weak_points)")}
    if wcols and "right_streak" not in wcols:
        con.execute("ALTER TABLE student_weak_points "
                    "ADD COLUMN right_streak INTEGER DEFAULT 0")
    # 轻量迁移：提示词类型从「批改/报告」扩展到知识点分析，移除旧 CHECK 约束
    prompt_sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='prompts'").fetchone()
    if prompt_sql and "CHECK(kind" in (prompt_sql[0] or ""):
        con.executescript("""
            ALTER TABLE prompts RENAME TO prompts_old;
            CREATE TABLE prompts(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              teacher_id INTEGER NOT NULL DEFAULT 0,
              kind TEXT NOT NULL,
              name TEXT NOT NULL,
              content TEXT DEFAULT '',
              is_default INTEGER DEFAULT 0,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
            INSERT INTO prompts(id,teacher_id,kind,name,content,is_default,
                                created_at,updated_at)
              SELECT id,teacher_id,kind,name,content,is_default,
                     created_at,updated_at FROM prompts_old;
            DROP TABLE prompts_old;
        """)
    # 系统内置提示词：全局可用、不可删除，代码升级时内容随之更新
    for kind, name, content in default_prompts:
        row = con.execute("SELECT id FROM prompts WHERE is_default=1 AND kind=?",
                          (kind,)).fetchone()
        if row:
            con.execute("UPDATE prompts SET name=?, content=?, updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=?", (name, content, row[0]))
        else:
            con.execute("INSERT INTO prompts(teacher_id,kind,name,content,is_default) "
                        "VALUES(0,?,?,?,1)", (kind, name, content))
    # 轻量迁移：保留临时密码强制修改标记；系统初始密码本身不触发该标记。
    ucols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
    if "must_change_password" not in ucols:
        con.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER DEFAULT 0")
    # 轻量迁移：学籍号（与登录用户名分离）与末次登录时间
    if "student_no" not in ucols:
        con.execute("ALTER TABLE users ADD COLUMN student_no TEXT DEFAULT ''")
    if "last_login_at" not in ucols:
        con.execute("ALTER TABLE users ADD COLUMN last_login_at TEXT DEFAULT ''")
    # 轻量迁移：账号启用状态（停用后不能登录，也不会被加入新课程）
    if "active" not in ucols:
        con.execute("ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
    # 课程可多名老师共同管理：把每门课的原创建者补进 course_teachers
    con.execute("INSERT OR IGNORE INTO course_teachers(course_id, teacher_id) "
                "SELECT id, teacher_id FROM courses")
    # 轻量迁移：旧的单条 AI 配置导入多 Key 列表，页面改为在 ai_api_keys 中管理
    legacy = con.execute(
        "SELECT teacher_id, "
        "MAX(CASE WHEN key='ai_api_url' THEN value END), "
        "MAX(CASE WHEN key='ai_api_key' THEN value END) "
        "FROM settings WHERE key IN ('ai_api_url','ai_api_key') GROUP BY teacher_id").fetchall()
    for teacher_id, base_url, api_key in legacy:
        has_key = con.execute("SELECT 1 FROM ai_api_keys WHERE teacher_id=? LIMIT 1",
                              (teacher_id,)).fetchone()
        if not has_key and (api_key or "").strip():
            model_row = con.execute(
                "SELECT value FROM settings WHERE teacher_id=? AND key='ai_model'",
                (teacher_id,)).fetchone()
            con.execute(
                "INSERT INTO ai_api_keys(teacher_id,name,base_url,api_key,model,is_active) "
                "VALUES(?,?,?,?,?,1)",
                (teacher_id, "默认配置", base_url or "", api_key,
                 model_row[0] if model_row else ""))
    # 轻量迁移：多 Key 增加每组独立的模型字段
    key_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_api_keys)")}
    if "model" not in key_cols:
        con.execute("ALTER TABLE ai_api_keys ADD COLUMN model TEXT DEFAULT ''")
    # 知识图谱建图断点续建与逐请求进度
    operation_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_operations)")}
    if "material_id" not in operation_cols:
        con.execute("ALTER TABLE ai_operations ADD COLUMN material_id INTEGER")
    if "resource_key" not in operation_cols:
        con.execute("ALTER TABLE ai_operations ADD COLUMN resource_key TEXT DEFAULT ''")
    event_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_usage_events)")}
    if "chunk_id" not in event_cols:
        con.execute("ALTER TABLE ai_usage_events ADD COLUMN chunk_id INTEGER")
    material_cols = {r[1] for r in con.execute("PRAGMA table_info(kg_materials)")}
    for col in ("started_at", "finished_at"):
        if col not in material_cols:
            con.execute(f"ALTER TABLE kg_materials ADD COLUMN {col} TEXT")
    # 轻量迁移：资料归档后源文件移出备份目录，仅保留建图历史
    if "archived_at" not in material_cols:
        con.execute("ALTER TABLE kg_materials ADD COLUMN archived_at TEXT DEFAULT ''")
    chunk_cols = {r[1] for r in con.execute("PRAGMA table_info(kg_chunks)")}
    for col, ddl in (("status", "TEXT NOT NULL DEFAULT 'pending'"),
                     ("error", "TEXT DEFAULT ''"),
                     ("extraction_json", "TEXT DEFAULT ''"),
                     ("started_at", "TEXT"), ("finished_at", "TEXT")):
        if col not in chunk_cols:
            con.execute(f"ALTER TABLE kg_chunks ADD COLUMN {col} {ddl}")
    # 图谱体检操作的 token 归属：记录体检调用的 ai_operations
    audit_cols = {r[1] for r in con.execute("PRAGMA table_info(kg_audits)")}
    if "operation_id" not in audit_cols:
        con.execute("ALTER TABLE kg_audits ADD COLUMN operation_id INTEGER")
    # 智能去重：进度透明与断点续跑所需的运行态字段（旧库幂等补列）
    dedup_cols = {r[1] for r in con.execute("PRAGMA table_info(kg_dedup_runs)")}
    for col, ddl in (("plan", "TEXT DEFAULT '[]'"), ("progress", "TEXT DEFAULT '{}'"),
                     ("graph_sig", "TEXT DEFAULT ''"), ("started_at", "TEXT"),
                     ("finished_at", "TEXT")):
        if col not in dedup_cols:
            con.execute(f"ALTER TABLE kg_dedup_runs ADD COLUMN {col} {ddl}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_operations_material "
                "ON ai_operations(material_id, id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_chunk "
                "ON ai_usage_events(chunk_id, id)")
    # 轻量迁移：AI 任务进度日志和元数据
    operation_cols = {r[1] for r in con.execute("PRAGMA table_info(ai_operations)")}
    for col, ddl in (("progress_log", "TEXT DEFAULT ''"),
                     ("metadata_json", "TEXT DEFAULT ''"),
                     ("exam_id", "INTEGER")):
        if col not in operation_cols:
            con.execute(f"ALTER TABLE ai_operations ADD COLUMN {col} {ddl}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_operations_exam "
                "ON ai_operations(exam_id)")
    # ETA 预估历史表：记录成功完成的任务执行时间，用于预估类似任务
    con.execute("""
        CREATE TABLE IF NOT EXISTS ai_task_eta(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          operation_type TEXT NOT NULL,
          subject TEXT DEFAULT '',
          model TEXT DEFAULT '',
          pdf_pages INTEGER DEFAULT 0,
          question_count INTEGER DEFAULT 0,
          duration_seconds REAL NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP)
    """)
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_task_eta_lookup "
                "ON ai_task_eta(operation_type, subject, model)")
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        con.execute("INSERT INTO users(username,password_hash,display_name,role,must_change_password) "
                    "VALUES(?,?,?,?,0)",
                    ("admin", generate_password_hash("admin123"), "系统管理员", "admin"))
    # 附件目录结构：把旧版平铺文件迁入 course_<id>/lecture_<id>[/student_<id>]/
    if upload_migrator is not None:
        try:
            upload_migrator(con)
        except OSError:
            _log.exception("附件目录迁移失败，旧路径仍可用")
    if recover_interrupted:
        # 题库始终停在人工步骤，重启不得自动再次收费或越过核对点。
        con.execute("UPDATE system_bank_papers SET workflow_status=CASE "
                    "WHEN workflow_status IN ('parse_queued','parsing') THEN 'parse_failed' ELSE 'generation_failed' END,"
                    "workflow_error='服务重启，题库任务已中断；已保存内容保留，请手动重试',workflow_token='' "
                    "WHERE workflow_status IN ('parse_queued','parsing','generation_queued','generating')")
        # 上次进程退出时未完成的操作标记失败；知识图谱随后由启动恢复自动续建
        con.execute("UPDATE ai_operations SET status='failed', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type='kg_build'",
                    ("服务重启，知识图谱建图已中断，已自动重新排队，将从未完成块续建",))
        con.execute("UPDATE ai_operations SET status='failed', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type='kg_dedup'",
                    ("服务重启，智能去重已中断，可点击「继续去重」从未完成的候选组续跑",))
        con.execute("UPDATE ai_operations SET status='failed', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type='kg_relevance'",
                    ("服务重启，无关性分析已中断，可点击「继续分析」从未完成的批次续跑",))
        con.execute("UPDATE ai_operations SET status='failed', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type='kg_cycle'",
                    ("服务重启，成环分析已中断，可重新点击「让 AI 分析成环并给建议」",))
        # 考试识别和分析任务：标记中断但保留 exam_id，启动时由 start_exam_recovery 自动恢复
        con.execute("UPDATE ai_operations SET status='interrupted', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type IN ('exam_scope','exam_analysis')",
                    ("服务重启，考试任务已中断，正在自动恢复",))
        con.execute("UPDATE ai_operations SET status='failed', error=?, "
                    "finished_at=datetime('now','+8 hours') WHERE status IN ('queued','running') "
                    "AND operation_type NOT IN ('kg_build','kg_dedup','kg_relevance','kg_cycle','exam_scope','exam_analysis')",
                    ("服务重启，后台 AI 任务已中断，请重新提交",))
        # 智能出题的草稿包不会自动恢复，重启后标记失败并提示重新发起，避免一直停在「出题中」。
        con.execute("UPDATE exams SET parse_status='failed', "
                    "parse_error='服务重启，出题任务已中断，请重新发起智能出题' "
                    "WHERE parse_status='generating'")
        # 去重逐组状态落库：重启后正在进行/排队中的运行标记为「已中断」，
        # 失败/进行中的候选组回到待处理，已完成组保留结果供断点续跑。
        con.execute("UPDATE kg_dedup_groups SET status='pending', finished_at=NULL "
                    "WHERE status='running'")
        con.execute("UPDATE kg_dedup_runs SET status='已中断', finished_at=datetime('now','+8 hours') "
                    "WHERE status='进行中'")
        con.execute("UPDATE kg_relevance_runs SET status='已中断', finished_at=datetime('now','+8 hours') "
                    "WHERE status='进行中'")
    # 轻量迁移：考试独立的试卷/答案 OCR 链路，支持一体/分开两种上传模式
    ecols = {r[1] for r in con.execute("PRAGMA table_info(exams)")}
    if "exam_pdf" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN exam_pdf TEXT DEFAULT ''")
    if "answer_pdf" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN answer_pdf TEXT DEFAULT ''")
    if "scope_candidates" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN scope_candidates TEXT DEFAULT ''")
    if "scope_selected" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN scope_selected TEXT DEFAULT ''")
    if "parse_status" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN parse_status TEXT DEFAULT ''")
    if "parse_error" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN parse_error TEXT DEFAULT ''")
    # 外部试卷 AI 履历只作来源快照，不写入本地用量表或恢复后台任务。
    if "ai_history" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN ai_history TEXT NOT NULL DEFAULT ''")
    # 智能出题生成的整卷 Markdown，用于草稿包预览与下载。
    if "paper_markdown" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN paper_markdown TEXT NOT NULL DEFAULT ''")
    # 整卷 AI 校验标记；题目与子问的标记保存在 scope_candidates JSON 内。
    # 仅在首次加列时回填，避免每次启动都解析全部试卷 JSON。
    if "ai_marks" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN ai_marks TEXT NOT NULL DEFAULT '[]'")
        _backfill_exam_ai_marks(con)
    # 历史字段：保留列以兼容旧库；学生可见的题目快照已不再依赖该开关。
    if "student_self_select" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN student_self_select INTEGER NOT NULL DEFAULT 0")
    # 工作台草稿是否已推送：传输到课程或发布到系统题库后归入「已推送」。
    if "pushed_at" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN pushed_at TEXT NOT NULL DEFAULT ''")
    if "pushed_kind" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN pushed_kind TEXT NOT NULL DEFAULT ''")
    # Workbench is deliberately staged: deconstruct -> teacher confirms -> enrich -> publish.
    if "workspace_stage" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN workspace_stage TEXT NOT NULL DEFAULT 'legacy'")
    if "workspace_mode" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN workspace_mode TEXT NOT NULL DEFAULT ''")
    if "structure_confirmed_signature" not in ecols:
        con.execute("ALTER TABLE exams ADD COLUMN structure_confirmed_signature TEXT NOT NULL DEFAULT ''")
    con.execute("""
            UPDATE ai_usage_events SET status='error',
              error=CASE WHEN EXISTS(
                SELECT 1 FROM ai_operations o WHERE o.id=ai_usage_events.operation_id
                  AND o.operation_type='kg_build')
                THEN '服务重启，知识图谱建图请求已中断'
                ELSE '服务重启，本次 AI 请求已中断' END,
              latency_ms=MAX(0, CAST(ROUND(
                (julianday(CURRENT_TIMESTAMP)-julianday(created_at))*86400000) AS INTEGER))
            WHERE status='running'""")
    # --- tag 同步链路 ---
    # tags 主表：所有唯一标签文本，ref_count 记录被多少个题目引用
    con.execute("""CREATE TABLE IF NOT EXISTS tags(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      tag TEXT NOT NULL UNIQUE,
      category TEXT NOT NULL DEFAULT '',
      ref_count INTEGER NOT NULL DEFAULT 0,
      graph_node_id INTEGER DEFAULT 0,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_tags_refcount
                  ON tags(ref_count DESC)""")
    # Explicit aliases are lookup aids, never independent canonical tags/references.
    con.execute("""CREATE TABLE IF NOT EXISTS tag_aliases(
      alias TEXT NOT NULL,
      tag_id INTEGER NOT NULL,
      category TEXT NOT NULL DEFAULT '',
      subject TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(alias,tag_id,category,subject))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_tag_alias_lookup ON tag_aliases(alias,category,subject)")
    # tag_cooccurrence：所有来源（题库+课程考试）的标签共现对，用于 Lift/PMI 效应与出题推荐
    con.execute("""CREATE TABLE IF NOT EXISTS tag_cooccurrence(
      tag_a TEXT NOT NULL,
      tag_b TEXT NOT NULL,
      co_count INTEGER NOT NULL DEFAULT 0,
      tag_a_freq INTEGER NOT NULL DEFAULT 0,
      tag_b_freq INTEGER NOT NULL DEFAULT 0,
      source_count INTEGER NOT NULL DEFAULT 0,
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(tag_a, tag_b))""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_tag_cooccurrence_a
                  ON tag_cooccurrence(tag_a, co_count DESC)""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_tag_cooccurrence_b
                  ON tag_cooccurrence(tag_b, co_count DESC)""")
    # question_tags 扩展：支持 exam_id 来源 + tag_id 外键
    qt_cols = {r[1] for r in con.execute("PRAGMA table_info(question_tags)")}
    if "exam_id" not in qt_cols:
        con.execute("ALTER TABLE question_tags ADD COLUMN exam_id INTEGER DEFAULT 0")
        con.execute("CREATE INDEX IF NOT EXISTS idx_question_tags_exam ON question_tags(exam_id) WHERE exam_id<>0")
    if "tag_id" not in qt_cols:
        con.execute("ALTER TABLE question_tags ADD COLUMN tag_id INTEGER DEFAULT 0")
        con.execute("CREATE INDEX IF NOT EXISTS idx_question_tags_tag_id ON question_tags(tag_id) WHERE tag_id>0")
    # system_bank_question_tags 扩展：加 tag_id
    try:
        sbt_cols = {r[1] for r in con.execute("PRAGMA table_info(system_bank_question_tags)")}
        if "tag_id" not in sbt_cols:
            con.execute("ALTER TABLE system_bank_question_tags ADD COLUMN tag_id INTEGER DEFAULT 0")
            con.execute("CREATE INDEX IF NOT EXISTS idx_system_bank_tags_tag_id ON system_bank_question_tags(tag_id) WHERE tag_id>0")
    except sqlite3.OperationalError:
        pass  # 老库可能没这张表，忽略
    con.commit()
    con.close()
    try:
        os.chmod(path, 0o600)  # 数据库含账号哈希与 API Key，仅当前用户可读写
    except OSError:
        pass
