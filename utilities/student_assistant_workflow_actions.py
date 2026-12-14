"""Build safe, structured student navigation actions from assistant tool traces."""
import json
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


ALLOWED_TOOLS = frozenset({
    "my_courses",
    "my_wrong_questions",
    "my_similar_questions",
    "search_my_library_questions",
    "my_library_question",
    "my_lectures",
    "my_pending",
    "my_report",
    "my_course_papers",
})
MAX_ACTIONS = 6
MAX_HREF_LENGTH = 2048
_WRONG_PATH_RE = re.compile(
    r"/student/wrong-question/(homework|bank|school|manual)/([1-9][0-9]{0,18})\Z")
_BANK_PATH_RE = re.compile(r"/student/bank/questions/([A-Za-z0-9_.-]{1,200})\Z")
_SCHOOL_PATH_RE = re.compile(
    r"/student/bank/school/papers/([A-Za-z0-9_.-]{1,200})/question\Z")
_HOMEWORK_TOOL_URL_RE = re.compile(
    r"/student/lecture/([A-Za-z0-9_.-]{1,200})\Z")
_HOMEWORK_FRAGMENT_RE = re.compile(r"question-([1-9][0-9]{0,18})\Z")
_COURSE_PAPERS_QUERY_RE = re.compile(r"course=([1-9][0-9]*)\Z")
_BAD_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _has_control(value):
    return any(unicodedata.category(char) == "Cc" for char in value)


def _text(value, limit):
    if not isinstance(value, str):
        return None
    if _has_control(value):
        return None
    value = value.strip()
    if not value or len(value) > limit:
        return None
    return value


def _safe_question_href(value):
    """Return a canonical href only for explicitly supported student detail routes."""
    if not isinstance(value, str) or not value or len(value) > MAX_HREF_LENGTH:
        return None
    if _has_control(value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/"):
        return None
    if _BAD_ESCAPE_RE.search(parsed.query):
        return None

    wrong = _WRONG_PATH_RE.fullmatch(parsed.path)
    bank = _BANK_PATH_RE.fullmatch(parsed.path)
    school = _SCHOOL_PATH_RE.fullmatch(parsed.path)
    if not (wrong or bank or school):
        return None
    if (bank or school) and (bank or school).group(1).isdigit():
        # Raw database IDs are not accepted in routes whose converter requires a signature.
        return None

    allowed_keys = ({"part"} if wrong else
                    {"part", "review"} if bank else
                    {"key", "review"})
    if parsed.query and any(not component or "=" not in component
                           for component in parsed.query.split("&")):
        return None
    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True,
                          max_num_fields=4, encoding="utf-8", errors="strict")
    except (ValueError, UnicodeError):
        return None
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys) or any(key not in allowed_keys for key in keys):
        return None
    for key, item in pairs:
        if (not item or len(item) > 200 or _has_control(key) or _has_control(item)):
            return None
        if key == "review" and item != "1":
            return None
    if school and not any(key == "key" for key in keys):
        return None
    href = urlunsplit(("", "", parsed.path, urlencode(pairs), ""))
    return href if len(href) <= MAX_HREF_LENGTH else None


