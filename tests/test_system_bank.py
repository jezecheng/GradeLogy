"""系统题库使用合成 ZIP 和隔离数据库，不访问教学数据或真实模型。"""
import base64
import io
import json
import sqlite3
import stat
import zipfile
from pathlib import Path
from unittest import mock

import pytest
from werkzeug.datastructures import FileStorage

import app as a
from utilities import assistant, deletion, exam_package, system_bank as bank

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\nsynthetic-paper\n%%EOF\n"


@pytest.fixture
def bank_app(teaching_app):
    teaching_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    teaching_app.config["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    with teaching_app.app_context():
        a.get_db().execute("UPDATE users SET must_change_password=0 WHERE id=1")
        a.get_db().commit()
    return teaching_app


@pytest.fixture
def manifest():
    return {"version": "1.0", "exam": {"title": "2024 年物理期中 ExamABC", "subject": "物理",
            "year": 2024, "exam_type": "期中考试", "exam_date": "2024-10-15", "full_score": 100,
            "description": "合成 ZIP 试卷"}, "files": {}, "images": [], "questions": [
                {"key": "q0", "no": "10", "stem": "根据牛顿第二定律求加速度。", "answer": "5m/s²",
                 "tags": ["力学"], "difficulty": 2},
                {"key": "q1", "no": "11", "stem": "已知电路电压 U 和电阻 R。", "tags": ["电学"],
                 "subquestions": [
                     {"key": "q1.1", "no": "(1)", "stem": "写出电流公式。", "answer": "$I=U/R$",
                      "tags": ["欧姆定律"], "difficulty": 3},
                     {"key": "q1.2", "no": "(2)", "stem": "计算电流并分析串联电路。", "answer": "2A",
                      "tags": ["欧姆定律", {"tag": "串联电路", "category": "电学"}], "difficulty": 4}]}]}


def package(manifest, files=None, *, compression=zipfile.ZIP_DEFLATED):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in (files or {}).items():
            archive.writestr(name, data)
    return output.getvalue()


def import_zip(application, data, *, imported_by=1, **options):
    with application.app_context():
        return bank.import_package(a.get_db(), application.config["STORAGE_DIR"], data,
                                   package_name="合成试卷.zip", imported_by=imported_by, **options)


def folders(application):
    root = Path(application.config["STORAGE_DIR"]) / "system_bank"
    return sorted(path.name for path in root.iterdir()) if root.exists() else []


def assert_empty(application):
    with application.app_context():
        db = a.get_db()
        for table in ("system_bank_papers", "system_bank_questions", "system_bank_question_tags"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert folders(application) == []


def test_import_indexes_mothers_without_changing_courses_or_ai_usage(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    assert result.question_count == 2 and not result.duplicate
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        assert (paper["subject"], paper["year"], paper["exam_type"], paper["source_type"]) == ("物理", 2024, "期中考试", "zip")
        questions = bank.paper_questions(db, result.paper_id)["rows"]
        assert len(questions) == 2
        assert questions[1]["data"]["subquestions"][1]["answer"] == "2A"
        assert questions[1]["difficulty"] == 4
        assert questions[1]["difficulty_source"] == "subquestions"
        assert questions[1]["tags"] == ["串联电路", "欧姆定律", "电学"]
        assert db.execute("SELECT part_key,category FROM system_bank_question_tags WHERE tag='串联电路'").fetchone()[:] == ("q1.2", "电学")
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 0
        assert bank.stats(db) == {"subjects": 1, "papers": 1, "questions": 2}


def test_duplicate_zip_and_repack_preserve_stable_ids(bank_app, manifest):
    data = package(manifest)
    first = import_zip(bank_app, data)
    again = import_zip(bank_app, data, metadata={"subject": "数学", "year": "2025", "exam_type": "高考"})
    assert again.duplicate and again.paper_id == first.paper_id
    manifest["export_time"] = "another-export-time"
    repack = import_zip(bank_app, package(manifest, compression=zipfile.ZIP_STORED))
    assert repack.duplicate and repack.paper_id == first.paper_id
    with bank_app.app_context():
        assert bank.get_paper(a.get_db(), first.paper_id)["subject"] == "物理"
        assert bank.paper_questions(a.get_db(), first.paper_id)["rows"][0]["index_code"] == "SBQ-000001"
    assert len(folders(bank_app)) == 1


def test_changed_paper_is_new_even_with_same_title(bank_app, manifest):
    first = import_zip(bank_app, package(manifest))
    manifest["questions"][0]["stem"] = "另一版本的题干。"
    second = import_zip(bank_app, package(manifest))
    assert first.paper_id != second.paper_id and not second.duplicate
    with bank_app.app_context():
        old = bank.paper_questions(a.get_db(), first.paper_id)["rows"][0]
        new = bank.paper_questions(a.get_db(), second.paper_id)["rows"][0]
        assert old["id"] != new["id"]
        assert old["stem"] == "根据牛顿第二定律求加速度。"


def test_legacy_classification_can_be_supplemented_and_year_comes_from_date(bank_app, manifest):
    for field in ("subject", "year", "exam_type"):
        manifest["exam"].pop(field)
    result = import_zip(bank_app, package(manifest), metadata={"subject": "物理", "exam_type": "一模"})
    with bank_app.app_context():
        paper = bank.get_paper(a.get_db(), result.paper_id)
        assert paper["year"] == 2024 and paper["exam_type"] == "一模"


def test_missing_keys_are_assigned_once_and_parent_difficulty_has_priority(bank_app, manifest):
    for q in manifest["questions"]:
        for part in bank.walk_parts(q):
            part.pop("key")
    manifest["questions"][1]["difficulty"] = 2.5
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        rows = bank.paper_questions(a.get_db(), result.paper_id)["rows"]
        assert rows[1]["source_key"] == "q1"
        assert rows[1]["data"]["subquestions"][0]["key"] == "q1.1"
        assert (rows[1]["difficulty"], rows[1]["difficulty_source"]) == (2.5, "package")


def test_assets_are_rewritten_and_private_history_is_not_extracted(bank_app, manifest):
    manifest["version"] = "1.1"
    manifest["files"] = {"exam_pdf": "course_10/exams/exam.pdf", "answer_pdf": "answer.pdf"}
    manifest["questions"][1]["stem_image"] = "course_10/stem.png"
    manifest["questions"][1]["subquestions"][0]["answer_images"] = ["images/answer.png"]
    manifest["images"] = ["course_10/stem.png", "images/answer.png"]
    files = {"course_10/exams/exam.pdf": PDF, "answer.pdf": PDF,
             "images/stem.png": PNG, "images/answer.png": PNG, "ai_history.json": b'{}',
             "ai_payloads/private.json": b'{"secret":"synthetic"}'}
    result = import_zip(bank_app, package(manifest, files))
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        mother = bank.paper_questions(db, result.paper_id)["rows"][1]
        assert mother["data"]["stem_images"][0].startswith("image_")
        directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
        assert set(path.name for path in directory.iterdir()) == {"exam.pdf", "answer.pdf", "image_0001.png", "image_0002.png"}
        assert not (directory / "source.zip").exists()
        assert db.execute("SELECT COUNT(*) FROM ai_usage_events").fetchone()[0] == 0


@pytest.mark.parametrize("change", [
    lambda m: m.update(version=["1.0"]),
    lambda m: m.update(version="9.0"),
    lambda m: m.update(questions=[]),
    lambda m: m.update(questions={}),
    lambda m: m.update(questions=["not-a-question"]),
    lambda m: m["questions"][0].update(stem=""),
    lambda m: m["questions"][1].update(subquestions={}),
    lambda m: m["questions"][0].update(stem_images={}),
    lambda m: m["questions"][0].update(tags=[{}]),
    lambda m: m["questions"][0].update(difficulty=True),
    lambda m: m["questions"][0].update(difficulty=6),
    lambda m: m["questions"][0].update(difficulty=float("nan")),
    lambda m: m["questions"][1]["subquestions"][0].update(key="q0"),
    lambda m: m["exam"].update(subject=""),
    lambda m: m["exam"].update(year=2024.5),
    lambda m: m["exam"].update(full_score=True),
    lambda m: m.update(files=[]),
    lambda m: m.update(images={}),
])
def test_invalid_manifest_rejected_without_partial_import(bank_app, manifest, change):
    change(manifest)
    with pytest.raises(bank.PackageError):
        import_zip(bank_app, package(manifest))
    assert_empty(bank_app)


@pytest.mark.parametrize("name", ["../outside", "/absolute", "images/../../outside", "images\\bad.png", "a//b", "a/./b", "C:/bad.png"])
def test_all_archive_paths_checked_even_for_unreferenced_files(bank_app, manifest, name):
    with pytest.raises(bank.PackageError, match="路径"):
        import_zip(bank_app, package(manifest, {name: b"unreferenced"}))
    assert_empty(bank_app)


@pytest.mark.parametrize("mode", ["duplicate", "symlink"])
def test_duplicate_and_symlink_members_rejected(bank_app, manifest, mode):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        if mode == "duplicate":
            with pytest.warns(UserWarning):
                archive.writestr("manifest.json", "{}")
        else:
            info = zipfile.ZipInfo("images/link.png")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "outside")
    with pytest.raises(bank.PackageError):
        import_zip(bank_app, output.getvalue())
    assert_empty(bank_app)


@pytest.mark.parametrize("mode", ["not-zip", "missing-manifest", "invalid-json", "duplicate-json-key", "missing-image", "wrong-image-magic", "unsafe-reference", "missing-pdf"])
def test_invalid_package_and_assets_rejected(bank_app, manifest, mode):
    files = {}
    if mode == "not-zip":
        data = PDF
    elif mode in ("missing-manifest", "invalid-json", "duplicate-json-key"):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            if mode == "invalid-json":
                archive.writestr("manifest.json", "{bad-json")
            elif mode == "duplicate-json-key":
                archive.writestr("manifest.json", '{"version":"1.0","version":"1.1"}')
            else:
                archive.writestr("exam.pdf", PDF)
        data = output.getvalue()
    else:
        if mode == "missing-pdf":
            manifest["files"] = {"exam_pdf": "missing.pdf"}
        else:
            ref = "../outside.png" if mode == "unsafe-reference" else "images/stem.png"
            manifest["questions"][0]["stem_images"] = [ref]
            if mode == "wrong-image-magic":
                files[ref] = b"<html>not-an-image</html>"
        data = package(manifest, files)
    with pytest.raises(bank.PackageError):
        import_zip(bank_app, data)
    assert_empty(bank_app)


def test_size_limits_and_zip_only_are_enforced(bank_app, manifest):
    data = package(manifest)
    for options in ({"max_package_bytes": 10}, {"max_extract_bytes": 256}):
        with pytest.raises(bank.PackageError, match="大小"):
            import_zip(bank_app, data, **options)
    with bank_app.app_context(), pytest.raises(bank.PackageError, match="ZIP"):
        bank.import_package(a.get_db(), bank_app.config["STORAGE_DIR"], data,
                            package_name="renamed.pdf", imported_by=1)
    assert_empty(bank_app)


def test_database_failure_rolls_back_only_import_and_cleans_staging(bank_app, manifest):
    root = Path(bank_app.config["STORAGE_DIR"])
    sentinel = root / "unrelated.txt"
    sentinel.write_text("keep user file")
    with bank_app.app_context():
        db = a.get_db()
        db.execute("CREATE TRIGGER fail_bank_tags BEFORE INSERT ON system_bank_question_tags BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        import_zip(bank_app, package(manifest))
    assert_empty(bank_app)
    assert sentinel.read_text() == "keep user file"


def test_commit_failure_cleans_final_directory(bank_app, manifest):
    class FailingCommit:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, key):
            return getattr(self.connection, key)

        def commit(self):
            raise sqlite3.OperationalError("synthetic commit failure")

    with bank_app.app_context(), pytest.raises(sqlite3.OperationalError):
        bank.import_package(FailingCommit(a.get_db()), bank_app.config["STORAGE_DIR"], package(manifest),
                            package_name="synthetic.zip", imported_by=1)
    assert_empty(bank_app)


def test_import_does_not_commit_or_rollback_existing_user_work(bank_app, manifest):
    with bank_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO settings(teacher_id,key,value) VALUES(2,'uncommitted','preserve')")
        with pytest.raises(RuntimeError, match="事务"):
            bank.import_package(db, bank_app.config["STORAGE_DIR"], package(manifest),
                                package_name="synthetic.zip", imported_by=1)
        assert db.in_transaction
        assert db.execute("SELECT value FROM settings WHERE key='uncommitted'").fetchone()[0] == "preserve"
        db.rollback()
    assert_empty(bank_app)


def test_search_filters_are_literal_and_return_one_mother_for_child_matches(bank_app, manifest):
    manifest["questions"].append({"key": "q2", "stem": "没有标注难度的题。"})
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        assert bank.list_papers(db, q="2024 examabc")["total"] == 1
        assert bank.list_papers(db, q="%")["total"] == 0
        assert bank.list_papers(db, q="' OR 1=1 --")["total"] == 0
        assert bank.list_papers(db, subject="数学")["total"] == 0
        rows = bank.search_questions(db, tags=["欧姆定律", "串联电路"], difficulty_min=3, difficulty_max=5)["rows"]
        assert len(rows) == 1 and rows[0]["source_key"] == "q1"
        assert rows[0]["paper_id"] == result.paper_id
        assert len(rows[0]["data"]["subquestions"]) == 2
        assert bank.search_questions(db, q="计算电流")["total"] == 1
        assert bank.search_questions(db)["total"] == 3
        assert bank.search_questions(db, difficulty_max=5)["total"] == 2
        assert bank.search_questions(db, tags="不存在的知识点")["total"] == 0
        assert bank.search_questions(db, tags="力学", year=2025)["total"] == 0
        with pytest.raises(ValueError):
            bank.search_questions(db, difficulty_min=5, difficulty_max=1)


def test_tree_groups_and_pagination_have_stable_order(bank_app, manifest):
    import_zip(bank_app, package(manifest))
    manifest["exam"].update(year=2026, exam_type="高考")
    import_zip(bank_app, package(manifest))
    manifest["exam"].update(subject="数学", year=2025)
    import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        physics = next(subject for subject in bank.tree(db) if subject["name"] == "物理")
        assert physics["count"] == 2
        assert [year["year"] for year in physics["years"]] == [2026, 2024]
        result = bank.list_papers(db, per_page=1, page=999999)
        assert result["pages"] == result["page"] == 3
        assert result["rows"][0]["year"] == 2024
        assert bank.list_papers(db, per_page=1, page=-1)["page"] == 1


def test_future_student_collection_is_private_pending_and_idempotent(bank_app, manifest):
    paper = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        ids = [q["id"] for q in bank.paper_questions(db, paper.paper_id)["rows"]]
        assert bank.collect_for_review(db, 3, [*ids, ids[0]]) == 2
        assert db.in_transaction  # caller retains the commit boundary
        db.commit()
        assert [r[0] for r in db.execute("SELECT status FROM student_bank_question_reviews WHERE student_id=3")] == ["open", "open"]
        db.execute("UPDATE student_bank_question_reviews SET status='reviewed' WHERE student_id=3 AND question_id=?", (ids[0],))
        db.commit()
        assert bank.collect_for_review(db, 3, ids) == 0
        assert bank.collect_for_review(db, 4, ids) == 2
        db.commit()
        assert db.execute("SELECT status FROM student_bank_question_reviews WHERE student_id=3 AND question_id=?", (ids[0],)).fetchone()[0] == "reviewed"
        assert db.execute("SELECT COUNT(*) FROM student_question_reviews").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3


@pytest.mark.parametrize("student_id,ids", [(2, [1]), (3, []), (3, [True]), (3, ["q1.1"]), (3, [1, 99999])])
def test_invalid_collection_never_partially_writes(bank_app, manifest, student_id, ids):
    import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        with pytest.raises(ValueError):
            bank.collect_for_review(db, student_id, ids)
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews").fetchone()[0] == 0


def test_course_unenroll_preserves_bank_collection_and_delete_student_cleans_it(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        qid = bank.paper_questions(db, result.paper_id)["rows"][0]["id"]
        bank.collect_for_review(db, 3, [qid])
        db.commit()
        deletion.unenroll(db, 10, 3)
        db.commit()
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0] == 1
        deletion.delete_user(db, 3, 1)
        db.commit()
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews").fetchone()[0] == 0
        assert bank.get_paper(db, result.paper_id) is not None


def test_initialization_is_idempotent_and_bank_survives_importer_account_deletion(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        a.init_db()
        db = a.get_db()
        db.execute("INSERT INTO users(id,username,password_hash,display_name,role) VALUES(7,'bank_admin','synthetic','另一管理员','admin')")
        db.commit()
        deletion.delete_user(db, 1, 7)
        db.commit()
        assert bank.get_paper(db, result.paper_id)["imported_by"] == 7
        assert bank.paper_questions(db, result.paper_id)["total"] == 2


def test_http_import_and_teacher_editing_pages(bank_app, manifest, client_for, route_url):
    admin, teacher = client_for(1), client_for(2)
    response = admin.post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                          "package": (io.BytesIO(package(manifest)), "合成.zip")})
    assert response.status_code == 302
    page = teacher.get(response.location)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "SBQ-000001" in html and "SBQ-000002" in html
    assert "串联电路" in html and "最高小问难度" in html
    assert "下载原始 ZIP" not in html and "导入 ZIP 试卷" not in html
    assert "编辑试卷信息" in html and "编辑本题" in html
    with bank_app.app_context():
        qid = a.get_db().execute("SELECT id FROM system_bank_questions ORDER BY id LIMIT 1").fetchone()[0]
    assert teacher.get(route_url("system_bank_question", qid=qid)).status_code == 200
    listing = teacher.get(route_url("system_bank", q="2024 examabc", subject="物理", year=2024)).get_data(as_text=True)
    assert "共 1 份" in listing and "试卷目录" in listing and "学生检索" in listing
    assert admin.get(route_url("system_bank_import")).status_code == 200


def test_paper_ai_marks_manual_add_dedupe_and_remove(bank_app, manifest, client_for, route_url):
    admin, teacher = client_for(1), client_for(2)
    response = admin.post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                          "package": (io.BytesIO(package(manifest)), "合成.zip")})
    assert response.status_code == 302
    with bank_app.app_context():
        pid = a.get_db().execute("SELECT id FROM system_bank_papers").fetchone()[0]
    url = route_url("system_bank_paper_ai_marks", pid=pid)
    teacher.post(url, data={"_csrf": "regression-token", "action": "add", "mark": "google|Gemini 3 Pro"})
    teacher.post(url, data={"_csrf": "regression-token", "action": "add", "mark": "google|Gemini 3 Pro"})
    teacher.post(url, data={"_csrf": "regression-token", "action": "add", "mark": "google|不存在模型"})
    with bank_app.app_context():
        marks = bank.get_paper(a.get_db(), pid)["ai_marks"]
    assert [mark["model"] for mark in marks] == ["Gemini 3 Pro"]
    html = teacher.get(route_url("system_bank_paper", pid=pid)).get_data(as_text=True)
    assert "Gemini 3 Pro" in html and "ai-mark-menu" in html and "gemini.svg" in html
    listing = teacher.get(route_url("system_bank")).get_data(as_text=True)
    assert "Gemini 3 Pro" in listing and "gemini.svg" in listing
    teacher.post(url, data={"_csrf": "regression-token", "action": "remove",
                            "vendor": "google", "model": "Gemini 3 Pro"})
    with bank_app.app_context():
        assert bank.get_paper(a.get_db(), pid)["ai_marks"] == []


