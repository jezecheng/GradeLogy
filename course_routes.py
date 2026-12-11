"""Teacher HTTP adapters for course and lecture creation/editing."""

import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import course_management

log = logging.getLogger("gradelogy.system")


def register(registry, role_required, *, get_db, own_course, is_course_owner,
             temporary_global_access, deadline_storage, allowed_file,
             validate_upload, save_upload, delete_course, unenroll_student,
             delete_lecture, parse_tolerance, row_tolerance,
             accessible_graph_ids, graph_logger):
    @registry.route("/course/create", methods=["POST"])
    @role_required("teacher")
    def course_create():
        name = request.form.get("name", "").strip()
        subject = request.form.get("subject", "").strip()
        if not name:
            flash("课程名称不能为空")
            return redirect(url_for("courses"))
        if not subject:
            flash("请选择学科")
            return redirect(url_for("courses"))
        course_management.create_course(
            get_db(), g.user["id"], name, subject,
            request.form.get("description", "").strip())
        return redirect(url_for("courses"))

    @registry.route("/course/<oid:cid>/edit", methods=["POST"])
    @role_required("teacher", "admin")
    def course_edit(cid):
        course = own_course(cid)
        if not is_course_owner(course) and not temporary_global_access():
            abort(403)
        name = request.form.get("name", "").strip()
        if not name:
            flash("课程名称不能为空")
            return redirect(url_for("course_detail", cid=cid))
        subject = request.form.get("subject", "").strip() or course["subject"]
        old_subject, changed = course_management.update_course(
            get_db(), course, name, request.form.get("description", "").strip(), subject)
        if changed:
            flash(f"课程信息已更新（科目已由「{old_subject}」改为「{subject}」，"
                  "不匹配的知识图谱关联已自动清理）")
        else:
            flash("课程信息已更新")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/lecture/create", methods=["POST"])
    @role_required("teacher")
    def lecture_create(cid):
        own_course(cid)
        title = request.form.get("title", "").strip()
        if not title:
            return redirect(url_for("course_detail", cid=cid))
        pending = {}
        try:
            for field in ("answer_pdf", "student_pdf"):
                upload = request.files.get(field)
                if upload and upload.filename and allowed_file(upload.filename):
                    pending[field] = (upload, validate_upload(upload))
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for("course_detail", cid=cid))
        course_management.create_lecture(
            get_db(), cid, title, request.form.get("description", "").strip(),
            deadline_storage(request.form.get("deadline", "")), pending, save_upload)
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/lecture/<oid:hid>/edit", methods=["POST"])
    @role_required("teacher")
    def lecture_edit(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        course_management.update_lecture(
            db, hid, request.form.get("title", "").strip(),
            request.form.get("description", "").strip(),
            deadline_storage(request.form.get("deadline", "")))
        return redirect(url_for("lecture_detail", hid=hid))

    @registry.route("/course/<oid:cid>/teachers", methods=["POST"])
    @role_required("teacher")
    def course_teacher_add(cid):
        course = own_course(cid)
        if not is_course_owner(course):
            abort(403)
        db = get_db()
        target = course_management.add_course_teacher(
            db, cid, request.form.get("teacher_id", ""))
        if not target:
            flash("请选择有效的老师账号")
        else:
            log.info("课程加老师 operator=%s#%s course=%s teacher=%s#%s",
                     g.user["username"], g.user["id"], cid,
                     target["display_name"], target["id"])
            flash(f"已把 {target['display_name']} 加入课程共同管理")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/teachers/<oid:tid>/delete", methods=["POST"])
    @role_required("teacher")
    def course_teacher_remove(cid, tid):
        course = own_course(cid)
        if not is_course_owner(course):
            abort(403)
        if not course_management.remove_course_teacher(
                get_db(), cid, tid, course["teacher_id"]):
            flash("不能移除课程创建者")
            return redirect(url_for("course_detail", cid=cid))
        flash("已移除该共同管理老师")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/enroll", methods=["POST"])
    @role_required("teacher")
    def course_enroll(cid):
        db = get_db()
        student_ids = request.form.getlist("student_ids")
        # Preserve the older single-value form for bookmarks and legacy clients.
        if "student_ids" not in request.form:
            student_ids = request.form.getlist("student_id")
        result = course_management.batch_enroll_students(
            db, cid, student_ids, authorize_course=own_course)
        summary = (f"批量加入结果：新增 {result['added']} 人，已在课程中 "
                   f"{result['already_enrolled']} 人，不可用 {result['unavailable']} 项。")
        if not student_ids:
            summary += "请选择至少一名学生后重试。"
        flash(summary)
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/delete", methods=["POST"])
    @role_required("teacher")
    def course_delete(cid):
        course = own_course(cid)
        if not is_course_owner(course):
            flash("只有课程创建者可以删除课程")
            return redirect(url_for("course_detail", cid=cid))
        db = get_db()
        delete_course(db, cid)
        db.commit()
        return redirect(url_for("courses"))

    @registry.route("/course/<oid:cid>/unenroll/<oid:sid>", methods=["POST"])
    @role_required("teacher")
    def course_unenroll(cid, sid):
        """Remove the student's records within this course, using the existing cascade service."""
        own_course(cid)
        db = get_db()
        student = db.execute("SELECT username,display_name FROM users WHERE id=?", (sid,)).fetchone()
        if not student:
            abort(404)
        counts = unenroll_student(db, cid, sid)
        db.commit()
        log.info("移出学生 course=%s operator=%s#%s student=%s#%s 提交=%s 题目=%s 成绩=%s",
                 cid, g.user["username"], g.user["id"], student["username"], sid,
                 *counts)
        flash(f"已把 {student['display_name']} 移出课程，"
              f"并删除其在本课程的 {counts[0]} 份提交、{counts[2]} 条考试成绩（不可恢复）")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/prompts", methods=["POST"])
    @role_required("teacher")
    def course_prompts_save(cid):
        course = own_course(cid)
        tolerance = parse_tolerance(
            request.form.get("calc_tolerance"), row_tolerance(course))
        course_management.update_tolerance(get_db(), cid, tolerance)
        flash("本课程设置已更新；Prompt 正文由系统文件统一管理")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/course/<oid:cid>/knowledge-graphs", methods=["POST"])
    @role_required("teacher", "admin")
    def course_knowledge_graphs_save(cid):
        own_course(cid)
        db = get_db()
        valid = accessible_graph_ids(db)
        chosen = set()
        for raw in request.form.getlist("graph_ids"):
            try:
                graph_id = int(raw)
            except (TypeError, ValueError):
                continue
            if graph_id in valid:
                chosen.add(graph_id)
        chosen = course_management.replace_course_graphs(db, cid, chosen)
        graph_logger.info("课程绑定知识图谱 user=%s#%s course=%s graphs=%s",
                          g.user["username"], g.user["id"], cid, chosen)
        flash(f"已关联 {len(chosen)} 张知识图谱" if chosen else "已解除全部知识图谱关联")
        return redirect(url_for("course_detail", cid=cid))

    @registry.route("/lecture/<oid:hid>/delete", methods=["POST"])
    @role_required("teacher")
    def lecture_delete(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        delete_lecture(db, hid)
        db.commit()
        return redirect(url_for("course_detail", cid=lecture["course_id"]))
