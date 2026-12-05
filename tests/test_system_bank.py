"""系统题库使用合成 ZIP 和隔离数据库，不访问教学数据或真实模型。"""
import base64
import io
import json
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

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


def import_zip(application, data, **options):
    with application.app_context():
        return bank.import_package(a.get_db(), application.config["STORAGE_DIR"], data,
                                   package_name="合成试卷.zip", imported_by=1, **options)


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
        assert set(path.name for path in directory.iterdir()) == {"exam.pdf", "answer.pdf", "image_0001.png", "image_0002.png", "source.zip"}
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


def test_http_import_and_readonly_pages(bank_app, manifest, client_for, route_url):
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
    with bank_app.app_context():
        qid = a.get_db().execute("SELECT id FROM system_bank_questions ORDER BY id LIMIT 1").fetchone()[0]
    assert teacher.get(route_url("system_bank_question", qid=qid)).status_code == 200
    listing = teacher.get(route_url("system_bank", q="2024 examabc", subject="物理", year=2024)).get_data(as_text=True)
    assert "共 1 份" in listing and "试卷目录" in listing and "学生检索" in listing
    assert admin.get(route_url("system_bank_import")).status_code == 200


def test_routes_deny_students_anonymous_and_teacher_writes(bank_app, manifest, client_for, route_url):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        qid = bank.paper_questions(a.get_db(), result.paper_id)["rows"][0]["id"]
    for endpoint, values in (("system_bank", {}), ("system_bank_paper", {"pid": result.paper_id}),
                             ("system_bank_question", {"qid": qid}), ("system_bank_template", {}), ("system_bank_import", {})):
        url = route_url(endpoint, **values)
        assert client_for(3).get(url).status_code == 403
        assert bank_app.test_client().get(url).status_code == 302
    for user_id in (2, 3):
        response = client_for(user_id).post(route_url("system_bank_import"), data={"_csrf": "regression-token",
                                             "package": (io.BytesIO(package(manifest)), "x.zip")})
        assert response.status_code == 403


def test_assets_have_explicit_whitelist_and_source_zip_is_admin_only(bank_app, manifest, client_for, route_url):
    manifest["files"] = {"exam_pdf": "exam.pdf"}
    result = import_zip(bank_app, package(manifest, {"exam.pdf": PDF, "ai_history.json": b'{}'}))
    pdf_url = route_url("system_bank_file", pid=result.paper_id, filename="exam.pdf")
    assert client_for(2).get(pdf_url).data == PDF
    assert client_for(3).get(pdf_url).status_code == 403
    assert bank_app.test_client().get(pdf_url).status_code == 302
    source_url = route_url("system_bank_file", pid=result.paper_id, filename="source.zip")
    assert client_for(2).get(source_url).status_code == 403
    source = client_for(1).get(source_url)
    assert source.status_code == 200 and "attachment" in source.headers["Content-Disposition"]
    assert source.headers["Cache-Control"] == "private, no-store"
    for filename in ("manifest.json", "ai_history.json", "outside.pdf"):
        assert client_for(2).get(route_url("system_bank_file", pid=result.paper_id, filename=filename)).status_code == 404
    with bank_app.app_context():
        key = bank.get_paper(a.get_db(), result.paper_id)["storage_key"]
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
    backup = tmp_path / "complete.zip"
    with bank_app.app_context():
        db = a.get_db()
        qid = bank.paper_questions(db, result.paper_id)["rows"][0]["id"]
        bank.collect_for_review(db, 3, [qid])
        db.commit()
        paper = bank.get_paper(db, result.paper_id)
        backup_manifest = a._build_backup_zip(str(backup))
        assert backup_manifest["counts"]["system_bank_papers"] == 1
        assert backup_manifest["counts"]["student_bank_question_reviews"] == 1
        restored = tmp_path / "restored"
        database, error = a._extract_backup_zip(str(backup), str(restored))
        assert error is None
    with zipfile.ZipFile(backup) as archive:
        assert f"uploads/system_bank/{paper['storage_key']}/source.zip" in archive.namelist()
        assert not any(".import_synthetic" in name for name in archive.namelist())
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id FROM system_bank_papers").fetchone()[0] == result.paper_id
        assert db.execute("SELECT question_id,status FROM student_bank_question_reviews").fetchone() == (qid, "open")
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0] == 5
    assert (restored / "uploads" / "system_bank" / paper["storage_key"] / "source.zip").is_file()
    assert (staging / "pending.zip").is_file()  # backup does not delete uncommitted files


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
    ("admin", "系统题库怎么从 ZIP 导入", "没有手动建题"),
    ("teacher", "系统题库可以直接添加题目吗", "只有管理员"),
    ("student", "系统题库可以搜索试题加入错题本吗", "尚未开放"),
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
