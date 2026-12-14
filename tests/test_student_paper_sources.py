import hashlib

import pytest

from utilities.student_paper_sources import resolve_paper_questions


def _card(record_id, *, source_type="bank", parts=None, **values):
    return {
        "source_type": source_type,
        "record_id": record_id,
        "subject": "English",
        "context": "Owner's saved question",
        "no": str(record_id),
        "stem": "server card stem",
        "target_stem": "selected stem",
        "target_parts": parts or [
            {"part_key": "a", "source_no": "1(a)", "stem": "A", "answer": "A answer",
             "solution": "A solution", "tags": ["tag-a"], "options": ["x", "y"]},
            {"part_key": "b", "source_no": "1(b)", "stem": "B", "answer": "B answer",
             "solution": "B solution", "tags": ["tag-b"], "options": []},
        ],
        "selected_part_keys": ["a", "b"],
        "mother_context": {"stem": "Read the passage", "parts": []},
        **values,
    }


def test_resolves_owner_cards_by_reference_in_request_order_and_ignores_client_content():
    cards = [
        _card(11, question_type="grammar"),
        _card(22, source_type="manual", question_type="reading"),
    ]
    items = [
        {"source_type": "manual", "id": 22, "stem": "untrusted client content"},
        {"source_type": "bank", "id": 11, "answer": "untrusted answer"},
    ]

    resolved, assets = resolve_paper_questions(items, cards)

    assert assets == []
    assert [(question["source_type"], question["source_id"]) for question in resolved] == [
        ("manual", 22), ("bank", 11)]
    assert [question["original_order"] for question in resolved] == [1, 2]
    assert resolved[0]["parts"][0]["stem"] == "A"
    assert resolved[0]["parts"][0]["answer"] == "A answer"
    assert resolved[0]["parent_stem"] == "Read the passage"
    assert len(resolved[0]["source_revision"]) == 64


def test_part_selection_filters_only_selected_leaves_and_keeps_card_part_order():
    card = _card(8)
    resolved, _ = resolve_paper_questions(
        [{"source_type": "bank", "id": 8, "part_keys": ["b", "a"]}], [card])

    assert [part["part_key"] for part in resolved[0]["parts"]] == ["a", "b"]
    selected, _ = resolve_paper_questions(
        [{"source_type": "bank", "id": 8, "part_keys": ["b"]}], [card])
    assert [part["part_key"] for part in selected[0]["parts"]] == ["b"]
    assert selected[0]["parts"][0]["stem"] == "B"


def test_missing_duplicate_and_unselected_part_references_are_rejected():
    card = _card(8)
    with pytest.raises(ValueError, match="not available"):
        resolve_paper_questions([{"source_type": "bank", "id": 9}], [card])
    with pytest.raises(ValueError, match="duplicate paper item"):
        resolve_paper_questions([
            {"source_type": "bank", "id": 8}, {"source_type": "bank", "id": 8}], [card])
    with pytest.raises(ValueError, match="part is not available"):
        resolve_paper_questions(
            [{"source_type": "bank", "id": 8, "part_keys": ["not-selected"]}], [card])
    with pytest.raises(ValueError, match="duplicate resolved source"):
        resolve_paper_questions([{"source_type": "bank", "id": 8}], [card, card])


def test_practice_variants_resolve_by_saved_variant_id_and_unknown_types_fall_back():
    variant = {
        "id": 41,
        "subject": "Math",
        "title": "Generated practice",
        "question_type": "new-unrecognized-kind",
        "stem": "Generated stem",
        "answer": "Generated answer",
        "solution": "Generated solution",
        "tested_concepts": ["fractions"],
    }
    resolved, _ = resolve_paper_questions(
        [{"source_type": "practice_variant", "id": 41}], [], [variant])

    assert resolved[0]["question_type"] == "other"
    assert resolved[0]["parts"][0]["question_type"] == "other"
    assert resolved[0]["parts"][0]["stem"] == "Generated stem"
    assert resolved[0]["parts"][0]["tags"] == ["fractions"]


def test_images_are_content_deduplicated_and_paths_are_always_relative_and_normalized():
    content = b"same synthetic image bytes"
    expected_hash = hashlib.sha256(content).hexdigest()
    cards = [_card(1, image_url="https://unsafe.example/image.png"),
             _card(2, source_type="manual", image_url="/private/image.png")]

    def loader(card, part):
        if part is None or part["part_key"] == "a":
            # The unsafe path supplied by a loader is never copied into the DTO.
            return {"path": "/etc/passwd", "mime_type": "image/png",
                    "content_hash": "attacker-controlled", "content": content}
        return None

    resolved, assets = resolve_paper_questions(
        [{"source_type": "bank", "id": 1}, {"source_type": "manual", "id": 2}],
        cards, image_asset_loader=loader)

    assert len(assets) == 1
    assert assets[0]["content_hash"] == expected_hash
    assert assets[0]["path"] == f"assets/{expected_hash}.png"
    for question in resolved:
        for part in question["parts"]:
            for path in part["asset_paths"]:
                assert path.startswith("assets/")
                assert "://" not in path
                assert not path.startswith("/")
                assert ".." not in path.split("/")


def test_untrusted_image_url_is_not_used_without_safe_loader_result():
    card = _card(4, image_url="https://example.invalid/secret.png")
    resolved, assets = resolve_paper_questions([{"source_type": "bank", "id": 4}], [card])

    assert assets == []
    assert all(not part["asset_paths"] for part in resolved[0]["parts"])
