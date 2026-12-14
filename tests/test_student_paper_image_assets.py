import json
import sqlite3

from utilities.student_paper_image_assets import load_paper_image_asset


PNG = b"\x89PNG\r\n\x1a\nsynthetic-png"


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE student_bank_question_reviews(
            id INTEGER PRIMARY KEY, student_id INTEGER, question_id INTEGER,
            selected_parts TEXT DEFAULT '[]');
        CREATE TABLE system_bank_questions(
            id INTEGER PRIMARY KEY, paper_id INTEGER, question_json TEXT);
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY, storage_key TEXT, assets_json TEXT);
        CREATE TABLE student_exam_question_reviews(
            id INTEGER PRIMARY KEY, student_id INTEGER, exam_id INTEGER,
            publication_id INTEGER, source_key TEXT, selected_parts TEXT DEFAULT '[]');
        CREATE TABLE exam_publications(
            id INTEGER PRIMARY KEY, exam_id INTEGER, teacher_id INTEGER,
            md_content TEXT, html_content TEXT, content_hash TEXT,
            visibility TEXT, include_answers INTEGER, include_solutions INTEGER,
            questions_json TEXT, created_at TEXT);
        CREATE TABLE exams(id INTEGER PRIMARY KEY, title TEXT, course_id INTEGER, exam_date TEXT);
        CREATE TABLE courses(id INTEGER PRIMARY KEY, name TEXT, subject TEXT);
        CREATE TABLE enrollments(course_id INTEGER, student_id INTEGER);
        CREATE TABLE student_manual_wrong_questions(
            id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER,
            image_path TEXT, dismissed INTEGER DEFAULT 0);
    """)
    return db


def _bank_setup(db, question_json=None, *, selected='["leaf"]', image_name="stem.png"):
    if question_json is None:
        question_json = {
            "key": "mother", "stem_images": ["mother.png"],
            "answer_images": ["answer.png"],
            "subquestions": [{"key": "leaf", "stem_images": [image_name],
                              "answer_images": ["answer.png"]}],
        }
    db.execute("INSERT INTO system_bank_papers VALUES(1,?,?)", (
        "paper_" + "a" * 32,
        json.dumps([{"name": "mother.png", "kind": "image"},
                    {"name": "stem.png", "kind": "image"},
                    {"name": "answer.png", "kind": "image"}]),
    ))
    db.execute("INSERT INTO system_bank_questions VALUES(9,1,?)", (json.dumps(question_json),))
    db.execute("INSERT INTO student_bank_question_reviews VALUES(7,3,9,?)", (selected,))


def _bank_card(**updates):
    return {"source_type": "bank", "record_id": 7, "qid": 9,
            "target_parts": [{"part_key": "leaf"}], **updates}


def test_bank_reads_only_selected_stem_images_and_rechecks_review_owner(tmp_path):
    db = _db()
    _bank_setup(db)
    bank_dir = tmp_path / "system_bank" / ("paper_" + "a" * 32)
    bank_dir.mkdir(parents=True)
    (bank_dir / "mother.png").write_bytes(PNG)
    (bank_dir / "stem.png").write_bytes(PNG + b"leaf")
    (bank_dir / "answer.png").write_bytes(PNG + b"answer")

    mother = load_paper_image_asset(db, 3, _bank_card(), None,
                                    storage_dir=tmp_path, upload_dir=tmp_path)
    leaf = load_paper_image_asset(db, 3, _bank_card(), {"part_key": "leaf"},
                                  storage_dir=tmp_path, upload_dir=tmp_path)
    assert mother == {"content": PNG, "mime_type": "image/png"}
    assert leaf == {"content": PNG + b"leaf", "mime_type": "image/png"}
    assert load_paper_image_asset(db, 4, _bank_card(), {"part_key": "leaf"},
                                  storage_dir=tmp_path, upload_dir=tmp_path) is None
    # A caller-supplied part cannot redirect the read to its answer image.
    assert load_paper_image_asset(
        db, 3, _bank_card(), {"part_key": "leaf", "stem_images": ["answer.png"]},
        storage_dir=tmp_path, upload_dir=tmp_path) == leaf
    assert load_paper_image_asset(db, 3, _bank_card(qid=10), {"part_key": "leaf"},
                                  storage_dir=tmp_path, upload_dir=tmp_path) is None

    answer_only_db = _db()
    _bank_setup(answer_only_db, {
        "key": "mother", "subquestions": [{"key": "leaf", "answer_images": ["answer.png"]}],
    })
    assert load_paper_image_asset(
        answer_only_db, 3, _bank_card(), {"part_key": "leaf"},
        storage_dir=tmp_path, upload_dir=tmp_path) is None


def test_bank_rejects_traversal_and_symlink_escape(tmp_path):
    db = _db()
    _bank_setup(db)
    bank_dir = tmp_path / "system_bank" / ("paper_" + "a" * 32)
    bank_dir.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    (bank_dir / "stem.png").symlink_to(outside)
    symlink_result = load_paper_image_asset(
        db, 3, _bank_card(), {"part_key": "leaf"},
        storage_dir=tmp_path, upload_dir=tmp_path)
    assert symlink_result is None

    traversal_db = _db()
    _bank_setup(traversal_db, {
        "key": "mother", "subquestions": [{"key": "leaf", "stem_images": ["../outside.png"]}],
    })
    result = load_paper_image_asset(
        traversal_db, 3, _bank_card(), {"part_key": "leaf"},
        storage_dir=tmp_path, upload_dir=tmp_path)
    assert result is None


def test_manual_uploads_are_omitted_until_clean_question_crops_can_be_confirmed(tmp_path):
    db = _db()
    private_dir = tmp_path / "manual_questions" / "student_3"
    private_dir.mkdir(parents=True)
    (private_dir / "upload.png").write_bytes(PNG)
    db.execute("INSERT INTO enrollments VALUES(12,3)")
    db.execute("INSERT INTO student_manual_wrong_questions VALUES(31,3,12,?,0)",
               ("manual_questions/student_3/upload.png",))
    card = {"source_type": "manual", "record_id": 31, "qid": 31,
            "image_url": "https://untrusted.invalid/other.png"}
    args = {"storage_dir": tmp_path, "upload_dir": tmp_path}

    assert load_paper_image_asset(db, 3, card, **args) is None
    assert load_paper_image_asset(db, 4, card, **args) is None
    db.execute("DELETE FROM enrollments")
    assert load_paper_image_asset(db, 3, card, **args) is None


def test_manual_and_homework_scans_are_omitted_even_if_upload_paths_look_safe(tmp_path):
    db = _db()
    private_dir = tmp_path / "manual_questions" / "student_3"
    private_dir.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    (private_dir / "escape.png").symlink_to(outside)
    (private_dir / "bad.png").write_bytes(b"not actually an image")
    db.execute("INSERT INTO enrollments VALUES(12,3)")
    args = {"storage_dir": tmp_path, "upload_dir": tmp_path}

    for index, filename in enumerate(("../outside.png", "escape.png", "bad.png"), 31):
        db.execute("INSERT INTO student_manual_wrong_questions VALUES(?,3,12,?,0)",
                   (index, f"manual_questions/student_3/{filename}"))
        assert load_paper_image_asset(
            db, 3, {"source_type": "manual", "record_id": index}, **args) is None

    assert load_paper_image_asset(
        db, 3, {"source_type": "homework", "record_id": 1,
                "image_url": "https://example.invalid/student-work.png"}, **args) is None


def test_school_uses_published_question_stem_allowlist_and_owner_enrollment(tmp_path):
    db = _db()
    (tmp_path / "school-stem.png").write_bytes(PNG)
    (tmp_path / "school-answer.png").write_bytes(PNG + b"answer")
    questions = [{
        "key": "exam-question", "no": "1", "stem": "Read",
        "stem_images": ["school-stem.png"],
        "answer_images": ["school-answer.png"],
        "subquestions": [{"key": "school-leaf", "stem": "Leaf",
                          "stem_images": ["school-stem.png"]}],
    }]
    db.execute("INSERT INTO courses VALUES(5,'Class','English')")
    db.execute("INSERT INTO exams VALUES(6,'Exam',5,'2026-01-01')")
    db.execute("INSERT INTO enrollments VALUES(5,3)")
    db.execute("INSERT INTO exam_publications VALUES(8,6,2,'','','hash','students',0,0,?,'now')",
               (json.dumps(questions),))
    db.execute("INSERT INTO student_exam_question_reviews VALUES(13,3,6,8,'exam-question','[\"school-leaf\"]')")
    card = {"source_type": "school", "record_id": 13, "qid": "school-8-1",
            "target_parts": [{"part_key": "school-leaf"}]}
    args = {"storage_dir": tmp_path, "upload_dir": tmp_path}

    result = load_paper_image_asset(db, 3, card, {"part_key": "school-leaf"}, **args)
    assert result == {"content": PNG, "mime_type": "image/png"}
    assert load_paper_image_asset(db, 4, card, {"part_key": "school-leaf"}, **args) is None
    assert load_paper_image_asset(db, 3, card, {"part_key": "unselected"}, **args) is None
    answer_card = {**card, "target_parts": [{"part_key": "exam-question"}]}
    assert load_paper_image_asset(db, 3, answer_card, None, **args) == {
        "content": PNG, "mime_type": "image/png"}
    db.execute("DELETE FROM enrollments")
    assert load_paper_image_asset(db, 3, card, {"part_key": "school-leaf"}, **args) is None
