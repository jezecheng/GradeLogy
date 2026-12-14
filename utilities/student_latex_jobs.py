"""Owner-scoped storage, snapshot, and spool helpers for LaTeX compile jobs.

Spool protocol: inbox/<id>.zip, running/<id>.zip, outbox/<id>.pdf followed by
outbox/<id>.result.json (the result is the worker's completion marker), and
cancel/<id>.cancel. The worker resolves package layers at
latex_package_cache/<texlive_version>/<layer_id>.
"""

import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath

from utilities.student_latex_compile_contracts import (
    MAX_COMPILE_BUNDLE_BYTES,
)


MAX_LOCAL_FILE_BYTES = 5 * 1024 * 1024
MAX_LOCAL_FILES = 64
MAX_LOCAL_FILES_TOTAL_BYTES = 25 * 1024 * 1024
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_RESULT_BYTES = 64 * 1024
MAX_ACTIVE_JOBS_PER_OWNER = 2
PREPARING_RESERVATION_MAX_AGE_SECONDS = 30 * 60
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LAYER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LOCAL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(?:sty|cls)$", re.I)


class JobNotFoundError(LookupError):
    """A job or local file does not exist for this owner."""


class ActiveJobLimitError(ValueError):
    """The owner already has the maximum number of active compile jobs."""


class LocalFileConflictError(ValueError):
    """The expected project revision is stale."""


class LocalFileValidationError(ValueError):
    """A local TeX file name or content is invalid."""


def _row_dict(row, names):
    if row is None:
        return None
    try:
        return dict(row)
    except (TypeError, ValueError):
        return dict(zip(names, row))


def _safe_local_name(name):
    if (not isinstance(name, str) or not _LOCAL_NAME_RE.fullmatch(name)
            or "/" in name or "\\" in name or name in (".", "..")
            or any(ord(char) < 32 for char in name)):
        raise LocalFileValidationError("File name must be a simple .sty or .cls basename")
    return name


def validate_local_file_name(name):
    """Public basename validator shared by the route adapter and stores."""
    return _safe_local_name(name)


def validate_local_content(content):
    if not isinstance(content, str):
        raise LocalFileValidationError("content must be text")
    try:
        encoded = content.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise LocalFileValidationError("content must be valid UTF-8 text") from exc
    if len(encoded) > MAX_LOCAL_FILE_BYTES:
        raise LocalFileValidationError("Local TeX file exceeds the size limit")
    if "\x00" in content:
        raise LocalFileValidationError("Local TeX file contains invalid binary data")
    return encoded, hashlib.sha256(encoded).hexdigest()


def save_local_file(db, owner_id, project_id, file_name, content, expected_revision):
    """Upsert one owner-local .sty/.cls and advance the project revision."""
    name = _safe_local_name(file_name)
    encoded, digest = validate_local_content(content)
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
        raise LocalFileValidationError("expected_revision must be a positive integer")
    project = db.execute(
        "SELECT revision FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
        (project_id, owner_id)).fetchone()
    if project is None:
        raise JobNotFoundError("Project not found")
    count = db.execute(
        "SELECT COUNT(*) FROM student_tex_workbench_local_files "
        "WHERE project_id=? AND owner_id=? AND file_name<>?",
        (project_id, owner_id, name)).fetchone()[0]
    existing = db.execute(
        "SELECT length(content) FROM student_tex_workbench_local_files "
        "WHERE project_id=? AND owner_id=? AND file_name=?",
        (project_id, owner_id, name)).fetchone()
    if existing is None and count >= MAX_LOCAL_FILES:
        raise LocalFileValidationError("A project may contain at most 64 local TeX files")
    current_total = db.execute(
        "SELECT COALESCE(SUM(length(content)),0) FROM student_tex_workbench_local_files "
        "WHERE project_id=? AND owner_id=?", (project_id, owner_id)).fetchone()[0]
    previous_size = existing[0] if existing is not None else 0
    if current_total - previous_size + len(encoded) > MAX_LOCAL_FILES_TOTAL_BYTES:
        raise LocalFileValidationError("Project local TeX files exceed the 25 MiB total limit")

    db.execute("SAVEPOINT student_tex_local_file_save")
    try:
        cursor = db.execute(
            "UPDATE student_tex_workbench_projects "
            "SET revision=revision+1,updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND owner_id=? AND revision=?",
            (project_id, owner_id, expected_revision))
        if cursor.rowcount != 1:
            raise LocalFileConflictError("Project revision changed; reload before uploading")
        db.execute(
            "INSERT INTO student_tex_workbench_local_files "
            "(project_id,owner_id,file_name,content,content_hash,size_bytes,revision) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,file_name) DO UPDATE SET "
            "owner_id=excluded.owner_id,content=excluded.content,"
            "content_hash=excluded.content_hash,size_bytes=excluded.size_bytes,"
            "revision=excluded.revision,updated_at=CURRENT_TIMESTAMP",
            (project_id, owner_id, name, encoded, digest, len(encoded), expected_revision + 1))
        db.execute("RELEASE student_tex_local_file_save")
    except BaseException:
        db.execute("ROLLBACK TO student_tex_local_file_save")
        db.execute("RELEASE student_tex_local_file_save")
        raise
    return {
        "name": name,
        "sha256": digest,
        "size_bytes": len(encoded),
        "revision": expected_revision + 1,
    }


