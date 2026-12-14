"""Dependency-injected HTTP adapter for student TeX Workbench projects."""

import json
import re
from collections.abc import Mapping

from flask import (
    Response,
    jsonify,
    make_response,
    render_template,
    request,
)

from utilities.student_tex_workbench_store import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectValidationError,
)


_SOURCE_TYPES = frozenset({"homework", "bank", "school", "manual", "practice_variant"})
_WRONG_SOURCE_TYPES = _SOURCE_TYPES - {"practice_variant"}
_IMAGE_PATH = re.compile(r"^assets/[0-9a-f]{64}\.(?:png|jpg|webp)$")
_IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_MAX_ITEMS = 100
_MAX_TITLE_LENGTH = 120
_MAX_ID = 9223372036854775807


def _private_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _error(message, status):
    return _private_json({"ok": False, "error": message}, status)


def _valid_id(value):
    return (isinstance(value, int) and not isinstance(value, bool)
            and 0 < value <= _MAX_ID)


def _validated_post_payload(data):
    if not isinstance(data, dict) or set(data) != {"items", "title", "include_images"}:
        raise ValueError("Request must contain exactly items, title, and include_images")
    items = data["items"]
    if not isinstance(items, list) or not items or len(items) > _MAX_ITEMS:
        raise ValueError("Items must be a non-empty list of at most 100 references")

    validated = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each item must be a source reference")
        if set(item) not in ({"source_type", "id"}, {"source_type", "id", "part_keys"}):
            raise ValueError("Item references may contain only source_type, id, and part_keys")
        source_type, source_id = item.get("source_type"), item.get("id")
        if (not isinstance(source_type, str) or source_type not in _SOURCE_TYPES
                or not _valid_id(source_id)):
            raise ValueError("Invalid source type or id")
        key = (source_type, source_id)
        if key in seen:
            raise ValueError("Duplicate source reference")
        seen.add(key)

        ref = {"source_type": source_type, "id": source_id}
        if "part_keys" in item:
            part_keys = item["part_keys"]
            if (not isinstance(part_keys, list) or not part_keys
                    or any(not isinstance(key, str) or not key.strip() for key in part_keys)
                    or len(set(part_keys)) != len(part_keys)):
                raise ValueError("Invalid part_keys selection")
            ref["part_keys"] = list(part_keys)
        validated.append(ref)

    title = data["title"]
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > _MAX_TITLE_LENGTH:
        raise ValueError("Title must be text between 1 and 120 characters")
    if not isinstance(data["include_images"], bool):
        raise ValueError("include_images must be a boolean")
    return validated, title.strip(), data["include_images"]


def _request_json():
    if not request.is_json:
        raise ValueError("A JSON request body is required")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object")
    return data


