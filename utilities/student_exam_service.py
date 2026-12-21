# -*- coding: utf-8 -*-
"""学生自主模拟考试：会话管理、题目快照、计时器、答题持久化。

设计要点：
1. 试卷来源：system_bank_papers（系统题库）或 校内 exams。
2. 时间管理：服务端保存 time_used_seconds 累计值，暂停时冻结；前端本地倒计时仅做展示，
   每次提交答题都会上报已用时，以服务端累计为准，防止前端篡改。
3. 防作弊：刷新不丢状态（全部存服务端），但关闭浏览器不会自动暂停，
   下次打开同一会话会提示"上次中途退出，继续计时还是重置？"
4. 答题图片：最多 10 张，复用 uploads.py 的安全校验。
"""
import hashlib
import json
import logging
import os
import secrets
import time

from utilities import system_bank as bank

log = logging.getLogger("gradelogy.system")

MAX_IMAGES_PER_QUESTION = 10
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_ANSWER_TEXT = 8000


# ---------- 工具 ----------

def _snapshot_mother_question(q_row):
    """把 system_bank 母题压缩成轻量快照，存入 student_exam_answers.snapshot_json。"""
    root = json.loads(q_row["question_json"]) if isinstance(q_row["question_json"], str) else q_row["question_json"]
    # walk_parts 只识别 subquestions；若 question_json 是扁平结构（如 parts 列表），做兼容
    parts = []
    try:
        parts = list(bank.walk_parts(root))
    except Exception:
        parts = []
    # 兜底：扁平 parts 列表
    if not parts and isinstance(root, dict) and isinstance(root.get("parts"), list):
        parts = [root] + root["parts"]
    elif not parts and isinstance(root, dict):
        parts = [root]

    part_keys, stems, stems_with_no = [], [], []
    for part in parts:
        if not isinstance(part, dict):
            continue
        part_keys.append(part.get("key") or "")
        text = str(part.get("stem") or "").strip()
        qno = str(part.get("no") or part.get("source_no") or "")
        if text:
            stems.append(text)
            if qno:
                stems_with_no.append(f"**{qno}.** {text}")
            else:
                stems_with_no.append(text)
    images = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        for img in (part.get("stem_images") or []):
            if isinstance(img, str) and img:
                images.append(img)
        if isinstance(part.get("stem_image"), str) and part["stem_image"]:
            images.append(part["stem_image"])

    mother_stem = str(root.get("stem") or "").strip() if isinstance(root, dict) else ""
    full_stem_parts = []
    if mother_stem:
        full_stem_parts.append(mother_stem)
    full_stem_parts.extend(stems_with_no or stems)

    return {
        "source_key": q_row["source_key"],
        "question_no": q_row["question_no"],
        "ordinal": q_row["ordinal"],
        "stem": "\n\n".join(full_stem_parts)[:12000],
        "images": images[:30],
        "part_keys": [k for k in part_keys if k][:20],
        "part_count": len([k for k in part_keys if k]),
    }


def _paper_hash(db, paper_source, paper_id):
    """对整卷内容做一个简化 hash，用来检测试卷是否被更新过。"""
    if paper_source == "system_bank":
        row = db.execute(
            "SELECT content_hash FROM system_bank_papers WHERE id=?", (paper_id,)).fetchone()
        return row["content_hash"] if row else ""
    elif paper_source == "school_exam":
        row = db.execute(
            "SELECT COALESCE(ai_marks,'') as ai_marks FROM exams WHERE id=?", (paper_id,)).fetchone()
        if not row:
            return ""
        return hashlib.sha1(row["ai_marks"].encode("utf-8")).hexdigest()
    return ""


# ---------- 试卷浏览（选卷页面用） ----------