def test_batch_delete_questions_http_handles_parts_mothers_and_keeps_one(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    teacher = client_for(2)
    url = route_url("system_bank_questions_delete", pid=result.paper_id)
    headers = {"X-CSRF-Token": "regression-token"}
    with bank_app.app_context():
        db = a.get_db()
        version = bank.get_paper(db, result.paper_id)["content_hash"]
        mother_id = db.execute("SELECT id FROM system_bank_questions WHERE paper_id=? AND source_key='q1'",
                               (result.paper_id,)).fetchone()[0]
    response = teacher.post(url, json={"selected": ["part:q1.1"], "version": version}, headers=headers)
    assert response.status_code == 200 and response.get_json()["deleted_parts"] == 1
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        parts = bank.paper_questions(db, result.paper_id)["rows"][1]["data"]["subquestions"]
        assert [part["key"] for part in parts] == ["q1.2"] and paper["question_count"] == 2
        assert not db.execute("SELECT 1 FROM system_bank_question_tags WHERE question_id=? AND part_key='q1.1'",
                              (mother_id,)).fetchone()
        version = paper["content_hash"]
    response = teacher.post(url, json={"selected": [f"mother:{mother_id}"], "version": version}, headers=headers)
    assert response.status_code == 200 and response.get_json()["deleted_mothers"] == 1
    with bank_app.app_context():
        db = a.get_db()
        assert bank.get_paper(db, result.paper_id)["question_count"] == 1
        assert db.execute("SELECT COUNT(*) FROM system_bank_questions WHERE paper_id=?",
                          (result.paper_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags WHERE question_id=?",
                          (mother_id,)).fetchone()[0] == 0
        remaining = db.execute("SELECT id FROM system_bank_questions WHERE paper_id=?",
                               (result.paper_id,)).fetchone()[0]
        current = bank.get_paper(db, result.paper_id)["content_hash"]
    assert teacher.post(url, json={"selected": [f"mother:{mother_id}"], "version": version},
                        headers=headers).status_code == 409
    response = teacher.post(url, json={"selected": [f"mother:{remaining}"], "version": current}, headers=headers)
    assert response.status_code == 400 and "至少保留" in response.get_json()["error"]


def test_related_questions_use_tags_methods_and_degrade(bank_app, client_for, route_url):
    manifest = {"version": "1.0", "exam": {"title": "2025 年物理相关题测试", "subject": "物理",
                "year": 2025, "exam_type": "模拟考试", "full_score": 100}, "files": {}, "images": [],
                "questions": [
                    {"key": "q0", "no": "1", "stem": "在串联电路中应用欧姆定律求电流。", "answer": "1A",
                     "tags": ["欧姆定律", "串联电路"], "method_tags": ["控制变量法"], "difficulty": 3},
                    {"key": "q1", "no": "2", "stem": "另一道考查欧姆定律与串联电路的题目。", "answer": "2A",
                     "tags": ["串联电路", "欧姆定律"], "method_tags": ["控制变量法"], "difficulty": 3},
                    {"key": "q2", "no": "3", "stem": "画出光的折射光路。", "answer": "略",
                     "tags": ["光的折射"], "difficulty": 4},
                    {"key": "q3", "no": "4", "stem": "未标注知识点与解法的题目。", "answer": "略", "difficulty": 2}]}
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        rows = bank.paper_questions(db, result.paper_id)["rows"]
        by_no = {row["question_no"]: row for row in rows}
        related = bank.related_questions(db, by_no["1"])
        assert [item["question_no"] for item in related] == ["2"]
        reasons = " ".join(related[0]["reasons"])
        assert "共同知识点" in reasons and "同解法" in reasons and "难度相同" in reasons
        assert related[0]["index_code"] != by_no["1"]["index_code"]
        degraded = bank.related_questions(db, by_no["4"])
        assert len(degraded) == 3
        assert all("同科目" in item["reasons"][0] for item in degraded)
    html = client_for(2).get(route_url("system_bank_question", qid=by_no["1"]["id"])).get_data(as_text=True)
    assert "相关题" in html and "共同知识点" in html and "同解法" in html
    assert by_no["3"]["index_code"] not in html


def test_admin_can_delete_entire_paper_and_cascades_only_bank_data(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
        question_ids = [row["id"] for row in bank.paper_questions(db, result.paper_id)["rows"]]
        bank.collect_for_review(db, 3, question_ids)
        db.commit()
        db.execute("UPDATE student_bank_question_reviews SET status='reviewed' WHERE student_id=3")
        db.commit()
        assert directory.is_dir()

        assert bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                                 deleted_by=1, confirmed_title=paper["title"])
        assert bank.get_paper(db, result.paper_id) is None
        for table in ("system_bank_questions", "system_bank_question_tags", "student_bank_question_reviews"):
            count = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count == 0, f"{table} still has {count} rows"
        # Whole-paper deletion must not reach unrelated course/exam/grading data.
        assert db.execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3
        assert bank.stats(db) == {"subjects": 0, "papers": 0, "questions": 0}
        assert not directory.exists()


def test_published_bank_tags_reconcile_refs_idempotently_on_import_and_delete(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        refs = db.execute(
            "SELECT t.tag_id,COUNT(DISTINCT t.question_id || ':' || t.part_key || ':' || t.category) AS n "
            "FROM system_bank_question_tags t JOIN system_bank_questions q ON q.id=t.question_id "
            "WHERE q.paper_id=? GROUP BY t.tag_id", (result.paper_id,)).fetchall()
        expected = {row["tag_id"]: row["n"] for row in refs}
        assert expected
        for tag_id, count in expected.items():
            assert db.execute("SELECT ref_count FROM tags WHERE id=?", (tag_id,)).fetchone()[0] == count

    duplicate = import_zip(bank_app, package(manifest))
    assert duplicate.duplicate and duplicate.paper_id == result.paper_id
    with bank_app.app_context():
        db = a.get_db()
        for tag_id, count in expected.items():
            assert db.execute("SELECT ref_count FROM tags WHERE id=?", (tag_id,)).fetchone()[0] == count
        paper = bank.get_paper(db, result.paper_id)
        assert bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                                 deleted_by=1, confirmed_title=paper["title"])
        for tag_id in expected:
            assert db.execute("SELECT ref_count FROM tags WHERE id=?", (tag_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tags WHERE id IN (%s)" % ",".join("?" * len(expected)),
                          tuple(expected)).fetchone()[0] == len(expected)


def test_whole_paper_delete_requires_admin_exact_title_and_idle_workflow(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
        with pytest.raises(bank.PackageError, match="管理员"):
            bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                              deleted_by=2, confirmed_title=paper["title"])
        with pytest.raises(bank.PackageError, match="标题完全一致"):
            bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                              deleted_by=1, confirmed_title=paper["title"] + " ")
        db.execute("UPDATE system_bank_papers SET workflow_status='generating' WHERE id=?", (result.paper_id,))
        db.commit()
        with pytest.raises(bank.EditConflict, match="正在解构或生成"):
            bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                              deleted_by=1, confirmed_title=paper["title"])
        assert bank.get_paper(db, result.paper_id) is not None
        assert directory.is_dir()


def test_whole_paper_delete_restores_attachment_directory_on_database_failure(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, result.paper_id)
        directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
        db.execute("CREATE TRIGGER fail_bank_paper_delete BEFORE DELETE ON system_bank_papers "
                   "BEGIN SELECT RAISE(ABORT,'synthetic delete failure'); END")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            bank.delete_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id,
                              deleted_by=1, confirmed_title=paper["title"])
        assert bank.get_paper(db, result.paper_id) is not None
        assert directory.is_dir()