def list_local_files(db, owner_id, project_id):
    """Return metadata only; never return local file contents."""
    project = db.execute(
        "SELECT revision FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
        (project_id, owner_id)).fetchone()
    if project is None:
        raise JobNotFoundError("Project not found")
    rows = db.execute(
        "SELECT f.file_name,f.content,f.content_hash,f.size_bytes FROM "
        "student_tex_workbench_local_files f JOIN student_tex_workbench_projects p "
        "ON p.id=f.project_id WHERE p.id=? AND p.owner_id=? AND f.owner_id=? "
        "ORDER BY f.file_name", (project_id, owner_id, owner_id)).fetchall()
    files = []
    for row in rows:
        name = _safe_local_name(row[0])
        content = bytes(row[1])
        digest = hashlib.sha256(content).hexdigest()
        if digest != row[2] or len(content) != row[3]:
            raise LocalFileValidationError("Stored local TeX file failed integrity validation")
        files.append({"name": name, "sha256": digest, "size_bytes": len(content)})
    return {"revision": project[0], "files": files}


def snapshot_local_files(db, owner_id, project_id):
    """Read exact local-file bytes with an owner-qualified query."""
    rows = db.execute(
        "SELECT f.file_name,f.content,f.content_hash,f.size_bytes "
        "FROM student_tex_workbench_local_files f JOIN student_tex_workbench_projects p "
        "ON p.id=f.project_id WHERE p.id=? AND p.owner_id=? AND f.owner_id=? "
        "ORDER BY f.file_name", (project_id, owner_id, owner_id)).fetchall()
    snapshots = []
    for row in rows:
        name = _safe_local_name(row[0])
        content = bytes(row[1])
        digest = hashlib.sha256(content).hexdigest()
        if digest != row[2] or len(content) != row[3]:
            raise LocalFileValidationError("Stored local TeX file failed integrity validation")
        snapshots.append({"name": name, "content": content, "sha256": digest,
                          "size_bytes": len(content)})
    return snapshots


def project_revision(db, owner_id, project_id):
    row = db.execute(
        "SELECT revision FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
        (project_id, owner_id)).fetchone()
    if row is None:
        raise JobNotFoundError("Project not found")
    return row[0]


def reserve_job_record(db, record, *, active_limit=MAX_ACTIVE_JOBS_PER_OWNER):
    """Atomically reserve an owner slot before package resolution/build work."""
    db.execute("SAVEPOINT student_latex_job_create")
    try:
        cursor = db.execute(
            "INSERT INTO student_latex_compile_jobs "
            "(id,owner_id,project_id,project_revision,source_sha256,engine,texlive_version,"
            "package_profile,package_lock_json,status,queued_at) "
            "SELECT ?,p.owner_id,p.id,?,?,?,?,?,'{}','preparing',? "
            "FROM student_tex_workbench_projects p WHERE p.id=? AND p.owner_id=? AND p.revision=? "
            "AND (SELECT COUNT(*) FROM student_latex_compile_jobs active "
            "WHERE active.owner_id=p.owner_id AND active.status IN "
            "('queued','preparing','running')) < ?",
            (record["id"], record["project_revision"], record["source_sha256"],
             record["engine"], record["texlive_version"], record["package_profile"],
             record["queued_at"], record["project_id"], record["owner_id"],
             record["project_revision"], active_limit))
        if cursor.rowcount != 1:
            project = db.execute(
                "SELECT revision FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
                (record["project_id"], record["owner_id"])).fetchone()
            if project is None:
                raise JobNotFoundError("Project not found")
            if project[0] != record["project_revision"]:
                raise LocalFileConflictError("Project revision changed; reload before compiling")
            raise ActiveJobLimitError("Too many active compile jobs")
        db.execute("RELEASE student_latex_job_create")
    except BaseException:
        db.execute("ROLLBACK TO student_latex_job_create")
        db.execute("RELEASE student_latex_job_create")
        raise


