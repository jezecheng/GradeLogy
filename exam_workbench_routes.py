"""HTTP adapters for the explicitly gated exam-workbench flow."""

from flask import abort, flash, g, redirect, render_template, request, url_for

from utilities import exam_workspace as workspace


def register(registry, role_required, *, get_db, own_exam, own_course,
             upload_dir, ai_endpoint, submit_task, enrichment_runner):
    def workspace_exam(eid):
        exam = own_exam(eid)
        course = own_course(exam["course_id"])
        if not workspace.is_workspace_course(course):
            abort(404)
        return exam, course

    @registry.route("/exam-workspace")
    @role_required("teacher")
    def exam_workspace_page():
        from utilities.prompts_subjects import supported_subjects
        db = get_db()
        return render_template("exam_workspace.html",
                               drafts=workspace.list_drafts(db, g.user["id"], upload_dir()),
                               available_subjects=supported_subjects())

    @registry.route("/exam-workspace/create", methods=["POST"])
    @role_required("teacher")
    def exam_workspace_create():
        title = request.form.get("title", "").strip()
        subject = request.form.get("subject", "").strip()
        if not title:
            flash("请填写考试包标题")
            return redirect(url_for("exam_workspace_page"))
        if not subject:
            flash("请选择学科")
            return redirect(url_for("exam_workspace_page"))
        try:
            full_score = float(request.form.get("full_score") or 100)
        except ValueError:
            full_score = 100.0
        exam_id = workspace.create_draft(
            get_db(), g.user["id"], title=title, subject=subject,
            description=request.form.get("description", "").strip(),
            exam_date=request.form.get("exam_date", "").strip(), full_score=full_score)
        return redirect(url_for("exam_detail", eid=exam_id))

    @registry.route("/exam-workspace/<int:eid>/confirm-structure", methods=["POST"])
    @role_required("teacher")
    def exam_workspace_confirm_structure(eid):
        """Only a teacher-confirmed, unchanged structure may start enrichment."""
        exam, _course = workspace_exam(eid)
        db = get_db()
        questions = workspace.load_scope(exam["scope_candidates"] or "[]")
        try:
            workspace.confirm_structure_inputs(db, exam, questions, upload_dir())
        except workspace.WorkspaceFlowError as exc:
            if exam["workspace_stage"] != "structure_review":
                abort(409, description=str(exc))
            flash(str(exc))
            return redirect(url_for("exam_detail", eid=eid))

        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            workspace.reset_structure_confirmation(db, eid)
            flash(error)
            return redirect(url_for("exam_detail", eid=eid))
        exam_pdf, answer_pdf = exam["exam_pdf"] or "", exam["answer_pdf"] or ""

        def runner(database, operation):
            enrichment_runner(database, operation, eid, exam_pdf, answer_pdf,
                              (api_url, api_key, model))

        operation, queue_error = submit_task(
            g.user["id"], "exam_analysis", model=model, runner=runner,
            course_id=exam["course_id"], resource_key=f"exam:{eid}",
            dedup_key=f"exam_workspace_enrichment|{eid}")
        if queue_error:
            workspace.reset_structure_confirmation(db, eid)
            flash(queue_error)
            return redirect(url_for("exam_detail", eid=eid))
        db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
        db.commit()
        flash("结构已确认，正在生成答案评阅、解题步骤、难度与标签")
        return redirect(url_for("exam_detail", eid=eid))

    @registry.route("/exam-workspace/<int:eid>/approve-content", methods=["POST"])
    @role_required("teacher")
    def exam_workspace_approve_content(eid):
        """Approve content only after required fields, conflicts and reviews clear."""
        exam, _course = workspace_exam(eid)
        db = get_db()
        if exam["workspace_stage"] != "content_review":
            abort(409, description="当前草稿不在资料复核阶段")
        questions = workspace.load_scope(exam["scope_candidates"] or "[]")
        if not questions:
            flash("没有可发布的结构化题目")
            return redirect(url_for("exam_detail", eid=eid))
        try:
            issues = workspace.content_approval_issues(questions)
        except (TypeError, ValueError):
            flash("题目结构无效，请返回检查结构化题目")
            return redirect(url_for("exam_detail", eid=eid))
        if issues["missing"]:
            flash("尚有题目资料缺项，请补齐：" + "、".join(issues["missing"][:12]))
            return redirect(url_for("exam_detail", eid=eid))
        if issues["conflicts"]:
            flash("有参考答案与 AI 核验不一致的题目；请逐题选择保留参考答案或采用修订建议后再发布")
            return redirect(url_for("exam_detail", eid=eid))
        if issues["unreviewed"]:
            flash("仍有 AI 建议需要人工核对并逐题确认：" + "、".join(issues["unreviewed"][:12]))
            return redirect(url_for("exam_detail", eid=eid))
        try:
            workspace.mark_content_ready(db, eid, exam["scope_candidates"])
        except workspace.WorkspaceFlowError as exc:
            abort(409, description=str(exc))
        flash("资料已确认，可以传输到课程或发布到系统题库")
        return redirect(url_for("exam_detail", eid=eid))

    @registry.route("/exam-workspace/<int:eid>/transfer", methods=["POST"])
    @role_required("teacher")
    def exam_workspace_transfer(eid):
        """Transfer an approved workbench package into an ordinary course."""
        exam, _course = workspace_exam(eid)
        if exam["workspace_stage"] != "ready":
            flash("请先完成结构确认、AI 资料生成及内容复核，再传输到课程。")
            return redirect(url_for("exam_detail", eid=eid))
        questions = workspace.load_scope(exam["scope_candidates"] or "[]")
        if not questions:
            flash("请先在工作台完成结构化题目整理，再传输到课程供学生勾选。")
            return redirect(url_for("exam_detail", eid=eid))
        if not (exam["exam_pdf"] or "").strip():
            flash("该草稿还没有试卷 PDF（DOCX 仅能文字解析）。请先在考试详情中补传 PDF，再传输到课程。")
            return redirect(url_for("exam_detail", eid=eid))
        course_id = request.form.get("course_id", type=int)
        if not course_id:
            flash("请选择目标课程")
            return redirect(url_for("exam_detail", eid=eid))
        target = own_course(course_id)
        if workspace.is_workspace_course(target):
            flash("请选择普通课程作为目标")
            return redirect(url_for("exam_detail", eid=eid))
        try:
            new_id = workspace.transfer_to_course(
                get_db(), exam, target, upload_dir(), g.user["id"])
        except (ValueError, OSError, workspace.WorkspaceFlowError) as exc:
            flash(f"传输失败：{exc}")
            return redirect(url_for("exam_detail", eid=eid))
        flash("已传输到课程")
        return redirect(url_for("exam_detail", eid=new_id))

    @registry.route("/exam-workspace/<int:eid>/publish-bank", methods=["POST"])
    @role_required("teacher")
    def exam_workspace_publish_bank(eid):
        """Publish an approved package to the system bank."""
        exam, _course = workspace_exam(eid)
        if exam["workspace_stage"] != "ready":
            flash("请先完成结构确认、AI 资料生成及内容复核，再发布到系统题库。")
            return redirect(url_for("exam_detail", eid=eid))
        if not (exam["exam_pdf"] or "").strip():
            flash("该草稿还没有试卷 PDF（DOCX 仅能文字解析）。请先在考试详情中补传 PDF，再发布到系统题库。")
            return redirect(url_for("exam_detail", eid=eid))
        subject = request.form.get("subject", "").strip()
        year = request.form.get("year", "").strip()
        exam_type = request.form.get("exam_type", "").strip()
        if not subject or not year or not exam_type:
            flash("发布到系统题库需要补充学科、年份和考试类型")
            return redirect(url_for("exam_detail", eid=eid))
        try:
            item = workspace.publish_to_system_bank(
                get_db(), exam, upload_dir(), g.user["id"],
                subject=subject, year=year, exam_type=exam_type)
        except Exception as exc:  # noqa: BLE001
            flash(f"发布到系统题库失败：{exc}")
            return redirect(url_for("exam_detail", eid=eid))
        if item and item.status == "duplicate":
            flash("该考试包已存在于系统题库（内容重复），未重复导入")
        elif item and item.status == "imported":
            flash(f"已发布到系统题库：{item.subject} · {item.year} · {item.exam_type}，共 {item.question_count} 题")
        else:
            flash(f"发布失败：{item.error if item else '系统题库未返回结果'}")
        return redirect(url_for("exam_detail", eid=eid))
