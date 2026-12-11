"""Forward-only additive migrations for assessment and grading tables."""

import json


def add_exam_scoring_columns(db):
    score_columns = {row[1] for row in db.execute("PRAGMA table_info(exam_scores)")}
    if "status" not in score_columns:
        db.execute("ALTER TABLE exam_scores ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
        db.execute(
            "UPDATE exam_scores SET status=CASE "
            "WHEN TRIM(COALESCE(score,''))<>'' OR TRIM(COALESCE(comment,''))<>'' "
            "THEN 'recorded' ELSE 'pending' END")
        score_columns.add("status")
    for column, ddl in (
            ("answer_sheet", "TEXT DEFAULT ''"),
            ("grading_report", "TEXT DEFAULT ''"),
            ("grading_status", "TEXT DEFAULT ''"),
            ("per_question_scores", "TEXT DEFAULT ''"),
            ("scorecard_file", "TEXT DEFAULT ''")):
        if column not in score_columns:
            db.execute(f"ALTER TABLE exam_scores ADD COLUMN {column} {ddl}")
            score_columns.add(column)


def add_question_scoring_columns(db):
    exam_columns = {row[1] for row in db.execute("PRAGMA table_info(exams)")}
    if "source_no_map" not in exam_columns:
        db.execute("ALTER TABLE exams ADD COLUMN source_no_map TEXT DEFAULT ''")

    question_columns = {row[1] for row in db.execute("PRAGMA table_info(questions)")}
    for column, ddl in (
            ("page_no", "INTEGER DEFAULT 1"),
            ("max_score", "REAL DEFAULT 0"),
            ("verdict", "TEXT DEFAULT ''"),
            ("ai_comment", "TEXT DEFAULT ''"),
            ("confidence", "REAL DEFAULT NULL"),
            ("reviewed", "INTEGER DEFAULT 0"),
            ("calc_in_range", "INTEGER NOT NULL DEFAULT 0"),
            ("answer_page", "INTEGER DEFAULT 0"),
            ("page_match", "TEXT DEFAULT ''"),
            ("student_box", "TEXT DEFAULT ''"),
            ("answer_box", "TEXT DEFAULT ''")):
        if column not in question_columns:
            db.execute(f"ALTER TABLE questions ADD COLUMN {column} {ddl}")
            question_columns.add(column)

    submission_columns = {row[1] for row in db.execute("PRAGMA table_info(submissions)")}
    if "ai_marks" not in submission_columns:
        db.execute("ALTER TABLE submissions ADD COLUMN ai_marks TEXT NOT NULL DEFAULT '[]'")


def backfill_exam_ai_marks(db):
    """Add empty marks to legacy scope JSON without disturbing other fields."""
    for row in db.execute("SELECT id,scope_candidates FROM exams").fetchall():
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
            db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
                       (json.dumps(candidates, ensure_ascii=False), row[0]))


def add_exam_workspace_columns(db):
    """Add exam workbench lifecycle fields and migrate legacy scope JSON once."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(exams)")}
    additions = (
        ("exam_pdf", "TEXT DEFAULT ''"),
        ("answer_pdf", "TEXT DEFAULT ''"),
        ("scope_candidates", "TEXT DEFAULT ''"),
        ("scope_selected", "TEXT DEFAULT ''"),
        ("parse_status", "TEXT DEFAULT ''"),
        ("parse_error", "TEXT DEFAULT ''"),
        ("ai_history", "TEXT NOT NULL DEFAULT ''"),
        ("paper_markdown", "TEXT NOT NULL DEFAULT ''"),
        ("ai_marks", "TEXT NOT NULL DEFAULT '[]'"),
        ("student_self_select", "INTEGER NOT NULL DEFAULT 0"),
        ("pushed_at", "TEXT NOT NULL DEFAULT ''"),
        ("pushed_kind", "TEXT NOT NULL DEFAULT ''"),
        ("workspace_stage", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("workspace_mode", "TEXT NOT NULL DEFAULT ''"),
        ("structure_confirmed_signature", "TEXT NOT NULL DEFAULT ''"),
    )
    ai_marks_added = False
    for column, ddl in additions:
        if column not in columns:
            db.execute(f"ALTER TABLE exams ADD COLUMN {column} {ddl}")
            columns.add(column)
            ai_marks_added = ai_marks_added or column == "ai_marks"
    if ai_marks_added:
        backfill_exam_ai_marks(db)
