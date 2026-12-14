"""Owner-private HTTP and orchestration adapter for student LaTeX compilation.

Phase 10F integration contract for :func:`register` dependencies:

* ``store_get_project(db, owner_id, project_id) -> project summary``
* ``store_read_project_file(db, owner_id, project_id, name, storage_root) -> str|bytes``
  (or a four-argument closure with its storage root already bound)
* ``package_index_provider(texlive_version) -> versioned index``
* ``package_resolver(index, *, engine, texlive_version, package_profile,
  packages, local_files) -> PackageLock``; ``local_files`` is a list of
  ``{file_name, content}`` dictionaries containing exact snapshotted bytes.
* ``queue_root`` is the compile queue directory. If ``None``, it is resolved
  as ``data_dir/latex_compile_queue``. ``artifact_root`` is private storage.

Spool paths and the package-layer cache layout are documented in
``utilities.student_latex_jobs``. No compiler or CTAN access runs in this module.
"""

import hashlib
import inspect
import json
import logging
import os
import re
import stat
import uuid
from collections.abc import Mapping
from pathlib import Path

from flask import Response, jsonify, make_response, request

from utilities.student_latex_compile_contracts import (
    LATEX_QUEUE_DIRNAME,
    MAX_COMPILE_BUNDLE_BYTES,
    validate_compile_request,
)
from utilities import student_latex_jobs as jobs


_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_LOGGER = logging.getLogger(__name__)


def _private_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _error(message, status, error_code=None):
    payload = {"ok": False, "error": message}
    if error_code:
        payload["error_code"] = error_code
    return _private_json(payload, status)


def _request_json():
    if not request.is_json:
        raise ValueError("A JSON request body is required")
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError("Request body must be a JSON object")
    return value


def _value(root):
    return root() if callable(root) else root


def _as_text_or_bytes(value, label):
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    raise ValueError(f"Stored {label} has an invalid content type")


def _file_reader(reader, storage_root):
    """Adapt either the frozen five-argument store reader or a bound closure."""
    if storage_root is not None:
        return lambda db, owner, project, name: reader(
            db, owner, project, name, _value(storage_root))
    try:
        signature = inspect.signature(reader)
        signature.bind(None, None, None, None)
        accepts_four = True
    except (TypeError, ValueError):
        accepts_four = False
    if accepts_four:
        return lambda db, owner, project, name: reader(db, owner, project, name)
    raise ValueError(
        "store_read_project_file must be a four-argument bound reader, or "
        "project_storage_root must be supplied")


def _valid_project_images(file_names):
    if not isinstance(file_names, (list, tuple)):
        raise ValueError("Project file listing is invalid")
    result = []
    for name in file_names:
        if not isinstance(name, str) or not name.startswith(("assets/", "images/")):
            continue
        parts = name.split("/")
        if (len(parts) < 2 or any(part in ("", ".", "..") for part in parts)
                or "\\" in name or Path(name).suffix.lower() not in _IMAGE_SUFFIXES):
            raise ValueError("Project contains an unsafe image path")
        result.append(name)
    return sorted(set(result))


def _snapshot_project(db, owner_id, project_id, expected_revision, summary, read_file):
    actual_revision = jobs.project_revision(db, owner_id, project_id)
    summary_revision = summary.get("revision")
    if actual_revision != expected_revision or summary_revision != expected_revision:
        raise jobs.LocalFileConflictError("Project revision changed; reload before compiling")
    files = {}
    for name in ("exam.tex", "solutions.tex", "manifest.json"):
        content = _as_text_or_bytes(
            read_file(db, owner_id, project_id, name), name)
        if name == "manifest.json":
            manifest_bytes = content
        else:
            files[name] = content
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ValueError("Project manifest is invalid") from exc
    if not isinstance(manifest, dict):
        raise ValueError("Project manifest is invalid")
    for name in _valid_project_images(summary.get("file_names", [])):
        bundle_name = name if name.startswith("assets/") else "assets/" + name
        if bundle_name in files:
            raise ValueError("Project contains duplicate image paths")
        files[bundle_name] = _as_text_or_bytes(
            read_file(db, owner_id, project_id, name), name)
    local_files = jobs.snapshot_local_files(db, owner_id, project_id)
    for item in local_files:
        files["local/" + item["name"]] = item["content"]
    if sum(map(len, files.values())) > MAX_COMPILE_BUNDLE_BYTES:
        raise ValueError("Compile bundle exceeds the size limit")
    # Recheck after all owner-scoped reads so a concurrent edit cannot create a
    # bundle whose metadata says one revision while its files belong to another.
    if jobs.project_revision(db, owner_id, project_id) != expected_revision:
        raise jobs.LocalFileConflictError("Project revision changed; reload before compiling")
    return files, local_files