def _homework_detail_href(value):
    """Translate the trusted wrong-question tool's lecture anchor to its detail route."""
    if not isinstance(value, str) or len(value) > MAX_HREF_LENGTH or _has_control(value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or parsed.query:
        return None
    lecture = _HOMEWORK_TOOL_URL_RE.fullmatch(parsed.path)
    question = _HOMEWORK_FRAGMENT_RE.fullmatch(parsed.fragment)
    if not lecture or not question or lecture.group(1).isdigit():
        return None
    return f"/student/wrong-question/homework/{question.group(1)}"


def _result(step):
    raw = step.get("result")
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or len(raw) > 512_000:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _question_label(item):
    if "material" in item and item.get("material") not in (None, "") and not _text(item.get("material"), 180):
        return None
    if "no" in item and item.get("no") not in (None, "") and not _text(item.get("no"), 80):
        return None
    material = _text(item.get("material"), 180)
    number = _text(item.get("no"), 80)
    if material and number:
        middle = "小问" if item.get("granularity") == "part" else "题"
        label = f"{material} · 第{number}{middle}"
    else:
        label = material or (f"第{number}题" if number else None)
    return _text(label, 240)


def _context(item, href):
    context = {"url": href}
    for key, limit in (("material", 180), ("no", 80), ("part_no", 80), ("subject", 80)):
        if key in item and item.get(key) not in (None, "") and not _text(item.get(key), limit):
            return None
        value = _text(item.get(key), limit)
        if value:
            context[key] = value
    tags = item.get("tags")
    if "tags" in item and not isinstance(tags, list):
        return None
    if isinstance(tags, list) and len(tags) <= 30:
        safe_tags = []
        for tag in tags:
            value = _text(tag, 100)
            if not value:
                safe_tags = []
                break
            safe_tags.append(value)
        if safe_tags:
            context["tags"] = safe_tags
    elif isinstance(tags, list) and tags:
        return None
    return context


def _question_action(tool, item):
    if not isinstance(item, dict):
        return None
    raw_href = item.get("url")
    href = _safe_question_href(raw_href)
    if href is None and tool == "my_wrong_questions" and item.get("source") == "homework":
        href = _safe_question_href(_homework_detail_href(raw_href))
    label = _question_label(item)
    context = _context(item, href) if href is not None else None
    if href is None or label is None or context is None:
        return None
    return {"type": "navigate", "href": href, "label": label,
            "context": context}


def _safe_lecture_href(href):
    if not isinstance(href, str) or len(href) > MAX_HREF_LENGTH or _has_control(href):
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    match = _HOMEWORK_TOOL_URL_RE.fullmatch(parsed.path)
    if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or not match
            or match.group(1).isdigit()):
        return None
    return href


