"""Pure contract tests for the student Digital Assistant skill registry."""

from dataclasses import FrozenInstanceError

import pytest

from utilities.student_assistant_skills import (
    STUDENT_SKILL_IDS,
    get_skill,
    public_catalog,
    validate_skill_request,
)


EXPECTED_ALIASES = {
    "wrong_question_review": ("错题复盘", "错题"),
    "subject_weakness": ("单科薄弱点", "薄弱点"),
    "similar_questions": ("找相似题", "相似题"),
    "capture_wrong_question": ("图片录题", "录入错题"),
    "solve_image_question": ("图片解题", "拍题讲解"),
    "memory_card": ("记忆卡整理", "专属记忆卡"),
    "homework_tasks": ("作业待办", "课程作业"),
    "library_lookup": ("题库定位", "找一道题"),
}


def test_registry_has_the_exact_frozen_first_batch_and_aliases():
    assert STUDENT_SKILL_IDS == (
        "wrong_question_review",
        "subject_weakness",
        "similar_questions",
        "capture_wrong_question",
        "solve_image_question",
        "memory_card",
        "homework_tasks",
        "library_lookup",
    )

    for skill_id, aliases in EXPECTED_ALIASES.items():
        skill = get_skill(skill_id)
        assert skill is not None
        assert skill.id == skill_id
        assert skill.role == "student"
        assert skill.aliases == aliases
        with pytest.raises(FrozenInstanceError):
            skill.label = "mutated"


def test_public_catalog_has_stable_student_schema_and_hides_server_metadata():
    catalog = public_catalog()
    assert set(catalog) == {"skills"}
    assert [skill["id"] for skill in catalog["skills"]] == list(STUDENT_SKILL_IDS)

    skill_keys = {"id", "label", "aliases", "category", "description", "parameters"}
    parameter_keys = {"id", "label", "type", "required", "options_source"}
    for skill in catalog["skills"]:
        assert set(skill) == skill_keys
        for parameter in skill["parameters"]:
            assert parameter_keys <= set(parameter)
            assert set(parameter) <= parameter_keys | {"options"}
            assert isinstance(parameter["required"], bool)
            if "options" in parameter:
                assert isinstance(parameter["options"], list)

    source = next(
        parameter for parameter in catalog["skills"][0]["parameters"]
        if parameter["id"] == "source"
    )
    assert source["options_source"] == "static"
    assert source["options"] == ["homework", "notebook", "manual"]
    subjects = next(
        parameter for parameter in catalog["skills"][1]["parameters"]
        if parameter["id"] == "subject"
    )
    assert subjects["options_source"] == "student_subjects"
    assert "options" not in subjects

    serialized = repr(catalog).lower()
    for internal_name in (
        "allowed_tools", "workflow_endpoints", "execution_kind",
        "confirmation_stages", "foreground_fallback_endpoint", "api_key",
        "teacher_only", "mcp_server",
    ):
        assert internal_name not in serialized

    # Each call is detached from the immutable server registry.
    catalog["skills"][0]["aliases"].append("poison")
    assert "poison" not in public_catalog()["skills"][0]["aliases"]


def test_tool_allowlists_execution_kinds_and_side_effects_are_server_only():
    expected = {
        "wrong_question_review": ("my_wrong_questions",),
        "subject_weakness": ("my_weak_points", "my_wrong_questions"),
        "similar_questions": ("my_similar_questions", "my_library_question"),
        "capture_wrong_question": (),
        "solve_image_question": (),
        "memory_card": (),
        "homework_tasks": ("my_pending", "my_lectures", "my_report"),
        "library_lookup": ("search_my_library_questions", "my_library_question"),
    }
    for skill_id, tools in expected.items():
        assert get_skill(skill_id).allowed_tools == tools

    for skill_id in (
        "wrong_question_review", "subject_weakness", "similar_questions",
        "homework_tasks", "library_lookup",
    ):
        skill = get_skill(skill_id)
        assert skill.execution_kind == "chat_tool"
        assert skill.side_effects == ("read",)
        assert skill.side_effect == "read"

    capture = get_skill("capture_wrong_question")
    assert capture.execution_kind == "workflow_api"
    assert capture.side_effects == ("ai_cost", "write")
    assert capture.side_effect == "ai_cost+write"
    assert capture.confirmation_stages == ("before_upload",)
    assert capture.workflow_endpoints == ("student_manual_wrong_question_upload",)

    image_solve = get_skill("solve_image_question")
    assert image_solve.execution_kind == "workflow_api"
    assert image_solve.side_effects == ("ai_cost", "write")
    assert image_solve.confirmation_stages == ("before_analysis", "before_notebook_save")
    assert image_solve.workflow_endpoints == (
        "student_assistant_image_solve", "student_assistant_image_solve_save")
    assert image_solve.parameters[0].id == "image"
    assert image_solve.parameters[0].input_source == "context"
    assert image_solve.parameters[1].id == "subject"

    memory = get_skill("memory_card")
    assert memory.execution_kind == "workflow_api"
    assert memory.side_effects == ("ai_cost", "write")
    assert memory.confirmation_stages == ("dedup", "generation", "adoption")
    assert memory.workflow_endpoints == (
        "student_wrong_question_card_suggestions",
        "student_wrong_question_card_suggestion_generate",
        "student_wrong_question_card_suggestion_adopt",
    )

    assert capture.foreground_fallback_endpoint == "student_wrong_questions"
    assert get_skill("similar_questions").requires_context == ("authenticated_question",)
    assert memory.requires_context == ("authorized_wrong_question",)
    assert get_skill("library_lookup").context_requirements_for(
        "my_library_question"
    ) == (
        "student_visible_search",
        "explicit_candidate_selection_if_ambiguous",
    )


