"""Teacher HTTP adapter for selecting the questions included in lecture grading."""

from flask import abort, flash, redirect, request, url_for

from utilities import lecture_scope


def register(registry, role_required, *, get_db, own_course, service_dependencies):
    @registry.route("/lecture/<oid:hid>/scope/save", methods=["POST"])
    @role_required("teacher")
    def lecture_scope_save(hid):
        db = get_db()
        row = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not row:
            abort(404)
        own_course(row["course_id"])
        raw_keys = [key.strip() for key in request.form.getlist("no") if key.strip()]
        result = lecture_scope.save_scope(
            db, row, raw_keys, request.form.get("calc_tolerance"),
            request.form.get("confirm_scope_reset"), **service_dependencies())
        error = result.get("error")
        if error == "no_selection":
            flash("请至少勾选一道题再保存；未划定作业范围时 AI 批阅不会执行。")
        elif error == "busy":
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再改作业范围。")
        elif error == "confirmation_required":
            impact = result["impact"]
            flash(f"修改作业范围将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请再次保存并确认。")
        else:
            flash(f"已保存作业范围：{result['selected_count']} 个独立批改项。" +
                  (f" 已自动加入批改队列 {result['queued']} 份。"
                   if result["queued"] else ""))
        return redirect(url_for("lecture_detail", hid=hid))
