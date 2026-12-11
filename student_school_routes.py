"""本人课程的校内考试真题与主动收录；所有内容来自学生可见发布快照。"""
import os
import json

from flask import abort, flash, g, jsonify, redirect, render_template, request, send_from_directory, url_for

import config as cfg
from db import get_db
from student_routes_common import filters as _filters, wants_json as _json_request
from utilities import student_bank as student
from utilities import student_school_exams as school


def register(registry, role_required):
    def publication_or_404(pid):
        pub = school.get_publication(get_db(), g.user["id"], pid)
        if not pub:
            abort(404)
        return pub

    def question_or_404(pub):
        question = school.question_view(pub, request.args.get("key", ""))
        if not question:
            abort(404)
        return question

    def views(pub, question, *, reviewing=False):
        paper = {"id": pub["exam_id"], "source": "school", "publication_id": pub["id"], "title": pub["title"],
                 "course_name": pub["course_name"], "subject": pub["subject"], "year": (pub["exam_date"] or "—")[:4],
                 "exam_type": "校内考试", "include_answers": bool(pub["include_answers"]), "content_hash": pub["version"],
                 "url": url_for("student_school_paper", pid=pub["id"])}
        for field, endpoint in (("selection_url", "student_school_selection"), ("question_url", "student_school_question"),
                                ("review_url", "student_school_review"), ("feedback_url", "student_school_feedback")):
            question[field] = url_for(endpoint, pid=pub["id"], key=question["source_key"])
        question["similar_url"] = url_for("student_school_question", pid=pub["id"], key=question["source_key"], review=1) + "#similar"
        question["paper"] = paper
        student.decorate_parts(question, school.review_for(get_db(), g.user["id"], question), reviewing=reviewing)
        return paper, question

    def render_question(pub, question, **extra):
        reviewing = request.args.get("review") == "1" and school.review_for(get_db(), g.user["id"], question) is not None
        paper, question = views(pub, question, reviewing=reviewing)
        focus = request.args.get("part", "")
        if focus and focus not in {part["key"] for part in student.bank.walk_parts(question["data"])}:
            abort(404, description="该小问不属于当前题目。")
        student.decorate_parts(question, question["review"], reviewing=reviewing, focus_key=focus)
        similar, policy = student.similar_questions(get_db(), question, keys=[focus] if focus else (question["review"]["keys"] if question["review"] else []), paper=paper)
        return render_template("student_school_paper.html", publication=pub, paper=paper, questions=[question],
                               reviewing=reviewing, detail=True, similar=similar, policy=policy, **extra)

    @registry.route("/student/bank/school")
    @role_required("student")
    def student_school_exams():
        db, filters = get_db(), _filters()
        course = request.args.get("course", 0, type=int) or 0
        result = school.list_exams(db, g.user["id"], course=course, subject=filters["subject"], q=filters["q"],
                                  page=request.args.get("page", 1, type=int) or 1)
        db.commit()  # 首次浏览会为已导入题目生成/刷新不含答案的快照
        courses = db.execute("SELECT c.id,c.name,c.subject FROM courses c JOIN enrollments n ON n.course_id=c.id "
                             "WHERE n.student_id=? ORDER BY c.name", (g.user["id"],)).fetchall()
        return render_template("student_school_exams.html", result=result, courses=courses, course_filter=course,
                               filters=filters, counts=school.counts(db, g.user["id"]))

    @registry.route("/student/bank/school/papers/<oid:pid>")
    @role_required("student")
    def student_school_paper(pid):
        pub = publication_or_404(pid)
        questions = [school.question_view(pub, part["key"]) for part in pub["questions"]]
        pages = max(1, (len(questions) + 9) // 10)
        page = max(1, min(pages, request.args.get("page", 1, type=int) or 1))
        questions = questions[(page - 1) * 10:page * 10]
        paper = None
        for question in questions:
            paper, _ = views(pub, question)
        return render_template("student_school_paper.html", publication=pub, paper=paper, questions=questions,
                               reviewing=False, detail=False, page=page, pages=pages)

    @registry.route("/student/bank/school/papers/<oid:pid>/question")
    @role_required("student")
    def student_school_question(pid):
        pub = publication_or_404(pid)
        return render_question(pub, question_or_404(pub))

    @registry.route("/student/bank/school/papers/<oid:pid>/selection", methods=["POST"])
    @role_required("student")
    def student_school_selection(pid):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        pub = publication_or_404(pid)
        question = question_or_404(pub)
        try:
            review = school.save_selection(db, g.user["id"], pub, question, request.form.getlist("part_key"),
                                           revision=request.form.get("revision", type=int), version=request.form.get("version", ""))
        except ValueError as exc:
            db.rollback()
            status = 409 if isinstance(exc, student.Conflict) else 400
            if _json_request():
                return jsonify(ok=False, error=str(exc)), status
            return render_question(pub, question, selection_error=str(exc)), status
        db.commit()
        message = "校内考试题已收录，母题自动关联" if review else "已从个人错题本移除"
        if _json_request():
            return jsonify(ok=True, message=message, keys=review["keys"] if review else [],
                           revision=review["revision"] if review else 0, status=review["status"] if review else "")
        flash(message)
        return redirect(url_for("student_school_question", pid=pid, key=question["source_key"]))

    @registry.route("/student/wrong-questions/school")
    @role_required("student")
    def student_school_notebook():
        db, filters = get_db(), _filters()
        status = request.args.get("review", "")
        if status not in ("", "open", "reviewed", "mastered"):
            abort(400)
        result = school.notebook(db, g.user["id"], status=status, subject=filters["subject"], q=filters["q"],
                                 page=request.args.get("page", 1, type=int) or 1)
        for question in result["rows"]:
            views(question["publication"], question, reviewing=True)
            card = student.notebook_card_content(question)
            question["record_id"] = question["review"]["id"]
            question["card_stem"] = card["stem"] or question.get("stem", "")
            question["card_tags"] = card["tags"]
            question["card_image_url"] = (url_for("student_school_file", pid=question["publication"]["id"],
                                                   filename=card["image_name"]) if card["image_name"] else "")
            question["card_context"] = question["publication"].get("title", "校内考试")
            question["card_date"] = question["review"].get("created_at", "")
            question["card_source_type"] = "school"
        subjects = sorted({row[0] for row in db.execute("SELECT c.subject FROM courses c JOIN enrollments n ON n.course_id=c.id "
                                                       "WHERE n.student_id=?", (g.user["id"],))})
        return render_template("student_bank_notebook.html", result=result, filters=filters, review_filter=status,
                               subjects=subjects, counts=school.counts(db, g.user["id"]), school_source=True)

    @registry.route("/student/bank/school/papers/<oid:pid>/review", methods=["POST"])
    @role_required("student")
    def student_school_review(pid):
        status = request.form.get("status", "")
        if request.form.get("review_checkbox") == "1":
            status = "reviewed" if request.form.get("reviewed") == "1" else "open"
        if status not in ("open", "reviewed", "mastered"):
            abort(400)
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        pub = publication_or_404(pid)
        question = question_or_404(pub)
        review = school.review_for(db, g.user["id"], question)
        if not review or review["publication_id"] != pid:
            abort(404)
        if review["revision"] != request.form.get("revision", type=int):
            abort(409, description="收录记录已更新，请刷新后重试。")
        db.execute("UPDATE student_exam_question_reviews SET status=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (status, review["id"]))
        db.commit()
        flash({"open": "已标记为未掌握", "reviewed": "已标记为学习中",
               "mastered": "已标记为熟练掌握"}[status])
        if request.form.get("return_to") == "question":
            return redirect(url_for("student_school_question", pid=pid, key=question["source_key"], review=1))
        return redirect(url_for("student_school_notebook", review=request.form.get("review_filter", ""),
                                q=request.form.get("q", ""), subject=request.form.get("subject", "")))

    @registry.route("/student/bank/school/papers/<oid:pid>/files/<path:filename>")
    @role_required("student")
    def student_school_file(pid, filename):
        pub = publication_or_404(pid)
        allowed = {name for question in pub["questions"] for part in student.bank.walk_parts(question)
                   for field in student.bank.IMAGE_FIELDS for name in part[field]}
        root = os.path.realpath(cfg.get("STORAGE_DIR"))
        path = os.path.realpath(os.path.join(root, filename))
        if filename not in allowed or not path.startswith(root + os.sep):
            abort(404)
        response = send_from_directory(root, filename, max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @registry.route("/student/bank/school/papers/<oid:pid>/feedback", methods=["POST"])
    @role_required("student")
    def student_school_feedback(pid):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        pub = publication_or_404(pid)
        question = question_or_404(pub)
        kind, content = request.form.get("kind", ""), request.form.get("content", "").strip()
        part_key = request.form.get("part_key", "")
        part = next((part for part in student.bank.walk_parts(question["data"]) if part["key"] == part_key), None)
        error = ""
        if request.form.get("version", "") != pub["version"]:
            error = "发布资料已变化，请刷新后核对再提交。"
        elif kind not in ("question", "answer") or not part or not 5 <= len(content) <= 2000 or "\x00" in content:
            error = "请选择有效的小问 / 问题类型，并填写 5～2000 字描述。"
        if error:
            db.rollback()
            return render_question(pub, question, feedback_error=error, feedback_draft=request.form), 400
        snapshot = {"source": "school", "publication_id": pid, "exam_id": pub["exam_id"], "course_id": pub["course_id"],
                    "source_key": question["source_key"], "paper_title": pub["title"], "subject": pub["subject"],
                    "year": (pub["exam_date"] or "—")[:4], "exam_type": "校内考试", "index_code": question["index_code"],
                    "question_no": question["question_no"], "part_no": part["source_no"],
                    "stem": part["stem"][:4000], "answer": part["answer"][:4000], "version": pub["version"]}
        encoded = json.dumps(snapshot, ensure_ascii=False)
        duplicate = db.execute("SELECT id FROM system_bank_feedback WHERE student_id=? AND source_snapshot=? "
                               "AND part_key=? AND kind=? AND content=? AND status<>'resolved'",
                               (g.user["id"], encoded, part_key, kind, content)).fetchone()
        if not duplicate:
            db.execute("INSERT INTO system_bank_feedback(student_id,part_key,kind,content,source_snapshot) VALUES(?,?,?,?,?)",
                       (g.user["id"], part_key, kind, content, encoded))
        db.commit()
        flash("校内考试问题已提交给管理端核实，不会直接修改题目或答案")
        return redirect(url_for("student_bank_feedbacks"))
