# -*- coding: utf-8 -*-
"""学生自主模拟考试路由。

注册模式 student_exam_routes.register(routes, role_required)，
endpoint 命名沿用函数名，均加 student_exam_ 前缀避免冲突。
"""
import json
import logging
import os

from flask import (g, jsonify, render_template, request, abort, url_for, send_from_directory)

import config as cfg
from db import get_db
from utilities import student_exam_service as svc

log = logging.getLogger("gradelogy.system")


def register(routes, role_required):

    def jresp(payload, status=200):
        r = jsonify(payload)
        r.status_code = status
        r.headers["Cache-Control"] = "private, no-store"
        return r

    # ---------- 选卷/列表 ----------

    @routes.route("/student/exams")
    @role_required("student")
    def student_exam_list():
        """模拟考试主页：展示可选题库试卷 + 自己的考试历史。"""
        db = get_db()
        source = request.args.get("source", "").strip() or None
        q = request.args.get("q", "").strip() or None
        subject = request.args.get("subject", "").strip() or None
        papers = svc.list_available_papers(db, g.user["id"], paper_source=source, q=q, subject=subject)
        sessions = svc.list_my_sessions(db, g.user["id"])
        return render_template(
            "student_exam_list.html",
            papers=papers, sessions=sessions,
            source=source or "", q=q or "", subject=subject or "",
        )

    @routes.route("/student/exams/papers/<paper_source>/<int:paper_id>")
    @role_required("student")
    def student_exam_preview(paper_source, paper_id):
        """启动前预览试卷题目（只读，不含答案）。"""
        if paper_source not in ("system_bank", "school_exam"):
            abort(400)
        db = get_db()
        detail = svc.get_paper_detail(db, paper_source, paper_id, g.user["id"])
        if not detail:
            abort(404)
        return render_template(
            "student_exam_preview.html",
            detail=detail,
            paper_source=paper_source, paper_id=paper_id,
        )

    # ---------- 会话启动 ----------

    @routes.route("/student/exams/start", methods=["POST"])
    @role_required("student")
    def student_exam_start():
        """创建并开始一场模拟考试（AJAX）。"""
        db = get_db()
        data = request.get_json(silent=True) or {}
        paper_source = data.get("paper_source")
        paper_id = data.get("paper_id")
        time_limit = data.get("time_limit_seconds", 0)

        if paper_source not in ("system_bank", "school_exam") or not isinstance(paper_id, int) or paper_id <= 0:
            return jresp({"ok": False, "error": "试卷来源无效"}, 400)
        if not isinstance(time_limit, int) or time_limit < 0 or time_limit > 86400 * 7:
            return jresp({"ok": False, "error": "时间限制必须是 0-604800 秒之间的整数"}, 400)

        try:
            session_id = svc.create_session(db, g.user["id"], paper_source, paper_id, time_limit)
            svc.start_session(db, session_id, g.user["id"])
        except ValueError as e:
            return jresp({"ok": False, "error": str(e)}, 400)

        return jresp({"ok": True, "session_id": session_id,
                      "redirect": url_for("student_exam_session", session_id=session_id)})

    # ---------- 考试会话页面 ----------

    @routes.route("/student/exams/sessions/<int:session_id>")
    @role_required("student")
    def student_exam_session(session_id):
        """Flashcard 考试主界面。"""
        db = get_db()
        session = svc.get_session(db, session_id, g.user["id"])
        if not session:
            abort(404)
        if session["status"] == "submitted":
            return render_template("student_exam_result.html", session=session)
        if session["status"] == "abandoned":
            return render_template("student_exam_result.html", session=session, abandoned=True)

        if session["status"] == "draft":
            svc.start_session(db, session_id, g.user["id"])
            session = svc.get_session(db, session_id, g.user["id"])

        return render_template("student_exam_session.html", session=session)

    # ---------- 计时控制 ----------

    @routes.route("/student/exams/sessions/<int:session_id>/pause", methods=["POST"])
    @role_required("student")
    def student_exam_pause(session_id):
        data = request.get_json(silent=True) or {}
        elapsed = int(data.get("elapsed_seconds") or 0)
        db = get_db()
        try:
            new_used = svc.pause_session(db, session_id, g.user["id"], elapsed)
        except PermissionError:
            return jresp({"ok": False, "error": "会话不存在"}, 404)
        return jresp({"ok": True, "time_used_seconds": new_used})

    @routes.route("/student/exams/sessions/<int:session_id>/resume", methods=["POST"])
    @role_required("student")
    def student_exam_resume(session_id):
        db = get_db()
        svc.resume_session(db, session_id, g.user["id"])
        return jresp({"ok": True})

    # ---------- 答题读写 ----------

    @routes.route("/student/exams/sessions/<int:session_id>/answers/<int:question_index>", methods=["GET"])
    @role_required("student")
    def student_exam_get_answer(session_id, question_index):
        db = get_db()
        answer = svc.get_answer(db, session_id, question_index, g.user["id"])
        if not answer:
            return jresp({"ok": False, "error": "题目不存在"}, 404)
        return jresp({"ok": True, "answer": answer})

    @routes.route("/student/exams/sessions/<int:session_id>/answers/<int:question_index>/save",
                  methods=["POST"])
    @role_required("student")
    def student_exam_save_answer(session_id, question_index):
        data = request.get_json(silent=True) or {}
        answer_text = data.get("answer_text")
        status = data.get("status")
        elapsed = int(data.get("elapsed_seconds") or 0)

        db = get_db()
        try:
            result = svc.save_answer(
                db, session_id, question_index, g.user["id"],
                answer_text=answer_text, status=status,
                reported_elapsed_seconds=elapsed)
        except PermissionError as e:
            return jresp({"ok": False, "error": str(e)}, 403)
        except ValueError as e:
            return jresp({"ok": False, "error": str(e)}, 400)
        return jresp({"ok": True, "answer": result})

    @routes.route("/student/exams/sessions/<int:session_id>/answers/<int:question_index>/mark",
                  methods=["POST"])
    @role_required("student")
    def student_exam_mark(session_id, question_index):
        data = request.get_json(silent=True) or {}
        mark = data.get("mark")
        if mark not in (None, "reviewed", "uncertain"):
            return jresp({"ok": False, "error": "无效标记值"}, 400)
        db = get_db()
        try:
            result = svc.toggle_mark(db, session_id, question_index, g.user["id"], mark)
        except PermissionError as e:
            return jresp({"ok": False, "error": str(e)}, 403)
        return jresp({"ok": True, "answer": result})

    # ---------- 答题图片上传 ----------

    @routes.route("/student/exams/sessions/<int:session_id>/answers/<int:question_index>/upload",
                  methods=["POST"])
    @role_required("student")
    def student_exam_upload_image(session_id, question_index):
        db = get_db()
        if "image" not in request.files:
            return jresp({"ok": False, "error": "缺少 image 文件字段"}, 400)
        file_storage = request.files["image"]
        if not file_storage or not file_storage.filename:
            return jresp({"ok": False, "error": "未选择文件"}, 400)

        try:
            rel_path = svc.save_uploaded_image(
                db, session_id, question_index, g.user["id"],
                file_storage, cfg.UPLOAD_FOLDER)
        except PermissionError:
            return jresp({"ok": False, "error": "会话不存在"}, 404)
        except ValueError as e:
            return jresp({"ok": False, "error": str(e)}, 400)
        except OSError as e:
            log.exception("保存答题图片失败")
            return jresp({"ok": False, "error": "保存失败，请稍后重试"}, 500)

        answer = svc.get_answer(db, session_id, question_index, g.user["id"])
        existing = answer.get("answer_images") if answer else []
        if rel_path not in existing:
            existing.append(rel_path)
        svc.save_answer(
            db, session_id, question_index, g.user["id"],
            answer_image_paths=existing)

        return jresp({"ok": True, "path": rel_path, "url": url_for(
            "student_exam_file", session_id=session_id, filename=os.path.basename(rel_path),
            _external=False)})

    @routes.route("/student/exams/sessions/<int:session_id>/answers/<int:question_index>/images/<path:filename>",
                  methods=["DELETE"])
    @role_required("student")
    def student_exam_delete_image(session_id, question_index, filename):
        db = get_db()
        answer = svc.get_answer(db, session_id, question_index, g.user["id"])
        if not answer:
            return jresp({"ok": False, "error": "题目不存在"}, 404)
        target = None
        for p in answer.get("answer_images") or []:
            if os.path.basename(p) == filename:
                target = p
                break
        if not target:
            return jresp({"ok": False, "error": "图片不存在"}, 404)
        try:
            remaining = svc.delete_answer_image(
                db, session_id, question_index, g.user["id"], target, cfg.UPLOAD_FOLDER)
        except PermissionError as e:
            return jresp({"ok": False, "error": str(e)}, 403)
        return jresp({"ok": True, "remaining_count": len(remaining)})

    @routes.route("/student/exams/files/<int:session_id>/<path:filename>")
    @role_required("student")
    def student_exam_file(session_id, filename):
        db = get_db()
        session = db.execute(
            "SELECT id FROM student_exam_sessions WHERE id=? AND student_id=?",
            (session_id, g.user["id"])).fetchone()
        if not session:
            abort(404)
        safe_name = os.path.basename(filename)
        base_dir = os.path.join(cfg.UPLOAD_FOLDER, "student_exam", str(session_id))
        if not os.path.isdir(base_dir):
            abort(404)
        for entry in os.listdir(base_dir):
            q_dir = os.path.join(base_dir, entry)
            candidate = os.path.join(q_dir, safe_name)
            if os.path.isfile(candidate):
                return send_from_directory(q_dir, safe_name)
        abort(404)

    # ---------- 结束考试 ----------

    @routes.route("/student/exams/sessions/<int:session_id>/submit", methods=["POST"])
    @role_required("student")
    def student_exam_submit(session_id):
        data = request.get_json(silent=True) or {}
        elapsed = int(data.get("elapsed_seconds") or 0)
        db = get_db()
        try:
            svc.submit_session(db, session_id, g.user["id"], final_elapsed_seconds=elapsed)
        except PermissionError as e:
            return jresp({"ok": False, "error": str(e)}, 403)

        # ===== 自动批改 =====
        grading_result = None
        try:
            from utilities import student_exam_grader as grader
            grading_result = grader.grade_exam_session(db, session_id, g.user["id"])
        except Exception as exc:
            log.exception("[student_exam] 自动批改异常: %s", exc)

        return jresp({
            "ok": True,
            "redirect": url_for("student_exam_result", session_id=session_id),
            "grading": grading_result,
        })

    @routes.route("/student/exams/sessions/<int:session_id>/abandon", methods=["POST"])
    @role_required("student")
    def student_exam_abandon(session_id):
        db = get_db()
        svc.abandon_session(db, session_id, g.user["id"])
        return jresp({"ok": True, "redirect": url_for("student_exam_list")})

    # ---------- 结果页 ----------

    @routes.route("/student/exams/sessions/<int:session_id>/result")
    @role_required("student")
    def student_exam_result(session_id):
        db = get_db()
        session = svc.get_session(db, session_id, g.user["id"])
        if not session:
            abort(404)
        abandoned = session["status"] == "abandoned"

        # 注入批改数据
        grading_data = None
        try:
            from utilities import student_exam_grader as grader
            grading_data = grader.get_session_gradings(db, session_id, g.user["id"])
        except Exception:
            grading_data = None

        return render_template(
            "student_exam_result.html",
            session=session, abandoned=abandoned, grading_data=grading_data)

    @routes.route("/student/exams/sessions/<int:session_id>/grading-status")
    @role_required("student")
    def student_exam_grading_status(session_id):
        """结果页轮询批改状态（AJAX）。"""
        db = get_db()
        from utilities import student_exam_grader as grader
        info = grader.get_session_gradings(db, session_id, g.user["id"])
        if not info:
            return jresp({"ok": False, "error": "会话不存在"}, 404)
        return jresp({"ok": True, "info": info})