def test_whole_paper_delete_http_confirmation_admin_only_and_csrf(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        title = bank.get_paper(a.get_db(), result.paper_id)["title"]
    admin, teacher, student = client_for(1), client_for(2), client_for(3)
    detail_url = route_url("system_bank_paper", pid=result.paper_id)
    page = admin.get(detail_url)
    assert page.status_code == 200 and "永久删除整卷" in page.get_data(as_text=True)
    assert "永久删除整卷" not in teacher.get(detail_url).get_data(as_text=True)
    delete_url = route_url("system_bank_paper_delete", pid=result.paper_id)
    assert teacher.post(delete_url, data={"_csrf": "regression-token", "confirm_title": title}).status_code == 403
    assert student.post(delete_url, data={"_csrf": "regression-token", "confirm_title": title}).status_code == 403
    missing_csrf = admin.post(delete_url, data={"confirm_title": title})
    assert missing_csrf.status_code == 302
    assert admin.get(detail_url).status_code == 200
    wrong = admin.post(delete_url, data={"_csrf": "regression-token", "confirm_title": "不是标题"})
    assert wrong.status_code == 400
    assert admin.get(detail_url).status_code == 200
    deleted = admin.post(delete_url, data={"_csrf": "regression-token", "confirm_title": title})
    assert deleted.status_code == 302 and deleted.location.endswith("/system-bank")
    assert admin.get(detail_url).status_code == 404


def test_routes_deny_students_and_anonymous_users(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        qid = bank.paper_questions(a.get_db(), result.paper_id)["rows"][0]["id"]
    for endpoint, values in (("system_bank", {}), ("system_bank_paper", {"pid": result.paper_id}),
                             ("system_bank_question", {"qid": qid}), ("system_bank_template", {}), ("system_bank_import", {}),
                             ("system_bank_paper_edit", {"pid": result.paper_id}), ("system_bank_question_edit", {"qid": qid})):
        url = route_url(endpoint, **values)
        assert client_for(3).get(url).status_code == 403
        assert bank_app.test_client().get(url).status_code == 302
    for user_id in (3,):
        response = client_for(user_id).post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                                             "package": (io.BytesIO(package(manifest)), "x.zip")})
        assert response.status_code == 403