def test_unknown_skills_aliases_and_non_student_roles_are_rejected():
    assert get_skill("unknown_skill") is None
    assert get_skill("错题") is None  # Only canonical IDs authorize a request.
    assert get_skill("subject_weakness", role="teacher") is None
    assert get_skill("subject_weakness", role="admin") is None
    assert public_catalog(role="teacher") == {"skills": []}
    assert public_catalog(role="admin") == {"skills": []}

    unknown = validate_skill_request("unknown_skill", {})
    assert not unknown.valid
    assert "skill_id" in unknown.field_errors

    alias = validate_skill_request("错题", {})
    assert not alias.valid
    assert "skill_id" in alias.field_errors

    for role in ("teacher", "admin", "unknown", None):
        result = validate_skill_request("subject_weakness", {}, role=role)
        assert not result.valid
        assert result.skill is None
        assert "role" in result.field_errors


def test_subject_skill_requires_a_student_visible_subject_enum():
    missing = validate_skill_request("subject_weakness", {})
    assert not missing.valid
    assert "subject" in missing.field_errors

    unknown_subject = validate_skill_request(
        "subject_weakness", {"subject": "化学"},
        context={"student_subjects": ["物理", "数学"]},
    )
    assert not unknown_subject.valid
    assert "subject" in unknown_subject.field_errors

    unavailable_context = validate_skill_request(
        "subject_weakness", {"subject": "物理"}, context={}
    )
    assert not unavailable_context.valid
    assert "subject" in unavailable_context.field_errors

    valid = validate_skill_request(
        "subject_weakness", {"subject": " 物理 "},
        context={"student_subjects": ["物理", "数学"]},
    )
    assert valid.valid and valid.ready_for_tools
    assert dict(valid.normalized_args) == {"subject": "物理"}
    with pytest.raises(TypeError):
        valid.normalized_args["subject"] = "数学"


def test_wrong_question_review_has_optional_subject_and_source_filters():
    empty = validate_skill_request("wrong_question_review", {})
    assert empty.valid
    assert dict(empty.normalized_args) == {}

    valid = validate_skill_request(
        "wrong_question_review",
        {"subject": "物理", "source": "notebook"},
        context={"student_subjects": ["物理"]},
    )
    assert valid.valid
    assert dict(valid.normalized_args) == {"subject": "物理", "source": "notebook"}

    invalid = validate_skill_request(
        "wrong_question_review", {"source": "teacher_private"},
    )
    assert not invalid.valid
    assert "source" in invalid.field_errors