def _lecture_action(item, lecture_href):
    if not isinstance(item, dict) or not callable(lecture_href):
        return None
    lecture_id = item.get("id")
    if isinstance(lecture_id, bool) or not (
            isinstance(lecture_id, int) or
            isinstance(lecture_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", lecture_id)):
        return None
    if int(lecture_id) <= 0:
        return None
    title = _text(item.get("title"), 200)
    if not title:
        return None
    try:
        href = _safe_lecture_href(lecture_href(int(lecture_id)))
    except Exception:
        return None
    if href is None:
        return None
    return {"type": "navigate", "href": href, "label": title}


def _pending_action(item, pending_href):
    if not isinstance(item, dict) or not callable(pending_href):
        return None
    course_name = _text(item.get("course_name"), 200)
    title = _text(item.get("title"), 200)
    if not course_name or not title:
        return None
    try:
        href = _safe_lecture_href(
            pending_href({"course_name": course_name, "title": title}))
    except Exception:
        return None
    if href is None:
        return None
    return {"type": "navigate", "href": href,
            "label": f"{course_name} · {title}"}


def _report_action(result, report_href):
    if not isinstance(result, dict) or result.get("published") is not True \
            or not callable(report_href):
        return None
    course = _text(result.get("course"), 200)
    lecture = _text(result.get("lecture"), 200)
    if not course or not lecture:
        return None
    try:
        href = _safe_lecture_href(report_href({"course": course, "lecture": lecture}))
    except Exception:
        return None
    if href is None:
        return None
    return {"type": "navigate", "href": href,
            "label": f"查看已发布批改：{course} · {lecture}"}


def _course_paper_action(item):
    if not isinstance(item, dict):
        return None
    value = item.get("url")
    if not isinstance(value, str) or not value or len(value) > MAX_HREF_LENGTH:
        return None
    if _has_control(value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (parsed.scheme or parsed.netloc or parsed.path != "/student/bank/school"
            or parsed.fragment or not _COURSE_PAPERS_QUERY_RE.fullmatch(parsed.query)):
        return None
    label = _text(item.get("course_name"), 200)
    if not label:
        return None
    return {"type": "navigate", "href": value, "label": label}


def _courses_action(result):
    courses = result.get("courses") if isinstance(result, dict) else None
    if not isinstance(courses, list) or not any(
            isinstance(course, dict) and _text(course.get("name"), 200)
            for course in courses):
        return None
    return {"type": "navigate", "href": "/student#student-homework",
            "label": "查看我的课程与作业"}


def build_student_workflow_actions(trace, *, lecture_href=None, pending_href=None,
                                   report_href=None):
    """Extract at most six deduplicated navigation actions from allowed tool results."""
    if not isinstance(trace, list):
        return []
    actions, seen = [], set()
    for step in trace:
        if len(actions) >= MAX_ACTIONS:
            break
        if not isinstance(step, dict) or step.get("tool") not in ALLOWED_TOOLS:
            continue
        data = _result(step)
        if not data or data.get("error"):
            continue
        candidates = []
        tool = step["tool"]
        if tool == "my_courses":
            candidates = [_courses_action(data)]
        elif tool == "my_lectures":
            lectures = data.get("lectures")
            if isinstance(lectures, list):
                candidates = [_lecture_action(item, lecture_href) for item in lectures]
        elif tool == "my_pending":
            pending = data.get("pending")
            if isinstance(pending, list):
                candidates = [_pending_action(item, pending_href) for item in pending]
        elif tool == "my_report":
            candidates = [_report_action(data, report_href)]
        elif tool == "my_course_papers":
            papers = data.get("papers")
            if isinstance(papers, list):
                candidates = [_course_paper_action(item) for item in papers]
        elif tool == "my_library_question":
            candidates = [_question_action(tool, data)]
        else:
            questions = data.get("questions")
            if isinstance(questions, list):
                candidates = [_question_action(tool, item) for item in questions]
        for action in candidates:
            if not action or action["href"] in seen:
                continue
            seen.add(action["href"])
            actions.append(action)
            if len(actions) >= MAX_ACTIONS:
                break
    return actions


def build_student_question_selections(trace, *, context_builder=None, limit=20):
    """Build checkbox-ready wrong-question rows only from the student's own read tool trace.

    The returned IDs are references, not authorization. Any later chat context or status
    update must re-resolve ownership through the student notebook services.
    """
    if not isinstance(trace, list):
        return {"items": [], "truncated": 0}
    try:
        limit = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        limit = 20
    source_aliases = {
        "homework": "homework", "notebook_bank": "bank",
        "notebook_school": "school", "manual": "manual",
    }
    items, seen, total = [], set(), 0
    for step in trace:
        if not isinstance(step, dict) or step.get("tool") != "my_wrong_questions":
            continue
        data = _result(step)
        questions = data.get("questions") if data and not data.get("error") else None
        if not isinstance(questions, list):
            continue
        for question in questions:
            if not isinstance(question, dict):
                continue
            source = question.get("source_type") or source_aliases.get(question.get("source"))
            record_id = question.get("record_id")
            if source not in ("homework", "bank", "school", "manual"):
                continue
            if isinstance(record_id, bool) or not (
                    isinstance(record_id, int) or
                    isinstance(record_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", record_id)):
                continue
            record_id = int(record_id)
            if record_id <= 0 or (source, record_id) in seen:
                continue
            seen.add((source, record_id))
            total += 1
            if len(items) >= limit:
                continue
            material = _text(question.get("material"), 180) or _text(question.get("course"), 180)
            number = _text(question.get("no"), 80)
            label = _question_label({"material": material or "错题本", "no": number})
            subject = _text(question.get("subject"), 80) or _text(question.get("course"), 80) or "未分类"
            if not label or not subject:
                continue
            try:
                context = (context_builder(source, record_id, question)
                           if callable(context_builder) else {
                               "url": f"/student/wrong-question/{source}/{record_id}",
                               "material": material or "错题本", "no": number or "",
                               "subject": subject,
                               "tags": question.get("tags") if isinstance(question.get("tags"), list) else [],
                           })
            except Exception:
                context = None
            if not isinstance(context, dict):
                continue
            raw_url = context.get("url")
            try:
                parsed = urlsplit(raw_url or "")
            except (TypeError, ValueError):
                continue
            match = _WRONG_PATH_RE.fullmatch(parsed.path)
            if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                    or not match or match.group(1) != source
                    or int(match.group(2)) != record_id):
                continue
            tags = question.get("tags")
            safe_tags = []
            if isinstance(tags, list):
                safe_tags = [value for tag in tags[:12]
                             if (value := _text(tag, 100))]
            items.append({
                "source_type": source, "record_id": record_id,
                "label": label, "subject": subject,
                "verdict": _text(question.get("verdict"), 40) or "",
                "review_status": _text(question.get("review_status"), 24) or "open",
                "reviewed": question.get("reviewed") is True,
                "context": context,
            })
    return {"items": items, "truncated": max(0, total - len(items))}