def test_assets_have_explicit_whitelist_and_original_zip_is_not_stored(bank_app, manifest, client_for, route_url):
    manifest["files"] = {"exam_pdf": "exam.pdf"}
    result = import_zip(bank_app, package(manifest, {"exam.pdf": PDF, "ai_history.json": b'{}'}))
    pdf_url = route_url("system_bank_file", pid=result.paper_id, filename="exam.pdf")
    assert client_for(2).get(pdf_url).data == PDF
    assert client_for(3).get(pdf_url).status_code == 403
    assert bank_app.test_client().get(pdf_url).status_code == 302
    source_url = route_url("system_bank_file", pid=result.paper_id, filename="source.zip")
    for user_id in (1, 2):
        assert client_for(user_id).get(source_url).status_code == 404
    assert client_for(3).get(source_url).status_code == 403
    for filename in ("manifest.json", "ai_history.json", "outside.pdf"):
        assert client_for(2).get(route_url("system_bank_file", pid=result.paper_id, filename=filename)).status_code == 404
    with bank_app.app_context():
        key = bank.get_paper(a.get_db(), result.paper_id)["storage_key"]
    assert not (Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / key / "source.zip").exists()
    generic_url = route_url("uploaded_file", filename=f"system_bank/{key}/source.zip")
    assert client_for(2).get(generic_url).status_code == 403
    assert client_for(3).get(generic_url).status_code == 403


def test_http_invalid_upload_and_csrf_make_no_changes(bank_app, manifest, client_for, route_url):
    admin = client_for(1)
    url = route_url("system_bank_import")
    assert admin.post(url, data={"_csrf": "regression-token"}).status_code == 400
    response = admin.post(url, data={"_csrf": "regression-token", "package": (io.BytesIO(PDF), "exam.pdf")})
    assert response.status_code == 400 and "只允许从 ZIP" in response.get_data(as_text=True)
    assert admin.post(url, data={"package": (io.BytesIO(package(manifest)), "x.zip")}).status_code == 302
    assert_empty(bank_app)


def test_import_request_uses_dedicated_size_limit(bank_app, client_for, route_url):
    bank_app.config["GRADELOGY_SETTINGS"]["SYSTEM_BANK_MAX_UPLOAD_MB"] = 1
    response = client_for(1).post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                                         "package": (io.BytesIO(b"x" * (1024 * 1024)), "x.zip")})
    assert response.status_code == 413
    assert_empty(bank_app)


def test_downloadable_example_imports_and_untrusted_text_is_escaped(bank_app, manifest, client_for, route_url):
    response = client_for(1).get(route_url("system_bank_template"))
    assert response.status_code == 200
    assert import_zip(bank_app, response.data).question_count == 2
    manifest["exam"]["title"] = '<script>alert("synthetic")</script>'
    manifest["questions"][0]["stem"] = '<img src=x onerror="alert(1)">'
    result = import_zip(bank_app, package(manifest))
    page = client_for(2).get(route_url("system_bank_paper", pid=result.paper_id)).get_data(as_text=True)
    assert "&lt;script&gt;" in page and "&lt;img" in page
    assert '<img src=x onerror="alert(1)">' not in page


def test_invalid_filters_unknown_ids_and_read_routes_cannot_create_papers(bank_app, client_for, route_url):
    teacher = client_for(2)
    assert teacher.get(route_url("system_bank", year="oops")).status_code == 400
    assert teacher.get(route_url("system_bank", q="a" * 201)).status_code == 400
    assert teacher.get(route_url("system_bank", q="\x00")).status_code == 400
    assert teacher.get(route_url("system_bank_paper", pid=99999)).status_code == 404
    assert teacher.get(route_url("system_bank_question", qid=99999)).status_code == 404
    assert teacher.post(route_url("system_bank"), data={"_csrf": "regression-token"}).status_code == 405
    assert teacher.get(route_url("system_bank")).status_code == 200
    assert_empty(bank_app)


def test_bank_navigation_is_visible_only_for_admin_and_teacher(bank_app, client_for, route_url):
    bank_url = route_url("system_bank")
    assert bank_url in client_for(1).get(route_url("admin_users")).get_data(as_text=True)
    assert bank_url in client_for(2).get(route_url("courses")).get_data(as_text=True)
    assert bank_url not in client_for(3).get(route_url("student_home")).get_data(as_text=True)


