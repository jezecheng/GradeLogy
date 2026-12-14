import hashlib
import json
import sqlite3
import zipfile
from io import BytesIO

import pytest
from flask import Flask

import student_latex_compile_routes as routes
from utilities import student_latex_jobs as jobs
from utilities.student_latex_migrations import create_student_latex_v29
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import (
    create_project,
    get_project,
    read_project_file,
)


@pytest.fixture
def service(tmp_path):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    create_student_tex_workbench_v28(db)
    create_student_latex_v29(db)
    project = create_project(db, 7, {
        "contract_version": 1,
        "title": "Compile fixture",
        "subject": "Math",
        "exam_tex": r"\begin{document}Exam\end{document}",
        "solutions_tex": r"\begin{document}Answer\end{document}",
        "assets": [{"path": "assets/" + "a" * 64 + ".png", "content": b"image",
                    "content_hash": hashlib.sha256(b"image").hexdigest(),
                    "mime_type": "image/png"}],
        "source_manifest": [],
        "group_order": [],
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_manifest": {},
    }, tmp_path / "projects")
    state = {"owner": 7, "indexes": [], "resolver_local_files": [],
             "pdf_parser_calls": 0, "package_environment_unavailable": False}

    def index_provider(version):
        state["indexes"].append(version)
        return {"texlive_version": version, "synthetic": True}

    def resolver(index, *, engine, texlive_version, package_profile, packages, local_files):
        assert index["texlive_version"] == texlive_version
        if state["package_environment_unavailable"]:
            raise OSError("injected package cache failure")
        state["resolver_local_files"] = local_files
        return {
            "contract_version": 1,
            "profile_id": package_profile,
            "texlive_version": texlive_version,
            "engine": engine,
            "packages": [{"requested_name": name, "ctan_package": name,
                          "version": "1.0", "archive_sha256": "b" * 64}
                         for name in packages],
            "local_files": [
                {"file_name": item["file_name"],
                 "sha256": hashlib.sha256(item["content"]).hexdigest(),
                 "size_bytes": len(item["content"])}
                for item in local_files],
            "layer_id": "layer-v1",
            "lock_sha256": "c" * 64,
        }

    def hostile_pdf_parser(_path):
        state["pdf_parser_calls"] += 1
        raise AssertionError("The web app must not parse worker-produced PDFs")

    app = Flask(__name__)
    routes.register(
        app,
        lambda role: (lambda fn: fn),
        get_db=lambda: db,
        get_student_id=lambda: state["owner"],
        store_get_project=get_project,
        store_read_project_file=read_project_file,
        package_index_provider=index_provider,
        package_resolver=resolver,
        queue_root=tmp_path / "latex_compile_queue",
        data_dir=tmp_path,
        artifact_root=tmp_path / "artifacts",
        project_storage_root=tmp_path / "projects",
        pdf_page_count=hostile_pdf_parser,
    )
    app.testing = True
    yield app.test_client(), db, project, state, tmp_path
    db.close()


def _compile_payload(revision=1, **extra):
    return {"revision": revision, "engine": "xelatex", "texlive_version": "2026",
            "package_profile": "base", "packages": [], **extra}


@pytest.mark.parametrize("page_count", [0, jobs.MAX_PDF_PAGES + 1, True])
def test_success_worker_page_count_is_bounded_integer(page_count):
    result = {"job_id": "a" * 32, "status": "succeeded", "exit_code": 0,
              "duration_ms": 1, "pdf_sha256": "b" * 64, "pdf_size_bytes": 10,
              "page_count": page_count, "log_summary": "done"}
    with pytest.raises(ValueError, match="successful worker result"):
        routes._validate_result(result, "a" * 32)


