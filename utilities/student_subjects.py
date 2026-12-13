"""Canonical subject names shared by student-facing workflows."""


_PREFIXES = ("初中", "高中")
_KNOWN_SUBJECTS = (
    "物理", "化学", "数学", "英语", "语文", "生物", "历史", "地理", "政治", "跨学科",
)
_ALIASES = {"english": "英语"}


def normalize_subject(subject):
    """Normalize known course aliases without guessing unknown subject names."""
    value = str(subject or "").strip()
    if not value:
        return ""
    alias = _ALIASES.get(value.casefold())
    if alias:
        return alias
    for prefix in _PREFIXES:
        if value.startswith(prefix) and value[len(prefix):] in _KNOWN_SUBJECTS:
            return value[len(prefix):]
    return value


def is_english(subject):
    return normalize_subject(subject) == "英语"
