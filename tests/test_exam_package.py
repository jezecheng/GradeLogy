"""Exam package AI provenance, private payloads and offline round-trip tests."""
import hashlib
import io
import json
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

import app as a
from utilities import ai_debug, exam_package


def read_package(data):
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        history = json.loads(bundle.read("ai_history.json"))
        return manifest, history, {name: bundle.read(name) for name in bundle.namelist()}


def make_package(manifest, files=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in (files or {}).items():
            bundle.writestr(name, data)
    return output.getvalue()


def legacy_manifest():
    return {"version": "1.0", "exam": {"title": "旧版合成试卷", "full_score": 2},
            "files": {"exam_pdf": None, "answer_pdf": None},
            "questions": [{"key": "q0", "no": "1", "stem": "合成题干"}], "images": []}


def record_history(application, teacher_id=2, operation_type="exam_scope", with_payloads=False):
    """Use the real usage recorder with synthetic data, never call a provider."""
    request = json.dumps({"model": "configured-model", "messages": [
        {"role": "user", "content": "合成试卷 sk-synthetic-secret"}]}).encode()
    response = json.dumps({"id": "synthetic-request-id", "model": "response-model",
                           "usage": {"prompt_tokens": 100, "completion_tokens": 25,
                                     "total_tokens": 125}}).encode()
    with application.app_context():
        operation = a._start_ai_operation(teacher_id, operation_type, "configured-model",
                                         course_id=10, resource_key="exam:50")
        db = a.get_db()
        db.execute("UPDATE ai_operations SET exam_id=50 WHERE id=?", (operation["id"],))
        db.commit()
        for attempt in (1, 2):
            event = {"call_key": "synthetic-call", "attempt": attempt,
                     "request_kind": "chat", "stage": "exam_scope_text:1p",
                     "status": "error" if attempt == 1 else "success",
                     "http_status": 429 if attempt == 1 else 200,
                     "model": "" if attempt == 1 else "response-model",
                     "provider_request_id": f"synthetic-request-{attempt}",
                     "prompt_tokens": None if attempt == 1 else 100,
                     "completion_tokens": None if attempt == 1 else 25,
                     "total_tokens": None if attempt == 1 else 125,
                     "cached_tokens": None if attempt == 1 else 10,
                     "reasoning_tokens": None if attempt == 1 else 3,
                     "error": "限流" if attempt == 1 else "",
                     "_debug_secrets": ("sk-synthetic-secret",)}
            if with_payloads:
                event.update(request_body=request, response_body=response)
            operation["usage_hook"](event)
        a._finish_ai_operation(operation, "success")
    return operation["id"], request.replace(b"sk-synthetic-secret", b"[REDACTED]"), response


def export(application, exam_id=50, teacher_id=2, **options):
    with application.app_context():
        db = a.get_db()
        exam = db.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        questions = json.loads(exam["scope_candidates"] or "[]")
        return exam_package.export_exam_package(
            exam, questions, application.config["STORAGE_DIR"], db=db,
            teacher_id=teacher_id, **options)


def import_package(application, data, teacher_id=2):
    with application.app_context():
        return exam_package.import_exam_package(
            data, application.config["STORAGE_DIR"], 10, a.get_db(), teacher_id=teacher_id)


def test_metadata_history_round_trip_preserves_usage_without_rebilling(teaching_app):
    source_id, _, _ = record_history(teaching_app)
    # Student grading and another teacher's private operation are not paper material.
    record_history(teaching_app, operation_type="exam_grading")
    record_history(teaching_app, teacher_id=6)
    data = export(teaching_app)
    manifest, history, files = read_package(data)
    assert manifest["version"] == "1.1"
    assert not any(name.startswith("ai_payloads/") for name in files)
    assert history["summary"]["operation_count"] == 1
    assert history["summary"]["request_count"] == 2
    assert history["summary"]["total_tokens"] == 125
    assert history["summary"]["unknown_usage_count"] == 1
    assert history["operations"][0]["source_operation_id"] == source_id
    assert history["operations"][0]["events"][0]["total_tokens"] is None
    assert history["operations"][0]["events"][1]["model"] == "response-model"
    assert {row["model"] for row in history["summary"]["models"]} == {
        "configured-model", "response-model"}
    assert "teacher_id" not in history["operations"][0]

    with teaching_app.app_context():
        before = tuple(a.get_db().execute(
            "SELECT (SELECT COUNT(*) FROM ai_operations),"
            "(SELECT COUNT(*) FROM ai_usage_events)").fetchone())
    exam_id, error = import_package(teaching_app, data)
    assert error is None
    with teaching_app.app_context():
        db = a.get_db()
        assert tuple(db.execute("SELECT (SELECT COUNT(*) FROM ai_operations),"
                                "(SELECT COUNT(*) FROM ai_usage_events)").fetchone()) == before
        stored = json.loads(db.execute("SELECT ai_history FROM exams WHERE id=?",
                                       (exam_id,)).fetchone()[0])
        assert stored["_import"]["teacher_id"] == 2
        assert stored["summary"]["request_count"] == 2
    _, reexported, _ = read_package(export(teaching_app, exam_id))
    assert reexported["summary"] == history["summary"]
    assert "_import" not in reexported


def test_full_payload_round_trip_keeps_safe_bytes_and_private_storage(teaching_app):
    _, expected_request, expected_response = record_history(teaching_app, with_payloads=True)
    data = export(teaching_app, include_ai_payloads=True)
    _, history, files = read_package(data)
    event = history["operations"][0]["events"][1]
    assert files[event["files"]["request"]["path"]] == expected_request
    assert files[event["files"]["response"]["path"]] == expected_response
    assert event["files"]["request"]["sha256"] == hashlib.sha256(expected_request).hexdigest()
    assert b"sk-synthetic-secret" not in b"".join(files.values())

    exam_id, error = import_package(teaching_app, data)
    assert error is None
    assert not list(Path(teaching_app.config["STORAGE_DIR"]).rglob("*request*"))
    _, again, again_files = read_package(export(teaching_app, exam_id, include_ai_payloads=True))
    again_event = again["operations"][0]["events"][1]
    assert again_files[again_event["files"]["request"]["path"]] == expected_request
    assert again_files[again_event["files"]["response"]["path"]] == expected_response
    assert "stored_path" not in json.dumps(again)


def test_export_to_file_streams_payloads_and_returns_manifest(teaching_app, tmp_path):
    record_history(teaching_app, with_payloads=True)
    with teaching_app.app_context(), (tmp_path / "streamed.zip").open("w+b") as output:
        db = a.get_db()
        exam = db.execute("SELECT * FROM exams WHERE id=50").fetchone()
        manifest = exam_package.export_exam_package(
            exam, json.loads(exam["scope_candidates"]), teaching_app.config["STORAGE_DIR"],
            db=db, teacher_id=2, include_ai_payloads=True, output=output)
        assert manifest["ai_summary"]["request_count"] == 2
        output.seek(0)
        assert exam_package.validate_exam_package(output)[0]


def test_old_package_import_has_no_fabricated_history(teaching_app):
    exam_id, error = import_package(teaching_app, make_package(legacy_manifest()))
    assert error is None
    _, history, _ = read_package(export(teaching_app, exam_id))
    assert history["operations"] == []
    assert history["summary"]["request_count"] == 0
    assert history["summary"]["total_tokens"] is None


def test_nullable_optional_exam_fields_produce_a_valid_package(tmp_path):
    data = exam_package.export_exam_package(
        {"title": "合成试卷", "description": None, "exam_date": None, "full_score": None},
        [], str(tmp_path))
    assert exam_package.validate_exam_package(data)[0]


def test_new_local_calls_append_to_imported_history_without_duplication(teaching_app):
    original, _, _ = record_history(teaching_app)
    exam_id, error = import_package(teaching_app, export(teaching_app))
    assert error is None
    new_operation, _, _ = record_history(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE ai_operations SET exam_id=?,resource_key=? WHERE id=?",
                   (exam_id, f"exam:{exam_id}", new_operation))
        db.commit()
    data = export(teaching_app, exam_id)
    _, history, _ = read_package(data)
    assert history["summary"]["request_count"] == 4
    assert history["summary"]["total_tokens"] == 250
    assert [item["source_operation_id"] for item in history["operations"]] == [original, new_operation]
    next_id, error = import_package(teaching_app, data)
    assert error is None
    _, again, _ = read_package(export(teaching_app, next_id))
    assert again["summary"] == history["summary"]


def test_external_history_keeps_unavailable_usage_unknown(teaching_app):
    manifest = legacy_manifest()
    manifest.update(version="1.1", ai_history="ai_history.json")
    history = {"format": "gradelogy-exam-ai-history-v1", "operations": [
        {"source": "external", "source_label": "外部聊天处理", "operation_type": "exam_processing",
         "model": "declared-external-model", "events": [{"attempt": 1}]}]}
    exam_id, error = import_package(teaching_app, make_package(
        manifest, {"ai_history.json": json.dumps(history)}))
    assert error is None
    _, result, _ = read_package(export(teaching_app, exam_id))
    assert result["summary"]["total_tokens"] is None
    assert result["summary"]["unknown_usage_count"] == 1
    assert result["operations"][0]["source_operation_id"] is None
    assert result["operations"][0]["events"][0]["provider_request_id"] == ""


def test_zero_tokens_are_known_not_missing(teaching_app):
    manifest = legacy_manifest()
    manifest.update(version="1.1", ai_history="ai_history.json")
    history = {"format": "gradelogy-exam-ai-history-v1", "operations": [
        {"operation_type": "exam_processing", "events": [
            {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}]}]}
    exam_id, error = import_package(teaching_app, make_package(
        manifest, {"ai_history.json": json.dumps(history)}))
    assert error is None
    _, result, _ = read_package(export(teaching_app, exam_id))
    assert result["summary"]["total_tokens"] == 0
    assert result["summary"]["unknown_usage_count"] == 0


def test_reexport_by_another_teacher_keeps_metadata_but_not_private_payloads(teaching_app):
    record_history(teaching_app, with_payloads=True)
    exam_id, error = import_package(teaching_app, export(teaching_app, include_ai_payloads=True))
    assert error is None
    _, history, files = read_package(export(teaching_app, exam_id, teacher_id=6, include_ai_payloads=True))
    assert history["summary"]["request_count"] == 2
    assert not any(name.startswith("ai_payloads/") for name in files)
    assert history["operations"][0]["events"][0]["payload_status"]["request"] == "restricted"


def test_missing_payloads_are_explicit_not_fabricated(teaching_app):
    record_history(teaching_app, with_payloads=True)
    with teaching_app.app_context():
        event = dict(a.get_db().execute("SELECT * FROM ai_usage_events ORDER BY id LIMIT 1").fetchone())
        Path(ai_debug.resolve_payload(event["operation_id"], event["request_path"])).unlink()
    _, history, _ = read_package(export(teaching_app, include_ai_payloads=True))
    assert history["operations"][0]["events"][0]["payload_status"]["request"] == "missing"
    assert history["summary"]["request_count"] == 2


def test_same_basename_images_and_repeated_imports_do_not_overwrite(teaching_app):
    root = Path(teaching_app.config["STORAGE_DIR"])
    for folder, contents in (("source_a", b"image-a"), ("source_b", b"image-b")):
        (root / folder).mkdir()
        (root / folder / "figure.png").write_bytes(contents)
    questions = [{"key": "q0", "stem": "图甲", "stem_image": "source_a/figure.png"},
                 {"key": "q1", "stem": "图乙", "stem_image": "source_b/figure.png"}]
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET scope_candidates=? WHERE id=50", (json.dumps(questions),))
        db.commit()
    data = export(teaching_app)
    for _ in range(2):
        exam_id, error = import_package(teaching_app, data)
        assert error is None
        with teaching_app.app_context():
            row = a.get_db().execute("SELECT scope_candidates FROM exams WHERE id=?", (exam_id,)).fetchone()
            imported = json.loads(row[0])
        assert (root / imported[0]["stem_image"]).read_bytes() == b"image-a"
        assert (root / imported[1]["stem_image"]).read_bytes() == b"image-b"


@pytest.mark.parametrize("field,value", [("total_tokens", -1), ("prompt_tokens", True),
                                         ("completion_tokens", "25")])
def test_invalid_usage_is_rejected_before_import(teaching_app, field, value):
    record_history(teaching_app)
    manifest, history, _ = read_package(export(teaching_app))
    history["operations"][0]["events"][0][field] = value
    data = make_package(manifest, {"ai_history.json": json.dumps(history)})
    valid, error = exam_package.validate_exam_package(data)
    assert not valid
    assert field in error
    exam_id, error = import_package(teaching_app, data)
    assert exam_id is None and error


def test_declared_totals_are_recomputed_and_import_privileges_cannot_be_forged(teaching_app):
    record_history(teaching_app)
    manifest, history, _ = read_package(export(teaching_app))
    history["summary"]["request_count"] = 999
    history["summary"]["total_tokens"] = 9999999
    history["_import"] = {"teacher_id": 6, "namespace": "../../other"}
    history["operations"][0]["events"][0]["stored_path"] = "../../other/request.json.gz"
    exam_id, error = import_package(teaching_app, make_package(
        manifest, {"ai_history.json": json.dumps(history)}))
    assert error is None
    _, result, _ = read_package(export(teaching_app, exam_id))
    assert result["summary"]["request_count"] == 2
    assert result["summary"]["total_tokens"] == 125
    assert "../../other" not in json.dumps(result)


def test_payload_hash_mismatch_rejects_package(teaching_app):
    record_history(teaching_app, with_payloads=True)
    manifest, history, files = read_package(export(teaching_app, include_ai_payloads=True))
    payload = history["operations"][0]["events"][0]["files"]["request"]["path"]
    files[payload] = b"tampered"
    files.pop("manifest.json")
    assert not exam_package.validate_exam_package(make_package(manifest, files))[0]


def test_shared_payload_references_do_not_amplify_import_disk_usage(teaching_app):
    record_history(teaching_app, with_payloads=True)
    manifest, history, files = read_package(export(teaching_app, include_ai_payloads=True))
    shared = history["operations"][0]["events"][0]["files"]["request"]
    for event in history["operations"][0]["events"]:
        event["files"] = {"request": dict(shared), "response": dict(shared)}
    data = make_package(manifest, {"ai_history.json": json.dumps(history),
                                   shared["path"]: files[shared["path"]]})
    exam_id, error = import_package(teaching_app, data)
    assert error is None
    with teaching_app.app_context():
        history = json.loads(a.get_db().execute("SELECT ai_history FROM exams WHERE id=?",
                                               (exam_id,)).fetchone()[0])
    paths = {descriptor["stored_path"] for event in history["operations"][0]["events"]
             for descriptor in event["files"].values()}
    assert len(paths) == 1
    assert len(list((Path(teaching_app.config["AI_DEBUG_DIR"]) / "exam_packages").rglob("*.gz"))) == 1


def test_shared_exam_answer_pdf_is_extracted_once(teaching_app):
    manifest = legacy_manifest()
    manifest["files"] = {"exam_pdf": "combined.pdf", "answer_pdf": "combined.pdf"}
    exam_id, error = import_package(teaching_app, make_package(manifest, {"combined.pdf": b"%PDF-synthetic"}))
    assert error is None
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT exam_pdf,answer_pdf FROM exams WHERE id=?", (exam_id,)).fetchone()
        assert row[0] == row[1]


@pytest.mark.parametrize("name", ["../outside.json", "/absolute.json", "ai_payloads/../../x.json",
                                  "ai_payloads\\outside.json"])
def test_unsafe_archive_paths_are_rejected(name):
    valid, error = exam_package.validate_exam_package(make_package(legacy_manifest(), {name: b"x"}))
    assert not valid and error


def test_duplicate_and_symlink_members_are_rejected():
    for mode in ("duplicate", "symlink"):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps(legacy_manifest()))
            if mode == "duplicate":
                with pytest.warns(UserWarning):
                    bundle.writestr("manifest.json", "{}")
            else:
                member = zipfile.ZipInfo("link")
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
                bundle.writestr(member, "outside")
        assert not exam_package.validate_exam_package(output.getvalue())[0]


