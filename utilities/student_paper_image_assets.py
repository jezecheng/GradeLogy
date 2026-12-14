"""Load owner-authorized question stem images for private TeX projects.

The card and part arguments select content only. Every source is re-authorized
against the database before any file is read; client-facing image URLs are never
used here.
"""

import json
import os
import re
import sqlite3
from collections.abc import Mapping
from pathlib import PurePosixPath


_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg", ".webp": "image/webp"}
_MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _value(row, key, default=None):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _parts(root):
    """Yield a validated source tree in parent-first order."""
    found = []
    seen = set()

    def walk(item, ancestors):
        if not isinstance(item, Mapping):
            raise ValueError("invalid source part")
        key = item.get("key")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("invalid source part key")
        seen.add(key)
        found.append((item, ancestors))
        children = item.get("subquestions") or []
        if not isinstance(children, list):
            raise ValueError("invalid source children")
        for child in children:
            walk(child, (*ancestors, item))

    walk(root, ())
    return found


def _selected_leaf_keys(root, selected_json, *, legacy_empty_all=False):
    try:
        selected = json.loads(selected_json or "[]")
    except (TypeError, ValueError):
        return set()
    if not isinstance(selected, list) or any(not isinstance(key, str) for key in selected):
        return set()
    entries = _parts(root)
    keys = {item["key"] for item, _ in entries}
    if any(key not in keys for key in selected):
        return set()
    whole = (legacy_empty_all and not selected) or root.get("key") in selected
    chosen = set()

    def walk(item, inherited=False):
        include = whole or inherited or item["key"] in selected
        children = item.get("subquestions") or []
        if not children and include:
            chosen.add(item["key"])
        for child in children:
            walk(child, include)

    walk(root)
    return chosen


def _selected_card_part(card, part, selected_leaf_keys):
    if part is None:
        return None
    part_key = part.get("part_key", part.get("key")) if isinstance(part, Mapping) else None
    if not isinstance(part_key, str) or part_key not in selected_leaf_keys:
        return None
    card_parts = card.get("target_parts")
    if not isinstance(card_parts, list):
        return None
    if not any(isinstance(candidate, Mapping)
               and candidate.get("part_key") == part_key for candidate in card_parts):
        return None
    return part_key


def _stem_refs(root, selected_leaf_keys, part_key=None):
    """Return stem images on the mother or a selected leaf's ancestry only."""
    entries = _parts(root)
    refs = []
    if part_key is None:
        candidates = [(item, ancestors) for item, ancestors in entries
                      if not ancestors and item.get("key") == root.get("key")]
    else:
        candidates = [(item, ancestors) for item, ancestors in entries
                      if item.get("key") == part_key and part_key in selected_leaf_keys]
    if not candidates:
        return []
    item, ancestors = candidates[0]
    # Prefer an image attached directly to the selected leaf; ancestors still
    # contribute shared stem figures if the leaf has none of its own.
    for current in (item, *reversed(ancestors)):
        values = current.get("stem_images")
        if isinstance(values, str):
            values = [values]
        if isinstance(values, list):
            refs.extend(value for value in values if isinstance(value, str))
    return list(dict.fromkeys(refs))


def _safe_relative_ref(reference, *, basename_only):
    if (not isinstance(reference, str) or not reference or "\x00" in reference
            or "\\" in reference or ":" in reference or reference.startswith("/")):
        return False
    pieces = reference.split("/")
    if any(piece in ("", ".", "..") for piece in pieces):
        return False
    if basename_only and len(pieces) != 1:
        return False
    return PurePosixPath(reference).suffix.lower() in _IMAGE_TYPES


def _read_image(root, reference, *, basename_only=False):
    if not _safe_relative_ref(reference, basename_only=basename_only):
        return None
    root_abs = os.path.abspath(os.fspath(root))
    root_real = os.path.realpath(root_abs)
    if not os.path.isdir(root_real):
        return None
    path = os.path.join(root_abs, *reference.split("/"))
    real_path = os.path.realpath(path)
    try:
        if os.path.commonpath((root_real, real_path)) != root_real or not os.path.isfile(real_path):
            return None
        size = os.path.getsize(real_path)
        if size <= 0 or size > _MAX_IMAGE_BYTES:
            return None
        with open(real_path, "rb") as source:
            content = source.read(_MAX_IMAGE_BYTES + 1)
    except (OSError, ValueError):
        return None
    if len(content) > _MAX_IMAGE_BYTES:
        return None
    mime_type = _sniff_image(content)
    expected = _IMAGE_TYPES[PurePosixPath(reference).suffix.lower()]
    if mime_type != expected:
        return None
    return {"content": content, "mime_type": mime_type}