def test_compile_enqueues_private_contract_bundle_and_rejects_request_source(service):
    client, db, project, state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    assert response.status_code == 202
    assert response.headers["Cache-Control"] == "private, no-store"
    job = response.json["job"]
    assert job["status"] == "queued" and job["revision"] == 1
    assert "owner_id" not in job and "artifact_name" not in job
    archive_path = root / "latex_compile_queue" / "inbox" / f"{job['id']}.zip"
    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {
            "manifest.json", "exam.tex", "solutions.tex",
            "assets/" + "a" * 64 + ".png",
        }
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["package_layer_id"] == "layer-v1"
        assert manifest["engine"] == "xelatex"
        assert len(manifest["source_sha256"]) == 64
        assert {entry["file_name"] for entry in manifest["files"]} == {
            "exam.tex", "solutions.tex", "assets/" + "a" * 64 + ".png"}
        assert archive.read("exam.tex").startswith(b"\\begin")
    row = db.execute(
        "SELECT owner_id,project_revision,status FROM student_latex_compile_jobs WHERE id=?",
        (job["id"],)).fetchone()
    assert tuple(row) == (7, 1, "queued")
    assert state["indexes"] == ["2026"]

    bad = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload(tex_source="untrusted"))
    assert bad.status_code == 400


def test_compile_package_environment_failure_returns_safe_error_code(service):
    client, _db, project, state, _root = service
    state["package_environment_unavailable"] = True

    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())

    assert response.status_code == 503
    assert response.json == {
        "ok": False,
        "error": "Package resolution is temporarily unavailable",
        "error_code": "package_environment_unavailable",
    }


def test_compile_queue_failure_returns_distinct_safe_error_code(service, monkeypatch):
    client, _db, project, _state, _root = service

    def fail_reconciliation(*_args):
        raise OSError("injected queue failure")

    monkeypatch.setattr(jobs, "reclaim_stale_preparing_jobs", fail_reconciliation)
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())

    assert response.status_code == 503
    assert response.json == {
        "ok": False,
        "error": "Unable to reconcile active compile jobs",
        "error_code": "compile_queue_unavailable",
    }


def test_compile_is_owner_and_revision_scoped(service):
    client, _db, project, state, _root = service
    owner_job = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    state["owner"] = 8
    assert owner_job.status_code == 202
    # A different account cannot access the first student's project or job.
    job_id = owner_job.json["job"]["id"]
    assert client.get(f"/student/tex-workbench/jobs/{job_id}").status_code == 404
    assert client.get(f"/student/tex-workbench/jobs/{job_id}/pdf").status_code == 404
    assert client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload()).status_code == 404
    state["owner"] = 7
    stale = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload(revision=2))
    assert stale.status_code == 409


def test_local_file_upload_listing_and_revision_guard(service):
    client, _db, project, state, _root = service
    base = f"/student/tex-workbench/projects/{project['project_id']}/local-files"
    upload = client.put(base + "/custom.sty", json={
        "content": "\\ProvidesPackage{custom}", "expected_revision": 1})
    assert upload.status_code == 200
    assert upload.json["project"]["revision"] == 2
    listing = client.get(base)
    assert listing.json["files"] == [{
        "name": "custom.sty",
        "sha256": hashlib.sha256(b"\\ProvidesPackage{custom}").hexdigest(),
        "size_bytes": len(b"\\ProvidesPackage{custom}"),
    }]
    assert "content" not in listing.json["files"][0]
    assert listing.headers["Cache-Control"] == "private, no-store"
    assert client.put(base + "/unsafe.txt", json={
        "content": "x", "expected_revision": 2}).status_code == 400
    assert client.put(base + "/other.cls", json={
        "content": "x", "expected_revision": 1}).status_code == 409
    state["owner"] = 8
    assert client.get(base).status_code == 404


def test_local_files_are_snapshotted_into_compile_bundle(service):
    client, _db, project, state, root = service
    base = f"/student/tex-workbench/projects/{project['project_id']}/local-files"
    client.put(base + "/custom.cls", json={"content": "class", "expected_revision": 1})
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload(revision=2))
    assert response.status_code == 202
    assert state["resolver_local_files"] == [
        {"file_name": "custom.cls", "content": b"class"}]
    job = response.json["job"]
    with zipfile.ZipFile(root / "latex_compile_queue" / "inbox" / f"{job['id']}.zip") as archive:
        assert archive.read("local/custom.cls") == b"class"
        manifest = json.loads(archive.read("manifest.json"))
        assert any(item["file_name"] == "local/custom.cls" for item in manifest["files"])


