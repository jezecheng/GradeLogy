import hashlib
import sqlite3

import pytest

from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_tex_workbench_store import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectValidationError,
    create_project,
    get_project,
    read_project_file,
    save_project_file,
)


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    create_student_tex_workbench_v28(connection)
    yield connection
    connection.close()


def paper_files(image_path="images/question.png", image_content=b"fake-png-data"):
    return {
        "contract_version": 1,
        "title": "Practice paper",
        "subject": "English",
        "exam_tex": r"\includegraphics{images/question.png}\n\begin{document}Exam\end{document}",
        "solutions_tex": r"\begin{document}Answer\end{document}",
        "assets": [{
            "path": image_path,
            "mime_type": "image/png",
            "content_hash": hashlib.sha256(image_content).hexdigest(),
            "content": image_content,
        }],
        "source_manifest": [{
            "source_type": "manual",
            "source_id": 7,
            "source_revision": "abc",
            "included_part_keys": ["a"],
            "generated_question_numbers": ["1"],
        }],
        "group_order": ["grammar"],
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_manifest": {"graphicx": "available"},
    }


def test_create_read_and_save_roundtrip_is_owner_scoped(db, tmp_path):
    image = b"image snapshot bytes"
    files = paper_files(image_content=image)
    project = create_project(db, 11, files, tmp_path)

    assert project["revision"] == 1
    assert project["title"] == "Practice paper"
    assert "owner_id" not in project
    assert read_project_file(db, 11, project["project_id"], "exam.tex", tmp_path) == files["exam_tex"]
    assert read_project_file(db, 11, project["project_id"], "solutions.tex", tmp_path) == files["solutions_tex"]
    assert read_project_file(db, 11, project["project_id"], "manifest.json", tmp_path)
    assert read_project_file(
        db, 11, project["project_id"], "images/question.png", tmp_path) == image

    stored_path = db.execute(
        "SELECT storage_path FROM student_tex_workbench_files "
        "WHERE project_id=? AND file_name=?", (project["project_id"], "images/question.png")
    ).fetchone()[0]
    assert stored_path.startswith(project["project_id"] + "/")
    assert hashlib.sha256(image).hexdigest() in stored_path
    assert (tmp_path / stored_path).read_bytes() == image

    with pytest.raises(ProjectNotFoundError):
        get_project(db, 12, project["project_id"])
    with pytest.raises(ProjectNotFoundError):
        read_project_file(db, 12, project["project_id"], "exam.tex", tmp_path)
    with pytest.raises(ProjectNotFoundError):
        save_project_file(db, 12, project["project_id"], "exam.tex", "stolen", 1)

    updated = save_project_file(
        db, 11, project["project_id"], "exam.tex", "updated source", 1)
    assert updated["revision"] == 2
    assert read_project_file(db, 11, project["project_id"], "exam.tex", tmp_path) == "updated source"


def test_revision_conflict_returns_409_style_error(db, tmp_path):
    project = create_project(db, 1, paper_files(), tmp_path)
    save_project_file(db, 1, project["project_id"], "exam.tex", "first edit", 1)

    with pytest.raises(ProjectConflictError) as error:
        save_project_file(db, 1, project["project_id"], "solutions.tex", "stale edit", 1)
    assert error.value.status_code == 409
    assert "revision" in str(error.value).lower() or "changed" in str(error.value).lower()
    assert get_project(db, 1, project["project_id"])["revision"] == 2


@pytest.mark.parametrize("bad_name", [
    "../escape.png", "/absolute.png", "folder/../../escape.png", r"folder\escape.png",
])
def test_rejects_unsafe_asset_paths(db, tmp_path, bad_name):
    with pytest.raises(ProjectValidationError):
        create_project(db, 1, paper_files(image_path=bad_name), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_only_tex_sources_are_editable_and_file_paths_are_validated(db, tmp_path):
    project = create_project(db, 1, paper_files(), tmp_path)
    for name in ("manifest.json", "images/question.png", "../exam.tex", "/exam.tex"):
        with pytest.raises(ProjectValidationError):
            save_project_file(db, 1, project["project_id"], name, "no", 1)
    with pytest.raises(ProjectValidationError):
        read_project_file(db, 1, project["project_id"], "../exam.tex", tmp_path)


def test_cleans_staged_assets_when_database_insert_fails(db, tmp_path):
    db.execute("CREATE TRIGGER reject_workbench_project BEFORE INSERT ON "
               "student_tex_workbench_projects BEGIN SELECT RAISE(ABORT,'rejected'); END")
    with pytest.raises(sqlite3.IntegrityError):
        create_project(db, 1, paper_files(), tmp_path)
    assert list(tmp_path.iterdir()) == []
