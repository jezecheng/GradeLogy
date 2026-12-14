"""Deterministic, defensive TeX generation for student paper projects."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from utilities.student_paper_contracts import (
    PAPER_PROJECT_CONTRACT_VERSION,
    PAPER_QUESTION_TYPE_LABELS,
    PAPER_QUESTION_TYPE_ORDER,
    PaperProjectFiles,
)


_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_TEMPLATES = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=False,
    undefined=StrictUndefined,
    keep_trailing_newline=True,
)

_MATH_COMMANDS = frozenset(
    "alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota "
    "kappa lambda mu nu xi pi varpi rho sigma varsigma tau upsilon phi varphi "
    "chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega "
    "frac dfrac tfrac sqrt mathrm mathbf mathit mathbb mathcal "
    "sin cos tan cot sec csc arcsin arccos arctan log ln exp lim max min "
    "cdot times div pm mp le leq ge geq neq ne approx equiv sim simeq "
    "in notin subset subseteq supset supseteq cup cap union intersect "
    "infty sum prod int oint partial nabla forall exists rightarrow leftarrow "
    "rightarrow leftarrow to mapsto gets implies iff therefore because "
    "ell hbar degree overline underline hat bar vec dot ddot left right "
    "big Big bigg Bigg lfloor rfloor lceil rceil "
    "quad qquad , ; : !"
    .split()
)
_MATH_PUNCTUATION = frozenset("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ+-=*/<>|.,:;!?()[]{}^_ '")
_TEX_SPECIALS = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
    "<": r"\textless{}",
    ">": r"\textgreater{}",
}
_SAFE_ASSET_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\Z")
_MISSING_ANSWER = "【缺少答案】"
_MISSING_SOLUTION = "【缺少解析】"


def _as_text(value: Any) -> str:
    """Convert a field to plain text without invoking arbitrary object reprs."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def _escape_tex_text(text: str) -> str:
    """Escape ordinary prose so it cannot introduce TeX commands or markup."""
    escaped = []
    for char in text:
        if char in "\n\t":
            escaped.append(" " if char == "\t" else char)
        elif ord(char) < 32 or ord(char) == 127:
            escaped.append(" ")
        else:
            escaped.append(_TEX_SPECIALS.get(char, char))
    return "".join(escaped)


def _valid_math(source: str) -> bool:
    """Accept a bounded inline-math subset with no arbitrary TeX commands."""
    if not source or len(source) > 512 or any(ord(char) < 32 and char not in "\t\n\r" for char in source):
        return False

    depth = 0
    index = 0
    while index < len(source):
        char = source[index]
        if char == "\\":
            match = re.match(r"\\([A-Za-z]+|[,;:!])", source[index:])
            if not match or match.group(1) not in _MATH_COMMANDS:
                return False
            index += len(match.group(0))
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
        elif char not in _MATH_PUNCTUATION and char not in "\t\n\r":
            return False
        index += 1
    return depth == 0