def test_current_course_exporter_round_trips_images_into_system_bank(bank_app, manifest):
    root = Path(bank_app.config["STORAGE_DIR"])
    for directory, payload in (("one", PNG), ("two", PNG + b"distinct-synthetic-image")):
        (root / directory).mkdir()
        (root / directory / "figure.png").write_bytes(payload)
    manifest["questions"][1]["stem_image"] = "one/figure.png"
    manifest["questions"][1]["subquestions"][0]["answer_image"] = "two/figure.png"
    data = exam_package.export_exam_package(manifest["exam"], manifest["questions"], str(root))
    result = import_zip(bank_app, data, metadata={"subject": "物理", "exam_type": "期中考试"})
    with bank_app.app_context():
        paper = bank.get_paper(a.get_db(), result.paper_id)
        directory = root / "system_bank" / paper["storage_key"]
        assert {file.read_bytes() for file in directory.glob("image_*.png")} == {PNG, PNG + b"distinct-synthetic-image"}
        assert result.question_count == 2
        assert a.get_db().execute("SELECT COUNT(*) FROM ai_usage_events").fetchone()[0] == 0


def test_backup_contains_bank_and_reviews_but_excludes_staging(bank_app, manifest, tmp_path):
    result = import_zip(bank_app, package(manifest))
    root = Path(bank_app.config["STORAGE_DIR"])
    staging = root / "system_bank" / ".import_synthetic"
    staging.mkdir()
    (staging / "pending.zip").write_bytes(b"not-yet-imported")
    editing_staging = root / "system_bank" / ".edit_synthetic"
    editing_staging.mkdir()
    (editing_staging / "pending.png").write_bytes(PNG)
    backup = tmp_path / "complete.zip"
    with bank_app.app_context():
        db = a.get_db()
        qid = bank.paper_questions(db, result.paper_id)["rows"][0]["id"]
        bank.collect_for_review(db, 3, [qid])
        db.commit()
        edit_question(bank_app, qid, {}, uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(PNG), filename="new.png")]}})
        paper = bank.get_paper(db, result.paper_id)
        backup_manifest = a._build_backup_zip(str(backup))
        assert backup_manifest["counts"]["system_bank_papers"] == 1
        assert backup_manifest["counts"]["student_bank_question_reviews"] == 1
        restored = tmp_path / "restored"
        database, error = a._extract_backup_zip(str(backup), str(restored))
        assert error is None
    with zipfile.ZipFile(backup) as archive:
        assert f"uploads/system_bank/{paper['storage_key']}/source.zip" not in archive.namelist()
        assert not any(".import_synthetic" in name for name in archive.namelist())
        assert not any(".edit_synthetic" in name for name in archive.namelist())
        assert any("/image_edit_" in name for name in archive.namelist())
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id FROM system_bank_papers").fetchone()[0] == result.paper_id
        assert db.execute("SELECT question_id,status FROM student_bank_question_reviews").fetchone() == (qid, "open")
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0] == 5
    assert not (restored / "uploads" / "system_bank" / paper["storage_key"] / "source.zip").exists()
    assert (staging / "pending.zip").is_file()  # backup does not delete uncommitted files
    assert (editing_staging / "pending.png").is_file()


def test_only_bank_data_also_closes_initialization_overwrite_wizard(isolated_app):
    with isolated_app.app_context():
        assert a._is_pristine()
    import_zip(isolated_app, bank.example_package())
    with isolated_app.app_context():
        assert not a._is_pristine()


def test_old_database_gains_bank_tables_without_changing_course_data(bank_app):
    with bank_app.app_context():
        db = a.get_db()
        before = [tuple(row) for row in db.execute("SELECT id,title FROM lectures ORDER BY id")]
        for table in ("student_bank_question_reviews", "system_bank_question_tags", "system_bank_questions", "system_bank_papers"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
        a.init_db()
        a.init_db()
        assert [tuple(row) for row in db.execute("SELECT id,title FROM lectures ORDER BY id")] == before
        assert bank.stats(db) == {"subjects": 0, "papers": 0, "questions": 0}


def test_bank_times_are_utc_storage_and_beijing_display(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        a.get_db().execute("UPDATE system_bank_papers SET created_at='2026-01-01 00:00:00' WHERE id=?", (result.paper_id,))
        a.get_db().commit()
    for url in (route_url("system_bank"), route_url("system_bank_paper", pid=result.paper_id)):
        assert "2026-01-01 08:00" in client_for(2).get(url).get_data(as_text=True)


@pytest.mark.parametrize("setting", ["MAX_MANIFEST_BYTES", "MAX_MEMBERS", "MAX_MOTHERS", "MAX_PARTS", "MAX_DEPTH"])
def test_structural_limits_are_enforced_before_storage(bank_app, manifest, monkeypatch, setting):
    monkeypatch.setattr(bank, setting, 1)
    with pytest.raises(bank.PackageError):
        import_zip(bank_app, package(manifest, {"extra.txt": b"x"}))
    assert_empty(bank_app)


def test_corrupt_crc_is_rejected_and_leaves_no_import(bank_app, manifest):
    manifest["questions"][0]["stem_image"] = "images/stem.png"
    data = bytearray(package(manifest, {"images/stem.png": PNG}, compression=zipfile.ZIP_STORED))
    data[data.index(PNG) + len(PNG) - 1] ^= 1
    with pytest.raises(bank.PackageError, match="损坏"):
        import_zip(bank_app, bytes(data))
    assert_empty(bank_app)


def test_nonfinite_overflow_in_unknown_json_field_is_rejected(bank_app, manifest):
    manifest["questions"][0]["extra"] = "OVERFLOW_NUMBER"
    text = json.dumps(manifest).replace('"OVERFLOW_NUMBER"', "1e309")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("manifest.json", text)
    with pytest.raises(bank.PackageError, match="有限"):
        import_zip(bank_app, output.getvalue())
    assert_empty(bank_app)


@pytest.mark.parametrize("role,question,expected", [
    ("admin", "系统题库怎么从 ZIP 导入", "手动建题入口"),
    ("teacher", "系统题库可以上传和编辑吗", "教师和管理员"),
    ("student", "系统题库可以搜索试题加入错题本吗", "将此小问加入错题本"),
])
def test_role_help_explains_bank_boundaries(role, question, expected):
    result = assistant.ask_help(question, role=role)
    assert result["found"]
    assert "系统题库" in result["sections"][0]["title"]
    assert expected in result["sections"][0]["excerpt"]


def test_renaming_figures_does_not_create_duplicate_mother_indexes(bank_app, manifest):
    manifest["questions"][0]["stem_image"] = "images/a.png"
    manifest["questions"][1]["stem_image"] = "images/b.png"
    first = import_zip(bank_app, package(manifest, {"images/a.png": PNG, "images/b.png": PNG + b"other"}))
    manifest["questions"][0]["stem_image"] = "images/z.png"
    manifest["questions"][1]["stem_image"] = "images/y.png"
    second = import_zip(bank_app, package(manifest, {"images/y.png": PNG + b"other", "images/z.png": PNG}))
    assert second.duplicate and second.paper_id == first.paper_id
    assert len(folders(bank_app)) == 1


def test_package_filename_cannot_inject_response_headers(bank_app, manifest):
    with bank_app.app_context(), pytest.raises(bank.PackageError, match="控制字符"):
        bank.import_package(a.get_db(), bank_app.config["STORAGE_DIR"], package(manifest),
                            package_name="paper\r\nunsafe.zip", imported_by=1)
    assert_empty(bank_app)


def test_corrupt_deflate_stream_returns_package_error(bank_app, manifest):
    manifest["questions"][0]["stem_image"] = "images/stem.png"
    data = package(manifest, {"images/stem.png": PNG})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        image = archive.getinfo("images/stem.png")
        offset = image.header_offset + 30 + len(image.filename.encode()) + len(image.extra)
    corrupt = bytearray(data)
    corrupt[offset] = 7  # DEFLATE 的保留块类型，不改动 JSON 清单。
    with pytest.raises(bank.PackageError, match="损坏"):
        import_zip(bank_app, bytes(corrupt))
    assert_empty(bank_app)


def test_unpaired_json_surrogates_are_rejected_before_storage(bank_app, manifest):
    manifest["questions"][0]["extra"] = "\ud800"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    with pytest.raises(bank.PackageError, match="UTF-8"):
        import_zip(bank_app, output.getvalue())
    assert_empty(bank_app)


def paper_state(application, paper_id):
    with application.app_context():
        db = a.get_db()
        return bank.get_paper(db, paper_id), bank.paper_questions(db, paper_id)["rows"]


def edit_paper(application, paper_id, changes, *, actor=2, version=None):
    with application.app_context():
        db = a.get_db()
        version = version or bank.get_paper(db, paper_id)["content_hash"]
        return bank.edit_paper(db, application.config["STORAGE_DIR"], paper_id, changes,
                               edited_by=actor, expected_version=version)


def edit_question(application, question_id, changes, *, actor=2, version=None, uploads=None):
    with application.app_context():
        db = a.get_db()
        question = bank.get_question(db, question_id)
        version = version or bank.get_paper(db, question["paper_id"])["content_hash"]
        return bank.edit_question(db, application.config["STORAGE_DIR"], question_id, changes,
                                  edited_by=actor, expected_version=version, uploads=uploads)


def question_form(application, question_id, changes=None, *, version=None):
    with application.app_context():
        db = a.get_db()
        question = bank.get_question(db, question_id)
        paper = bank.get_paper(db, question["paper_id"])
        parts = list(bank.walk_parts(question["data"]))
    data = {"_csrf": "regression-token", "version": version or paper["content_hash"], "part_count": str(len(parts))}
    for index, part in enumerate(parts):
        prefix = f"part_{index}_"
        data[prefix + "key"] = part["key"]
        for field, value in (changes or {}).get(part["key"], {}).items():
            data[prefix + field] = "\n".join(value) if field == "tags" and isinstance(value, list) else value
    return data


@pytest.mark.parametrize("teacher_id", [2, 6])
def test_all_teachers_can_import_zip_and_download_example(bank_app, manifest, client_for, route_url, teacher_id):
    teacher = client_for(teacher_id)
    form = teacher.get(route_url("system_bank_import"))
    assert form.status_code == 200
    assert 'href="/admin/users"' not in form.get_data(as_text=True)
    assert teacher.get(route_url("system_bank_template")).status_code == 200
    assert "导入 ZIP 试卷" in teacher.get(route_url("system_bank")).get_data(as_text=True)
    response = teacher.post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                            "package": (io.BytesIO(package(manifest)), "teacher.zip")})
    assert response.status_code == 302
    with bank_app.app_context():
        paper = dict(a.get_db().execute("SELECT * FROM system_bank_papers").fetchone())
        assert paper["imported_by"] == teacher_id
    source_url = route_url("system_bank_file", pid=paper["id"], filename="source.zip")
    assert teacher.get(source_url).status_code == 404
    assert client_for(6 if teacher_id == 2 else 2).get(source_url).status_code == 404
    assert client_for(1).get(source_url).status_code == 404


