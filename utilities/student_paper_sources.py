"""Resolve owner-authorized student question cards into the frozen paper DTO."""

import hashlib
import json
from collections.abc import Mapping

from utilities.student_paper_contracts import (
    PAPER_QUESTION_TYPE_ORDER,
    PAPER_SOURCE_TYPES,
)


_IMAGE_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}


def _text(value):
    return value if isinstance(value, str) else ""


def _string_list(value):
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, str)]


def _question_type(value):
    return value if value in PAPER_QUESTION_TYPE_ORDER[:-1] else "other"


def _positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _asset_from_loader(loader, card, part, assets_by_hash):
    if loader is None:
        return None
    try:
        candidate = loader(card, part)
    except Exception:
        return None
    if not isinstance(candidate, Mapping):
        return None
    content = candidate.get("content")
    mime_type = candidate.get("mime_type")
    extension = _IMAGE_TYPES.get(mime_type)
    if not isinstance(content, bytes) or not content or not extension:
        return None

    content_hash = hashlib.sha256(content).hexdigest()
    asset = assets_by_hash.get(content_hash)
    if asset is None:
        asset = {
            "path": f"assets/{content_hash}.{extension}",
            "mime_type": mime_type,
            "content_hash": content_hash,
            "content": content,
        }
        assets_by_hash[content_hash] = asset
    return asset["path"]


def _card_parts(card, source_type, source_id):
    if "target_parts" in card:
        raw_parts = card.get("target_parts")
        if not isinstance(raw_parts, list) or any(
                not isinstance(part, Mapping) for part in raw_parts):
            raise ValueError("resolved card has invalid selected parts")
        return raw_parts

    # Saved variants are single generated questions, not a set of source leaves.
    if source_type == "practice_variant":
        return [{
            "part_key": str(card.get("part_key") or source_id),
            "source_no": str(card.get("source_no") or card.get("no") or source_id),
            "stem": card.get("stem"),
            "options": card.get("options"),
            "answer": card.get("answer"),
            "solution": card.get("solution"),
            "tags": card.get("tested_concepts") or card.get("tags"),
            "question_type": card.get("question_type"),
        }]

    # Some already-authorized simple cards contain a single target rather than
    # target_parts. This fallback still uses only the card's safe display fields.
    return [{
        "part_key": str(card.get("no") or source_id),
        "source_no": str(card.get("no") or source_id),
        "stem": card.get("target_stem") or card.get("stem"),
        "options": card.get("options"),
        "answer": card.get("answer"),
        "solution": card.get("solution"),
        "tags": card.get("target_tags") or card.get("tags"),
        "question_type": card.get("question_type"),
    }]


def _index_cards(cards, *, variant=False):
    indexed = {}
    for card in cards:
        if not isinstance(card, Mapping):
            raise ValueError("resolved source card must be an object")
        if variant:
            record_id = card.get("id", card.get("record_id"))
            source_type = "practice_variant"
        else:
            record_id = card.get("record_id")
            source_type = card.get("source_type")
        if (not isinstance(source_type, str) or source_type not in PAPER_SOURCE_TYPES
                or not _positive_id(record_id)):
            raise ValueError("resolved source card has an invalid reference")
        key = (source_type, record_id)
        if key in indexed:
            raise ValueError("duplicate resolved source card")
        indexed[key] = card
    return indexed


def resolve_paper_questions(items, wrong_question_cards, practice_variant_cards=(), *,
                            image_asset_loader=None):
    """Resolve source-only refs against cards already authorized for this owner.

    The client-provided references select records only. Content is read exclusively
    from the server-provided cards, and output fields are explicitly whitelisted.
    """
    if not isinstance(items, (list, tuple)):
        raise ValueError("paper items must be a list")
    wrong_index = _index_cards(wrong_question_cards)
    variant_index = _index_cards(practice_variant_cards, variant=True)

    requested = []
    assets_by_hash = {}
    seen = set()
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("paper item reference must be an object")
        source_type, source_id = item.get("source_type"), item.get("id")
        if (not isinstance(source_type, str) or source_type not in PAPER_SOURCE_TYPES
                or not _positive_id(source_id)):
            raise ValueError("paper item reference is invalid")
        key = (source_type, source_id)
        if key in seen:
            raise ValueError("duplicate paper item reference")
        seen.add(key)
        card = (variant_index if source_type == "practice_variant" else wrong_index).get(key)
        if card is None:
            raise ValueError("requested paper item is not available")

        parts = _card_parts(card, source_type, source_id)
        if not parts:
            raise ValueError("resolved card has no selected parts")
        keyed_parts = {}
        for part in parts:
            part_key = part.get("part_key")
            if not isinstance(part_key, str) or not part_key:
                raise ValueError("resolved card part has an invalid key")
            if part_key in keyed_parts:
                raise ValueError("resolved card has duplicate part keys")
            keyed_parts[part_key] = part

        requested_part_keys = item.get("part_keys")
        if requested_part_keys is None:
            selected_keys = set(keyed_parts)
        else:
            if (not isinstance(requested_part_keys, list)
                    or any(not isinstance(part_key, str) for part_key in requested_part_keys)
                    or len(set(requested_part_keys)) != len(requested_part_keys)):
                raise ValueError("paper part selection is invalid")
            selected_keys = set(requested_part_keys)
            if not selected_keys or not selected_keys.issubset(keyed_parts):
                raise ValueError("requested paper part is not available")

        # The card's leaf order is canonical; part_keys only filters that order.
        selected_parts = [part for part in parts if part["part_key"] in selected_keys]
        context_data = card.get("mother_context")
        if not isinstance(context_data, Mapping):
            context_data = {}
        mother_stem = _text(context_data.get("stem"))
        card_asset_path = _asset_from_loader(
            image_asset_loader, card, None, assets_by_hash)
        dto_parts = []
        for part in selected_parts:
            asset_paths = []
            if card_asset_path:
                asset_paths.append(card_asset_path)
            part_asset_path = _asset_from_loader(
                image_asset_loader, card, part, assets_by_hash)
            if part_asset_path and part_asset_path not in asset_paths:
                asset_paths.append(part_asset_path)
            dto_parts.append({
                "part_key": part["part_key"],
                "source_no": _text(part.get("source_no") or part.get("no")),
                "question_type": _question_type(
                    part.get("question_type") or card.get("question_type")),
                "stem": _text(part.get("stem")),
                "options": _string_list(part.get("options")),
                "answer": _text(part.get("answer")),
                "solution": _text(part.get("solution")),
                "tags": _string_list(part.get("tags")),
                "asset_paths": asset_paths,
            })

        question = {
            "source_type": source_type,
            "source_id": source_id,
            "subject": _text(card.get("subject")),
            "title": _text(card.get("title") or card.get("paper_title") or card.get("context")),
            "context": _text(card.get("context")),
            "question_no": _text(card.get("no") or card.get("question_no")),
            "question_type": _question_type(card.get("question_type")),
            "original_order": len(requested) + 1,
            "parent_stem": mother_stem,
            "parts": dto_parts,
        }
        revision_payload = json.dumps(
            question, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        question["source_revision"] = hashlib.sha256(
            revision_payload.encode("utf-8")).hexdigest()
        requested.append(question)

    return requested, list(assets_by_hash.values())
