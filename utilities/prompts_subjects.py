# -*- coding: utf-8 -*-
"""Load subject-specific prompt rules from the unified prompts/ data registry."""
from .prompt_registry import load_prompt_data


_SUBJECT_DATA = load_prompt_data("subjects/variants.json")
DEFAULT_SUBJECT = _SUBJECT_DATA["default_subject"]
SUBJECT_VARIANTS = _SUBJECT_DATA["variants"]

_COMPATIBILITY_ALIASES = {
    "初中化学": "化学",
    "初中物理": "物理",
    "初中跨学科": "跨学科",
    "跨学科案例分析": "跨学科",
    "道德与法治": "道法",
}
for _alias, _canonical in _COMPATIBILITY_ALIASES.items():
    SUBJECT_VARIANTS[_alias] = SUBJECT_VARIANTS[_canonical]


def get_subject_variant(subject=None):
    """Return a registered subject rule set, falling back to the default one."""
    return SUBJECT_VARIANTS.get(subject, SUBJECT_VARIANTS[DEFAULT_SUBJECT])


def supported_subjects():
    """Return canonical subjects without compatibility aliases."""
    return [subject for subject in SUBJECT_VARIANTS if subject not in _COMPATIBILITY_ALIASES]
