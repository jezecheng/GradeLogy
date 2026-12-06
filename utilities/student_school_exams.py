"""校内考试选题：只读本人课程的学生发布快照，不读取教师当前题目草稿。"""
import hashlib
import json
from pathlib import PurePosixPath

from utilities import student_bank as student
from utilities import system_bank as bank

# 老师开启「允许学生自选错题」后，用这份不含答案的发布快照承载未发布考试。
SELF_VISIBILITY = "self"


def _images(value):
    values = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(item for item in values if isinstance(item, str)
                             and "\\" not in item and "\x00" not in item and ":" not in item
                             and not item.startswith("/") and all(part not in ("", ".", "..") for part in item.split("/"))
                             and PurePosixPath(item).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")))


def publication_questions(questions, *, include_answers, include_solutions):
    """发布时只保存明确选中的母题和公开字段，排除评分 / AI 候选等教师信息。"""
    used, count = set(), 0

    def normalize(raw, fallback, depth=0):
        nonlocal count
        if not isinstance(raw, dict) or depth > 4 or count >= bank.MAX_PARTS:
            raise ValueError("考试发布题目结构无效或超过上限")
        count += 1
        key = str(raw.get("key") or fallback)
        if key in used or len(key) > 200:
            raise ValueError("考试发布题目 key 重复或过长")
        used.add(key)
        no = str(raw.get("source_no") or raw.get("no") or fallback)
        item = {"key": key, "no": no, "source_no": no, "stem": str(raw.get("stem") or "")[:50000],
                "stem_images": _images(raw.get("stem_images") or raw.get("stem_image")),
                "answer": "", "solution": "", "method": "", "answer_images": [], "tags": [],
                "difficulty": None, "method_tags": [], "subquestions": []}
        tags = raw.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        if isinstance(tags, list):
            item["tags"] = [tag[:120] for tag in tags if isinstance(tag, str)][:50]
        difficulty = raw.get("difficulty")
        if type(difficulty) in (int, float) and 1 <= difficulty <= 5:
            item["difficulty"] = difficulty
        if include_answers:
            item["answer"] = str(raw.get("answer") or "")[:50000]
            item["answer_images"] = _images(raw.get("answer_images") or raw.get("answer_image"))
            if include_solutions:
                for field in ("solution", "method"):
                    item[field] = str(raw.get(field) or "")[:50000]
                methods = raw.get("method_tags") or []
                if isinstance(methods, str):
                    methods = [methods]
                if isinstance(methods, list):
                    item["method_tags"] = [tag[:120] for tag in methods if isinstance(tag, str)][:50]
        children = raw.get("subquestions") or []
        if not isinstance(children, list):
            raise ValueError("考试发布的小问结构无效")
        item["subquestions"] = [normalize(child, f"{key}.{index}", depth + 1) for index, child in enumerate(children, 1)]
        return item

    if not isinstance(questions, list) or len(questions) > bank.MAX_MOTHERS:
        raise ValueError("考试发布题目数量无效")
    return [normalize(question, f"q{index}") for index, question in enumerate(questions)]


def _self_questions(exam):
    """从老师已导入的题目生成公开字段快照；结构异常时不开放。"""
    try:
        candidates = json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(candidates, list) or not candidates:
        return None
    try:
        return publication_questions(candidates, include_answers=False, include_solutions=False)
    except (ValueError, TypeError, RecursionError):
        return None


def _self_teacher_id(db, course_id):
    row = db.execute("SELECT teacher_id FROM course_teachers WHERE course_id=? "
                     "ORDER BY teacher_id LIMIT 1", (course_id,)).fetchone()
    if not row:
        row = db.execute("SELECT id FROM users WHERE role='teacher' ORDER BY id LIMIT 1").fetchone()
    return row[0] if row else None


def ensure_self_publication(db, exam):
    """维护「学生自选」快照；内容未变化时不写库，返回 (发布ID, 题目数)。"""
    existing = db.execute(
        "SELECT id,content_hash FROM exam_publications WHERE exam_id=? AND visibility=? "
        "ORDER BY id DESC LIMIT 1", (exam["id"], SELF_VISIBILITY)).fetchone()
    questions = _self_questions(exam)
    if questions is None:
        if not existing:
            return None
        stored = db.execute("SELECT questions_json FROM exam_publications WHERE id=?",
                            (existing["id"],)).fetchone()[0]
        return existing["id"], len(json.loads(stored or "[]"))
    payload = json.dumps(questions, ensure_ascii=False, sort_keys=True)
    content_hash = hashlib.sha256(payload.encode()).hexdigest()[:16]
    if existing:
        if existing["content_hash"] != content_hash:
            db.execute("UPDATE exam_publications SET content_hash=?,questions_json=?,"
                       "include_answers=0,include_solutions=0,created_at=datetime('now','+8 hours') "
                       "WHERE id=?", (content_hash, payload, existing["id"]))
        return existing["id"], len(questions)
    teacher_id = _self_teacher_id(db, exam["course_id"])
    if not teacher_id:
        return None
    cursor = db.execute(
        "INSERT INTO exam_publications(exam_id,teacher_id,md_content,html_content,content_hash,"
        "visibility,include_answers,include_solutions,questions_json,created_at) "
        "VALUES(?,?,?,?,?,?,0,0,?,datetime('now','+8 hours'))",
        (exam["id"], teacher_id, "", "", content_hash, SELF_VISIBILITY, payload))
    return cursor.lastrowid, len(questions)


def get_publication(db, student_id, pid):
    row = db.execute(
        "SELECT p.*,e.title,e.course_id,e.exam_date,e.student_self_select,"
        "c.name AS course_name,c.subject "
        "FROM exam_publications p JOIN exams e ON e.id=p.exam_id JOIN courses c ON c.id=e.course_id "
        "JOIN enrollments n ON n.course_id=c.id AND n.student_id=? "
        "WHERE p.id=? AND (p.visibility='students' OR (p.visibility=? AND e.student_self_select=1))",
        (student_id, pid, SELF_VISIBILITY)).fetchone()
    if not row:
        return None
    pub = dict(row)
    if pub["visibility"] == SELF_VISIBILITY:
        pub["include_answers"] = 0
        pub["include_solutions"] = 0
    try:
        pub["questions"] = publication_questions(json.loads(pub["questions_json"] or "[]"),
                                                include_answers=bool(pub["include_answers"]),
                                                include_solutions=bool(pub["include_solutions"]))
    except (ValueError, TypeError, RecursionError):
        pub["questions"] = []
    pub["version"] = hashlib.sha256(f"{pid}|{pub['content_hash']}|{pub['questions_json']}|{pub['include_answers']}|{pub['include_solutions']}".encode()).hexdigest()
    return pub


def list_exams(db, student_id, *, course=0, subject="", q="", page=1):
    clauses, params = ["n.student_id=?"], [student_id]
    if course:
        clauses.append("e.course_id=?")
        params.append(course)
    if subject:
        clauses.append("c.subject=?")
        params.append(subject)
    for word in q.split():
        clauses.append("instr(lower(e.title || char(10) || c.name),lower(?))>0")
        params.append(word)
    result = bank._paginate(
        db, "FROM exams e JOIN courses c ON c.id=e.course_id JOIN enrollments n ON n.course_id=c.id "
        "LEFT JOIN exam_publications p ON p.id=(SELECT MAX(p2.id) FROM exam_publications p2 "
        "WHERE p2.exam_id=e.id AND p2.visibility='students') WHERE " + " AND ".join(clauses), params,
        order="e.exam_date DESC,e.id DESC", page=page, per_page=20,
        select="e.id,e.title,e.exam_date,e.course_id,c.name AS course_name,c.subject,"
               "e.student_self_select,e.scope_candidates,p.id AS publication_id,p.questions_json")
    for row in result["rows"]:
        exam = {"id": row["id"], "course_id": row["course_id"],
                "student_self_select": row["student_self_select"],
                "scope_candidates": row.pop("scope_candidates")}
        questions_json = row.pop("questions_json")
        row["self_publication_id"] = None
        if exam["student_self_select"] and not row["publication_id"]:
            ensured = ensure_self_publication(db, exam)
            if ensured:
                row["self_publication_id"], row["question_count"] = ensured
                continue
        row["question_count"] = len(json.loads(questions_json or "[]"))
    return result


def question_view(pub, key):
    for index, part in enumerate(pub["questions"], 1):
        if part["key"] == key:
            return {"id": f"school-{pub['id']}-{index}", "source": "school", "source_key": key,
                    "publication_id": pub["id"], "exam_id": pub["exam_id"], "ordinal": index,
                    "question_no": part["source_no"], "index_code": f"EX-{pub['exam_id']}-{index}",
                    "data": part, "difficulty": part["difficulty"], "stem": part["stem"]}
    return None


def review_for(db, student_id, question):
    row = db.execute("SELECT * FROM student_exam_question_reviews WHERE student_id=? AND exam_id=? AND source_key=?",
                     (student_id, question["exam_id"], question["source_key"])).fetchone()
    if not row:
        return None
    review = dict(row)
    valid = {part["key"] for part in bank.walk_parts(question["data"])}
    review["keys"] = [key for key in json.loads(review["selected_parts"]) if key in valid]
    return review


def save_selection(db, student_id, pub, question, keys, *, revision, version):
    if version != pub["version"]:
        raise student.Conflict("考试发布资料已变化，请刷新后重新勾选。")
    valid = {part["key"] for part in bank.walk_parts(question["data"])}
    if len(keys) > bank.MAX_PARTS or any(key not in valid for key in keys):
        raise ValueError("勾选项不属于这道已发布母题。")
    keys = list(dict.fromkeys(keys))
    if question["source_key"] in keys:
        keys = [question["source_key"]]
    old = review_for(db, student_id, question)
    if revision != (old["revision"] if old else 0):
        raise student.Conflict("收录已在其他页面变化，请刷新后重试。")
    if not keys:
        db.execute("DELETE FROM student_exam_question_reviews WHERE student_id=? AND exam_id=? AND source_key=?",
                   (student_id, question["exam_id"], question["source_key"]))
        return None
    status = old["status"] if old else "open"
    if old and (old["publication_id"] != pub["id"] or student.covered_part_keys(question, keys) - student.covered_part_keys(question, old["keys"])):
        status = "open"
    db.execute(
        "INSERT INTO student_exam_question_reviews(student_id,exam_id,publication_id,source_key,selected_parts,status,revision) "
        "VALUES(?,?,?,?,?,?,1) ON CONFLICT(student_id,exam_id,source_key) DO UPDATE SET "
        "publication_id=excluded.publication_id,selected_parts=excluded.selected_parts,status=excluded.status,"
        "revision=revision+1,updated_at=CURRENT_TIMESTAMP",
        (student_id, question["exam_id"], pub["id"], question["source_key"], json.dumps(keys, ensure_ascii=False), status))
    return review_for(db, student_id, question)


def notebook(db, student_id, *, status="", subject="", q="", page=1):
    clauses, params = ["r.student_id=?",
                       "(p.visibility='students' OR (p.visibility=? AND e.student_self_select=1))"], [student_id, SELF_VISIBILITY]
    if status:
        clauses.append("r.status=?")
        params.append(status)
    if subject:
        clauses.append("c.subject=?")
        params.append(subject)
    rows = db.execute(
        "SELECT r.* FROM student_exam_question_reviews r JOIN exam_publications p ON p.id=r.publication_id "
        "JOIN exams e ON e.id=r.exam_id JOIN courses c ON c.id=e.course_id "
        "JOIN enrollments n ON n.course_id=c.id AND n.student_id=r.student_id "
        "WHERE " + " AND ".join(clauses) + " ORDER BY r.created_at DESC,r.id DESC", params).fetchall()
    questions, publications = [], {}
    for row in rows:
        if row["publication_id"] not in publications:
            publications[row["publication_id"]] = get_publication(db, student_id, row["publication_id"])
        pub = publications[row["publication_id"]]
        question = question_view(pub, row["source_key"]) if pub else None
        if not question:
            continue
        text = "\n".join([pub["title"], *[part["stem"] for part in bank.walk_parts(question["data"])]])
        if any(word.lower() not in text.lower() for word in q.split()):
            continue
        question["publication"] = pub
        questions.append(student.decorate_parts(question, review_for(db, student_id, question), reviewing=True))
    total = len(questions)
    pages = max(1, (total + 9) // 10)
    page = max(1, min(pages, page))
    return {"rows": questions[(page - 1) * 10:page * 10], "total": total, "page": page, "pages": pages}


def counts(db, student_id):
    questions = notebook(db, student_id, page=1)
    pending = notebook(db, student_id, status="open", page=1)["total"]
    return {"total": questions["total"], "open": pending, "reviewed": questions["total"] - pending}