def test_get_reconciles_worker_result_and_serves_only_owner_pdf(service):
    client, db, project, state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.pdf", pdf)
    result = {"job_id": job_id, "status": "succeeded", "exit_code": 0,
              "duration_ms": 12, "pdf_sha256": digest, "pdf_size_bytes": len(pdf),
              "page_count": 1, "log_summary": "compiled successfully"}
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.result.json",
                      json.dumps(result).encode("utf-8"))

    status = client.get(f"/student/tex-workbench/jobs/{job_id}")
    assert status.status_code == 200 and status.json["job"]["status"] == "succeeded"
    assert status.json["job"]["duration_ms"] == 12
    assert status.json["job"]["pdf_size_bytes"] == len(pdf)
    assert status.json["job"]["pdf_url"].endswith(f"/{job_id}/pdf")
    assert state["pdf_parser_calls"] == 0
    stored = db.execute(
        "SELECT duration_ms,pdf_size_bytes FROM student_latex_compile_jobs WHERE id=?",
        (job_id,)).fetchone()
    assert tuple(stored) == (12, len(pdf))
    assert not (dirs["outbox"] / f"{job_id}.result.json").exists()
    assert not (dirs["outbox"] / f"{job_id}.pdf").exists()
    pdf_response = client.get(f"/student/tex-workbench/jobs/{job_id}/pdf")
    assert pdf_response.status_code == 200 and pdf_response.data == pdf
    assert pdf_response.mimetype == "application/pdf"
    assert pdf_response.headers["Cache-Control"] == "private, no-store"
    assert pdf_response.headers["X-Content-Type-Options"] == "nosniff"
    state["owner"] = 11
    assert client.get(f"/student/tex-workbench/jobs/{job_id}/pdf").status_code == 404


def test_delete_cleans_cancel_marker_when_terminalizing_queued_job(service):
    client, _db, project, state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    state["owner"] = 9
    assert client.delete(f"/student/tex-workbench/jobs/{job_id}").status_code == 404
    state["owner"] = 7
    cancelled = client.delete(f"/student/tex-workbench/jobs/{job_id}")
    assert cancelled.status_code == 200
    assert cancelled.json["job"]["status"] == "cancelled"
    assert not (root / "latex_compile_queue" / "cancel" / f"{job_id}.cancel").exists()
    assert not (root / "latex_compile_queue" / "inbox" / f"{job_id}.zip").exists()


def test_active_job_cap_is_owner_scoped_and_queued_cancel_frees_slot(service):
    client, _db, project, state, root = service
    endpoint = f"/student/tex-workbench/projects/{project['project_id']}/compile"
    first = client.post(endpoint, json=_compile_payload())
    second = client.post(endpoint, json=_compile_payload())
    assert first.status_code == second.status_code == 202
    assert len(state["indexes"]) == 2

    capped = client.post(endpoint, json=_compile_payload())
    assert capped.status_code == 429
    assert "active compile jobs" in capped.json["error"]
    assert len(state["indexes"]) == 2  # Rejected before package-index/layer resolution.

    other_project = create_project(_db, 8, {
        "contract_version": 1,
        "title": "Another student's paper",
        "subject": "Math",
        "exam_tex": r"\begin{document}Other\end{document}",
        "solutions_tex": r"\begin{document}Answer\end{document}",
        "assets": [],
        "source_manifest": [],
        "group_order": [],
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_manifest": {},
    }, root / "projects")
    state["owner"] = 8
    other = client.post(
        f"/student/tex-workbench/projects/{other_project['project_id']}/compile",
        json=_compile_payload())
    assert other.status_code == 202
    state["owner"] = 7

    cancelled = client.delete(
        f"/student/tex-workbench/jobs/{first.json['job']['id']}")
    assert cancelled.status_code == 200
    assert cancelled.json["job"]["status"] == "cancelled"
    available = client.post(endpoint, json=_compile_payload())
    assert available.status_code == 202