def test_teachers_edit_shared_paper_and_preserve_indices_and_review_state(bank_app, manifest):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    before, questions = paper_state(bank_app, result.paper_id)
    with bank_app.app_context():
        db = a.get_db()
        bank.collect_for_review(db, 3, [questions[1]["id"]])
        db.execute("UPDATE student_bank_question_reviews SET status='reviewed'")
        db.commit()
    updated = edit_paper(bank_app, result.paper_id, {"title": "修订后的数学试卷", "subject": "数学", "year": "2026",
                         "exam_type": "模拟考试", "exam_date": "2026-06-07", "full_score": "120", "description": "教师修订"}, actor=6)
    after, current = paper_state(bank_app, result.paper_id)
    assert after["id"] == before["id"] == updated["id"]
    assert [q["id"] for q in current] == [q["id"] for q in questions]
    assert after["imported_by"] == 2
    assert (after["subject"], after["year"], after["exam_type"], after["full_score"]) == ("数学", 2026, "模拟考试", 120)
    assert after["content_hash"] != before["content_hash"]
    assert after["source_content_hash"] == before["source_content_hash"]
    with bank_app.app_context():
        assert bank.tree(a.get_db())[0]["name"] == "数学"
        assert bank.list_papers(a.get_db(), q="修订后的")["total"] == 1
        assert a.get_db().execute("SELECT status FROM student_bank_question_reviews").fetchone()[0] == "reviewed"


def test_mother_and_child_edits_update_search_tags_and_difficulty_without_rebuilding(bank_app, manifest):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    before, questions = paper_state(bank_app, result.paper_id)
    target = questions[1]
    edit_question(bank_app, target["id"], {"q1": {"source_no": "13", "stem": "修订后的公共电路题干", "answer": "公共答案"},
                  "q1.1": {"stem": "修订后的小问", "answer": "新参考答案", "solution": "详细解析", "method": "代入求解",
                           "tags": ["电流计算"], "difficulty": "5"},
                  "q1.2": {"tags": ["串联电路", "电阻"]}}, actor=6)
    after, current = paper_state(bank_app, result.paper_id)
    edited = current[1]
    assert edited["id"] == target["id"] and edited["index_code"] == target["index_code"]
    assert edited["source_key"] == "q1" and edited["question_no"] == "13"
    assert edited["data"]["subquestions"][0]["key"] == "q1.1"
    assert edited["data"]["subquestions"][0]["solution"] == "详细解析"
    assert edited["difficulty"] == 5 and edited["difficulty_source"] == "subquestions"
    assert current[0] == questions[0]
    assert after["source_content_hash"] == before["source_content_hash"]
    with bank_app.app_context():
        db = a.get_db()
        assert bank.search_questions(db, tags=["电流计算", "电阻"], difficulty_min=5)["total"] == 1
        assert bank.search_questions(db, q="修订后的小问")["rows"][0]["id"] == target["id"]
        assert bank.search_questions(db, tags="欧姆定律")["total"] == 0
        assert db.execute("SELECT category FROM system_bank_question_tags WHERE tag='串联电路'").fetchone()[0] == "电学"
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 0


def test_question_editor_prefills_existing_content_and_saves_for_other_teachers(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    paper, questions = paper_state(bank_app, result.paper_id)
    target = questions[1]
    teacher = client_for(6)
    url = route_url("system_bank_question_edit", qid=target["id"])
    page = teacher.get(url)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "已知电路电压 U 和电阻 R。" in html and "$I=U/R$" in html
    assert 'name="part_1_key" value="q1.1"' in html
    assert 'data-upload-mode="defer"' in html and 'data-bank-image-pending' in html
    assert 'id="exam-preview"' in html and "exam_workspace.js" in html
    response = teacher.post(url, data=question_form(bank_app, target["id"], {"q1.1": {"stem": "通过表单修订", "tags": ["新的知识点"]}}))
    assert response.status_code == 302
    assert "通过表单修订" in teacher.get(response.location).get_data(as_text=True)
    source_url = route_url("system_bank_file", pid=paper["id"], filename="source.zip")
    assert teacher.get(source_url).status_code == 404  # 原始 ZIP 不再落盘，也不可下载


def test_paper_preview_edits_inline_and_returns_to_same_page(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    paper, questions = paper_state(bank_app, result.paper_id)
    target = questions[1]
    teacher = client_for(6)
    page_url = route_url("system_bank_paper", pid=result.paper_id)
    html = teacher.get(page_url).get_data(as_text=True)
    assert f'data-bank-editor-toggle="edit-{target["id"]}"' in html
    assert 'name="return_to" value="paper"' in html
    assert 'name="part_1_key" value="q1.1"' in html
    assert 'id="exam-preview"' in html and "exam_workspace.js" in html
    data = question_form(bank_app, target["id"], {"q1.2": {"stem": "整卷页直接修订"}})
    data.update({"return_to": "paper", "return_page": "1"})
    response = teacher.post(route_url("system_bank_question_edit", qid=target["id"]), data=data)
    assert response.status_code == 302
    assert response.location == page_url + "?page=1"
    assert "整卷页直接修订" in teacher.get(response.location).get_data(as_text=True)


def test_paper_inline_edit_conflict_reopens_editor_with_draft(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    old, questions = paper_state(bank_app, result.paper_id)
    target = questions[1]
    edit_paper(bank_app, result.paper_id, {"title": "另一教师最新标题"}, actor=2)
    data = question_form(bank_app, target["id"], {"q1.1": {"stem": "整卷页未保存草稿"}}, version=old["content_hash"])
    data.update({"return_to": "paper", "return_page": "1"})
    response = client_for(6).post(route_url("system_bank_question_edit", qid=target["id"]), data=data)
    assert response.status_code == 409
    html = response.get_data(as_text=True)
    assert "整卷页未保存草稿" in html
    assert 'aria-expanded="true"' in html
    assert f'id="edit-{target["id"]}"' in html


def test_paper_rows_expose_capture_and_delete_without_opening_editor(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    paper, questions = paper_state(bank_app, result.paper_id)
    target = questions[0]
    edit_question(bank_app, target["id"], {}, uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(PNG), "crop.png")]}})
    paper, _ = paper_state(bank_app, result.paper_id)
    html = client_for(6).get(route_url("system_bank_paper", pid=result.paper_id)).get_data(as_text=True)
    upload_path = route_url("system_bank_question_image_upload", qid=target["id"])
    delete_path = route_url("system_bank_question_image_delete", qid=target["id"])
    # 行内图片槽直接可用，不依赖展开「编辑本题」。
    assert f'data-upload-url="{upload_path}"' in html
    assert 'data-append-images="1"' in html and "✂ 动态截图" in html and "📋 粘贴" in html
    assert f'data-bank-paper-version="{paper["content_hash"]}"' in html
    # 已有截图带删除按钮，删除指向本卷题目接口。
    assert "data-bank-image-delete" in html
    assert f'data-delete-url="{delete_path}"' in html


