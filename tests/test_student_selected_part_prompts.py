"""Selected subquestion tags stay separate from parent reference material."""
import json

from utilities import card_suggestions, student_bank, student_wrong_question_cards, system_bank, variant_service


def _question_tree():
    return {"data": {
        "key": "q0", "no": "IV", "stem": "母题共同条件", "tags": ["母题汇总标签"],
        "answer": "母题参考答案", "solution": "母题参考解析",
        "subquestions": [
            {"key": "q0.1", "no": "44", "source_no": "44", "stem": "第一小问",
             "tags": ["名词复数"], "answer": "proofs", "solution": "复数拼写"},
            {"key": "q0.2", "no": "45", "source_no": "45", "stem": "第二小问",
             "tags": ["被动语态"], "answer": "was built", "solution": "一般过去时被动"},
            {"key": "q0.3", "no": "46", "source_no": "46", "stem": "第三小问",
             "tags": ["反身代词"], "answer": "themselves", "solution": "主语与宾语同指"},
        ],
    }}


def test_selected_leaf_payload_excludes_mother_and_unselected_sibling_tags():
    scope = student_bank.selected_leaf_payload(_question_tree(), {"keys": ["q0.2"]})
    assert scope["selected_part_keys"] == ["q0.2"]
    assert scope["target_tags"] == ["被动语态"]
    assert [part["part_key"] for part in scope["target_parts"]] == ["q0.2"]
    assert scope["mother_context"]["role"] == "reference_only"
    assert scope["mother_context"]["stem"] == "母题共同条件"
    assert "tags" not in scope["mother_context"]["parts"][0]
    assert "母题汇总标签" not in json.dumps(scope["target_parts"], ensure_ascii=False)
    assert "名词复数" not in json.dumps(scope["target_parts"], ensure_ascii=False)


def test_explicit_parent_selection_expands_to_all_leaves_but_not_parent_tags():
    scope = student_bank.selected_leaf_payload(_question_tree(), {"keys": ["q0"]})
    assert scope["selected_part_keys"] == ["q0.1", "q0.2", "q0.3"]
    assert scope["target_tags"] == ["名词复数", "被动语态", "反身代词"]
    assert "母题汇总标签" not in scope["target_tags"]


def test_wrong_question_card_content_uses_selected_tags_and_parent_as_reference_only():
    content = student_wrong_question_cards._structured_content(
        _question_tree()["data"], {"keys": ["q0.1"]}, system_bank, student_bank)
    assert content["tags"] == ["名词复数"]
    assert content["target_parts"][0]["part_key"] == "q0.1"
    assert "母题共同条件" in content["stem"]
    assert content["mother_context"]["tags"] == []


def test_variant_prompt_keeps_parent_as_reference_and_targets_selected_leaf(monkeypatch):
    captured = {}
    response = {"variants": [
        {"title": str(index), "question_type": "grammar",
         "tested_concepts": ["被动语态"], "stem": f"Question {index}",
         "answer": "答案", "solution": "解析"}
        for index in range(1, 4)]}

    def fake_chat(*args, **kwargs):
        captured["content"] = args[3][0]["text"]
        return json.dumps(response, ensure_ascii=False), "stop", ""

    monkeypatch.setattr(variant_service.llm, "chat", fake_chat)
    variants, error = variant_service.generate_variant_questions(
        "第二小问", ["被动语态", "母题汇总标签", "未选兄弟标签"], "英语",
        "https://offline.example/v1", "key", "model",
        selected_parts=[{"part_key": "q0.2", "stem": "第二小问", "tags": ["被动语态"]}],
        mother_context={"role": "reference_only", "stem": "母题共同条件",
                        "tags": ["母题汇总标签"],
                        "parts": [{"part_key": "q0", "stem": "母题共同条件",
                                   "tags": ["母题汇总标签"]}]})

    assert not error and len(variants) == 3
    assert "被动语态" in captured["content"]
    assert '{"role": "reference_only"' in captured["content"]
    assert "未选兄弟标签" not in captured["content"]
    assert "母题共同条件" in captured["content"]
    assert "母题汇总标签" not in captured["content"]
    assert "名词复数" not in captured["content"]
    assert all(item["tested_concepts"] == ["被动语态"] for item in variants)


def test_variant_does_not_fall_back_to_mother_tags_when_selected_leaf_has_no_tags(monkeypatch):
    monkeypatch.setattr(
        variant_service.llm, "chat",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not call AI")))
    variants, error = variant_service.generate_variant_questions(
        "第二小问", [], "英语", "https://offline.example/v1", "key", "model",
        selected_parts=[{"part_key": "q0.2", "stem": "第二小问", "tags": []}],
        mother_context={"role": "reference_only", "stem": "母题条件", "tags": ["母题汇总标签"]})
    assert not variants
    assert "没有已确认的考点标签" in error


def test_flashcard_match_and_generation_prompts_use_target_tags_only(monkeypatch):
    question = {
        "subject": "英语", "stem": "母题共同条件\n第二小问", "tags": ["母题汇总标签", "被动语态"],
        "target_stem": "第二小问", "target_tags": ["被动语态"],
        "target_parts": [{"part_key": "q0.2", "stem": "第二小问", "tags": ["被动语态"]}],
        "mother_context": {"role": "reference_only", "stem": "母题共同条件",
                           "tags": ["母题汇总标签"],
                           "parts": [{"part_key": "q0", "stem": "母题共同条件",
                                      "tags": ["母题汇总标签"]}]},
        "answer": "母题答案", "target_answer": "was built", "solution": "母题解析",
        "target_solution": "一般过去时被动", "figure_complexity": "simple",
    }
    prompts = []

    def fake_chat(*args, **kwargs):
        prompts.append(args[3][0]["text"])
        if len(prompts) == 1:
            data = {"matches": [], "uncovered_points": ["被动语态"]}
        else:
            data = {"cards": [{"front": "怎样判断被动语态？", "back": "看 be + 过去分词。",
                               "tags": "被动语态", "kind": "knowledge", "reason": "目标考点", "confidence": 0.9}]}
        return json.dumps(data, ensure_ascii=False), "stop", ""

    monkeypatch.setattr(card_suggestions.llm, "chat", fake_chat)
    classified, uncovered, error = card_suggestions.judge_system_card_matches(
        question, {"student_answer": "was build", "error_reason": "过去分词形式错误"},
        [], "https://offline.example/v1", "key", "model")
    assert not error and not classified and uncovered == ["被动语态"]
    cards, error = card_suggestions.generate_card_suggestions(
        question, {"student_answer": "was build", "error_reason": "过去分词形式错误"},
        [], "https://offline.example/v1", "key", "model", uncovered_points=uncovered)
    assert not error and len(cards) == 1
    for prompt in prompts:
        assert "被动语态" in prompt
        assert "母题共同条件" in prompt
        assert "母题汇总标签" not in prompt