def test_uncompressed_archive_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(exam_package, "MAX_PACKAGE_UNCOMPRESSED_BYTES", 256)
    data = make_package(legacy_manifest(), {"large.bin": b"x" * 300})
    assert not exam_package.validate_exam_package(data)[0]


def test_import_failure_rolls_back_only_its_rows_and_files(teaching_app):
    record_history(teaching_app, with_payloads=True)
    data = export(teaching_app, include_ai_payloads=True)
    root = Path(teaching_app.config["STORAGE_DIR"])
    sentinel = root / "user-owned.txt"
    sentinel.write_text("keep")
    debug_root = Path(teaching_app.config["AI_DEBUG_DIR"])
    files_before = {p.relative_to(debug_root) for p in debug_root.rglob("*") if p.is_file()}

    class FailingConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, params=()):
            if sql.startswith("UPDATE exams SET"):
                raise sqlite3.IntegrityError("synthetic final write failure")
            return self.connection.execute(sql, params)

    with teaching_app.app_context():
        db = a.get_db()
        before = db.execute("SELECT COUNT(*) FROM exams").fetchone()[0]
        db.execute("UPDATE courses SET description='pending caller change' WHERE id=10")
        exam_id, error = exam_package.import_exam_package(
            data, str(root), 10, FailingConnection(db), teacher_id=2)
        assert exam_id is None and "synthetic final write failure" in error
        assert db.execute("SELECT COUNT(*) FROM exams").fetchone()[0] == before
        assert db.execute("SELECT description FROM courses WHERE id=10").fetchone()[0] == "pending caller change"
        db.rollback()
    assert sentinel.read_text() == "keep"
    assert {p.relative_to(debug_root) for p in debug_root.rglob("*") if p.is_file()} == files_before


