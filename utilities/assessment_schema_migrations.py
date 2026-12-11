"""Forward-only additive migrations for assessment and grading tables."""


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