def test_capture_requires_file_context_and_an_enrolled_course_id():
    missing = validate_skill_request(
        "capture_wrong_question", {},
        context={"student_courses": [{"id": 10, "name": "物理课"}]},
    )
    assert not missing.valid
    assert {"image", "course_id"} <= set(missing.field_errors)

    valid = validate_skill_request(
        "capture_wrong_question",
        {"course_id": "10", "description": "  我把符号看反了。  "},
        context={
            "image_attached": True,
            "student_courses": [{"id": 10, "name": "本人课程"}],
        },
    )
    assert valid.valid and valid.ready_for_tools
    assert dict(valid.normalized_args) == {
        "course_id": 10,
        "description": "我把符号看反了。",
    }

    no_image = validate_skill_request(
        "capture_wrong_question", {"course_id": 10},
        context={"student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not no_image.valid
    assert "image" in no_image.field_errors

    unverified_image_flag = validate_skill_request(
        "capture_wrong_question", {"course_id": 10},
        context={"image_attached": "yes",
                 "student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not unverified_image_flag.valid
    assert "image" in unverified_image_flag.field_errors

    not_enrolled = validate_skill_request(
        "capture_wrong_question", {"course_id": 11},
        context={"image_attached": True,
                 "student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not not_enrolled.valid
    assert "course_id" in not_enrolled.field_errors

    boolean_id = validate_skill_request(
        "capture_wrong_question", {"course_id": True},
        context={"image_attached": True,
                 "student_courses": [{"id": 1, "name": "本人课程"}]},
    )
    assert not boolean_id.valid
    assert "course_id" in boolean_id.field_errors

    serialized_image = validate_skill_request(
        "capture_wrong_question", {"image": "question.png", "course_id": 10},
        context={"student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not serialized_image.valid
    assert "image" in serialized_image.field_errors


def test_image_solver_requires_an_uploaded_image_but_not_a_course():
    missing_image = validate_skill_request(
        "solve_image_question", {"subject": "物理"},
        context={"image_attached": False, "student_subjects": ["物理"]},
    )
    assert not missing_image.valid and "image" in missing_image.field_errors

    valid = validate_skill_request(
        "solve_image_question", {"subject": "物理"},
        context={"image_attached": True, "student_subjects": ["物理"],
                 "student_courses": []},
    )
    assert valid.valid and valid.ready_for_tools
    assert dict(valid.normalized_args) == {"subject": "物理"}

    invalid_subject = validate_skill_request(
        "solve_image_question", {"subject": "他人课程学科"},
        context={"image_attached": True, "student_subjects": ["物理"]},
    )
    assert not invalid_subject.valid and "subject" in invalid_subject.field_errors


def test_unknown_args_and_non_string_or_oversized_text_are_rejected():
    extra = validate_skill_request(
        "subject_weakness", {"subject": "物理", "user_id": 7},
        context={"student_subjects": ["物理"]},
    )
    assert not extra.valid
    assert "user_id" in extra.field_errors

    non_object = validate_skill_request("homework_tasks", ["course_id", 10])
    assert not non_object.valid
    assert "skill_args" in non_object.field_errors

    missing_query = validate_skill_request("library_lookup", {})
    assert not missing_query.valid
    assert "query" in missing_query.field_errors

    non_string = validate_skill_request("library_lookup", {"query": 123})
    assert not non_string.valid
    assert "query" in non_string.field_errors

    too_long = validate_skill_request("library_lookup", {"query": "题" * 201})
    assert not too_long.valid
    assert "query" in too_long.field_errors

    normalized = validate_skill_request("library_lookup", {"query": "  欧姆定律  "})
    assert normalized.valid
    assert dict(normalized.normalized_args) == {"query": "欧姆定律"}

    bad_optional_text = validate_skill_request(
        "capture_wrong_question",
        {"course_id": 10, "description": 17},
        context={"image_attached": True,
                 "student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not bad_optional_text.valid
    assert "description" in bad_optional_text.field_errors

    long_optional_text = validate_skill_request(
        "capture_wrong_question",
        {"course_id": 10, "description": "补充" * 501},
        context={"image_attached": True,
                 "student_courses": [{"id": 10, "name": "本人课程"}]},
    )
    assert not long_optional_text.valid
    assert "description" in long_optional_text.field_errors


@pytest.mark.parametrize(
    ("skill_id", "required_context"),
    [
        ("similar_questions", "authenticated_question"),
        ("memory_card", "authorized_wrong_question"),
    ],
)
def test_context_dependent_skills_ask_for_clarification_before_tools(
        skill_id, required_context):
    unresolved = validate_skill_request(skill_id, {})
    assert unresolved.valid
    assert unresolved.needs_clarification
    assert not unresolved.ready_for_tools
    assert unresolved.missing_context == (required_context,)

    authorized_context = {required_context: {"server_resolved": True}}
    ready = validate_skill_request(skill_id, {}, context=authorized_context)
    assert ready.valid
    assert not ready.needs_clarification
    assert ready.ready_for_tools
    assert not ready.missing_context


def test_library_search_can_start_but_candidate_read_requires_explicit_selection():
    skill = get_skill("library_lookup")
    assert skill.allowed_tools == (
        "search_my_library_questions", "my_library_question",
    )
    assert skill.context_requirements_for("search_my_library_questions") == ()
    assert skill.context_requirements_for("my_library_question") == (
        "student_visible_search",
        "explicit_candidate_selection_if_ambiguous",
    )
    assert "先由你明确选择" in skill.description
