"""Teacher HTTP adapters for answer PDF replacement and selected-page extraction."""

import json
import logging
import os

from flask import abort, flash, g, redirect, request, url_for

from utilities import lecture_sources

log = logging.getLogger("gradelogy.system")


def _answer_pages_note(picked, total):
    if not picked:
        return f"已清除页码限制：将发送教师版 PDF 的全部 {total} 页。"
    if len(picked) == total:
        return f"已保存页码：全部 {total} 页（与不限制相同）。"
    return f"已保存页码：{len(picked)}/{total} 页，只发送这些页。"


def register(registry, role_required, *, get_db, own_course, allowed_file,
             save_upload, upload_dir, pdf_page_count, service_dependencies,
             get_setting, offpeak_block, get_max_tokens, analyze_answer_pdf,
             submit_task, finish_operation):
    @registry.route("/lecture/<oid:hid>/answer", methods=["POST"])
    @role_required("teacher")
    def lecture_answer(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        dependencies = service_dependencies()
        dependencies.pop("current_generation", None)
        result = lecture_sources.replace_teacher_answer(
            db, lecture, request.files.get("answer_pdf"), request.form.get("confirm_scope_reset"),
            allowed_file=allowed_file, save_upload=save_upload, **dependencies)
        if result["state"] == "busy":
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再更换教师版答案。")
        elif result["state"] == "confirmation_required":
            impact = result["impact"]
            flash(f"更换教师版答案将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请重新选择文件并确认。")
        elif result["state"] == "invalid_upload":
            flash(result["error"])
        elif result["state"] == "updated":
            flash("教师版答案已更新；旧题目范围与批阅结果已作废，请重新生成题目清单。")
        return redirect(url_for("lecture_detail", hid=hid))

    @registry.route("/lecture/<oid:hid>/answer/pages", methods=["POST"])
    @role_required("teacher")
    def lecture_answer_pages(hid):
        """Save page selection, invalidate stale results, then queue a new question extraction."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        total = pdf_page_count(os.path.join(upload_dir(), lecture["answer_pdf"])) \
            if lecture["answer_pdf"] else 0
        if not total:
            flash("暂时无法读取教师版 PDF 页数，请刷新页面后重试；若持续失败，请联系管理员查看服务日志。")
            return redirect(url_for("lecture_detail", hid=hid))
        dependencies = service_dependencies()
        current_generation = dependencies.pop("current_generation")
        result = lecture_sources.save_answer_pages(
            db, lecture, total, request.form.getlist("page"),
            request.form.get("confirm_scope_reset"), **dependencies)
        if result["state"] == "stale":
            flash("教师版答案已更新，请重新选择页码。")
            return redirect(url_for("lecture_detail", hid=hid))
        if result["state"] == "busy":
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再重设范围。")
            return redirect(url_for("lecture_detail", hid=hid))
        if result["state"] == "confirmation_required":
            impact = result["impact"]
            flash(f"重新提取题目清单将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请回到本页再次操作并确认。")
            return redirect(url_for("lecture_detail", hid=hid))

        picked, stored_pages = result["picked"], result["stored_pages"]
        generation = result["generation"]
        note = _answer_pages_note(picked, total)
        note += " 旧题目范围和批阅结果已作废，待新清单生成后重新选择。"
        teacher_id = g.user["id"]
        if get_setting(teacher_id, "ai_demo") == "1":
            flash(f"{note} 演示模式不会调用 AI，无法生成题目清单。")
            return redirect(url_for("lecture_detail", hid=hid))
        block = offpeak_block(teacher_id)
        if block:
            flash(f"{note} {block}")
            return redirect(url_for("lecture_detail", hid=hid))
        api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
        api_key = get_setting(teacher_id, "ai_api_key")
        model = get_setting(teacher_id, "ai_model")
        if not api_url or not api_key or not model:
            flash(f"{note} 尚未配置 AI 接口，无法生成题目清单。")
            return redirect(url_for("lecture_detail", hid=hid))
        max_tokens = get_max_tokens(teacher_id, "max_tokens_answer_pdf")
        answer_pdf, course_id = lecture["answer_pdf"], lecture["course_id"]

        def runner(database, operation):
            try:
                questions, error = analyze_answer_pdf(
                    os.path.join(upload_dir(), answer_pdf), api_url, api_key, model,
                    pages=picked, usage_hook=operation["usage_hook"], max_tokens=max_tokens)
            except Exception as exc:  # noqa: BLE001
                finish_operation(operation, "failed", str(exc))
                log.exception("生成题目清单失败 lecture=%s", hid)
                return
            if error:
                finish_operation(operation, "failed", error)
                return
            with service_dependencies()["analysis_lock"]:
                current = current_generation(hid)
                cursor = None
                if current == generation:
                    cursor = database.execute(
                        "UPDATE lectures SET scope_candidates=?, scope_selected='' "
                        "WHERE id=? AND COALESCE(answer_pdf,'')=? AND COALESCE(answer_pages,'')=?",
                        (json.dumps(questions, ensure_ascii=False), hid,
                         answer_pdf or "", stored_pages))
                if cursor is None or cursor.rowcount != 1:
                    finish_operation(operation, "failed", "答案文件或页码已更改，已忽略过期题目清单")
                    return
                finish_operation(operation, "success")
            log.info("作业范围题目清单生成成功 lecture=%s 题目=%s", hid, len(questions))

        log.info("分析作业范围 lecture=%s answer_pdf=%s pages=%s", hid, answer_pdf, picked)
        operation, queue_error = submit_task(
            teacher_id, "scope_analyze", model=model, runner=runner,
            course_id=course_id, lecture_id=hid,
            dedup_key=f"scope_analyze|{hid}|{generation}")
        if queue_error:
            flash(f"{note} {queue_error}")
        else:
            flash(f"{note} 题目清单生成已加入后台队列，可离开当前页面。")
        return redirect(url_for("lecture_detail", hid=hid))

    @registry.route("/lecture/<oid:hid>/student-pdf", methods=["POST"])
    @role_required("teacher")
    def lecture_student_pdf(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        upload = request.files.get("student_pdf")
        if upload and upload.filename and allowed_file(upload.filename):
            try:
                filename = save_upload(upload, lecture["course_id"], hid)
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("lecture_detail", hid=hid))
            db.execute("UPDATE lectures SET student_pdf=? WHERE id=?", (filename, hid))
            db.commit()
            flash("学生版讲义已更新，学生端可预览")
        return redirect(url_for("lecture_detail", hid=hid))