def test_package_page_export_and_imported_payload_access(teaching_app, client_for, route_url):
    record_history(teaching_app, with_payloads=True)
    teacher = client_for(2)
    page_url = route_url("exam_package_page", eid=50)
    page = teacher.get(page_url)
    assert page.status_code == 200
    assert "AI 履历" in page.text
    assert "response-model" in page.text
    assert 'name="include_ai_payloads"' in page.text
    assert "学生答卷" in page.text
    assert client_for(3).get(page_url).status_code == 403

    exported = teacher.get(route_url("exam_package_export", eid=50, include_ai_payloads=1))
    assert exported.status_code == 200
    response = teacher.post(route_url("exam_workspace_import"), data={
        "subject": "物理", "package": (io.BytesIO(exported.data), "paper.zip"), "_csrf": "regression-token"})
    assert response.status_code == 302
    with teaching_app.app_context():
        exam_id = a.get_db().execute("SELECT MAX(id) FROM exams").fetchone()[0]
    raw_url = route_url("exam_package_payload", eid=exam_id, operation_index=0,
                        event_index=1, kind="request")
    raw = teacher.get(raw_url)
    assert raw.status_code == 200
    assert raw.headers["Cache-Control"] == "no-store"
    assert "[REDACTED]" in raw.text
    assert "attachment" in raw.headers["Content-Disposition"]
    assert client_for(6).get(raw_url).status_code == 404
    assert client_for(3).get(raw_url).status_code == 403
    assert teaching_app.test_client().get(raw_url).status_code in (302, 401)
    assert teacher.get(route_url("exam_package_payload", eid=exam_id, operation_index=99,
                                 event_index=0, kind="request")).status_code == 404