def list_available_papers(db, student_id, *, paper_source=None, q=None, subject=None, limit=30, offset=0):
    """返回学生可选的试卷列表。

    paper_source=None 时返回全部；可限定 'system_bank' 或 'school_exam'。
    """
    results = []
    if paper_source in (None, "system_bank"):
        sql = """
          SELECT p.id, p.title, p.subject, p.year, p.exam_type,
                 p.question_count, p.full_score, p.package_name
          FROM system_bank_papers p
          WHERE p.workflow_status='ready' AND p.question_count > 0
        """
        args = []
        if q:
            sql += " AND (p.title LIKE ? OR p.package_name LIKE ?)"
            like = f"%{q}%"
            args.extend([like, like])
        if subject:
            sql += " AND p.subject=?"
            args.append(subject)
        sql += " ORDER BY p.year DESC, p.id DESC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        for row in db.execute(sql, args):
            results.append({
                "paper_source": "system_bank",
                "paper_id": row["id"],
                "title": row["title"],
                "subject": row["subject"],
                "year": row["year"],
                "exam_type": row["exam_type"],
                "question_count": row["question_count"],
                "full_score": row["full_score"],
            })

    if paper_source in (None, "school_exam"):
        # 校内考试：学生必须是课程 enrolled
        sql = """
          SELECT e.id, e.title, e.description, e.exam_date, e.full_score,
                 c.name as course_name, c.subject,
                 ep.questions_json
          FROM exams e
          JOIN courses c ON c.id = e.course_id
          JOIN enrollments en ON en.course_id = c.id AND en.student_id = ?
          LEFT JOIN exam_publications ep ON ep.exam_id = e.id AND ep.visibility='student' AND ep.include_answers=0
          WHERE e.pushed_at != ''
        """
        args = [student_id]
        if q:
            sql += " AND (e.title LIKE ? OR c.name LIKE ?)"
            like = f"%{q}%"
            args.extend([like, like])
        if subject:
            sql += " AND c.subject=?"
            args.append(subject)
        sql += " ORDER BY e.exam_date DESC, e.id DESC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        for row in db.execute(sql, args):
            qcount = 0
            if row["questions_json"]:
                try:
                    qcount = len(json.loads(row["questions_json"]))
                except (TypeError, ValueError):
                    qcount = 0
            results.append({
                "paper_source": "school_exam",
                "paper_id": row["id"],
                "title": row["title"],
                "subject": row["subject"],
                "year": (row["exam_date"] or "")[:4],
                "exam_type": "校内考试",
                "question_count": qcount,
                "full_score": row["full_score"],
                "course_name": row["course_name"],
            })

    results.sort(key=lambda r: (r["subject"], -(r["paper_id"] or 0)))
    return results


def get_paper_detail(db, paper_source, paper_id, student_id):
    """返回试卷的母题列表（不含答案），用于启动考试前预览和 session 内取题。"""
    if paper_source == "system_bank":
        row = db.execute(
            "SELECT id, title, subject, year, exam_type, question_count, full_score "
            "FROM system_bank_papers WHERE id=? AND workflow_status='ready'",
            (paper_id,)).fetchone()
        if not row:
            return None
        questions = list(db.execute(
            "SELECT id, source_key, ordinal, question_no, stem, question_json "
            "FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal ASC",
            (paper_id,)))
        return {
            "paper_source": "system_bank",
            "paper_id": row["id"],
            "title": row["title"],
            "subject": row["subject"],
            "year": row["year"],
            "exam_type": row["exam_type"],
            "question_count": row["question_count"],
            "full_score": row["full_score"],
            "questions": [_snapshot_mother_question(q) for q in questions],
        }
    elif paper_source == "school_exam":
        row = db.execute(
            "SELECT e.id, e.title, e.description, e.exam_date, e.full_score, c.name as course_name, c.subject "
            "FROM exams e JOIN courses c ON c.id=e.course_id "
            "JOIN enrollments en ON en.course_id=c.id AND en.student_id=? "
            "WHERE e.id=? AND e.pushed_at!=''",
            (student_id, paper_id)).fetchone()
        if not row:
            return None
        # 取 student 可见的 publication（不含答案）
        pub = db.execute(
            "SELECT questions_json FROM exam_publications "
            "WHERE exam_id=? AND visibility='student' AND include_answers=0 "
            "ORDER BY id DESC LIMIT 1", (paper_id,)).fetchone()
        questions = []
        if pub and pub["questions_json"]:
            try:
                raw = json.loads(pub["questions_json"])
                if isinstance(raw, list):
                    for idx, q in enumerate(raw, 1):
                        if isinstance(q, dict):
                            stems = []
                            for p in q.get("parts") or []:
                                t = str(p.get("stem") or "").strip()
                                if t:
                                    stems.append(t)
                            questions.append({
                                "source_key": q.get("key") or f"school_q_{idx}",
                                "question_no": q.get("no") or str(idx),
                                "ordinal": idx,
                                "stem": "\n\n".join(stems)[:12000],
                                "images": [],
                                "part_keys": [],
                                "part_count": 0,
                            })
            except (TypeError, ValueError):
                pass
        return {
            "paper_source": "school_exam",
            "paper_id": row["id"],
            "title": row["title"],
            "subject": row["subject"],
            "year": (row["exam_date"] or "")[:4],
            "exam_type": "校内考试",
            "question_count": len(questions),
            "full_score": row["full_score"],
            "questions": questions,
        }
    return None


