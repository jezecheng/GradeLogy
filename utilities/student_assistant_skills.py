"""Immutable, student-scoped registry for Digital Assistant skills.

This module is intentionally pure: it does not query the database, inspect Flask
sessions, or authorize question references. Callers must build ``context`` from
the currently authenticated student's server-side data and let existing services
re-check ownership before reading or writing referenced records.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
import re
import unicodedata


STUDENT_SKILL_IDS = (
    "wrong_question_review",
    "subject_weakness",
    "similar_questions",
    "capture_wrong_question",
    "solve_image_question",
    "memory_card",
    "homework_tasks",
    "library_lookup",
)

_STUDENT_WEB_TOOL_NAMES = frozenset({
    "my_wrong_questions",
    "my_weak_points",
    "my_similar_questions",
    "my_library_question",
    "my_pending",
    "my_lectures",
    "my_report",
    "search_my_library_questions",
})
_SIDE_EFFECTS = frozenset({"read", "ai_cost", "write"})
_EXECUTION_KINDS = frozenset({"chat_tool", "workflow_api"})
_POSITIVE_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")


@dataclass(frozen=True)
class SkillParameter:
    """A structured skill argument, or a required composer state such as a file."""

    id: str
    label: str
    type: str
    required: bool
    options_source: str | None = None
    options: tuple[str, ...] = ()
    # These fields are server-side validation details and are not in the catalog.
    max_length: int | None = None
    input_source: str = "skill_args"
    context_key: str | None = None


@dataclass(frozen=True)
class SkillDefinition:
    """Server-only skill metadata. Public clients receive ``public_catalog`` only."""

    id: str
    label: str
    aliases: tuple[str, ...]
    category: str
    role: str
    description: str
    parameters: tuple[SkillParameter, ...]
    allowed_tools: tuple[str, ...]
    execution_kind: str
    side_effects: tuple[str, ...]
    confirmation_stages: tuple[str, ...] = ()
    requires_context: tuple[str, ...] = ()
    clarify_before_tool: bool = False
    workflow_endpoints: tuple[str, ...] = ()
    foreground_fallback_endpoint: str | None = None
    # Tool-specific gates are checked by the adapter before each tool call. In
    # particular, a library search is allowed before a candidate is selected,
    # while reading one candidate requires an explicit student selection.
    tool_context_requirements: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def side_effect(self):
        """Convenient display form, e.g. ``"ai_cost+write"``."""
        return "+".join(self.side_effects)

    def context_requirements_for(self, tool_name):
        """Return context guards for one tool in this skill, if any."""
        for name, requirements in self.tool_context_requirements:
            if name == tool_name:
                return requirements
        return ()


@dataclass(frozen=True)
class SkillValidationResult:
    """Schema-validation outcome, separate from source ownership authorization.

    ``valid`` means role and structured arguments are valid. A result can be
    valid but not ``ready_for_tools`` when a server-authenticated question
    context is absent; callers should ask a clarification and must not expose
    the skill's tools until that context is available.
    """

    valid: bool
    skill: SkillDefinition | None
    normalized_args: Mapping
    field_errors: Mapping
    missing_context: tuple[str, ...] = ()
    needs_clarification: bool = False

    @property
    def ready_for_tools(self):
        return self.valid and not self.missing_context

    @property
    def args(self):
        """Alias for the immutable normalized argument mapping."""
        return self.normalized_args

    @property
    def errors(self):
        """Alias suitable for callers that name validation errors generically."""
        return self.field_errors


_DEFINITIONS = (
    SkillDefinition(
        id="wrong_question_review",
        label="错题复盘",
        aliases=("错题复盘", "错题"),
        category="错题复盘",
        role="student",
        description="按可选学科或来源整理本人可见的错题与复习线索；查询只读，不会修改复习状态。",
        parameters=(
            SkillParameter("subject", "学科", "enum", False,
                           options_source="student_subjects"),
            SkillParameter("source", "来源", "enum", False,
                           options_source="static",
                           options=("homework", "notebook", "manual")),
        ),
        allowed_tools=("my_wrong_questions",),
        execution_kind="chat_tool",
        side_effects=("read",),
        foreground_fallback_endpoint="student_wrong_questions",
    ),
    SkillDefinition(
        id="subject_weakness",
        label="单科薄弱点",
        aliases=("单科薄弱点", "薄弱点"),
        category="学习诊断",
        role="student",
        description="汇总本人可见的单科学习薄弱点，并结合错题证据与样本量；不把标签当作诊断结论。",
        parameters=(
            SkillParameter("subject", "学科", "enum", True,
                           options_source="student_subjects"),
        ),
        allowed_tools=("my_weak_points", "my_wrong_questions"),
        execution_kind="chat_tool",
        side_effects=("read",),
        foreground_fallback_endpoint="student_weak_points",
    ),
    SkillDefinition(
        id="similar_questions",
        label="找相似题",
        aliases=("找相似题", "相似题"),
        category="练习拓展",
        role="student",
        description="基于已确认的本人题目查找可见相似题；没有已授权题目时先请你选择或定位，不自动收录。",
        parameters=(),
        allowed_tools=("my_similar_questions", "my_library_question"),
        execution_kind="chat_tool",
        side_effects=("read",),
        requires_context=("authenticated_question",),
        clarify_before_tool=True,
        foreground_fallback_endpoint="student_bank",
        tool_context_requirements=(
            ("my_similar_questions", ("authenticated_question",)),
            ("my_library_question", ("authenticated_question",)),
        ),
    ),
    SkillDefinition(
        id="capture_wrong_question",
        label="图片录题",
        aliases=("图片录题", "录入错题"),
        category="错题复盘",
        role="student",
        description="选择一张错题图片和本人已加入的课程；识别前会再次确认，处理会消耗 AI 用量并新增错题记录。",
        parameters=(
            SkillParameter("image", "错题图片", "image", True,
                           options_source="composer_attachment",
                           input_source="context", context_key="image_attached"),
            SkillParameter("course_id", "课程", "course", True,
                           options_source="student_courses"),
            SkillParameter("description", "补充说明", "text", False,
                           max_length=1000),
        ),
        allowed_tools=(),
        execution_kind="workflow_api",
        side_effects=("ai_cost", "write"),
        confirmation_stages=("before_upload",),
        workflow_endpoints=("student_manual_wrong_question_upload",),
        foreground_fallback_endpoint="student_wrong_questions",
    ),
    SkillDefinition(
        id="solve_image_question",
        label="图片解题",
        aliases=("图片解题", "拍题讲解"),
        category="题目讲解",
        role="student",
        description="检查一张题目图片是否完整，识别题目与图片中的作答，并给出参考解答、难度、知识点和方法标签；结果先用于对话，保存到本人错题本需另行确认且不关联课程。",
        parameters=(
            SkillParameter("image", "题目图片", "image", True,
                           options_source="composer_attachment",
                           input_source="context", context_key="image_attached"),
            SkillParameter("subject", "学科", "enum", False,
                           options_source="student_subjects"),
        ),
        allowed_tools=(),
        execution_kind="workflow_api",
        side_effects=("ai_cost", "write"),
        confirmation_stages=("before_analysis", "before_notebook_save"),
        workflow_endpoints=(
            "student_assistant_image_solve",
            "student_assistant_image_solve_save",
        ),
        foreground_fallback_endpoint="student_wrong_questions",
    ),
    SkillDefinition(
        id="memory_card",
        label="记忆卡整理",
        aliases=("记忆卡整理", "专属记忆卡"),
        category="错题复盘",
        role="student",
        description="围绕已授权的本人错题进行卡片查重、生成建议和采纳；每个阶段分别确认，不会自动覆盖卡片。",
        parameters=(),
        allowed_tools=(),
        execution_kind="workflow_api",
        side_effects=("ai_cost", "write"),
        confirmation_stages=("dedup", "generation", "adoption"),
        requires_context=("authorized_wrong_question",),
        clarify_before_tool=True,
        workflow_endpoints=(
            "student_wrong_question_card_suggestions",
            "student_wrong_question_card_suggestion_generate",
            "student_wrong_question_card_suggestion_adopt",
        ),
        foreground_fallback_endpoint="student_wrong_questions",
    ),
    SkillDefinition(
        id="homework_tasks",
        label="作业待办",
        aliases=("作业待办", "课程作业"),
        category="课程任务",
        role="student",
        description="查看本人课程作业、讲次和已发布批改；只读，可选本人课程筛选。",
        parameters=(
            SkillParameter("course_id", "课程", "course", False,
                           options_source="student_courses"),
        ),
        allowed_tools=("my_pending", "my_lectures", "my_report"),
        execution_kind="chat_tool",
        side_effects=("read",),
        foreground_fallback_endpoint="student_home",
    ),
    SkillDefinition(
        id="library_lookup",
        label="题库定位",
        aliases=("题库定位", "找一道题"),
        category="练习拓展",
        role="student",
        description="在本人可见题库中搜索候选；多个候选时先由你明确选择，再读取原题。",
        parameters=(
            SkillParameter("query", "搜索线索", "text", True, max_length=200),
            SkillParameter("subject", "学科", "enum", False,
                           options_source="student_subjects"),
        ),
        allowed_tools=("search_my_library_questions", "my_library_question"),
        execution_kind="chat_tool",
        side_effects=("read",),
        foreground_fallback_endpoint="student_bank",
        tool_context_requirements=(
            ("my_library_question", (
                "student_visible_search",
                "explicit_candidate_selection_if_ambiguous",
            )),
        ),
    ),
)


def _build_index(definitions):
    by_id = {}
    alias_owner = {}
    for definition in definitions:
        if definition.id in by_id:
            raise ValueError(f"duplicate student skill id: {definition.id}")
        if definition.role != "student":
            raise ValueError("the public student registry may contain student skills only")
        if definition.execution_kind not in _EXECUTION_KINDS:
            raise ValueError(f"unsupported execution kind for {definition.id}")
        if not set(definition.allowed_tools) <= _STUDENT_WEB_TOOL_NAMES:
            raise ValueError(f"unsupported student web tool for {definition.id}")
        if not set(definition.side_effects) <= _SIDE_EFFECTS:
            raise ValueError(f"unsupported side effect for {definition.id}")
        by_id[definition.id] = definition
        for alias in definition.aliases:
            owner = alias_owner.get(alias)
            if owner is not None and owner != definition.id:
                raise ValueError(f"student skill alias collision: {alias}")
            alias_owner[alias] = definition.id
    if tuple(by_id) != STUDENT_SKILL_IDS:
        raise ValueError("student skill IDs do not match the frozen first-batch contract")
    return MappingProxyType(by_id)


_SKILLS_BY_ID = _build_index(_DEFINITIONS)


def get_skill(skill_id, role="student"):
    """Return an immutable definition only for its authorized role.

    This registry currently contains student skills only. Alias strings are not
    accepted here; requests must use a canonical skill ID.
    """
    if role != "student" or not isinstance(skill_id, str):
        return None
    return _SKILLS_BY_ID.get(skill_id)


def public_catalog(role="student"):
    """Return a fresh, JSON-safe student catalog without server-only metadata.

    A non-student role receives an empty catalog. The result deliberately omits
    tool allowlists, execution/workflow endpoints, side effects, confirmation
    metadata, context references, and any database or transport details.
    """
    if role != "student":
        return {"skills": []}

    skills = []
    for definition in _DEFINITIONS:
        parameters = []
        for parameter in definition.parameters:
            item = {
                "id": parameter.id,
                "label": parameter.label,
                "type": parameter.type,
                "required": parameter.required,
                "options_source": parameter.options_source,
            }
            if parameter.options:
                item["options"] = list(parameter.options)
            parameters.append(item)
        skills.append({
            "id": definition.id,
            "label": definition.label,
            "aliases": list(definition.aliases),
            "category": definition.category,
            "description": definition.description,
            "parameters": parameters,
        })
    return {"skills": skills}


def _readonly_mapping(value):
    return MappingProxyType(dict(value))


def _result(valid, skill=None, normalized_args=None, field_errors=None,
            missing_context=(), needs_clarification=False):
    return SkillValidationResult(
        valid=valid,
        skill=skill,
        normalized_args=_readonly_mapping(normalized_args or {}),
        field_errors=_readonly_mapping(field_errors or {}),
        missing_context=tuple(missing_context),
        needs_clarification=needs_clarification,
    )


def _safe_text(value, max_length):
    if not isinstance(value, str):
        return None, "必须是文字。"
    value = value.strip()
    if not value:
        return None, "不能为空。"
    if len(value) > max_length:
        return None, f"最多可输入 {max_length} 个字符。"
    if any(unicodedata.category(char) == "Cc" for char in value):
        return None, "不能包含控制字符。"
    return value, None


def _positive_id(value):
    """Normalize a positive database ID without treating bool as an integer."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 < value <= 10**19 - 1 else None
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _POSITIVE_ID_RE.fullmatch(value):
        return None
    return int(value)


