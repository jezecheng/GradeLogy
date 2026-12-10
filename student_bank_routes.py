"""学生题库的独立只读边界与个人写操作；不扩大教师题库端点权限。"""
import json
import os

from flask import (Response, abort, flash, g, jsonify, redirect, render_template,
                   request, send_from_directory, url_for)

import config as cfg
from db import get_db
from utilities import student_bank as student
from utilities import system_bank as bank
from utilities.pdfgrade import pdf_page_count, render_page_jpeg


def _filters():
    values = {key: request.args.get(key, "").strip() for key in ("q", "subject", "year", "exam_type")}
    if any("\x00" in value or len(value) > (200 if key == "q" else 40) for key, value in values.items()):
        abort(400, description="搜索条件无效或过长。")
    if values["year"] and (not values["year"].isdigit() or not 1900 <= int(values["year"]) <= 2100):
        abort(400, description="年份须在 1900～2100 之间。")
    return values


def _json_request():
    return request.accept_mimetypes.best == "application/json"


def register(registry, role_required):
    def question_or_404(qid):
        question = bank.get_question(get_db(), qid)
        if not question:
            abort(404)
        return question

    def render_question(question, **extra):
        db = get_db()
        review = student.review_for(db, g.user["id"], question)
        reviewing = request.args.get("review") == "1" and review is not None
        focus = request.args.get("part", "")
        if focus and focus not in {part["key"] for part in bank.walk_parts(question["data"])}:
            abort(404, description="该小问不属于当前题目。")
        student.decorate_parts(question, review, reviewing=reviewing, focus_key=focus)
        similar, policy = student.similar_questions(db, question, keys=[focus] if focus else (review["keys"] if review else []))
        return render_template("student_bank_question.html", question=question,
                               paper=bank.get_paper(db, question["paper_id"]), reviewing=reviewing,
                               similar=similar, policy=policy, **extra)

    @registry.route("/student/bank")
    @role_required("student")
    def student_bank():
        db, filters = get_db(), _filters()
        mode = "questions" if request.args.get("mode") == "questions" else "papers"
        catalog = bank.tree(db)
        search = bank.search_questions if mode == "questions" else bank.list_papers
        result = search(db, **dict(filters, year=int(filters["year"] or 0)),
                        page=request.args.get("page", 1, type=int) or 1)

        def bank_url(**changes):
            return url_for("student_bank", **{**filters, "mode": mode, **changes})

        return render_template("student_bank.html", result=result, mode=mode, catalog=catalog,
                               filters=filters, stats=bank.stats(db), bank_url=bank_url,
                               years=sorted({year["year"] for subject in catalog for year in subject["years"]}, reverse=True),
                               exam_types=sorted({kind["name"] for subject in catalog for year in subject["years"] for kind in year["types"]}),
                               counts=student.notebook_counts(db, g.user["id"]))

    @registry.route("/student/bank/papers/<oid:pid>")
    @role_required("student")
    def student_bank_paper(pid):
        db = get_db()
        paper = bank.get_paper(db, pid)
        if not paper:
            abort(404)
        result = bank.paper_questions(db, pid, page=request.args.get("page", 1, type=int) or 1, per_page=10)
        for question in result["rows"]:
            student.decorate_parts(question, student.review_for(db, g.user["id"], question))
        return render_template("student_bank_paper.html", paper=paper, result=result)

    @registry.route("/student/bank/questions/<oid:qid>")
    @role_required("student")
    def student_bank_question(qid):
        return render_question(question_or_404(qid))

    @registry.route("/student/bank/questions/<oid:qid>/selection", methods=["POST"])
    @role_required("student")
    def student_bank_selection(qid):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        question = question_or_404(qid)
        try:
            review = student.save_selection(
                db, g.user["id"], question, request.form.getlist("part_key"),
                revision=request.form.get("revision", type=int), version=request.form.get("version", ""))
        except ValueError as exc:
            db.rollback()
            status = 409 if isinstance(exc, student.Conflict) else 400
            if _json_request():
                return jsonify(ok=False, error=str(exc)), status
            return render_question(question, selection_error=str(exc)), status

        # 勾选成功时，把题目的知识点标签同步为薄弱点（让"主动勾选题库错题"也能驱动薄弱点图谱）
        if review:
            paper = bank.get_paper(db, question["paper_id"])
            subject = (paper or {}).get("subject", "")
            # 找到学生已选的同科目课程（第一个匹配）
            course_row = db.execute(
                "SELECT c.id FROM courses c JOIN enrollments e ON e.course_id=c.id "
                "WHERE e.student_id=? AND c.subject=? LIMIT 1",
                (g.user["id"], subject)).fetchone()
            if course_row:
                course_id = course_row["id"]
                # 收集所有子题的 tags（母题 + 各级 subquestion）
                all_tags = set()
                for part in bank.walk_parts(question.get("data", {})):
                    for tag in (part.get("tags") or []):
                        name = tag["tag"] if isinstance(tag, dict) else str(tag)
                        if name:
                            all_tags.add(name)
                for tag_name in all_tags:
                    db.execute(
                        "INSERT INTO student_weak_points(student_id,course_id,graph_id,node_id,tag,"
                        "node_name,definition,source_submission_id,status,status_lecture_id,"
                        "wrong_count,partial_count,right_count,total_count) "
                        "VALUES(?, ?, 0, 0, ?, ?, '', 0, 'weak', 0, 0, 0, 0, 0) "
                        "ON CONFLICT(student_id,course_id,tag) DO UPDATE SET "
                        "source_submission_id=0,node_name=excluded.node_name,updated_at=CURRENT_TIMESTAMP",
                        (g.user["id"], course_id, tag_name, tag_name))
                db.commit()
            else:
                db.commit()
        else:
            db.commit()

        message = "已保存到错题本，母题已自动关联" if review else "已从个人错题本移除"
        if _json_request():
            return jsonify(ok=True, message=message, keys=review["keys"] if review else [],
                           revision=review["revision"] if review else 0,
                           status=review["status"] if review else "")
        flash(message)
        return redirect(url_for("student_bank_question", qid=qid))

    @registry.route("/student/wrong-questions/bank")
    @role_required("student")
    def student_bank_notebook():
        db, filters = get_db(), _filters()
        review = request.args.get("review", "").strip()
        if review not in ("", "open", "reviewed", "mastered"):
            abort(400)
        result = student.notebook(db, g.user["id"], status=review, subject=filters["subject"],
                                  q=filters["q"], page=request.args.get("page", 1, type=int) or 1)
        for question in result["rows"]:
            question["paper"] = bank.get_paper(db, question["paper_id"])
            card = student.notebook_card_content(question)
            question["record_id"] = question["review"]["id"]
            question["card_stem"] = card["stem"] or question.get("stem", "")
            question["card_tags"] = card["tags"]
            question["card_image_url"] = (url_for("student_bank_file", pid=question["paper_id"],
                                                   filename=card["image_name"]) if card["image_name"] else "")
            question["card_context"] = question.get("paper_title", "")
            question["card_date"] = question["review"].get("created_at", "")
            question["card_source_type"] = "bank"
        subjects = [row[0] for row in db.execute(
            "SELECT DISTINCT p.subject FROM student_bank_question_reviews r "
            "JOIN system_bank_questions b ON b.id=r.question_id JOIN system_bank_papers p ON p.id=b.paper_id "
            "WHERE r.student_id=? ORDER BY p.subject", (g.user["id"],))]
        return render_template("student_bank_notebook.html", result=result, filters=filters,
                               review_filter=review, subjects=subjects,
                               counts=student.notebook_counts(db, g.user["id"]))

    @registry.route("/student/bank/questions/<oid:qid>/review", methods=["POST"])
    @role_required("student")
    def student_bank_review(qid):
        status = request.form.get("status")
        if request.form.get("review_checkbox") == "1":
            status = "reviewed" if request.form.get("reviewed") == "1" else "open"
        if status not in ("open", "reviewed", "mastered"):
            abort(400)
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        question = question_or_404(qid)
        review = student.review_for(db, g.user["id"], question)
        if not review:
            abort(404)
        if request.form.get("revision", type=int) != review["revision"]:
            abort(409, description="复习记录已变化，请刷新后重试。")
        db.execute("UPDATE student_bank_question_reviews SET status=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP "
                   "WHERE student_id=? AND question_id=?", (status, g.user["id"], qid))
        db.commit()
        flash({"open": "已标记为未掌握", "reviewed": "已标记为学习中",
               "mastered": "已标记为熟练掌握"}[status])
        return redirect(url_for("student_bank_question", qid=qid, review=1) if request.form.get("return_to") == "question"
                        else url_for("student_bank_notebook", review=request.form.get("review_filter", ""),
                                     subject=request.form.get("subject", ""), q=request.form.get("q", ""),
                                     page=request.form.get("page", 1, type=int) or 1))

    @registry.route("/student/bank/questions/<oid:qid>/feedback", methods=["POST"])
    @role_required("student")
    def student_bank_feedback(qid):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        question = question_or_404(qid)
        try:
            feedback_id = student.submit_feedback(
                db, g.user["id"], question, part_key=request.form.get("part_key", ""),
                kind=request.form.get("kind", ""), content=request.form.get("content", ""),
                version=request.form.get("version", ""))
        except ValueError as exc:
            db.rollback()
            return render_question(question, feedback_error=str(exc), feedback_draft=request.form), 409 if isinstance(exc, student.Conflict) else 400
        db.commit()
        flash(f"反馈 #{feedback_id} 已提交，管理员和老师将核实；不会自动修改题目或答案")
        return redirect(url_for("student_bank_feedbacks"))

    @registry.route("/student/bank/feedback")
    @role_required("student")
    def student_bank_feedbacks():
        result = student.feedback_list(get_db(), student_id=g.user["id"], page=request.args.get("page", 1, type=int) or 1)
        return render_template("bank_feedback.html", result=result, is_staff=False, status_filter="", labels=student.FEEDBACK_LABELS)

    @registry.route("/system-bank/feedback")
    @role_required("admin", "teacher")
    def system_bank_feedbacks():
        status = request.args.get("status", "pending")
        if status not in ("", *student.FEEDBACK_LABELS):
            abort(400)
        teacher_id = g.user["id"] if g.user["role"] == "teacher" and not cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True) else None
        result = student.feedback_list(get_db(), status=status, page=request.args.get("page", 1, type=int) or 1, teacher_id=teacher_id)
        return render_template("bank_feedback.html", result=result, is_staff=True, status_filter=status, labels=student.FEEDBACK_LABELS)

    @registry.route("/system-bank/feedback/<int:fid>/resolve", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_feedback_resolve(fid):
        status, note = request.form.get("status", ""), request.form.get("resolution", "").strip()
        if status not in student.FEEDBACK_LABELS or len(note) > 2000 or "\x00" in note or (status == "resolved" and not note):
            abort(400, description="已处理必须填写核实结论（最多 2000 字）。")
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        if g.user["role"] == "teacher" and not cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True):
            row = db.execute("SELECT source_snapshot FROM system_bank_feedback WHERE id=?", (fid,)).fetchone()
            source = json.loads(row[0]) if row else {}
            if source.get("source") == "school" and not db.execute(
                    "SELECT 1 FROM courses c WHERE c.id=? AND (c.teacher_id=? OR EXISTS "
                    "(SELECT 1 FROM course_teachers ct WHERE ct.course_id=c.id AND ct.teacher_id=?))",
                    (source.get("course_id"), g.user["id"], g.user["id"])).fetchone():
                abort(404)
        changed = db.execute(
            "UPDATE system_bank_feedback SET status=?,resolution=?,handled_by=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND revision=?", (status, note, g.user["id"], fid, request.form.get("revision", type=int))).rowcount
        if not changed:
            abort(409, description="留言已被其他人处理或已不存在，请刷新后核对。")
        db.commit()
        flash("核实进度已保存，学生可以查看处理结果；如需更正题库，请另行编辑并核对")
        return redirect(url_for("system_bank_feedbacks", status=request.form.get("status_filter", "pending")))

    @registry.route("/student/bank/papers/<oid:pid>/files/<filename>")
    @role_required("student")
    def student_bank_file(pid, filename):
        db = get_db()
        paper = bank.get_paper(db, pid)
        if not paper:
            abort(404)
        allowed = {paper["exam_pdf"], paper["answer_pdf"]} - {""}
        for row in db.execute("SELECT question_json FROM system_bank_questions WHERE paper_id=?", (pid,)):
            for part in bank.walk_parts(json.loads(row[0])):
                for field in bank.IMAGE_FIELDS:
                    allowed.update(part.get(field) or [])
        if filename not in allowed or filename == "source.zip":
            abort(404)
        directory = os.path.join(cfg.get("STORAGE_DIR"), "system_bank", paper["storage_key"])
        path = os.path.join(directory, filename)
        if filename.endswith(".pdf") and request.args.get("meta") == "1":
            return jsonify(pages=pdf_page_count(path)), {"Cache-Control": "private, no-store"}
        if filename.endswith(".pdf") and "page" in request.args:
            page = request.args.get("page", type=int)
            if page is None or page < 1:
                abort(400)
            image = render_page_jpeg(path, page)
            if image is None:
                abort(404)
            return Response(image, mimetype="image/jpeg", headers={"Cache-Control": "private, no-store"})
        response = send_from_directory(directory, filename, max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        return response
