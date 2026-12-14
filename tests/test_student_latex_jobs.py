import hashlib
import json
import sqlite3
import zipfile
from io import BytesIO

import pytest

from utilities import student_latex_jobs as jobs
from utilities.student_latex_jobs import (
    JobNotFoundError,
    LocalFileConflictError,
    LocalFileValidationError,
    build_bundle,
    cleanup_outbox_result,
    list_local_files,
    queue_directories,
    save_local_file,
    snapshot_local_files,
    source_digest,
    validate_package_lock,
)
from utilities.student_latex_migrations import create_student_latex_v29
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import create_project


@pytest.fixture
def db(tmp_path):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    create_student_tex_workbench_v28(connection)
    create_student_latex_v29(connection)
    create_student_latex_v29(connection)
    job_columns = {row[1] for row in connection.execute(
        "PRAGMA table_info(student_latex_compile_jobs)")}
    assert {"duration_ms", "pdf_size_bytes"} <= job_columns
    project = create_project(connection, 17, {
        "contract_version": 1,
        "title": "Private paper",
        "subject": "Math",
        "exam_tex": r"\begin{document}Exam\end{document}",
        "solutions_tex": r"\begin{document}Answer\end{document}",
        "assets": [],
        "source_manifest": [],
        "group_order": [],
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_manifest": {},
    }, tmp_path)
    yield connection, project
    connection.close()


def test_local_file_metadata_hash_revision_and_owner_scope(db):
    connection, project = db
    saved = save_local_file(connection, 17, project["project_id"], "custom.sty", "\\ProvidesPackage{x}", 1)
    assert saved["revision"] == 2
    assert saved["sha256"] == hashlib.sha256(b"\\ProvidesPackage{x}").hexdigest()
    assert list_local_files(connection, 17, project["project_id"]) == {
        "revision": 2,
        "files": [{"name": "custom.sty", "sha256": saved["sha256"],
                   "size_bytes": len(b"\\ProvidesPackage{x}")}],
    }
    snapshot = snapshot_local_files(connection, 17, project["project_id"])
    assert snapshot[0]["content"] == b"\\ProvidesPackage{x}"
    with pytest.raises(JobNotFoundError):
        list_local_files(connection, 18, project["project_id"])


def test_upload_rejects_unsafe_names_and_stale_revision(db):
    connection, project = db
    for name in ("../evil.sty", "folder/a.cls", "evil.tex", "a\\b.sty"):
        with pytest.raises(LocalFileValidationError):
            save_local_file(connection, 17, project["project_id"], name, "x", 1)
    with pytest.raises(LocalFileConflictError):
        save_local_file(connection, 17, project["project_id"], "ok.cls", "x", 2)


def test_project_local_file_aggregate_quota_preserves_existing_data_and_revision(
        db, monkeypatch):
    connection, project = db
    monkeypatch.setattr(jobs, "MAX_LOCAL_FILES_TOTAL_BYTES", 10)
    project_id = project["project_id"]
    save_local_file(connection, 17, project_id, "a.sty", "123456", 1)
    save_local_file(connection, 17, project_id, "b.cls", "7890", 2)
    before = snapshot_local_files(connection, 17, project_id)

    with pytest.raises(LocalFileValidationError, match="total limit"):
        save_local_file(connection, 17, project_id, "c.sty", "x", 3)

    listing = list_local_files(connection, 17, project_id)
    assert listing["revision"] == 3
    after = snapshot_local_files(connection, 17, project_id)
    assert [(item["name"], item["content"]) for item in after] == [
        (item["name"], item["content"]) for item in before]

    # Replacing a file subtracts its previous size before applying the quota.
    replacement = save_local_file(connection, 17, project_id, "a.sty", "1234", 3)
    assert replacement["revision"] == 4
    assert list_local_files(connection, 17, project_id)["revision"] == 4


def test_bundle_manifest_and_source_hashes_match_exact_archive_files():
    files = {"exam.tex": b"exam", "solutions.tex": b"answer", "assets/p.png": b"img",
             "local/a.sty": b"package"}
    source_hash, descriptors = source_digest(files)
    payload = build_bundle({"source_sha256": source_hash, "files": descriptors}, files)
    with zipfile.ZipFile(BytesIO(payload)) as archive:
        assert sorted(archive.namelist()) == [
            "assets/p.png", "exam.tex", "local/a.sty", "manifest.json", "solutions.tex"]
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["source_sha256"] == source_hash
        assert {item["file_name"] for item in manifest["files"]} == set(files)
        assert archive.read("local/a.sty") == b"package"


@pytest.mark.parametrize("entry", ["../bad", "/absolute", "a\\b"])
def test_bundle_rejects_unsafe_paths(entry):
    with pytest.raises(ValueError):
        build_bundle({}, {entry: b"x"})


def test_package_lock_must_match_uploaded_local_file_snapshot():
    raw = b"package source"
    local = [{"name": "local.cls", "content": raw,
              "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}]
    lock = {
        "contract_version": 1,
        "profile_id": "base",
        "texlive_version": "2026",
        "engine": "xelatex",
        "packages": [],
        "local_files": [{"file_name": "local.cls", "sha256": local[0]["sha256"],
                          "size_bytes": len(raw)}],
        "layer_id": "sha256-abc",
        "lock_sha256": "a" * 64,
    }
    assert validate_package_lock(
        lock, engine="xelatex", texlive_version="2026", package_profile="base",
        local_files=local) == lock
    lock["local_files"] = []
    with pytest.raises(ValueError, match="does not match"):
        validate_package_lock(
            lock, engine="xelatex", texlive_version="2026", package_profile="base",
            local_files=local)


def test_terminal_spool_cleanup_removes_cancel_marker_safely(tmp_path):
    queue = queue_directories(tmp_path / "queue")
    job_id = "e" * 32
    marker = queue["cancel"] / f"{job_id}.cancel"
    marker.write_bytes(b"cancel\n")
    assert cleanup_outbox_result(tmp_path / "queue", job_id)
    assert not marker.exists()
