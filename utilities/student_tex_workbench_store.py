"""Owner-scoped persistence for student TeX Workbench projects."""

import hashlib
import json
import os
import re
import uuid
from pathlib import Path, PurePosixPath

try:
    from utilities.student_paper_contracts import PAPER_PROJECT_FILES
except ImportError:  # Python versions predating typing.NotRequired support.
    PAPER_PROJECT_FILES = ("exam.tex", "solutions.tex")


class ProjectNotFoundError(LookupError):
    """Project/file missing or not owned by the requesting user (HTTP 404)."""

    status_code = 404


class ProjectConflictError(ValueError):
    """The project's revision no longer matches the client's expectation."""

    status_code = 409


class ProjectValidationError(ValueError):
    """Invalid project or file data supplied to the store."""


_EDITABLE_FILES = frozenset(PAPER_PROJECT_FILES)
_MANIFEST_FILE = "manifest.json"
_HASH_NAME = re.compile(r"^[0-9a-f]{64}(?:\.[a-zA-Z0-9]{1,10})?$")


def _validated_file_name(file_name):
    if not isinstance(file_name, str) or not file_name or "\\" in file_name:
        raise ProjectValidationError("Invalid project file name")
    if "\x00" in file_name or any(ord(char) < 32 for char in file_name):
        raise ProjectValidationError("Invalid project file name")
    path = PurePosixPath(file_name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in file_name.split("/")):
        raise ProjectValidationError("Invalid project file path")
    if path.as_posix() != file_name:
        raise ProjectValidationError("Invalid project file path")
    return file_name


def _asset_data(asset):
    if not isinstance(asset, dict):
        raise ProjectValidationError("Invalid project image asset")
    name = _validated_file_name(asset.get("path"))
    if name in _EDITABLE_FILES or name == _MANIFEST_FILE:
        raise ProjectValidationError("Image asset path conflicts with a project file")
    data = asset.get("content")
    if not isinstance(data, bytes):
        raise ProjectValidationError("Image asset content must be bytes")
    digest = hashlib.sha256(data).hexdigest()
    supplied_hash = asset.get("content_hash")
    if supplied_hash and supplied_hash != digest:
        raise ProjectValidationError("Image asset content hash does not match")
    mime_type = asset.get("mime_type", "")
    if not isinstance(mime_type, str):
        raise ProjectValidationError("Invalid image MIME type")
    suffix = PurePosixPath(name).suffix
    if not re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", suffix or ""):
        suffix = ""
    return name, data, digest, mime_type, suffix


def _ensure_storage_directory(storage_root, project_id):
    root = Path(storage_root).expanduser().absolute()
    if root.is_symlink():
        raise ProjectValidationError("Storage root must not be a symlink")
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise ProjectValidationError("Invalid storage root")
    project_dir = root / project_id
    try:
        project_dir.mkdir(mode=0o700)
    except FileExistsError:
        if project_dir.is_symlink() or not project_dir.is_dir():
            raise ProjectValidationError("Invalid project storage directory")
    if project_dir.is_symlink() or project_dir.resolve().parent != root.resolve():
        raise ProjectValidationError("Invalid project storage directory")
    return root, project_dir


def _write_new_asset(path, content):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise


def _safe_asset_path(storage_root, project_id, stored_path):
    path = _validated_file_name(stored_path)
    parts = path.split("/")
    if len(parts) != 2 or parts[0] != project_id or not _HASH_NAME.fullmatch(parts[1]):
        raise ProjectValidationError("Invalid stored asset path")
    root = Path(storage_root).expanduser().absolute()
    project_dir = root / project_id
    target = project_dir / parts[1]
    if (root.is_symlink() or project_dir.is_symlink() or target.is_symlink() or
            not target.is_file() or target.resolve().parent != project_dir.resolve()):
        raise ProjectNotFoundError("Project asset was not found")
    return target


def _summary(db, project_row):
    project_id = project_row[0]
    names = [row[0] for row in db.execute(
        "SELECT file_name FROM student_tex_workbench_files "
        "WHERE project_id=? AND owner_id=? ORDER BY file_name",
        (project_id, project_row[1]))]
    return {
        "project_id": project_id,
        "contract_version": project_row[2],
        "title": project_row[3],
        "subject": project_row[4],
        "revision": project_row[5],
        "created_at": project_row[6],
        "updated_at": project_row[7],
        "file_names": names,
    }


