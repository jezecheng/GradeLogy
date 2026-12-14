"""Frozen DTOs for owner-scoped student question-to-TeX projects (Phase 9A)."""

from typing import Literal, NotRequired, TypedDict


PaperSourceType = Literal["homework", "bank", "school", "manual", "practice_variant"]
PaperQuestionType = Literal[
    "grammar", "word_bank", "cloze", "reading", "zh_to_en", "other",
]

PAPER_SOURCE_TYPES = frozenset({
    "homework", "bank", "school", "manual", "practice_variant",
})
PAPER_QUESTION_TYPE_ORDER = (
    "grammar", "word_bank", "cloze", "reading", "zh_to_en", "other",
)
PAPER_QUESTION_TYPE_LABELS = {
    "grammar": "语法选择",
    "word_bank": "选词填空",
    "cloze": "完形填空",
    "reading": "阅读理解",
    "zh_to_en": "中译英",
    "other": "其他题型",
}
PAPER_PROJECT_FILES = ("exam.tex", "solutions.tex")
PAPER_PROJECT_CONTRACT_VERSION = 1


class PaperItemRef(TypedDict):
    """Untrusted client payload: source reference only; never accept content fields."""

    source_type: PaperSourceType
    id: int
    part_keys: NotRequired[list[str]]


class PaperImageAsset(TypedDict):
    """Authorized image copied into a private project under a relative path."""

    path: str
    mime_type: str
    content_hash: str
    content: bytes


class PaperPart(TypedDict):
    part_key: str
    source_no: str
    question_type: PaperQuestionType
    stem: str
    options: list[str]
    answer: str
    solution: str
    tags: list[str]
    asset_paths: list[str]


class ResolvedPaperQuestion(TypedDict):
    """Owner-authorized parent item; children preserve selected mother-question parts."""

    source_type: PaperSourceType
    source_id: int
    source_revision: str
    subject: str
    title: str
    context: str
    question_no: str
    question_type: PaperQuestionType
    original_order: int
    parent_stem: str
    parts: list[PaperPart]


class PaperSourceManifestEntry(TypedDict):
    source_type: PaperSourceType
    source_id: int
    source_revision: str
    included_part_keys: list[str]
    generated_question_numbers: list[str]


class PaperProjectFiles(TypedDict):
    contract_version: int
    title: str
    subject: str
    exam_tex: str
    solutions_tex: str
    assets: list[PaperImageAsset]
    source_manifest: list[PaperSourceManifestEntry]
    group_order: list[PaperQuestionType]
    engine: str
    texlive_version: str
    package_manifest: dict[str, str]