def _find_unescaped(text: str, delimiter: str, start: int) -> int:
    position = start
    while True:
        position = text.find(delimiter, position)
        if position < 0:
            return -1
        backslashes = 0
        cursor = position - 1
        while cursor >= 0 and text[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2 == 0:
            return position
        position += len(delimiter)


def _is_escaped(text: str, position: int) -> bool:
    backslashes = 0
    cursor = position - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _render_text(value: Any) -> str:
    """Escape prose, preserving only validated ``$...$`` and ``\\(...\\)`` math."""
    text = _as_text(value)
    output: list[str] = []
    plain_start = 0
    index = 0

    def flush(end: int) -> None:
        nonlocal plain_start
        if end > plain_start:
            output.append(_escape_tex_text(text[plain_start:end]))

    while index < len(text):
        delimiter = None
        close = None
        if text.startswith(r"\(", index) and not _is_escaped(text, index):
            delimiter, close = r"\(", r"\)"
        elif (text[index] == "$" and not text.startswith("$$", index)
              and not _is_escaped(text, index)):
            delimiter, close = "$", "$"

        if delimiter is None:
            index += 1
            continue

        start = index + len(delimiter)
        end = _find_unescaped(text, close, start)
        if end < 0 or (delimiter == "$" and text.startswith("$$", end)):
            index += len(delimiter)
            continue
        math = text[start:end]
        if not _valid_math(math):
            index += len(delimiter)
            continue
        flush(index)
        output.append(delimiter + math + close)
        index = end + len(close)
        plain_start = index

    flush(len(text))
    return "".join(output)


def _safe_asset_path(path: Any) -> str | None:
    if not isinstance(path, str) or not _SAFE_ASSET_PATH.fullmatch(path):
        return None
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return path


def _ordered_questions(questions: Iterable[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    indexed = list(enumerate(questions))
    result: list[tuple[str, dict[str, Any]]] = []
    for group in PAPER_QUESTION_TYPE_ORDER:
        matching = []
        for index, question in indexed:
            kind = question.get("question_type") or "other"
            if kind not in PAPER_QUESTION_TYPE_ORDER:
                kind = "other"
            if kind == group:
                order = question.get("original_order")
                try:
                    order_key = (0, float(order)) if order is not None else (1, index)
                except (TypeError, ValueError, OverflowError):
                    order_key = (1, index)
                matching.append((order_key, index, question))
        for _, _, question in sorted(matching, key=lambda item: (item[0], item[1])):
            result.append((group, question))
    return result


def _field_list(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _normalize_part(part: dict[str, Any], assets_by_path: dict[str, dict[str, Any]]) -> dict[str, Any]:
    referenced = []
    for candidate in _field_list(part.get("asset_paths")):
        path = _safe_asset_path(candidate)
        if path in assets_by_path and path not in referenced:
            referenced.append(path)
    options = [_render_text(option) for option in _field_list(part.get("options"))]
    answer = _as_text(part.get("answer"))
    solution = _as_text(part.get("solution"))
    return {
        "source_no": _render_text(part.get("source_no")),
        "stem": _render_text(part.get("stem")),
        "options": options,
        "answer": _render_text(answer) if answer.strip() else _render_text(_MISSING_ANSWER),
        "solution": _render_text(solution) if solution.strip() else _render_text(_MISSING_SOLUTION),
        "assets": referenced,
    }


def render_paper_project(
    questions,
    title,
    subject,
    assets=(),
    *,
    engine="xelatex",
    texlive_version="2026",
    package_manifest=None,
) -> PaperProjectFiles:
    """Group resolved questions and render safe exam and answer TeX documents."""
    safe_assets: list[dict[str, Any]] = []
    assets_by_path: dict[str, dict[str, Any]] = {}
    for asset in list(assets or ()):
        if not isinstance(asset, dict):
            continue
        path = _safe_asset_path(asset.get("path"))
        mime_type = _as_text(asset.get("mime_type")).lower()
        if path is None or not mime_type.startswith("image/") or path in assets_by_path:
            continue
        copied = dict(asset)
        copied["path"] = path
        assets_by_path[path] = copied
        safe_assets.append(copied)

    grouped: dict[str, list[dict[str, Any]]] = {group: [] for group in PAPER_QUESTION_TYPE_ORDER}
    manifest_index: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for number, (group, question) in enumerate(_ordered_questions(questions), start=1):
        parts = [_normalize_part(part, assets_by_path) for part in _field_list(question.get("parts"))
                 if isinstance(part, dict)]
        source_type = question.get("source_type", "")
        source_id = question.get("source_id")
        revision = question.get("source_revision", "")
        key = (source_type, source_id, revision)
        entry = manifest_index.get(key)
        if entry is None:
            entry = {
                "source_type": source_type,
                "source_id": source_id,
                "source_revision": revision,
                "included_part_keys": [],
                "generated_question_numbers": [],
            }
            manifest_index[key] = entry
        entry["generated_question_numbers"].append(str(number))
        for part in _field_list(question.get("parts")):
            if not isinstance(part, dict):
                continue
            part_key = part.get("part_key")
            if isinstance(part_key, str) and part_key not in entry["included_part_keys"]:
                entry["included_part_keys"].append(part_key)

        grouped[group].append({
            "number": number,
            "context": _render_text(question.get("context")),
            "parent_stem": _render_text(question.get("parent_stem")),
            "parts": parts,
        })

    groups = [
        {"key": key, "label": _render_text(PAPER_QUESTION_TYPE_LABELS[key]), "questions": grouped[key]}
        for key in PAPER_QUESTION_TYPE_ORDER if grouped[key]
    ]
    template_context = {
        "title": _render_text(title),
        "subject": _render_text(subject),
        "groups": groups,
    }
    exam_tex = _TEMPLATES.get_template("latex_exam.tex.j2").render(**template_context)
    solutions_tex = _TEMPLATES.get_template("latex_solutions.tex.j2").render(**template_context)
    packages = dict(package_manifest) if isinstance(package_manifest, dict) else {
        "graphicx": "required for authorized question images",
        "fontspec": "required for XeLaTeX text fonts",
    }
    return {
        "contract_version": PAPER_PROJECT_CONTRACT_VERSION,
        "title": _as_text(title),
        "subject": _as_text(subject),
        "exam_tex": exam_tex,
        "solutions_tex": solutions_tex,
        "assets": safe_assets,
        "source_manifest": list(manifest_index.values()),
        "group_order": [group["key"] for group in groups],
        "engine": _as_text(engine),
        "texlive_version": _as_text(texlive_version),
        "package_manifest": packages,
    }
