"""错题的母题/小问结构：规范化、持久化与按小问标记状态。

一道母题下的小问以列表形式存进 ``student_manual_wrong_questions.subquestions_json``，
图片解题与手动录题共用同一份结构；每个小问形如::

    {"key": "p1", "label": "（1）", "question": "...", "answer": "...", "flag": ""}

``flag`` 取 ``""``（未判定）、``wrong``（有问题）、``ok``（没问题）、``mastered``（已掌握），
学生可以在错题详情页逐问切换，复习时优先看标了「有问题」的小问。
"""

import json
import re

PART_FLAGS = ("", "wrong", "ok", "mastered")
PART_FLAG_LABELS = {"": "未标记", "wrong": "有问题", "ok": "没问题", "mastered": "已掌握"}

_MAX_PARTS = 12
_LABEL_LIMIT = 40
_QUESTION_LIMIT = 1600
_ANSWER_LIMIT = 1600
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return _CONTROL_RE.sub("", value.replace("\r\n", "\n")).strip()[:limit]


def normalize_parts(raw, *, max_parts=_MAX_PARTS):
    """把小问列表整理成稳定结构：编号、序号 key 与合法标记。

    ``raw`` 兼容图片解题的 ``label/question/answer`` 与手动录题的 ``no/stem`` 字段；
    key 按顺序生成，重排一次编号即可保持前端提交的 part_key 一致。
    """
    parts = []
    if not isinstance(raw, list):
        return parts
    for item in raw[:max_parts]:
        if not isinstance(item, dict):
            continue
        label = _text(item.get("label") or item.get("no"), _LABEL_LIMIT)
        question = _text(item.get("question") or item.get("stem"), _QUESTION_LIMIT)
        answer = _text(item.get("answer"), _ANSWER_LIMIT)
        flag = item.get("flag") if item.get("flag") in PART_FLAGS else ""
        if not any((label, question, answer)):
            continue
        parts.append({
            "key": "p%d" % (len(parts) + 1),
            "label": label or "（%d）" % (len(parts) + 1),
            "question": question,
            "answer": answer,
            "flag": flag,
        })
    return parts


def parse_parts(raw):
    """读取已存的小问 JSON；旧数据、空值或损坏内容一律当作「没有小问结构」。"""
    if isinstance(raw, list):
        return normalize_parts(raw)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return normalize_parts(data)


def dump_parts(parts):
    """序列化后写库；不可序列化的内容已在 normalize 阶段被过滤。"""
    return json.dumps(normalize_parts(parts), ensure_ascii=False)


def set_part_flag(parts, key, flag):
    """切换某个小问的标记；重复点同一个状态即取消。返回 (新列表, 是否变化)。"""
    if flag not in PART_FLAGS:
        return normalize_parts(parts), False
    updated = []
    changed = False
    for part in normalize_parts(parts):
        if part["key"] == key:
            target = "" if part["flag"] == flag else flag
            changed = target != part["flag"]
            part = {**part, "flag": target}
        updated.append(part)
    return updated, changed


def summarize(parts):
    """给列表/详情页用的计数：总小问数、有问题、没问题、已掌握。"""
    counts = {"total": 0, "wrong": 0, "ok": 0, "mastered": 0}
    for part in parts or []:
        counts["total"] += 1
        flag = part.get("flag")
        if flag in counts:
            counts[flag] += 1
    return counts
