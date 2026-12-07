# -*- coding: utf-8 -*-
"""按学科返回界面展示用的图标，方便在课程与试卷标题前做视觉区分。"""

_ICONS = {
    "语文": "📖",
    "数学": "📐",
    "英语": "🔤",
    "物理": "⚛️",
    "化学": "🧪",
    "生物": "🧬",
    "历史": "🏛️",
    "地理": "🌏",
    "道法": "⚖️",
    "科学": "🔬",
    "思想政治": "⚖️",
    "跨学科": "🧩",
}
_ALIASES = {
    "道德与法治": "道法",
    "思想品德": "思想政治",
    "政治": "思想政治",
}
_PREFIXES = ("初中", "高中", "小学")


def normalize_subject(subject):
    """去掉学段前缀并归一常见别名，返回可用于查表的学科名。"""
    text = str(subject or "").strip()
    if not text:
        return ""
    for prefix in _PREFIXES:
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix):].strip()
            break
    return _ALIASES.get(text, text)


def icon_for(subject):
    """返回学科图标；未知学科使用通用书本图标。"""
    return _ICONS.get(normalize_subject(subject), "📚")