# ---------- 会话管理 ----------

def list_my_sessions(db, student_id, *, status=None, limit=20):
    """列出学生自己的考试会话，按创建时间倒序。"""
    sql = """
      SELECT s.id, s.paper_source, s.paper_id, s.paper_title, s.subject,
             s.total_questions, s.time_limit_seconds, s.time_used_seconds,
             s.status, s.created_at, s.started_at, s.submitted_at,
             (SELECT COUNT(*) FROM student_exam_answers a WHERE a.session_id=s.id) as answered_count
      FROM student_exam_sessions s
      WHERE s.student_id=?
    """
    args = [student_id]
    if status:
        sql += " AND s.status=?"
        args.append(status)
    sql += " ORDER BY COALESCE(s.submitted_at, s.started_at, s.created_at) DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in db.execute(sql, args)]


def get_session(db, session_id, student_id):
    """读取一个考试会话及它的所有答题记录。"""
    row = db.execute(
        "SELECT * FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not row:
        return None
    session = dict(row)
    answers = list(db.execute(
        "SELECT * FROM student_exam_answers WHERE session_id=? ORDER BY question_index ASC",
        (session_id,)))
    session["answers"] = [dict(a) for a in answers]

    # 统计
    answered = sum(1 for a in session["answers"] if a["status"] != "unanswered")
    reviewed = sum(1 for a in session["answers"] if a["status"] == "reviewed")
    uncertain = sum(1 for a in session["answers"] if a["status"] == "uncertain")
    session["stats"] = {
        "answered": answered,
        "reviewed": reviewed,
        "uncertain": uncertain,
        "unanswered": session["total_questions"] - answered,
        "progress_pct": round(answered / max(1, session["total_questions"]) * 100),
    }
    return session


def create_session(db, student_id, paper_source, paper_id, time_limit_seconds):
    """新建考试会话（status='draft'），同时为每道母题插入一个 unanswered 的空答题记录。"""
    detail = get_paper_detail(db, paper_source, paper_id, student_id)
    if not detail or not detail["questions"]:
        raise ValueError("试卷不存在或没有题目")

    if not isinstance(time_limit_seconds, int) or time_limit_seconds < 0 or time_limit_seconds > 86400 * 7:
        raise ValueError("时间限制必须是 0-604800 秒之间的整数（0 表示不限时）")

    source_hash = _paper_hash(db, paper_source, paper_id)

    cur = db.execute(
        "INSERT INTO student_exam_sessions "
        "(student_id, paper_source, paper_id, paper_title, subject, source_hash, "
        "total_questions, time_limit_seconds, time_used_seconds, status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (student_id, paper_source, paper_id, detail["title"], detail["subject"],
         source_hash, detail["question_count"], time_limit_seconds, 0, "draft"))
    session_id = cur.lastrowid

    for i, q in enumerate(detail["questions"], 1):
        db.execute(
            "INSERT INTO student_exam_answers "
            "(session_id, question_index, source_key, question_no, snapshot_json, status) "
            "VALUES (?,?,?,?,?,?)",
            (session_id, i, q.get("source_key", ""), q.get("question_no", str(i)),
             json.dumps(q, ensure_ascii=False), "unanswered"))
    db.commit()
    return session_id


def start_session(db, session_id, student_id):
    """开始考试：status 从 draft -> active，写入 started_at。"""
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE student_exam_sessions "
        "SET status='active', started_at=?, last_resumed_at=? "
        "WHERE id=? AND student_id=? AND status IN ('draft','paused')",
        (now_str, now_str, session_id, student_id))
    db.commit()


def pause_session(db, session_id, student_id, reported_elapsed_seconds):
    """暂停考试。

    reported_elapsed_seconds 是前端上报的"自上次 resume 以来的秒数"，
    服务端把它累加到 time_used_seconds，然后 status='paused'。
    """
    session = db.execute(
        "SELECT status, time_used_seconds FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")
    if session["status"] != "active":
        return  # 已经暂停/提交了，no-op

    delta = max(0, min(int(reported_elapsed_seconds or 0), 3600 * 12))  # 单次最多 12h 防异常
    new_used = session["time_used_seconds"] + delta
    db.execute(
        "UPDATE student_exam_sessions SET status='paused', time_used_seconds=? WHERE id=?",
        (new_used, session_id))
    db.commit()
    return new_used


def resume_session(db, session_id, student_id):
    """从 paused 恢复到 active。"""
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE student_exam_sessions "
        "SET status='active', last_resumed_at=? "
        "WHERE id=? AND student_id=? AND status='paused'",
        (now_str, session_id, student_id))
    db.commit()