def finalize_reserved_job(db, owner_id, job_id, package_lock_json):
    """Promote a live reservation to queued after bundle staging succeeds."""
    cursor = db.execute(
        "UPDATE student_latex_compile_jobs SET package_lock_json=?,status='queued' "
        "WHERE id=? AND owner_id=? AND status='preparing' AND cancel_requested=0",
        (package_lock_json, job_id, owner_id))
    if cursor.rowcount != 1:
        raise LocalFileConflictError("Compile reservation was cancelled or is no longer active")


def release_preparing_job(db, owner_id, job_id):
    """Release an unqueued reservation after a resolver/build error."""
    db.execute(
        "DELETE FROM student_latex_compile_jobs WHERE id=? AND owner_id=? AND status='preparing'",
        (job_id, owner_id))


_JOB_COLUMNS = (
    "id", "owner_id", "project_id", "project_revision", "source_sha256", "engine",
    "texlive_version", "package_profile", "package_lock_json", "status", "queued_at",
    "started_at", "finished_at", "cancel_requested", "artifact_name", "pdf_sha256",
    "page_count", "duration_ms", "pdf_size_bytes", "error_code", "log_summary",
)


def get_job(db, owner_id, job_id):
    if not isinstance(job_id, str) or not _ID_RE.fullmatch(job_id):
        raise JobNotFoundError("Job not found")
    row = db.execute(
        "SELECT " + ",".join(_JOB_COLUMNS) +
        " FROM student_latex_compile_jobs WHERE id=? AND owner_id=?",
        (job_id, owner_id)).fetchone()
    if row is None:
        raise JobNotFoundError("Job not found")
    return _row_dict(row, _JOB_COLUMNS)


def list_active_jobs(db, owner_id):
    """Return only this owner's active jobs for request-time reconciliation."""
    rows = db.execute(
        "SELECT " + ",".join(_JOB_COLUMNS) +
        " FROM student_latex_compile_jobs WHERE owner_id=? "
        "AND status IN ('queued','preparing','running') ORDER BY queued_at,id",
        (owner_id,)).fetchall()
    return [_row_dict(row, _JOB_COLUMNS) for row in rows]