def _sniff_image(content):
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def _bank_asset(db, student_id, card, part, upload_dir):
    review_id = card.get("record_id")
    if not _positive_id(review_id):
        return None
    row = db.execute(
        "SELECT q.id AS question_id,q.question_json,p.storage_key,p.assets_json "
        "FROM student_bank_question_reviews r "
        "JOIN system_bank_questions q ON q.id=r.question_id "
        "JOIN system_bank_papers p ON p.id=q.paper_id "
        "WHERE r.id=? AND r.student_id=?", (review_id, student_id)).fetchone()
    if row is None or (card.get("qid") is not None and card.get("qid") != _value(row, "question_id")):
        return None
    storage_key = _value(row, "storage_key", "")
    if not isinstance(storage_key, str) or not re.fullmatch(r"paper_[0-9a-f]{32}", storage_key):
        return None
    try:
        root = json.loads(_value(row, "question_json", ""))
        selected = db.execute(
            "SELECT selected_parts FROM student_bank_question_reviews WHERE id=? AND student_id=?",
            (review_id, student_id)).fetchone()
        if selected is None:
            return None
        leaf_keys = _selected_leaf_keys(
            root, _value(selected, "selected_parts", "[]"), legacy_empty_all=True)
        if not leaf_keys:
            return None
        part_key = _selected_card_part(card, part, leaf_keys)
        if part is not None and part_key is None:
            return None
        refs = _stem_refs(root, leaf_keys, part_key)
        assets = json.loads(_value(row, "assets_json", "[]"))
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(assets, list):
        return None
    allowed = {asset.get("name") for asset in assets if isinstance(asset, Mapping)
               and asset.get("kind") == "image" and isinstance(asset.get("name"), str)}
    for ref in refs:
        if ref not in allowed:
            continue
        result = _read_image(os.path.join(os.fspath(upload_dir), "system_bank", storage_key),
                             ref, basename_only=True)
        if result:
            return result
    return None


def _school_asset(db, student_id, card, part, storage_dir):
    review_id = card.get("record_id")
    if not _positive_id(review_id):
        return None
    row = db.execute(
        "SELECT exam_id,publication_id,source_key FROM student_exam_question_reviews "
        "WHERE id=? AND student_id=?", (review_id, student_id)).fetchone()
    if row is None:
        return None
    try:
        from utilities import student_school_exams

        pub = student_school_exams.get_publication(db, student_id, _value(row, "publication_id"))
        if pub is None or pub.get("exam_id") != _value(row, "exam_id"):
            return None
        question = student_school_exams.question_view(pub, _value(row, "source_key"))
        if question is None:
            return None
        root = question["data"]
        if card.get("qid") is not None and card.get("qid") != question.get("id"):
            return None
        review = db.execute(
            "SELECT selected_parts FROM student_exam_question_reviews WHERE id=? AND student_id=?",
            (review_id, student_id)).fetchone()
        if review is None:
            return None
        leaf_keys = _selected_leaf_keys(root, _value(review, "selected_parts", "[]"))
        if not leaf_keys:
            return None
        part_key = _selected_card_part(card, part, leaf_keys)
        if part is not None and part_key is None:
            return None
        refs = _stem_refs(root, leaf_keys, part_key)
    except (ImportError, KeyError, TypeError, ValueError, RecursionError, sqlite3.Error):
        return None
    for ref in refs:
        result = _read_image(storage_dir, ref)
        if result:
            return result
    return None


def load_paper_image_asset(db, student_id, card, part=None, *, storage_dir, upload_dir):
    """Return bytes for one authorized question-stem image, otherwise ``None``.

    Homework/manual scans and generated practice variants are deliberately
    omitted: the available source image may contain student answers and has not
    been independently cropped or confirmed as a clean question image.
    """
    if not _positive_id(student_id) or not isinstance(card, Mapping):
        return None
    source_type = card.get("source_type")
    if source_type not in ("bank", "school"):
        return None
    try:
        if source_type == "bank":
            return _bank_asset(db, student_id, card, part, upload_dir)
        return _school_asset(db, student_id, card, part, storage_dir)
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError):
        return None