def test_delete_reconciles_a_worker_result_before_cancelling(service):
    client, db, project, _state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.pdf", pdf)
    result = {"job_id": job_id, "status": "succeeded", "exit_code": 0,
              "duration_ms": 31, "pdf_sha256": digest, "pdf_size_bytes": len(pdf),
              "page_count": 1, "log_summary": "completed before delete"}
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.result.json",
                      json.dumps(result).encode("utf-8"))

    deleted = client.delete(f"/student/tex-workbench/jobs/{job_id}")
    assert deleted.status_code == 200
    assert deleted.json["job"]["status"] == "succeeded"
    row = db.execute(
        "SELECT status,duration_ms,pdf_size_bytes FROM student_latex_compile_jobs WHERE id=?",
        (job_id,)).fetchone()
    assert tuple(row) == ("succeeded", 31, len(pdf))
    assert not (dirs["cancel"] / f"{job_id}.cancel").exists()
    assert not (dirs["outbox"] / f"{job_id}.result.json").exists()
    assert not (dirs["outbox"] / f"{job_id}.pdf").exists()
    assert client.get(f"/student/tex-workbench/jobs/{job_id}/pdf").data == pdf


def test_terminal_reconciliation_retries_outbox_cleanup_without_deleting_artifact(
        service, monkeypatch):
    client, _db, project, _state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.pdf", pdf)
    result = {"job_id": job_id, "status": "succeeded", "exit_code": 0,
              "duration_ms": 5, "pdf_sha256": digest, "pdf_size_bytes": len(pdf),
              "page_count": 1, "log_summary": "success"}
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.result.json",
                      json.dumps(result).encode("utf-8"))
    cleanup = jobs.cleanup_outbox_result
    monkeypatch.setattr(jobs, "cleanup_outbox_result", lambda *_args: False)
    assert client.get(f"/student/tex-workbench/jobs/{job_id}").json["job"]["status"] == "succeeded"
    assert (dirs["outbox"] / f"{job_id}.pdf").exists()

    monkeypatch.setattr(jobs, "cleanup_outbox_result", cleanup)
    assert client.get(f"/student/tex-workbench/jobs/{job_id}").json["job"]["status"] == "succeeded"
    assert not (dirs["outbox"] / f"{job_id}.result.json").exists()
    assert not (dirs["outbox"] / f"{job_id}.pdf").exists()
    assert client.get(f"/student/tex-workbench/jobs/{job_id}/pdf").data == pdf


def test_oversized_result_failure_cleans_outbox_and_terminal_retry_preserves_artifact(
        service, monkeypatch):
    client, db, project, _state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    result_path = dirs["outbox"] / f"{job_id}.result.json"
    jobs.atomic_write(result_path, b"x" * (jobs.MAX_RESULT_BYTES + 1))
    artifact_dir = root / "artifacts" / "7"
    artifact_dir.mkdir(parents=True)
    private_artifact = artifact_dir / f"{job_id}.pdf"
    private_bytes = b"private artifact remains untouched"
    jobs.atomic_write(private_artifact, private_bytes)

    cleanup = jobs.cleanup_outbox_result
    monkeypatch.setattr(jobs, "cleanup_outbox_result", lambda *_args: False)
    status = client.get(f"/student/tex-workbench/jobs/{job_id}")
    assert status.status_code == 200
    assert status.json["job"]["status"] == "failed"
    row = db.execute(
        "SELECT error_code,duration_ms FROM student_latex_compile_jobs WHERE id=?",
        (job_id,)).fetchone()
    assert tuple(row) == ("invalid_worker_result", None)
    assert result_path.exists()  # First cleanup attempt intentionally failed.

    monkeypatch.setattr(jobs, "cleanup_outbox_result", cleanup)
    assert client.get(f"/student/tex-workbench/jobs/{job_id}").json["job"]["status"] == "failed"
    assert not result_path.exists()
    assert private_artifact.read_bytes() == private_bytes