def reclaim_stale_preparing_jobs(
    db, owner_id, queue_root, *, max_age_seconds=PREPARING_RESERVATION_MAX_AGE_SECONDS
):
    """Fail aged owner reservations only when no worker-visible bundle exists."""
    now = datetime.now(timezone.utc)
    rows = db.execute(
        "SELECT id,queued_at FROM student_latex_compile_jobs "
        "WHERE owner_id=? AND status='preparing'", (owner_id,)).fetchall()
    reclaimed = 0
    for job_id, queued_at in rows:
        try:
            created = datetime.fromisoformat(str(queued_at).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        if (now - created).total_seconds() < max_age_seconds:
            continue
        inbox = safe_spool_file(queue_root, "inbox", f"{job_id}.zip")
        running = safe_spool_file(queue_root, "running", f"{job_id}.zip")
        if inbox is not None or running is not None:
            continue
        cursor = db.execute(
            "UPDATE student_latex_compile_jobs SET status='failed',finished_at=?,"
            "error_code='preparation_timeout',log_summary='Package preparation expired' "
            "WHERE id=? AND owner_id=? AND status='preparing' AND queued_at=?",
            (now_iso(), job_id, owner_id, queued_at))
        reclaimed += max(cursor.rowcount, 0)
    if reclaimed:
        db.commit()
    return reclaimed


def update_job_result(db, owner_id, job_id, *, status, finished_at, error_code="",
                      log_summary="", artifact_name=None, pdf_sha256=None, page_count=None,
                      duration_ms=None, pdf_size_bytes=None):
    if status not in ("succeeded", "failed", "cancelled"):
        raise ValueError("Invalid terminal job status")
    cursor = db.execute(
        "UPDATE student_latex_compile_jobs SET status=?,finished_at=?,error_code=?,"
        "log_summary=?,artifact_name=?,pdf_sha256=?,page_count=?,duration_ms=?,pdf_size_bytes=? "
        "WHERE id=? AND owner_id=? AND status IN ('queued','preparing','running')",
        (status, finished_at, error_code or None, log_summary, artifact_name,
         pdf_sha256, page_count, duration_ms, pdf_size_bytes, job_id, owner_id))
    return cursor.rowcount == 1


def request_cancel(db, owner_id, job_id):
    db.execute(
        "UPDATE student_latex_compile_jobs SET cancel_requested=1 "
        "WHERE id=? AND owner_id=? AND status IN ('queued','preparing','running')",
        (job_id, owner_id))


def finish_unstarted_cancel(db, owner_id, job_id, queue_root, *, inbox_removed):
    """Terminalize only after this request removed inbox and running is absent."""
    if not inbox_removed:
        return False
    running = safe_spool_file(queue_root, "running", f"{job_id}.zip")
    inbox = safe_spool_file(queue_root, "inbox", f"{job_id}.zip")
    if running is not None or inbox is not None:
        return False
    cursor = db.execute(
        "UPDATE student_latex_compile_jobs SET status='cancelled',finished_at=?,"
        "cancel_requested=1 WHERE id=? AND owner_id=? AND cancel_requested=1 "
        "AND status='queued'",
        (now_iso(), job_id, owner_id))
    return cursor.rowcount == 1


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _root_path(value):
    return Path(value() if callable(value) else value).expanduser().absolute()


def queue_directories(queue_root):
    root = _root_path(queue_root)
    if root.is_symlink():
        raise ValueError("Queue root must not be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid queue root")
    result = {name: root / name for name in ("inbox", "running", "outbox", "cancel")}
    for path in result.values():
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or path.resolve().parent != root.resolve() or not path.is_dir():
            raise ValueError("Invalid queue directory")
    return result


def _zip_entry_name(name):
    path = PurePosixPath(name)
    if (not isinstance(name, str) or not name or path.is_absolute()
            or "\\" in name or any(part in ("", ".", "..") for part in name.split("/"))
            or path.as_posix() != name):
        raise ValueError("Unsafe compile bundle path")
    return name


def source_digest(files):
    descriptors = [
        {"file_name": name, "sha256": hashlib.sha256(content).hexdigest(),
         "size_bytes": len(content)}
        for name, content in sorted(files.items())
    ]
    canonical = json.dumps(descriptors, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest(), descriptors


def build_bundle(manifest, files):
    """Build a deterministic bounded zip payload (no filesystem writes)."""
    payload = BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        items = [("manifest.json", json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))]
        items.extend(files.items())
        expanded = 0
        for name, content in sorted(items, key=lambda item: item[0]):
            _zip_entry_name(name)
            if not isinstance(content, bytes):
                raise ValueError("Compile bundle entries must be bytes")
            expanded += len(content)
            if expanded > MAX_COMPILE_BUNDLE_BYTES:
                raise ValueError("Compile bundle exceeds the size limit")
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            archive.writestr(info, content)
    result = payload.getvalue()
    if len(result) > MAX_COMPILE_BUNDLE_BYTES:
        raise ValueError("Compile bundle exceeds the size limit")
    return result


def atomic_write(path, content, *, mode=0o600):
    """Atomically replace a private file in its already validated directory."""
    target = Path(path)
    parent = target.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError("Invalid private file directory")
    fd, temporary = tempfile.mkstemp(prefix="." + target.name + ".", dir=str(parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_bundle(queue_root, job_id, content):
    if not _ID_RE.fullmatch(job_id):
        raise ValueError("Invalid job id")
    dirs = queue_directories(queue_root)
    destination = dirs["inbox"] / f"{job_id}.zip"
    if destination.exists() or destination.is_symlink():
        raise ValueError("Compile bundle already exists")
    atomic_write(destination, content)
    return destination


def write_cancel_marker(queue_root, job_id):
    if not _ID_RE.fullmatch(job_id):
        raise ValueError("Invalid job id")
    dirs = queue_directories(queue_root)
    marker = dirs["cancel"] / f"{job_id}.cancel"
    if not marker.exists():
        atomic_write(marker, b"cancel\n")
    return marker


def safe_spool_file(queue_root, subdirectory, file_name, *, max_size=None):
    dirs = queue_directories(queue_root)
    if subdirectory not in dirs or "/" in file_name or "\\" in file_name:
        return None
    path = dirs[subdirectory] / file_name
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        return None
    if max_size is not None and info.st_size > max_size:
        raise ValueError("Spool file exceeds the size limit")
    return path


def unlink_spool_file(queue_root, subdirectory, file_name):
    """Remove only a regular direct child of a validated spool directory."""
    path = safe_spool_file(queue_root, subdirectory, file_name)
    if path is None:
        return False
    path.unlink()
    return True


def cleanup_outbox_result(queue_root, job_id):
    """Best-effort removal of terminal worker output and cancel marker files."""
    if not _ID_RE.fullmatch(job_id):
        return False
    clean = True
    for directory, name in (
            ("outbox", f"{job_id}.result.json"),
            ("outbox", f"{job_id}.pdf"),
            ("cancel", f"{job_id}.cancel")):
        try:
            unlink_spool_file(queue_root, directory, name)
        except (OSError, ValueError):
            clean = False
    return clean


def read_private_file(path, max_size):
    """Read a bounded regular file without following a final-component symlink."""
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_size:
            raise ValueError("Private file failed size or type validation")
        with os.fdopen(descriptor, "rb") as source:
            descriptor = -1
            data = source.read(max_size + 1)
        if len(data) > max_size:
            raise ValueError("Private file exceeds the size limit")
        return data
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def validate_package_lock(lock, *, engine, texlive_version, package_profile, local_files):
    """Validate resolver output before its lock enters a queue bundle/job row."""
    if not isinstance(lock, dict) or set(lock) != {
            "contract_version", "profile_id", "texlive_version", "engine", "packages",
            "local_files", "layer_id", "lock_sha256"}:
        raise ValueError("Package resolver returned an invalid lock")
    if (lock["contract_version"] != 1 or lock["profile_id"] != package_profile
            or lock["texlive_version"] != texlive_version or lock["engine"] != engine
            or not isinstance(lock["packages"], list)
            or not isinstance(lock["local_files"], list)
            or not isinstance(lock["layer_id"], str)
            or not _LAYER_RE.fullmatch(lock["layer_id"])
            or not isinstance(lock["lock_sha256"], str)
            or not _SHA256_RE.fullmatch(lock["lock_sha256"])):
        raise ValueError("Package resolver returned a mismatched lock")
    normalized_local = []
    for entry in lock["local_files"]:
        if (not isinstance(entry, dict) or set(entry) != {"file_name", "sha256", "size_bytes"}
                or not isinstance(entry["file_name"], str)
                or not _SHA256_RE.fullmatch(str(entry["sha256"]))
                or isinstance(entry["size_bytes"], bool) or not isinstance(entry["size_bytes"], int)):
            raise ValueError("Package resolver returned invalid local-file lock entries")
        normalized_local.append(entry)
    expected_local = [
        {"file_name": item["name"], "sha256": item["sha256"], "size_bytes": item["size_bytes"]}
        for item in local_files
    ]
    if sorted(normalized_local, key=lambda value: value["file_name"]) != sorted(
            expected_local, key=lambda value: value["file_name"]):
        raise ValueError("Package resolver local-file lock does not match the project snapshot")
    for entry in lock["packages"]:
        if (not isinstance(entry, dict) or set(entry) != {
                "requested_name", "ctan_package", "version", "archive_sha256"}
                or not all(isinstance(entry[key], str) and entry[key] for key in
                           ("requested_name", "ctan_package", "version"))
                or not _SHA256_RE.fullmatch(str(entry["archive_sha256"]))):
            raise ValueError("Package resolver returned invalid package lock entries")
    return lock


def sanitize_log_summary(value):
    if not isinstance(value, str):
        return ""
    # Worker log summaries are untrusted; remove control characters and path-like details.
    text = " ".join("".join(char if char >= " " else " " for char in value).split())
    text = re.sub(r"(?:[A-Za-z]:)?(?:[/\\][^\s:]+)+", "[path]", text)
    return text[:2000]