def submit_session(db, session_id, student_id, final_elapsed_seconds=0):
    """交卷：把剩余 time_used 补累计，然后 status='submitted'。"""
    session = db.execute(
        "SELECT status, time_used_seconds FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    delta = max(0, min(int(final_elapsed_seconds or 0), 3600 * 12))
    new_used = session["time_used_seconds"] + delta
    db.execute(
        "UPDATE student_exam_sessions "
        "SET status='submitted', submitted_at=?, time_used_seconds=? "
        "WHERE id=?",
        (now_str, new_used, session_id))
    db.commit()


def abandon_session(db, session_id, student_id):
    """放弃考试（status='abandoned'），不保存答题以外的状态。"""
    db.execute(
        "UPDATE student_exam_sessions SET status='abandoned', finished_at=CURRENT_TIMESTAMP "
        "WHERE id=? AND student_id=? AND status IN ('draft','active','paused')",
        (session_id, student_id))
    db.commit()


# ---------- 答题读写 ----------

def save_answer(db, session_id, question_index, student_id, *,
                answer_text=None, answer_image_paths=None, status=None,
                reported_elapsed_seconds=0):
    """保存某道母题的作答。

    参数：
      answer_text: 纯文本答案（可为 None 表示不更新）
      answer_image_paths: list[str]，服务器上已存储的相对路径（可为 None 表示不更新）
      status: None 保持当前；否则新的状态值
      reported_elapsed_seconds: 本题自上次保存以来的用时，累加到答题记录
    返回最新的 answer 记录。
    """
    session = db.execute(
        "SELECT id, status, time_used_seconds FROM student_exam_sessions "
        "WHERE id=? AND student_id=?", (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")
    if session["status"] in ("submitted", "abandoned"):
        raise PermissionError("考试已结束，不能再修改")

    row = db.execute(
        "SELECT * FROM student_exam_answers WHERE session_id=? AND question_index=?",
        (session_id, question_index)).fetchone()
    if not row:
        raise ValueError("题目不存在")

    # 计算新状态：有任一答案内容时，自动把 unanswered -> answered
    updates = []
    args = []
    current_status = row["status"]

    if answer_text is not None:
        answer_text = (answer_text or "")[:MAX_ANSWER_TEXT]
        updates.append("answer_text=?")
        args.append(answer_text)
    if answer_image_paths is not None:
        imgs = [p for p in answer_image_paths if isinstance(p, str) and p]
        imgs = imgs[:MAX_IMAGES_PER_QUESTION]
        updates.append("answer_images_json=?")
        args.append(json.dumps(imgs, ensure_ascii=False))

    # 判断是否有内容
    has_text = (answer_text is not None and answer_text.strip()) or bool(row["answer_text"])
    imgs_for_check = answer_image_paths if answer_image_paths is not None else json.loads(row["answer_images_json"] or "[]")
    has_images = bool(imgs_for_check)
    has_any_content = has_text or has_images

    if status is not None:
        # 显式指定的状态优先
        new_status = status
    elif has_any_content and current_status == "unanswered":
        new_status = "answered"
    else:
        new_status = current_status

    if new_status != current_status:
        updates.append("status=?")
        args.append(new_status)

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    updates.append("updated_at=?")
    args.append(now_str)

    if has_any_content and not row["answered_at"] and answer_text is None and answer_image_paths is None:
        # 未传入新答案但之前没有 answered_at，可能是状态标记；不改动 answered_at
        pass
    elif has_any_content:
        updates.append("answered_at=COALESCE(answered_at, ?)")
        args.append(now_str)

    if new_status in ("reviewed", "uncertain"):
        updates.append("marked_at=?")
        args.append(now_str)

    # 本题用时累计
    if reported_elapsed_seconds:
        delta = max(0, min(int(reported_elapsed_seconds), 3600))
        updates.append("time_spent_seconds=time_spent_seconds+?")
        args.append(delta)

    if not updates:
        return dict(row)

    args.append(session_id)
    args.append(question_index)
    sql = f"UPDATE student_exam_answers SET {', '.join(updates)} WHERE session_id=? AND question_index=?"
    db.execute(sql, args)

    # 同步累计会话用时（把本题用时也算进 session time_used）
    if reported_elapsed_seconds and session["status"] == "active":
        delta = max(0, min(int(reported_elapsed_seconds), 3600))
        db.execute(
            "UPDATE student_exam_sessions SET time_used_seconds=time_used_seconds+? WHERE id=?",
            (delta, session_id))

    db.commit()
    fresh = db.execute(
        "SELECT * FROM student_exam_answers WHERE session_id=? AND question_index=?",
        (session_id, question_index)).fetchone()
    return dict(fresh)


def toggle_mark(db, session_id, question_index, student_id, mark_kind):
    """切换题目的标记状态。

    mark_kind: None | 'reviewed' | 'uncertain'
      - reviewed: 学生已经检查过了 (✅)
      - uncertain: 学生标记不确定 (❓)
      - None: 清除 reviewed/uncertain 标记，回到 answered / unanswered
    """
    row = db.execute(
        "SELECT * FROM student_exam_answers WHERE session_id=? AND question_index=?",
        (session_id, question_index)).fetchone()
    if not row:
        raise PermissionError("题目不存在")
    session = db.execute(
        "SELECT status FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")
    if session["status"] in ("submitted", "abandoned"):
        raise PermissionError("考试已结束")

    current = row["status"]
    if mark_kind is None:
        # 清除标记
        new_status = "answered" if (row["answer_text"] or json.loads(row["answer_images_json"] or "[]")) else "unanswered"
    else:
        new_status = mark_kind
    if new_status == current:
        return dict(row)  # no-op

    db.execute(
        "UPDATE student_exam_answers SET status=?, marked_at=? WHERE id=?",
        (new_status, time.strftime("%Y-%m-%d %H:%M:%S"), row["id"]))
    db.commit()
    fresh = db.execute("SELECT * FROM student_exam_answers WHERE id=?", (row["id"],)).fetchone()
    return dict(fresh)


def get_answer(db, session_id, question_index, student_id):
    """读取一题的当前状态（含解析后的 snapshot 和 images）。"""
    row = db.execute(
        "SELECT a.* FROM student_exam_answers a "
        "JOIN student_exam_sessions s ON s.id=a.session_id "
        "WHERE a.session_id=? AND a.question_index=? AND s.student_id=?",
        (session_id, question_index, student_id)).fetchone()
    if not row:
        return None
    data = dict(row)
    try:
        data["snapshot"] = json.loads(data["snapshot_json"] or "{}")
    except (TypeError, ValueError):
        data["snapshot"] = {}
    try:
        data["answer_images"] = json.loads(data["answer_images_json"] or "[]")
    except (TypeError, ValueError):
        data["answer_images"] = []
    return data


def save_uploaded_image(db, session_id, question_index, student_id, file_storage, upload_dir_root):
    """校验并落盘一张答题图片，返回相对路径。"""
    # 会话权限校验
    session = db.execute(
        "SELECT id FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")

    filename = (file_storage.filename or "image").rsplit(".", 1)
    ext = filename[1].lower() if len(filename) == 2 else "png"
    if ext not in ("png", "jpg", "jpeg", "webp"):
        raise ValueError("只支持 png / jpg / webp 格式")

    # 魔数校验
    from utilities.uploads import MAGIC_HEADS
    head = file_storage.read(12)
    file_storage.seek(0)
    if ext in MAGIC_HEADS:
        if not head.startswith(MAGIC_HEADS[ext]):
            raise ValueError("文件头校验失败，疑似伪造的图片")

    # 读取内容 + 大小限制
    content = file_storage.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError(f"图片过大（超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB）")

    # 目录结构: uploads/student_exam/{session_id}/q{question_index}/
    rel_dir = f"student_exam/{session_id}/q{question_index}"
    abs_dir = os.path.join(upload_dir_root, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)

    safe_name = f"{secrets.token_hex(12)}.{ext}"
    abs_path = os.path.join(abs_dir, safe_name)
    with open(abs_path, "wb") as f:
        f.write(content)

    return f"{rel_dir}/{safe_name}"


def delete_answer_image(db, session_id, question_index, student_id, relative_path, upload_dir_root):
    """删除一张已上传的答题图片。"""
    answer = get_answer(db, session_id, question_index, student_id)
    if not answer:
        raise PermissionError("题目不存在")
    current = answer.get("answer_images") or []
    if relative_path not in current:
        raise ValueError("图片不存在或不归属于此题")

    current.remove(relative_path)
    db.execute(
        "UPDATE student_exam_answers SET answer_images_json=? WHERE id=?",
        (json.dumps(current, ensure_ascii=False), answer["id"]))
    db.commit()

    abs_path = os.path.join(upload_dir_root, relative_path)
    try:
        if os.path.isfile(abs_path):
            os.remove(abs_path)
    except OSError:
        log.warning("删除答题图片失败: %s", abs_path)
    return current