def test_import_uses_package_limit_not_regular_attachment_limit(teaching_app, client_for, route_url):
    settings = teaching_app.config["GRADELOGY_SETTINGS"]
    settings.update(MAX_UPLOAD_MB=0, MAX_RESTORE_MB=1)
    response = client_for(2).post(route_url("exam_workspace_import"), data={
        "subject": "物理",
        "package": (io.BytesIO(make_package(legacy_manifest())), "legacy.zip"),
        "_csrf": "regression-token"})
    assert response.status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 2


def test_missing_csrf_or_student_import_cannot_create_exam(teaching_app, client_for, route_url):
    url = route_url("exam_workspace_import")
    data = make_package(legacy_manifest())
    # HTML form CSRF failures redirect with a flash; the important contract is no write.
    assert client_for(2).post(url, data={"subject": "物理", "package": (io.BytesIO(data), "paper.zip")}).status_code == 302
    assert client_for(3).post(url, data={"subject": "物理", "package": (io.BytesIO(data), "paper.zip"),
                                        "_csrf": "regression-token"}).status_code == 403
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 1


def test_imported_history_strings_are_escaped_in_html(teaching_app, client_for, route_url):
    manifest = legacy_manifest()
    manifest.update(version="1.1", ai_history="ai_history.json")
    script = "<script>alert('package-history-xss')</script>"
    history = {"format": "gradelogy-exam-ai-history-v1", "operations": [
        {"source_label": script, "model": script, "operation_type": "exam_processing",
         "events": [{"error": script}]}]}
    exam_id, error = import_package(teaching_app, make_package(
        manifest, {"ai_history.json": json.dumps(history)}))
    assert error is None
    page = client_for(2).get(route_url("exam_package_page", eid=exam_id))
    assert page.status_code == 200
    assert script not in page.text
    assert "&lt;script&gt;" in page.text


def test_old_database_gains_empty_history_column_idempotently(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("ALTER TABLE exams DROP COLUMN ai_history")
        db.commit()
        from db import init_db
        init_db(recover_interrupted=False)
        init_db(recover_interrupted=False)
        assert a.get_db().execute("SELECT ai_history FROM exams WHERE id=50").fetchone()[0] == ""


def test_exam_package_preserves_ai_marks_on_round_trip(teaching_app):
    from utilities import ai_marks
    mark = ai_marks.make_mark(vendor="google", model="Gemini 3.8 Flash", source="review", by="Gemini")
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET ai_marks=? WHERE id=50", (ai_marks.dump([mark]),))
        db.commit()
    data = export(teaching_app, exam_id=50)
    manifest, _, _ = read_package(data)
    assert manifest["exam"]["ai_marks"] == [mark]
    exam_id, error = import_package(teaching_app, data)
    assert error is None
    with teaching_app.app_context():
        db = a.get_db()
        stored = json.loads(db.execute("SELECT ai_marks FROM exams WHERE id=?", (exam_id,)).fetchone()[0])
        assert stored == [mark]