def test_losing_reconciler_keeps_artifact_referenced_by_committed_winner(
        service, monkeypatch):
    client, db, project, _state, root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    job_id = response.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.pdf", pdf)
    result = {"job_id": job_id, "status": "succeeded", "exit_code": 0,
              "duration_ms": 17, "pdf_sha256": digest, "pdf_size_bytes": len(pdf),
              "page_count": 1, "log_summary": "success"}
    jobs.atomic_write(dirs["outbox"] / f"{job_id}.result.json",
                      json.dumps(result).encode("utf-8"))

    update_job_result = jobs.update_job_result

    def concurrent_winner(*args, **kwargs):
        update_job_result(*args, **kwargs)
        db.commit()  # Simulate the other reconciler committing first.
        return False  # This request observes itself as the losing conditional update.

    monkeypatch.setattr(jobs, "update_job_result", concurrent_winner)
    status = client.get(f"/student/tex-workbench/jobs/{job_id}")
    assert status.status_code == 200 and status.json["job"]["status"] == "succeeded"
    private_artifact = root / "artifacts" / "7" / f"{job_id}.pdf"
    assert private_artifact.read_bytes() == pdf
    row = db.execute(
        "SELECT status,artifact_name,pdf_sha256 FROM student_latex_compile_jobs WHERE id=?",
        (job_id,)).fetchone()
    assert tuple(row) == ("succeeded", f"{job_id}.pdf", digest)


def test_stale_preparing_reservation_without_spool_bundle_is_reclaimed(service):
    client, db, project, _state, root = service
    stale_id = "d" * 32
    jobs.reserve_job_record(db, {
        "id": stale_id,
        "owner_id": 7,
        "project_id": project["project_id"],
        "project_revision": 1,
        "source_sha256": "a" * 64,
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_profile": "base",
        "queued_at": "2000-01-01T00:00:00+00:00",
    })
    db.commit()

    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile",
        json=_compile_payload())
    assert response.status_code == 202
    stale = db.execute(
        "SELECT status,error_code FROM student_latex_compile_jobs WHERE id=?",
        (stale_id,)).fetchone()
    assert tuple(stale) == ("failed", "preparation_timeout")


def test_compile_post_reconciles_completed_worker_output_before_quota(service):
    client, db, project, state, root = service
    endpoint = f"/student/tex-workbench/projects/{project['project_id']}/compile"
    first = client.post(endpoint, json=_compile_payload())
    second = client.post(endpoint, json=_compile_payload())
    assert first.status_code == second.status_code == 202
    finished_id = first.json["job"]["id"]
    dirs = jobs.queue_directories(root / "latex_compile_queue")
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    jobs.atomic_write(dirs["outbox"] / f"{finished_id}.pdf", pdf)
    result = {"job_id": finished_id, "status": "succeeded", "exit_code": 0,
              "duration_ms": 23, "pdf_sha256": digest, "pdf_size_bytes": len(pdf),
              "page_count": 1, "log_summary": "compiled successfully"}
    jobs.atomic_write(dirs["outbox"] / f"{finished_id}.result.json",
                      json.dumps(result).encode("utf-8"))

    # No GET was made for the completed job; POST reconciles it before quota check.
    third = client.post(endpoint, json=_compile_payload())
    assert third.status_code == 202
    assert len(state["indexes"]) == 3
    assert state["pdf_parser_calls"] == 0
    stored = db.execute(
        "SELECT status,duration_ms,pdf_size_bytes FROM student_latex_compile_jobs WHERE id=?",
        (finished_id,)).fetchone()
    assert tuple(stored) == ("succeeded", 23, len(pdf))
    assert not (dirs["outbox"] / f"{finished_id}.result.json").exists()
    assert not (dirs["outbox"] / f"{finished_id}.pdf").exists()
    artifact = client.get(f"/student/tex-workbench/jobs/{finished_id}/pdf")
    assert artifact.status_code == 200 and artifact.data == pdf


@pytest.mark.parametrize("payload", [
    {"revision": True, "engine": "xelatex", "texlive_version": "2026",
     "package_profile": "base", "packages": []},
    {"revision": 1, "engine": "xelatex", "texlive_version": "2026",
     "package_profile": "base", "packages": [], "extra": 1},
])
def test_compile_request_is_strict(service, payload):
    client, _db, project, _state, _root = service
    response = client.post(
        f"/student/tex-workbench/projects/{project['project_id']}/compile", json=payload)
    assert response.status_code == 400
