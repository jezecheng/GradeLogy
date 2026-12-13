"""Frozen request options for student English variant generation."""
import json
from unittest import mock

from flask import Flask

from utilities import variant_service
import student_variant_routes


def _variants(count, question_types=None):
    question_types = question_types or ["grammar"] * count
    return {"variants": [
        {"title": f"题目{index}", "question_type": question_types[index - 1],
         "tested_concepts": ["被动语态"], "stem": f"Question {index}",
         "answer": "Answer", "solution": "Explanation"}
        for index in range(1, count + 1)
    ]}


def _generate(monkeypatch, reply, **options):
    prompts = []

    def fake_chat(*args, **kwargs):
        prompts.append(args[3][0]["text"])
        return json.dumps(reply, ensure_ascii=False), "stop", ""

    monkeypatch.setattr(variant_service.llm, "chat", fake_chat)
    result = variant_service.generate_variant_questions(
        "原题", ["被动语态"], "英语", "https://offline.example/v1", "key", "model",
        **options)
    return result, prompts


def test_variant_options_defaults_and_all_enum_values():
    assert variant_service.normalize_variant_options(None) == (
        {"question_type": "mixed", "difficulty": "similar", "count": 3}, "")
    assert variant_service.normalize_variant_options({}) == (
        {"question_type": "mixed", "difficulty": "similar", "count": 3}, "")

    for question_type in ("mixed", "grammar", "word_bank", "cloze", "reading", "zh_to_en"):
        normalized, error = variant_service.normalize_variant_options(
            {"question_type": question_type})
        assert not error and normalized["question_type"] == question_type
    for difficulty in ("easier", "similar", "harder"):
        normalized, error = variant_service.normalize_variant_options({"difficulty": difficulty})
        assert not error and normalized["difficulty"] == difficulty


def test_default_mixed_generation_still_returns_three_and_uses_legacy_schema(monkeypatch):
    reply = _variants(3, ["grammar", "reading", "cloze"])
    (variants, error), prompts = _generate(monkeypatch, reply)
    assert not error and len(variants) == 3
    assert [item["question_type"] for item in variants] == ["grammar", "reading", "cloze"]
    assert '"variants"' in prompts[0] and '"tested_concepts"' in prompts[0]
    assert "恰好 3 道" in prompts[0]
    assert "mixed" in prompts[0] and "similar" in prompts[0]


def test_count_bounds_and_strict_integer_type():
    for count in (1, 5):
        normalized, error = variant_service.normalize_variant_options({"count": count})
        assert not error and normalized["count"] == count
    for count in (0, 6, True, False, 1.0, 3.0, "3", None):
        normalized, error = variant_service.normalize_variant_options({"count": count})
        assert normalized is None and error
    assert variant_service.normalize_variant_options({"other": 1})[0] is None


def test_count_controls_prompt_and_output_length(monkeypatch):
    (variants, error), prompts = _generate(monkeypatch, _variants(2), count=2)
    assert not error and len(variants) == 2
    assert "恰好 2 道" in prompts[0]


def test_specific_question_type_must_match_every_item_exactly(monkeypatch):
    (variants, error), _ = _generate(
        monkeypatch, _variants(2, ["reading", "reading"]), question_type="reading", count=2)
    assert not error and len(variants) == 2

    (variants, error), _ = _generate(
        monkeypatch, _variants(2, ["reading", "grammar"]), question_type="reading", count=2)
    assert not variants and "题型" in error

    reply = _variants(1, ["Reading"])
    (variants, error), _ = _generate(
        monkeypatch, reply, question_type="reading", count=1)
    assert not variants and "题型" in error


def test_invalid_options_do_not_call_model():
    with mock.patch.object(variant_service.llm, "chat") as model:
        variants, error = variant_service.generate_variant_questions(
            "原题", ["被动语态"], "英语", "url", "key", "model", count=True)
    assert not variants and error
    model.assert_not_called()


def test_route_rejects_invalid_options_before_ai_config_or_quota_reserve():
    app = Flask(__name__)

    def role_required(_role):
        return lambda function: function

    ai_course = mock.Mock(side_effect=AssertionError("AI config must not be read"))
    student_variant_routes.register(
        app, role_required, get_db=lambda: object(), get_student_id=lambda: 17,
        normalize_items=lambda items: items,
        item_exists=lambda *_args: True,
        selected_cards=lambda *_args: ([{"subject": "英语"}], ""),
        ai_course=ai_course, start_operation=mock.Mock(), finish_operation=mock.Mock())

    with (mock.patch.object(student_variant_routes.variant_store, "reserve_request") as reserve,
          mock.patch.object(variant_service, "generate_variant_questions") as generate):
        response = app.test_client().post(
            "/student/wrong-question/manual/42/variants", json={"question_type": "essay"})
        malformed = app.test_client().post(
            "/student/wrong-question/manual/42/variants", data="{",
            content_type="application/json")

    assert response.status_code == 400
    assert malformed.status_code == 400
    reserve.assert_not_called()
    ai_course.assert_not_called()
    generate.assert_not_called()