def test_inline_image_upload_and_single_image_delete(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    paper, questions = paper_state(bank_app, result.paper_id)
    target = questions[0]
    teacher = client_for(6)
    upload_url = route_url("system_bank_question_image_upload", qid=target["id"])
    first = teacher.post(upload_url, data={"_csrf": "regression-token", "question_key": "q0", "field": "stem_image",
                                           "version": paper["content_hash"], "file": (io.BytesIO(PNG), "first.png")})
    assert first.status_code == 200
    first_data = first.get_json()
    assert first_data["ok"] and first_data["name"].endswith(".png")
    assert teacher.get(first_data["url"]).status_code == 200
    second = teacher.post(upload_url, data={"_csrf": "regression-token", "question_key": "q0", "field": "stem_image",
                                            "version": first_data["version"], "file": (io.BytesIO(PNG), "second.png")})
    assert second.status_code == 200
    second_data = second.get_json()
    with bank_app.app_context():
        question = bank.get_question(a.get_db(), target["id"])
        assert question["data"]["stem_images"] == [first_data["name"], second_data["name"]]
    delete_url = route_url("system_bank_question_image_delete", qid=target["id"])
    removed = teacher.post(delete_url, headers={"X-CSRF-Token": "regression-token"},
                           json={"question_key": "q0", "field": "stem_image",
                                 "path": first_data["name"], "version": second_data["version"]})
    assert removed.status_code == 200
    assert removed.get_json()["remaining"] == 1
    with bank_app.app_context():
        question = bank.get_question(a.get_db(), target["id"])
        assert question["data"]["stem_images"] == [second_data["name"]]
    # 过期版本不能覆盖其他教师的修改。
    stale = teacher.post(delete_url, headers={"X-CSRF-Token": "regression-token"},
                         json={"question_key": "q0", "field": "stem_image",
                               "path": second_data["name"], "version": paper["content_hash"]})
    assert stale.status_code == 409
    with bank_app.app_context():
        question = bank.get_question(a.get_db(), target["id"])
        assert question["data"]["stem_images"] == [second_data["name"]]


def test_paper_editor_saves_metadata_and_ignores_forged_importer(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest), imported_by=2)
    before, _ = paper_state(bank_app, result.paper_id)
    teacher = client_for(6)
    url = route_url("system_bank_paper_edit", pid=result.paper_id)
    assert teacher.get(url).status_code == 200
    response = teacher.post(url, data={"_csrf": "regression-token", "version": before["content_hash"],
                           "subject": "数学", "year": "2026", "exam_type": "高考", "imported_by": "6"})
    assert response.status_code == 302
    after, _ = paper_state(bank_app, result.paper_id)
    assert after["title"] == before["title"] and after["imported_by"] == 2
    assert after["subject"] == "数学"


def test_stale_edit_returns_conflict_keeps_draft_and_does_not_overwrite(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    old, questions = paper_state(bank_app, result.paper_id)
    target = questions[1]
    edit_paper(bank_app, result.paper_id, {"title": "另一教师最新标题"}, actor=2)
    data = question_form(bank_app, target["id"], {"q1": {"stem": "未保存的本地草稿"}}, version=old["content_hash"])
    response = client_for(6).post(route_url("system_bank_question_edit", qid=target["id"]), data=data)
    assert response.status_code == 409
    html = response.get_data(as_text=True)
    assert "未保存的本地草稿" in html and f'name="version" value="{old["content_hash"]}"' in html
    current, after = paper_state(bank_app, result.paper_id)
    assert current["title"] == "另一教师最新标题" and after[1]["stem"] == target["stem"]
    response = client_for(6).post(route_url("system_bank_paper_edit", pid=result.paper_id),
                                 data={"_csrf": "regression-token", "version": old["content_hash"], "title": "旧草稿标题"})
    assert response.status_code == 409


@pytest.mark.parametrize("changes", [{"title": ""}, {"year": "2101"}, {"full_score": "nan"}, {"imported_by": 6}])
def test_invalid_paper_edits_leave_data_unchanged(bank_app, manifest, changes):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    with pytest.raises(bank.PackageError):
        edit_paper(bank_app, result.paper_id, changes)
    after, current = paper_state(bank_app, result.paper_id)
    assert before == after and current == questions


@pytest.mark.parametrize("changes", [{"foreign_key": {"stem": "越界"}}, {"q0": {"key": "new_key"}},
                                     {"q0": {"subquestions": []}}, {"q0": {"stem": ""}},
                                     {"q0": {"difficulty": "6"}}, {"q0": {"stem_images": ["source.zip"]}}])
def test_invalid_question_edits_never_change_keys_or_partial_records(bank_app, manifest, changes):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    with pytest.raises(bank.PackageError):
        edit_question(bank_app, questions[0]["id"], changes)
    after, current = paper_state(bank_app, result.paper_id)
    assert before == after and current == questions


def test_student_disabled_teacher_and_missing_csrf_cannot_edit(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    for endpoint, values in (("system_bank_paper_edit", {"pid": result.paper_id}),
                             ("system_bank_question_edit", {"qid": questions[0]["id"]})):
        response = client_for(3).post(route_url(endpoint, **values), data={"_csrf": "regression-token", "version": before["content_hash"]})
        assert response.status_code == 403
        response = client_for(2).post(route_url(endpoint, **values), data={"version": before["content_hash"]})
        assert response.status_code == 302
    with bank_app.app_context():
        a.get_db().execute("UPDATE users SET active=0 WHERE id=2")
        a.get_db().commit()
    for actor in (2, 3):
        with pytest.raises(bank.PackageError):
            edit_paper(bank_app, result.paper_id, {"title": "不允许保存"}, actor=actor)
    assert paper_state(bank_app, result.paper_id)[0] == before


def test_question_form_rejects_foreign_part_key(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    data = question_form(bank_app, questions[1]["id"], {"q1": {"stem": "不应保存"}})
    data["part_0_key"] = "q0"
    response = client_for(2).post(route_url("system_bank_question_edit", qid=questions[1]["id"]), data=data)
    assert response.status_code == 400
    assert paper_state(bank_app, result.paper_id)[0] == before


def test_image_edits_are_atomic_and_keep_original_zip_and_old_files(bank_app, manifest, client_for, route_url):
    manifest["questions"][0]["stem_image"] = "images/stem.png"
    original = package(manifest, {"images/stem.png": PNG})
    result = import_zip(bank_app, original, imported_by=2)
    paper, questions = paper_state(bank_app, result.paper_id)
    target = questions[0]
    old_image = target["data"]["stem_images"][0]
    data = question_form(bank_app, target["id"])
    data.update({"part_0_stem_images_present": "1", "part_0_stem_images_upload":
                 (io.BytesIO(PNG + b"new-synthetic-figure"), "replacement.png")})
    response = client_for(6).post(route_url("system_bank_question_edit", qid=target["id"]), data=data)
    assert response.status_code == 302
    current, edited = paper_state(bank_app, result.paper_id)
    new_image = edited[0]["data"]["stem_images"][0]
    assert new_image != old_image and new_image.startswith("image_edit_")
    url = route_url("system_bank_file", pid=paper["id"], filename=new_image)
    assert client_for(2).get(url).data == PNG + b"new-synthetic-figure"
    directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
    assert (directory / old_image).read_bytes() == PNG
    assert not (directory / "source.zip").exists()
    assert current["source_content_hash"] == paper["source_content_hash"]
    assert len(folders(bank_app)) == 1


@pytest.mark.parametrize("filename,payload", [("bad.png", b"<html>not-an-image</html>"), ("paper.pdf", PDF)])
def test_invalid_edit_uploads_are_rejected_without_changes(bank_app, manifest, filename, payload):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    with pytest.raises(bank.PackageError):
        edit_question(bank_app, questions[0]["id"], {"q0": {"stem": "不应保存"}},
                      uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(payload), filename=filename)]}})
    after, current = paper_state(bank_app, result.paper_id)
    assert before == after and questions == current and len(folders(bank_app)) == 1