def _context_subjects(context):
    values = context.get("student_subjects")
    if not isinstance(values, (list, tuple, set, frozenset)):
        return None
    subjects = set()
    for value in values:
        if isinstance(value, str):
            normalized, error = _safe_text(value, 80)
            if normalized and not error:
                subjects.add(normalized)
    return subjects


def _context_course_ids(context):
    values = context.get("student_courses")
    if not isinstance(values, (list, tuple, set, frozenset)):
        return None
    course_ids = set()
    for value in values:
        raw_id = value.get("id") if isinstance(value, Mapping) else value
        normalized = _positive_id(raw_id)
        if normalized is not None:
            course_ids.add(normalized)
    return course_ids


def _present(value):
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    try:
        return bool(value)
    except Exception:
        return False


def _get_context(context):
    return context if isinstance(context, Mapping) else {}


def validate_skill_request(skill_id, skill_args, role="student", context=None):
    """Validate a skill request and return immutable normalized values.

    ``context`` must be assembled by the authenticated server, never copied
    directly from request JSON. Supported context keys are ``student_subjects``
    (strings), ``student_courses`` (course objects with ``id``),
    ``image_attached`` (bool set after validating the actual uploaded file),
    ``authenticated_question`` and ``authorized_wrong_question`` (references
    already resolved by existing ownership-checking services), and
    ``explicit_candidate_selection`` (the selected visible search candidate).

    Missing reference context is reported separately from argument errors so a
    caller may ask for clarification without invoking tools. ``valid`` alone is
    not permission to run tools; check ``ready_for_tools`` first.
    """
    if role != "student":
        return _result(False, field_errors={"role": "此技能仅适用于学生。"})

    skill = get_skill(skill_id, role=role)
    if skill is None:
        return _result(False, field_errors={"skill_id": "未知的学生技能。"})

    errors = {}
    normalized_args = {}
    context = _get_context(context)

    if skill_args is None:
        raw_args = {}
    elif isinstance(skill_args, Mapping):
        raw_args = skill_args
    else:
        return _result(False, skill=skill,
                       field_errors={"skill_args": "参数必须是对象。"})

    parameter_by_id = {parameter.id: parameter for parameter in skill.parameters}
    for key in raw_args:
        if not isinstance(key, str):
            errors["skill_args"] = "参数名必须是文字。"
            continue
        parameter = parameter_by_id.get(key)
        if parameter is None:
            errors[key] = "未知参数。"
        elif parameter.input_source != "skill_args":
            errors[key] = "此内容必须通过对应的附件或上下文槽提供，不能放入 skill_args。"

    for parameter in skill.parameters:
        if parameter.input_source != "skill_args":
            context_value = context.get(parameter.context_key)
            present = (context_value is True if parameter.type == "image"
                       else _present(context_value))
            if parameter.required and not present:
                errors[parameter.id] = "此项为必填，请先完成对应的附件或上下文选择。"
            continue

        provided = parameter.id in raw_args
        value = raw_args.get(parameter.id) if provided else None
        if value is None or value == "":
            if parameter.required:
                errors[parameter.id] = "此项为必填。"
            continue

        if parameter.type == "text":
            max_length = parameter.max_length or 200
            normalized, error = _safe_text(value, max_length)
            if error:
                errors[parameter.id] = error
            else:
                normalized_args[parameter.id] = normalized
            continue

        if parameter.type == "enum":
            if not isinstance(value, str):
                errors[parameter.id] = "请选择有效选项。"
                continue
            normalized = value.strip()
            if parameter.options_source == "static":
                allowed = parameter.options
            elif parameter.options_source == "student_subjects":
                allowed = _context_subjects(context)
                if allowed is None:
                    errors[parameter.id] = "暂时无法验证本人可选学科，请刷新后重试。"
                    continue
            else:
                allowed = ()
            if normalized not in allowed:
                errors[parameter.id] = "请选择当前可用的选项。"
            else:
                normalized_args[parameter.id] = normalized
            continue

        if parameter.type == "course":
            course_id = _positive_id(value)
            if course_id is None:
                errors[parameter.id] = "请选择有效课程。"
                continue
            enrolled_ids = _context_course_ids(context)
            if enrolled_ids is None:
                errors[parameter.id] = "暂时无法验证本人已加入的课程，请刷新后重试。"
            elif course_id not in enrolled_ids:
                errors[parameter.id] = "只能选择本人已加入的课程。"
            else:
                normalized_args[parameter.id] = course_id
            continue

        # Image state is context-only. Reject a JSON placeholder or filename in
        # args; the actual file remains in request.files/composer memory.
        errors[parameter.id] = "此参数类型不能通过 skill_args 提交。"

    missing_context = tuple(
        requirement for requirement in skill.requires_context
        if not _present(context.get(requirement))
    )
    valid = not errors
    needs_clarification = bool(missing_context and skill.clarify_before_tool)
    return _result(
        valid,
        skill=skill,
        normalized_args=normalized_args,
        field_errors=errors,
        missing_context=missing_context,
        needs_clarification=needs_clarification,
    )