def create_project(db, owner_id, project_files, storage_root):
    """Persist a generated project and return a serializable summary."""
    if not isinstance(project_files, dict):
        raise ProjectValidationError("Invalid PaperProjectFiles payload")
    for key in ("contract_version", "title", "subject", "exam_tex", "solutions_tex",
                "assets", "source_manifest", "group_order", "engine", "texlive_version",
                "package_manifest"):
        if key not in project_files:
            raise ProjectValidationError(f"Missing PaperProjectFiles field: {key}")
    if (not isinstance(project_files["exam_tex"], str) or
            not isinstance(project_files["solutions_tex"], str)):
        raise ProjectValidationError("TeX source files must be text")
    if not isinstance(project_files["assets"], list):
        raise ProjectValidationError("Project assets must be a list")

    assets = [_asset_data(asset) for asset in project_files["assets"]]
    if len({asset[0] for asset in assets}) != len(assets):
        raise ProjectValidationError("Duplicate project image asset path")
    project_id = uuid.uuid4().hex
    root, project_dir = _ensure_storage_directory(storage_root, project_id)
    staged_paths = []
    database_saved = False
    try:
        manifest = {
            "contract_version": project_files["contract_version"],
            "source_manifest": project_files["source_manifest"],
            "group_order": project_files["group_order"],
            "engine": project_files["engine"],
            "texlive_version": project_files["texlive_version"],
            "package_manifest": project_files["package_manifest"],
        }
        manifest_content = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        source_manifest_json = json.dumps(
            project_files["source_manifest"], ensure_ascii=False, sort_keys=True)
        group_order_json = json.dumps(
            project_files["group_order"], ensure_ascii=False, sort_keys=True)
        package_manifest_json = json.dumps(
            project_files["package_manifest"], ensure_ascii=False, sort_keys=True)
        stored_assets = []
        staged_by_path = {}
        for name, content, digest, mime_type, suffix in assets:
            generated_name = f"{digest}{suffix}"
            destination = project_dir / generated_name
            if destination not in staged_by_path:
                _write_new_asset(destination, content)
                staged_paths.append(destination)
                staged_by_path[destination] = digest
            stored_assets.append((name, f"{project_id}/{generated_name}", mime_type, digest))

        db.execute("SAVEPOINT student_tex_workbench_create")
        try:
            db.execute(
                "INSERT INTO student_tex_workbench_projects "
                "(id,owner_id,contract_version,title,subject,source_manifest_json,"
                "group_order_json,engine,texlive_version,package_manifest_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (project_id, owner_id, project_files["contract_version"],
                 str(project_files["title"]), str(project_files["subject"]),
                 source_manifest_json, group_order_json, str(project_files["engine"]),
                 str(project_files["texlive_version"]), package_manifest_json))
            file_rows = [
                ("exam.tex", project_files["exam_tex"], None, "", "", 1),
                ("solutions.tex", project_files["solutions_tex"], None, "", "", 1),
                (_MANIFEST_FILE, manifest_content, None, "application/json", "", 0),
            ]
            for name, stored_path, mime_type, digest in stored_assets:
                file_rows.append((name, None, stored_path, mime_type, digest, 0))
            db.executemany(
                "INSERT INTO student_tex_workbench_files "
                "(project_id,owner_id,file_name,text_content,storage_path,mime_type,"
                "content_hash,editable) VALUES(?,?,?,?,?,?,?,?)",
                [(project_id, owner_id, *row) for row in file_rows])
            db.execute("RELEASE student_tex_workbench_create")
            database_saved = True
        except BaseException:
            db.execute("ROLLBACK TO student_tex_workbench_create")
            db.execute("RELEASE student_tex_workbench_create")
            raise
        return get_project(db, owner_id, project_id)
    except BaseException:
        if not database_saved:
            for path in staged_paths:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            try:
                project_dir.rmdir()
            except OSError:
                pass
        raise


def get_project(db, owner_id, project_id):
    """Return safe project metadata only; never return stored bytes or secrets."""
    row = db.execute(
        "SELECT id,owner_id,contract_version,title,subject,revision,created_at,updated_at "
        "FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
        (project_id, owner_id)).fetchone()
    if row is None:
        raise ProjectNotFoundError("Project not found")
    return _summary(db, row)


def read_project_file(db, owner_id, project_id, file_name, storage_root):
    """Read a project source, manifest, or image with owner-qualified lookup."""
    name = _validated_file_name(file_name)
    row = db.execute(
        "SELECT f.text_content,f.storage_path FROM student_tex_workbench_files f "
        "JOIN student_tex_workbench_projects p ON p.id=f.project_id "
        "WHERE p.id=? AND p.owner_id=? AND f.owner_id=? AND f.file_name=?",
        (project_id, owner_id, owner_id, name)).fetchone()
    if row is None:
        raise ProjectNotFoundError("Project file not found")
    text_content, storage_path = row
    if text_content is not None:
        return text_content
    path = _safe_asset_path(storage_root, project_id, storage_path)
    return path.read_bytes()


def save_project_file(db, owner_id, project_id, file_name, content, expected_revision):
    """Save one editable source if the project revision still matches."""
    name = _validated_file_name(file_name)
    if name not in _EDITABLE_FILES:
        raise ProjectValidationError("Only exam.tex and solutions.tex are editable")
    if not isinstance(content, str):
        raise ProjectValidationError("TeX source content must be text")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        raise ProjectValidationError("Expected revision must be an integer")

    project = db.execute(
        "SELECT revision FROM student_tex_workbench_projects WHERE id=? AND owner_id=?",
        (project_id, owner_id)).fetchone()
    if project is None:
        raise ProjectNotFoundError("Project not found")
    file_row = db.execute(
        "SELECT id FROM student_tex_workbench_files "
        "WHERE project_id=? AND owner_id=? AND file_name=? AND editable=1",
        (project_id, owner_id, name)).fetchone()
    if file_row is None:
        raise ProjectNotFoundError("Editable project file not found")

    db.execute("SAVEPOINT student_tex_workbench_save")
    try:
        cursor = db.execute(
            "UPDATE student_tex_workbench_projects "
            "SET revision=revision+1,updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND owner_id=? AND revision=?",
            (project_id, owner_id, expected_revision))
        if cursor.rowcount != 1:
            raise ProjectConflictError(
                "Project changed since it was loaded; reload before saving (HTTP 409)")
        db.execute(
            "UPDATE student_tex_workbench_files SET text_content=?,revision=?,"
            "updated_at=CURRENT_TIMESTAMP WHERE id=? AND project_id=? AND owner_id=?",
            (content, expected_revision + 1, file_row[0], project_id, owner_id))
        db.execute("RELEASE student_tex_workbench_save")
    except BaseException:
        db.execute("ROLLBACK TO student_tex_workbench_save")
        db.execute("RELEASE student_tex_workbench_save")
        raise
    return get_project(db, owner_id, project_id)