def test_edit_upload_size_and_count_limits_rollback_prepared_files(bank_app, manifest, monkeypatch):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    monkeypatch.setattr(bank, "MAX_EDIT_IMAGES", 1)
    files = [FileStorage(io.BytesIO(PNG), filename="one.png"), FileStorage(io.BytesIO(PNG), filename="two.png")]
    with pytest.raises(bank.PackageError):
        edit_question(bank_app, questions[0]["id"], {}, uploads={"q0": {"stem_images": files}})
    monkeypatch.setattr(bank, "MAX_EDIT_IMAGE_BYTES", 16)
    with pytest.raises(bank.PackageError):
        edit_question(bank_app, questions[0]["id"], {}, uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(PNG), filename="large.png")]}})
    assert paper_state(bank_app, result.paper_id)[0] == before
    directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / before["storage_key"]
    assert {file.name for file in directory.iterdir()} == set()


def test_edit_commit_failure_restores_tags_and_removes_only_new_images(bank_app, manifest):
    class FailCommit:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, key):
            return getattr(self.db, key)

        def commit(self):
            raise sqlite3.OperationalError("synthetic edit commit failure")

    manifest["questions"][0]["stem_image"] = "images/stem.png"
    result = import_zip(bank_app, package(manifest, {"images/stem.png": PNG}))
    before, questions = paper_state(bank_app, result.paper_id)
    directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / before["storage_key"]
    files_before = {file.name for file in directory.iterdir()}
    with bank_app.app_context(), pytest.raises(sqlite3.OperationalError):
        bank.edit_question(FailCommit(a.get_db()), bank_app.config["STORAGE_DIR"], questions[0]["id"],
                           {"q0": {"tags": ["新标签"], "stem": "失败草稿"}}, edited_by=2, expected_version=before["content_hash"],
                           uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(PNG), filename="new.png")]}})
    after, current = paper_state(bank_app, result.paper_id)
    assert before == after and current == questions
    assert {file.name for file in directory.iterdir()} == files_before and len(folders(bank_app)) == 1


def test_original_and_repacked_zip_do_not_revert_edits_or_duplicate_indices(bank_app, manifest):
    original = package(manifest)
    result = import_zip(bank_app, original, imported_by=2)
    edit_paper(bank_app, result.paper_id, {"title": "保留最新编辑"}, actor=6)
    edited, questions = paper_state(bank_app, result.paper_id)
    again = import_zip(bank_app, original, imported_by=6)
    manifest["export_time"] = "repacked after editing"
    repacked = import_zip(bank_app, package(manifest), imported_by=6)
    assert again.duplicate and repacked.duplicate
    assert again.paper_id == repacked.paper_id == result.paper_id
    current, after = paper_state(bank_app, result.paper_id)
    assert current == edited and after == questions and current["imported_by"] == 2


def test_duplicate_material_edit_is_rejected_without_merging_ids(bank_app, manifest):
    first = import_zip(bank_app, package(manifest))
    manifest["exam"]["title"] = "另一份试卷"
    second = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, second.paper_id)
    with pytest.raises(bank.PackageError, match="重复"):
        edit_paper(bank_app, second.paper_id, {"title": "2024 年物理期中 ExamABC"})
    after, current = paper_state(bank_app, second.paper_id)
    assert before == after and questions == current
    assert first.paper_id != second.paper_id


def test_edit_migration_preserves_original_hash_ids_reviews_and_legacy_assets(bank_app, manifest):
    manifest["questions"][0]["stem_image"] = "images/stem.png"
    result = import_zip(bank_app, package(manifest, {"images/stem.png": PNG}))
    before, questions = paper_state(bank_app, result.paper_id)
    with bank_app.app_context():
        db = a.get_db()
        bank.collect_for_review(db, 3, [questions[0]["id"]])
        db.execute("UPDATE system_bank_papers SET assets_json=? WHERE id=?",
                   (json.dumps([{key: value for key, value in asset.items() if key != "sha256"} for asset in json.loads(before["assets_json"])]), result.paper_id))
        db.execute("DROP INDEX idx_system_bank_source_hash")
        db.execute("ALTER TABLE system_bank_papers DROP COLUMN source_content_hash")
        db.execute("ALTER TABLE system_bank_papers DROP COLUMN updated_at")
        db.execute("ALTER TABLE system_bank_questions DROP COLUMN updated_at")
        db.commit()
        a.init_db()
        a.init_db()
        migrated = bank.get_paper(db, result.paper_id)
        assert migrated["source_content_hash"] == before["content_hash"]
        assert migrated["updated_at"] == migrated["created_at"]
        assert db.execute("SELECT question_id FROM student_bank_question_reviews").fetchone()[0] == questions[0]["id"]
    edited = edit_paper(bank_app, result.paper_id, {"description": "首次编辑补充附件摘要"})
    assert all("sha256" in asset for asset in json.loads(edited["assets_json"]))


def test_version_is_checked_again_after_image_preparation(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    prepare = bank._prepare_edit_images

    def concurrent_edit(*args, **kwargs):
        assets = prepare(*args, **kwargs)
        # Another independent connection commits while this editor has not yet
        # acquired the write lock. No sleeps or timing assumptions are needed.
        with sqlite3.connect(bank_app.config["DB_PATH"]) as other:
            other.row_factory = sqlite3.Row
            bank.edit_paper(other, bank_app.config["STORAGE_DIR"], result.paper_id,
                           {"description": "并发保存的新说明"}, edited_by=6, expected_version=before["content_hash"])
        return assets

    with mock.patch.object(bank, "_prepare_edit_images", side_effect=concurrent_edit), pytest.raises(bank.EditConflict):
        edit_question(bank_app, questions[0]["id"], {"q0": {"stem": "过期的母题草稿"}},
                      uploads={"q0": {"stem_images": [FileStorage(io.BytesIO(PNG), filename="new.png")]}})
    current, after = paper_state(bank_app, result.paper_id)
    assert current["description"] == "并发保存的新说明" and after[0]["stem"] == questions[0]["stem"]
    directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / before["storage_key"]
    assert {file.name for file in directory.iterdir()} == set()
    assert len(folders(bank_app)) == 1


def test_partial_image_move_failure_rolls_back_database_and_new_files(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    before, questions = paper_state(bank_app, result.paper_id)
    rename, moved = bank.os.rename, []

    def fail_second(source, destination):
        if moved:
            raise OSError("synthetic image move failure")
        rename(source, destination)
        moved.append(destination)

    files = [FileStorage(io.BytesIO(PNG), filename="one.png"), FileStorage(io.BytesIO(PNG), filename="two.png")]
    with mock.patch.object(bank.os, "rename", side_effect=fail_second), pytest.raises(OSError):
        edit_question(bank_app, questions[0]["id"], {"q0": {"stem": "失败草稿"}}, uploads={"q0": {"stem_images": files}})
    after, current = paper_state(bank_app, result.paper_id)
    assert before == after and current == questions
    directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / before["storage_key"]
    assert {file.name for file in directory.iterdir()} == set()
    assert len(folders(bank_app)) == 1


def test_edit_does_not_commit_or_discard_an_existing_transaction(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    before, _ = paper_state(bank_app, result.paper_id)
    with bank_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO settings(teacher_id,key,value) VALUES(2,'pending-editor-work','preserve')")
        with pytest.raises(RuntimeError, match="事务"):
            bank.edit_paper(db, bank_app.config["STORAGE_DIR"], result.paper_id, {"title": "不保存"},
                           edited_by=2, expected_version=before["content_hash"])
        assert db.in_transaction
        assert db.execute("SELECT value FROM settings WHERE key='pending-editor-work'").fetchone()[0] == "preserve"
        db.rollback()
