"""Offline resolver → queue → worker → owner-private PDF integration."""

import hashlib
import io
import json
import os
import sqlite3
import tarfile
import textwrap
from pathlib import Path

from flask import Flask, jsonify, request, session

import student_latex_compile_routes
from services.latex_worker import runtime as worker_runtime
from services.latex_worker.runtime import run_once
from utilities.student_latex_migrations import create_student_latex_v29
from utilities.student_latex_packages import build_package_layer, resolve_package_lock
from scripts.sync_latex_package_cache import sync_package_cache
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import (
    create_project,
    get_project,
    read_project_file,
)


def test_compile_integration_runs_offline_fake_engine_and_serves_private_pdf(tmp_path, monkeypatch):
    # The isolated compiler identity and Landlock syscalls are Linux-container
    # features; this end-to-end test uses a fake engine on the local host.
    monkeypatch.setattr(worker_runtime, "_drop_compile_identity", lambda *_args: None)
    monkeypatch.setattr(worker_runtime, "_install_filesystem_sandbox", lambda *_args: None)
    monkeypatch.setattr(worker_runtime, "_limit_child", lambda *_args: None)
    monkeypatch.setattr(os, "chown", lambda *_args, **_kwargs: None)
    if hasattr(os, "setegid"):
        monkeypatch.setattr(os, "setegid", lambda *_args: None)
    supervisor_uid = os.geteuid() if hasattr(os, "geteuid") else None
    supervisor_gid = os.getegid() if hasattr(os, "getegid") else None
    compile_uid = 1001
    compile_gid = 1001
    while compile_uid == supervisor_uid:
        compile_uid += 1
    while compile_gid == supervisor_gid:
        compile_gid += 1
    monkeypatch.setenv("LATEX_COMPILE_UID", str(compile_uid))
    monkeypatch.setenv("LATEX_COMPILE_GID", str(compile_gid))
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    create_student_tex_workbench_v28(db)
    create_student_latex_v29(db)
    project = create_project(db, 7, {
        "contract_version": 1,
        "title": "Offline compile fixture",
        "subject": "Math",
        "exam_tex": "\\documentclass{article}\\begin{document}Exam\\end{document}",
        "solutions_tex": "\\documentclass{article}\\begin{document}Answer\\end{document}",
        "assets": [],
        "source_manifest": [],
        "group_order": [],
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_manifest": {},
    }, tmp_path / "projects")
    state = {"owner": 7}
    archive_buffer = io.BytesIO()
    package_content = b"\\ProvidesPackage{demo}"
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        member = tarfile.TarInfo("texmf-dist/tex/latex/demo/demo.sty")
        member.size = len(package_content)
        archive.addfile(member, io.BytesIO(package_content))
    package_archive = archive_buffer.getvalue()
    package_record = {
        "version": "1.0",
        "archive_sha256": hashlib.sha256(package_archive).hexdigest(),
        "archive_size_bytes": len(package_archive),
        "expanded_size_bytes": len(package_content),
        "archive_path": "archives/demo.tar.gz",
        "dependencies": [],
        "engines": ["xelatex", "pdflatex", "lualatex"],
    }
    index = {"schema_version": 1, "texlive_version": "2026",
             "packages": {"demo": package_record}}
    index_bytes = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
    mirror_base = "https://mirror.example.test/root/"
    responses = {
        mirror_base + "texlive/2026/index.json": index_bytes,
        mirror_base + "archives/demo.tar.gz": package_archive,
    }
    queue_root = tmp_path / "latex_compile_queue"
    artifacts = tmp_path / "artifacts"
    data_dir = tmp_path
    sync_package_cache(
        mirror_url=mirror_base,
        texlive_version="2026",
        engine="xelatex",
        requested_packages=["demo"],
        package_profile="base",
        data_dir=data_dir,
        index_sha256=hashlib.sha256(index_bytes).hexdigest(),
        fetch=lambda url, **_kwargs: responses[url],
    )

    def resolver(index_data, *, engine, texlive_version, package_profile, packages, local_files):
        lock = resolve_package_lock(
            package_profile=package_profile,
            texlive_version=texlive_version,
            engine=engine,
            requested_packages=packages,
            local_files=local_files,
            index=index_data,
            cache_root=data_dir,
        )
        build_package_layer(lock, index_data, data_dir)
        return lock

    app = Flask(__name__)
    app.secret_key = "test-only"

    @app.before_request
    def enforce_csrf():
        if request.method in ("POST", "PUT", "DELETE"):
            if request.headers.get("X-CSRF-Token") != session.get("csrf"):
                return jsonify(ok=False), 403
        return None

    student_latex_compile_routes.register(
        app,
        lambda *_roles: (lambda function: function),
        get_db=lambda: db,
        get_student_id=lambda: state["owner"],
        store_get_project=get_project,
        store_read_project_file=read_project_file,
        package_index_provider=lambda _version: index,
        package_resolver=resolver,
        queue_root=queue_root,
        data_dir=data_dir,
        artifact_root=artifacts,
        project_storage_root=tmp_path / "projects",
        pdf_page_count=lambda _path: 1,
    )
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["csrf"] = "valid-csrf"

    project_id = project["project_id"]
    local_url = f"/student/tex-workbench/projects/{project_id}/local-files/custom.sty"
    local_save = client.put(
        local_url,
        json={"content": "\\ProvidesPackage{custom}", "expected_revision": 1},
        headers={"X-CSRF-Token": "valid-csrf"},
    )
    assert local_save.status_code == 200
    assert local_save.get_json()["project"]["revision"] == 2
    queued = client.post(
        f"/student/tex-workbench/projects/{project_id}/compile",
        json={"revision": 2, "engine": "xelatex", "texlive_version": "2026",
              "package_profile": "base", "packages": ["demo"]},
        headers={"X-CSRF-Token": "valid-csrf"},
    )
    assert queued.status_code == 202
    job_id = queued.get_json()["job"]["id"]

    fake_engine = tmp_path / "fake-xelatex"
    fake_engine_debug = tmp_path / "fake-engine-debug.txt"
    fake_engine.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        printf '%s\\n' "$TEXMFHOME|$PWD|$TEXINPUTS" > {str(fake_engine_debug)!r}
        test -f "$TEXMFHOME/tex/latex/demo/demo.sty" || {{ echo "missing-layer" >> {str(fake_engine_debug)!r}; exit 9; }}
        test -f "$PWD/local/custom.sty" || {{ echo "missing-local" >> {str(fake_engine_debug)!r}; exit 10; }}
        case "$TEXINPUTS" in */local//:) ;; *) echo "bad-texinputs" >> {str(fake_engine_debug)!r}; exit 11 ;; esac
        cat > exam.pdf <<'PDF'
        %PDF-1.4
        1 0 obj << /Type /Page >> endobj
        %%EOF
        PDF
    """), encoding="utf-8")
    fake_engine.chmod(0o755)
    fake_pdfinfo = tmp_path / "fake-pdfinfo"
    fake_pdfinfo.write_text("#!/bin/sh\nprintf 'Pages: 1\\n'\n", encoding="utf-8")
    fake_pdfinfo.chmod(0o755)
    assert run_once(
        queue_root, data_dir, engine_paths={"xelatex": str(fake_engine)},
        pdfinfo_path=str(fake_pdfinfo)) == job_id

    status = client.get(f"/student/tex-workbench/jobs/{job_id}")
    assert status.status_code == 200
    job = status.get_json()["job"]
    assert job["status"] == "succeeded", (
        job.get("error_code"), job.get("log_summary"),
        fake_engine_debug.read_text() if fake_engine_debug.exists() else "no fake engine output")
    assert status.get_json()["job"]["stale"] is False
    assert status.get_json()["job"]["revision"] == 2
    pdf_url = status.get_json()["job"]["pdf_url"]
    response = client.get(pdf_url)
    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.data.startswith(b"%PDF-")

    state["owner"] = 8
    assert client.get(f"/student/tex-workbench/jobs/{job_id}").status_code == 404
    assert client.get(pdf_url).status_code == 404
    db.close()