def _validate_result(result, job_id):
    required = {"job_id", "status", "exit_code", "duration_ms", "log_summary"}
    allowed = required | {"pdf_sha256", "pdf_size_bytes", "page_count", "error_code"}
    if (not isinstance(result, dict) or not required.issubset(result)
            or not set(result).issubset(allowed) or result.get("job_id") != job_id
            or result.get("status") not in ("succeeded", "failed", "cancelled")
            or isinstance(result.get("exit_code"), bool)
            or not isinstance(result.get("exit_code"), int)
            or isinstance(result.get("duration_ms"), bool)
            or not isinstance(result.get("duration_ms"), int)
            or result["duration_ms"] < 0
            or not isinstance(result.get("log_summary"), str)):
        raise ValueError("Invalid worker result")
    if result["status"] == "succeeded":
        if (result["exit_code"] != 0
                or not isinstance(result.get("pdf_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", result["pdf_sha256"])
                or isinstance(result.get("pdf_size_bytes"), bool)
                or not isinstance(result.get("pdf_size_bytes"), int)
                or isinstance(result.get("page_count"), bool)
                or not isinstance(result.get("page_count"), int)
                or not 1 <= result["page_count"] <= jobs.MAX_PDF_PAGES):
            raise ValueError("Invalid successful worker result")
    if "error_code" in result and (
            not isinstance(result["error_code"], str)
            or not _ERROR_CODE_RE.fullmatch(result["error_code"])):
        raise ValueError("Invalid worker result error code")
    return result


def _private_artifact_path(artifact_root, owner_id, job_id, *, create=False):
    root = Path(_value(artifact_root)).expanduser().absolute()
    if root.is_symlink():
        raise ValueError("Artifact root must not be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid artifact root")
    owner_dir = root / str(owner_id)
    if create:
        owner_dir.mkdir(mode=0o700, exist_ok=True)
    if (owner_dir.is_symlink() or not owner_dir.is_dir()
            or owner_dir.resolve().parent != root.resolve()):
        raise ValueError("Invalid owner artifact directory")
    path = owner_dir / f"{job_id}.pdf"
    if path.is_symlink():
        raise ValueError("Invalid private artifact")
    return path


def _reconcile(db, owner_id, job, queue_root, artifact_root):
    job_id = job["id"]
    if job["status"] in ("succeeded", "failed", "cancelled"):
        # A terminal owner-scoped row is durable before this point. Cleanup
        # touches only validated direct-child spool files, never the private PDF.
        jobs.cleanup_outbox_result(queue_root, job_id)
        return job
    try:
        result_path = jobs.safe_spool_file(
            queue_root, "outbox", f"{job_id}.result.json", max_size=jobs.MAX_RESULT_BYTES)
    except ValueError:
        result_path = False
    if result_path is False:
        jobs.update_job_result(
            db, owner_id, job_id, status="failed", finished_at=jobs.now_iso(),
            error_code="invalid_worker_result", log_summary="Compile result failed validation")
        db.commit()
        jobs.cleanup_outbox_result(queue_root, job_id)
        return jobs.get_job(db, owner_id, job_id)
    if result_path is not None:
        persisted_result = False
        staged_artifact = None
        try:
            raw_result = jobs.read_private_file(result_path, jobs.MAX_RESULT_BYTES)
            result = _validate_result(json.loads(raw_result.decode("utf-8")), job_id)
            if result["status"] == "succeeded":
                pdf_path = jobs.safe_spool_file(
                    queue_root, "outbox", f"{job_id}.pdf", max_size=jobs.MAX_PDF_BYTES)
                if pdf_path is None:
                    raise ValueError("Successful result has no PDF")
                pdf_bytes = jobs.read_private_file(pdf_path, jobs.MAX_PDF_BYTES)
                digest = hashlib.sha256(pdf_bytes).hexdigest()
                if (len(pdf_bytes) != result["pdf_size_bytes"]
                        or digest != result["pdf_sha256"]
                        or not pdf_bytes.startswith(b"%PDF-")
                        or b"%%EOF" not in pdf_bytes[-2048:]):
                    raise ValueError("Worker PDF failed integrity validation")
                staged_artifact = _private_artifact_path(
                    artifact_root, owner_id, job_id, create=True)
                jobs.atomic_write(staged_artifact, pdf_bytes)
                # Page counting is performed by bounded pdfinfo inside the
                # isolated worker. Do not invoke a native PDF parser in Flask.
                page_count = result["page_count"]
                persisted_result = jobs.update_job_result(
                    db, owner_id, job_id, status="succeeded", finished_at=jobs.now_iso(),
                    log_summary=jobs.sanitize_log_summary(result["log_summary"]),
                    artifact_name=f"{job_id}.pdf", pdf_sha256=digest, page_count=page_count,
                    duration_ms=result["duration_ms"],
                    pdf_size_bytes=result["pdf_size_bytes"])
            else:
                persisted_result = jobs.update_job_result(
                    db, owner_id, job_id, status=result["status"], finished_at=jobs.now_iso(),
                    error_code=result.get("error_code") or (
                        "compile_failed" if result["status"] == "failed" else ""),
                    log_summary=jobs.sanitize_log_summary(result["log_summary"]),
                    duration_ms=result["duration_ms"])
            db.commit()
            if persisted_result:
                # The committed owner-private artifact is authoritative; cleanup
                # is safe now and can be retried on a later status/cancel request.
                jobs.cleanup_outbox_result(queue_root, job_id)
            elif staged_artifact is not None:
                # Another reconciler may have committed this exact result while
                # our conditional UPDATE lost. Both writes target the same
                # canonical path, so preserve it whenever the durable owner row
                # names this artifact and digest.
                committed = jobs.get_job(db, owner_id, job_id)
                winner_owns_artifact = (
                    committed["status"] == "succeeded"
                    and committed.get("artifact_name") == f"{job_id}.pdf"
                    and committed.get("pdf_sha256") == digest
                )
                if not winner_owns_artifact:
                    staged_artifact.unlink(missing_ok=True)
        except (OSError, UnicodeError, ValueError, TypeError):
            jobs.update_job_result(
                db, owner_id, job_id, status="failed", finished_at=jobs.now_iso(),
                error_code="invalid_worker_result", log_summary="Compile result failed validation")
            db.commit()
            jobs.cleanup_outbox_result(queue_root, job_id)
        return jobs.get_job(db, owner_id, job_id)

    # The worker atomically moves inbox -> running; check running first so a
    # momentary absence in inbox never presents a started job as missing.
    running_path = jobs.safe_spool_file(queue_root, "running", f"{job_id}.zip")
    inbox_path = jobs.safe_spool_file(queue_root, "inbox", f"{job_id}.zip")
    if running_path is not None:
        db.execute(
            "UPDATE student_latex_compile_jobs SET status='running',started_at=COALESCE(started_at,?) "
            "WHERE id=? AND owner_id=? AND status IN ('queued','preparing','running')",
            (jobs.now_iso(), job_id, owner_id))
        db.commit()
    elif inbox_path is not None:
        db.execute(
            "UPDATE student_latex_compile_jobs SET status='queued' "
            "WHERE id=? AND owner_id=? AND status IN ('queued','preparing')",
            (job_id, owner_id))
        db.commit()
    return jobs.get_job(db, owner_id, job_id)


def _public_job(db, job):
    current_revision = jobs.project_revision(db, job["owner_id"], job["project_id"])
    public = {
        "id": job["id"],
        "project_id": job["project_id"],
        "revision": job["project_revision"],
        "engine": job["engine"],
        "texlive_version": job["texlive_version"],
        "package_profile": job["package_profile"],
        "status": job["status"],
        "stale": current_revision != job["project_revision"],
        "queued_at": job["queued_at"],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "log_summary": jobs.sanitize_log_summary(job.get("log_summary", "")),
        "duration_ms": job.get("duration_ms"),
        "pdf_size_bytes": job.get("pdf_size_bytes"),
    }
    if job["status"] == "succeeded" and job.get("artifact_name") == f"{job['id']}.pdf":
        public["pdf_url"] = f"/student/tex-workbench/jobs/{job['id']}/pdf"
    return public


def register(
    registry,
    role_required,
    *,
    get_db,
    get_student_id,
    store_get_project,
    store_read_project_file,
    package_index_provider,
    package_resolver,
    queue_root,
    data_dir,
    artifact_root,
    project_storage_root=None,
    pdf_page_count=None,
):
    """Register owner-scoped compile and local package-file endpoints.

    Resolver adapter signature: ``package_resolver(index, *, engine,
    texlive_version, package_profile, packages, local_files)``. The index
    provider receives ``texlive_version``; each local file has ``file_name``
    and exact ``content`` bytes. The returned lock is checked against the
    snapshot's independently stored hash and size metadata. The project reader is either
    ``(db, owner_id, project_id, name, storage_root)`` with
    ``project_storage_root`` supplied, or a bound four-argument reader.
    ``pdf_page_count`` remains accepted for adapter compatibility but is never
    called; page counting is trusted only from the isolated worker's bounded result.
    """
    if queue_root is None:
        queue_root = lambda: Path(_value(data_dir)) / LATEX_QUEUE_DIRNAME
    read_file = _file_reader(store_read_project_file, project_storage_root)

    @registry.route(
        "/student/tex-workbench/projects/<project_id>/local-files/<file_name>",
        methods=["PUT"],
    )
    @role_required("student")
    def student_tex_workbench_local_file_upload(project_id, file_name):
        try:
            name = jobs.validate_local_file_name(file_name)
            body = _request_json()
            if set(body) != {"content", "expected_revision"}:
                raise ValueError("Request must contain exactly content and expected_revision")
            if not isinstance(body["content"], str):
                raise ValueError("content must be text")
            if (isinstance(body["expected_revision"], bool)
                    or not isinstance(body["expected_revision"], int)
                    or body["expected_revision"] < 1):
                raise ValueError("expected_revision must be a positive integer")
            jobs.validate_local_content(body["content"])
        except (ValueError, jobs.LocalFileValidationError) as exc:
            return _error(str(exc), 400)
        db, owner_id = get_db(), get_student_id()
        try:
            saved = jobs.save_local_file(
                db, owner_id, project_id, name, body["content"], body["expected_revision"])
            db.commit()
            summary = store_get_project(db, owner_id, project_id)
        except (jobs.JobNotFoundError, LookupError):
            return _error("Project not found", 404)
        except jobs.LocalFileConflictError as exc:
            return _error(str(exc), 409)
        except jobs.LocalFileValidationError as exc:
            return _error(str(exc), 400)
        return _private_json({
            "ok": True,
            "project": {"id": summary.get("project_id", project_id),
                        "revision": summary.get("revision")},
            "file": {"name": saved["name"], "sha256": saved["sha256"],
                     "size_bytes": saved["size_bytes"]},
        })

    @registry.route(
        "/student/tex-workbench/projects/<project_id>/local-files", methods=["GET"])
    @role_required("student")
    def student_tex_workbench_local_files(project_id):
        try:
            listing = jobs.list_local_files(get_db(), get_student_id(), project_id)
        except (jobs.JobNotFoundError, LookupError):
            return _error("Project not found", 404)
        except jobs.LocalFileValidationError:
            return _error("Stored local TeX files failed integrity validation", 500)
        return _private_json({"ok": True, "revision": listing["revision"],
                              "files": listing["files"]})

    @registry.route(
        "/student/tex-workbench/projects/<project_id>/compile", methods=["POST"])
    @role_required("student")
    def student_tex_workbench_compile(project_id):
        try:
            compile_request = validate_compile_request(_request_json())
        except ValueError as exc:
            return _error(str(exc), 400)
        db, owner_id = get_db(), get_student_id()
        try:
            active_jobs = jobs.list_active_jobs(db, owner_id)
            for active_job in active_jobs:
                _reconcile(db, owner_id, active_job, queue_root, artifact_root)
            jobs.reclaim_stale_preparing_jobs(db, owner_id, queue_root)
        except (OSError, ValueError):
            _LOGGER.exception("Student LaTeX compile queue reconciliation failed")
            return _error("Unable to reconcile active compile jobs", 503,
                          "compile_queue_unavailable")
        try:
            summary = store_get_project(db, owner_id, project_id)
            files, local_files = _snapshot_project(
                db, owner_id, project_id, compile_request["revision"], summary,
                read_file)
        except (jobs.JobNotFoundError, LookupError):
            return _error("Project not found", 404)
        except jobs.LocalFileConflictError as exc:
            return _error(str(exc), 409)
        except (ValueError, OSError) as exc:
            return _error(str(exc) or "Project snapshot is invalid", 400)

        source_sha256, descriptors = jobs.source_digest(files)
        job_id = uuid.uuid4().hex
        record = {
            "id": job_id,
            "owner_id": owner_id,
            "project_id": project_id,
            "project_revision": compile_request["revision"],
            "source_sha256": source_sha256,
            "engine": compile_request["engine"],
            "texlive_version": compile_request["texlive_version"],
            "package_profile": compile_request["package_profile"],
            "queued_at": jobs.now_iso(),
        }
        try:
            jobs.reserve_job_record(db, record)
            db.commit()
        except jobs.ActiveJobLimitError:
            return _error(
                "You already have 2 active compile jobs. Wait for one to finish or cancel it.",
                429)
        except jobs.JobNotFoundError:
            return _error("Project not found", 404)
        except jobs.LocalFileConflictError as exc:
            return _error(str(exc), 409)

        try:
            index = package_index_provider(compile_request["texlive_version"])
            # The resolver computes/verifies hashes itself. These bytes come only
            # from the owner-scoped immutable snapshot, never from request source.
            resolver_local_files = [
                {"file_name": item["name"], "content": item["content"]}
                for item in local_files]
            lock = package_resolver(
                index,
                engine=compile_request["engine"],
                texlive_version=compile_request["texlive_version"],
                package_profile=compile_request["package_profile"],
                packages=compile_request["packages"],
                local_files=resolver_local_files,
            )
            lock = jobs.validate_package_lock(
                lock, engine=compile_request["engine"],
                texlive_version=compile_request["texlive_version"],
                package_profile=compile_request["package_profile"], local_files=local_files)
        except (ValueError, LookupError) as exc:
            jobs.release_preparing_job(db, owner_id, job_id)
            db.commit()
            return _error(str(exc) or "Requested package set is unavailable", 400)
        except Exception:
            # Index or resolver infrastructure failures do not disclose internals.
            _LOGGER.exception("Student LaTeX package environment resolution failed")
            jobs.release_preparing_job(db, owner_id, job_id)
            db.commit()
            return _error("Package resolution is temporarily unavailable", 503,
                          "package_environment_unavailable")

        worker_manifest = {
            "contract_version": 1,
            "job_id": job_id,
            "project_revision": compile_request["revision"],
            "engine": compile_request["engine"],
            "texlive_version": compile_request["texlive_version"],
            "package_profile": compile_request["package_profile"],
            "package_lock_sha256": lock["lock_sha256"],
            "package_layer_id": lock["layer_id"],
            "source_sha256": source_sha256,
            "files": descriptors,
        }
        staged = None
        destination = None
        try:
            bundle = jobs.build_bundle(worker_manifest, files)
            root = Path(_value(queue_root)).expanduser().absolute()
            dirs = jobs.queue_directories(root)
            staged = root / f".{job_id}.staged"
            jobs.atomic_write(staged, bundle)
            db.execute("SAVEPOINT student_latex_enqueue")
            try:
                jobs.finalize_reserved_job(
                    db, owner_id, job_id,
                    json.dumps(lock, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                destination = dirs["inbox"] / f"{job_id}.zip"
                os.replace(staged, destination)
                db.execute("RELEASE student_latex_enqueue")
                db.commit()
            except BaseException:
                db.execute("ROLLBACK TO student_latex_enqueue")
                db.execute("RELEASE student_latex_enqueue")
                if staged is not None:
                    try:
                        staged.unlink()
                    except OSError:
                        pass
                if destination is not None:
                    try:
                        destination.unlink()
                    except OSError:
                        pass
                raise
        except jobs.LocalFileConflictError as exc:
            if staged is not None:
                try:
                    staged.unlink()
                except OSError:
                    pass
            jobs.release_preparing_job(db, owner_id, job_id)
            db.commit()
            return _error(str(exc), 409)
        except (OSError, ValueError) as exc:
            if staged is not None:
                try:
                    staged.unlink()
                except OSError:
                    pass
            jobs.release_preparing_job(db, owner_id, job_id)
            db.commit()
            return _error(str(exc) or "Unable to enqueue compile job", 500)

        job = jobs.get_job(db, owner_id, job_id)
        return _private_json({"ok": True, "job": _public_job(db, job)}, 202)

    @registry.route("/student/tex-workbench/jobs/<job_id>", methods=["GET", "DELETE"])
    @role_required("student")
    def student_tex_workbench_job(job_id):
        db, owner_id = get_db(), get_student_id()
        try:
            job = jobs.get_job(db, owner_id, job_id)
        except jobs.JobNotFoundError:
            return _error("Job not found", 404)
        # Result reconciliation takes precedence over a cancellation request: a
        # completed worker result must not be converted into a canceled job.
        job = _reconcile(db, owner_id, job, queue_root, artifact_root)
        if request.method == "DELETE":
            try:
                jobs.request_cancel(db, owner_id, job_id)
                if job["status"] in ("queued", "preparing", "running"):
                    jobs.write_cancel_marker(queue_root, job_id)
                    if job["status"] == "queued":
                        running = jobs.safe_spool_file(
                            queue_root, "running", f"{job_id}.zip")
                        if running is None:
                            inbox = jobs.safe_spool_file(
                                queue_root, "inbox", f"{job_id}.zip")
                            removed_inbox = False
                            if inbox is not None:
                                try:
                                    inbox.unlink()
                                    removed_inbox = True
                                except FileNotFoundError:
                                    # A worker won the atomic inbox->running move.
                                    pass
                            if removed_inbox:
                                job = _reconcile(db, owner_id, job, queue_root, artifact_root)
                                if job["status"] == "queued":
                                    jobs.finish_unstarted_cancel(
                                        db, owner_id, job_id, queue_root,
                                        inbox_removed=True)
                db.commit()
            except (OSError, ValueError):
                return _error("Unable to request job cancellation", 500)
            job = jobs.get_job(db, owner_id, job_id)
            if job["status"] in ("succeeded", "failed", "cancelled"):
                job = _reconcile(db, owner_id, job, queue_root, artifact_root)
        return _private_json({"ok": True, "job": _public_job(db, job)})

    @registry.route("/student/tex-workbench/jobs/<job_id>/pdf", methods=["GET"])
    @role_required("student")
    def student_tex_workbench_job_pdf(job_id):
        db, owner_id = get_db(), get_student_id()
        try:
            job = jobs.get_job(db, owner_id, job_id)
        except jobs.JobNotFoundError:
            return _error("Job not found", 404)
        job = _reconcile(db, owner_id, job, queue_root, artifact_root)
        if job["status"] != "succeeded" or job.get("artifact_name") != f"{job_id}.pdf":
            return _error("PDF is not available", 404)
        try:
            path = _private_artifact_path(artifact_root, owner_id, job_id)
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_size > jobs.MAX_PDF_BYTES
                    or info.st_size < 5):
                raise ValueError("Invalid private PDF")
            content = jobs.read_private_file(path, jobs.MAX_PDF_BYTES)
            if (not content.startswith(b"%PDF-")
                    or hashlib.sha256(content).hexdigest() != job.get("pdf_sha256")):
                raise ValueError("Private PDF failed integrity validation")
        except (OSError, ValueError):
            return _error("PDF is not available", 404)
        response = make_response(Response(content, mimetype="application/pdf"))
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return {
        "compile": student_tex_workbench_compile,
        "job": student_tex_workbench_job,
        "job_pdf": student_tex_workbench_job_pdf,
        "local_file_upload": student_tex_workbench_local_file_upload,
        "local_files": student_tex_workbench_local_files,
    }