def _student_variant_cards(db, student_id, variant_ids):
    """Load only requested saved variants owned by this student."""
    if not variant_ids:
        return []
    placeholders = ",".join("?" for _ in variant_ids)
    rows = db.execute(
        "SELECT id,subject,title,question_type,tested_concepts_json,stem,answer,solution "
        "FROM student_variant_questions WHERE student_id=? AND saved_at<>'' "
        f"AND id IN ({placeholders}) ORDER BY id",
        (student_id, *variant_ids),
    ).fetchall()
    cards = []
    for row in rows:
        card = dict(row) if isinstance(row, Mapping) else {
            key: row[index] for index, key in enumerate((
                "id", "subject", "title", "question_type", "tested_concepts_json",
                "stem", "answer", "solution"))
        }
        try:
            tags = json.loads(card.pop("tested_concepts_json") or "[]")
        except (TypeError, ValueError):
            tags = []
        card["tested_concepts"] = (
            [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [])
        cards.append(card)
    return cards


def _project_id(summary):
    return summary.get("project_id", summary.get("id"))


def _storage_root_value(storage_root):
    return storage_root() if callable(storage_root) else storage_root


def _source_return_url(source):
    source_type = source.get("source_type")
    source_id = source.get("source_id")
    if (not isinstance(source_type, str) or source_type not in _SOURCE_TYPES
            or not _valid_id(source_id)):
        return ""
    if source_type == "practice_variant":
        return f"/student/practice-questions?variant_id={source_id}"
    return f"/student/wrong-question/{source_type}/{source_id}"


def _project_response(summary):
    project_id = _project_id(summary)
    return {
        "id": project_id,
        "title": summary.get("title", ""),
        "url": f"/student/tex-workbench/projects/{project_id}",
        "revision": summary.get("revision"),
    }


def _safe_file_name(file_name):
    if file_name in ("exam.tex", "solutions.tex", "manifest.json"):
        return file_name
    if isinstance(file_name, str) and _IMAGE_PATH.fullmatch(file_name):
        return file_name
    raise ProjectValidationError("Invalid project file name")


def register(
    registry,
    role_required,
    *,
    get_db,
    get_student_id,
    normalize_items,
    item_exists,
    selected_cards,
    resolve_paper_questions,
    render_paper_project,
    store_create_project,
    store_get_project,
    store_read_project_file,
    store_save_project_file,
    storage_root,
    image_asset_loader=None,
):
    """Register routes without importing or configuring the host application."""

    @registry.route("/student/tex-workbench/projects", methods=["POST"])
    @role_required("student")
    def student_tex_workbench_create_project():
        try:
            items, title, include_images = _validated_post_payload(_request_json())
        except ValueError as exc:
            return _error(str(exc), 400)

        db = get_db()
        student_id = get_student_id()
        wrong_refs = [item for item in items if item["source_type"] in _WRONG_SOURCE_TYPES]
        wrong_cards = []
        if wrong_refs:
            try:
                normalized = normalize_items([
                    {"source_type": item["source_type"], "id": item["id"]}
                    for item in wrong_refs
                ])
            except (TypeError, ValueError):
                return _error("Invalid source references", 400)
            expected = {(item["source_type"], item["id"]) for item in wrong_refs}
            normalized_keys = {
                (item.get("source_type"), item.get("id"))
                for item in normalized or () if isinstance(item, Mapping)
            }
            if normalized_keys != expected or len(normalized or ()) != len(expected):
                return _error("Invalid source references", 400)
            if any(not item_exists(db, student_id, item) for item in normalized):
                return _error("A selected source is unavailable", 404)
            try:
                wrong_cards, source_error = selected_cards(student_id, normalized)
            except (TypeError, ValueError):
                return _error("A selected source is unavailable", 404)
            if source_error or not isinstance(wrong_cards, (list, tuple)):
                return _error(source_error or "A selected source is unavailable", 404)
            card_keys = [
                (card.get("source_type"), card.get("record_id"))
                for card in wrong_cards if isinstance(card, Mapping)
            ]
            if (len(card_keys) != len(wrong_cards) or len(set(card_keys)) != len(expected)
                    or set(card_keys) != expected):
                return _error("A selected source is unavailable", 404)

        variant_ids = [
            item["id"] for item in items if item["source_type"] == "practice_variant"
        ]
        variant_cards = _student_variant_cards(db, student_id, variant_ids)
        if len(variant_cards) != len(variant_ids):
            return _error("A selected source is unavailable", 404)

        try:
            questions, assets = resolve_paper_questions(
                items,
                wrong_cards,
                variant_cards,
                image_asset_loader=image_asset_loader if include_images else None,
            )
            if not questions:
                return _error("At least one available question is required", 400)
            subject = next((question.get("subject") for question in questions
                            if isinstance(question, Mapping) and question.get("subject")), "")
            project_files = render_paper_project(questions, title, subject, assets=assets)
            summary = store_create_project(
                db, student_id, project_files, _storage_root_value(storage_root))
            db.commit()
        except (ProjectNotFoundError, LookupError) as exc:
            return _error(str(exc) or "A selected source is unavailable", 404)
        except (ProjectValidationError, ProjectConflictError, ValueError) as exc:
            return _error(str(exc) or "Invalid project request", 400)

        return _private_json({"ok": True, "project": _project_response(summary)})

    @registry.route("/student/tex-workbench/projects/<project_id>", methods=["GET"])
    @role_required("student")
    def student_tex_workbench_project(project_id):
        db = get_db()
        student_id = get_student_id()
        try:
            summary = store_get_project(db, student_id, project_id)
            project_id_value = _project_id(summary)
            exam_tex = store_read_project_file(
                db, student_id, project_id_value, "exam.tex", _storage_root_value(storage_root))
            solutions_tex = store_read_project_file(
                db, student_id, project_id_value, "solutions.tex", _storage_root_value(storage_root))
            manifest_text = store_read_project_file(
                db, student_id, project_id_value, "manifest.json", _storage_root_value(storage_root))
        except ProjectNotFoundError:
            return _error("Project not found", 404)
        except ProjectValidationError as exc:
            return _error(str(exc), 400)

        try:
            manifest = json.loads(manifest_text)
            if not isinstance(manifest, dict):
                raise ValueError("manifest must be an object")
        except (TypeError, ValueError):
            return _error("Project manifest is invalid", 500)

        source_manifest = manifest.get("source_manifest")
        if not isinstance(source_manifest, list):
            source_manifest = []
        source_manifest = [
            {**source, "return_url": _source_return_url(source)}
            for source in source_manifest if isinstance(source, Mapping)
        ]
        project = {
            "id": project_id_value,
            "title": summary.get("title", ""),
            "subject": summary.get("subject", ""),
            "revision": summary.get("revision", 1),
            "updated_at": summary.get("updated_at", ""),
            "files": {"exam.tex": exam_tex, "solutions.tex": solutions_tex},
            "engine": manifest.get("engine"),
            "texlive_version": manifest.get("texlive_version"),
            "package_manifest": manifest.get("package_manifest") or {},
            "source_manifest": source_manifest,
        }
        response = make_response(render_template(
            "student_tex_workbench.html",
            project=project,
            exam_file_url=(
                f"/student/tex-workbench/projects/{project_id_value}/files/exam.tex"),
            solutions_file_url=(
                f"/student/tex-workbench/projects/{project_id_value}/files/solutions.tex"),
            save_file_url_template=(
                f"/student/tex-workbench/projects/{project_id_value}/files/__FILE__"),
        ))
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @registry.route(
        "/student/tex-workbench/projects/<project_id>/files/<path:file_name>",
        methods=["GET", "PUT"],
    )
    @role_required("student")
    def student_tex_workbench_project_file(project_id, file_name):
        if request.method == "PUT":
            try:
                name = _safe_file_name(file_name)
                data = _request_json()
                if set(data) != {"content", "expected_revision"}:
                    raise ValueError("Request must contain exactly content and expected_revision")
                content = data["content"]
                revision = data["expected_revision"]
                if not isinstance(content, str):
                    raise ValueError("content must be text")
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                    raise ValueError("expected_revision must be a positive integer")
            except (ProjectValidationError, ValueError) as exc:
                return _error(str(exc), 400)

            db = get_db()
            student_id = get_student_id()
            try:
                summary = store_save_project_file(
                    db, student_id, project_id, name, content, revision)
                db.commit()
            except ProjectNotFoundError:
                return _error("Project not found", 404)
            except ProjectConflictError as exc:
                return _error(str(exc), 409)
            except ProjectValidationError as exc:
                return _error(str(exc), 400)
            return _private_json({"ok": True, "project": _project_response(summary)})

        try:
            name = _safe_file_name(file_name)
            content = store_read_project_file(
                get_db(), get_student_id(), project_id, name, _storage_root_value(storage_root))
        except ProjectNotFoundError:
            return _error("Project file not found", 404)
        except ProjectValidationError as exc:
            return _error(str(exc), 400)

        if name.startswith("assets/"):
            extension = "." + name.rsplit(".", 1)[-1]
            response = make_response(Response(content, mimetype=_IMAGE_MIME_TYPES[extension]))
            response.headers["X-Content-Type-Options"] = "nosniff"
        else:
            response = make_response(_private_json({
                "ok": True,
                "file": {"name": name, "content": content},
            }))
        response.headers["Cache-Control"] = "private, no-store"
        return response

    return {
        "create_project": student_tex_workbench_create_project,
        "project": student_tex_workbench_project,
        "project_file": student_tex_workbench_project_file,
    }
