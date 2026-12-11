"""HTTP adapters for asynchronous lecture analytics and class summaries."""

import json
import logging

from flask import abort, flash, g, jsonify, redirect, request, url_for

log = logging.getLogger("gradelogy.system")


def register(registry, role_required, *, get_db, own_course, services):
    @registry.route("/lecture/<oid:hid>/tag-analysis", methods=["POST"])
    @role_required("teacher")
    def lecture_tag_analysis(hid):
        """Queue analysis of this lecture's tags and class-wide question outcomes."""
        svc = services()
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        course = own_course(lecture["course_id"])
        stats = svc["lecture_stats"](db, hid)
        if not stats:
            flash("本讲还没有知识点标签；请先在「作业范围」保存一次，系统会自动调用 AI 标注。")
            return redirect(url_for("lecture_detail", hid=hid))
        question_stats = svc["lecture_question_stats"](db, hid)
        if not question_stats:
            flash("本讲还没有批改完成的作业，暂时无法做知识点分析。")
            return redirect(url_for("lecture_detail", hid=hid))
        total_students = db.execute(
            "SELECT COUNT(DISTINCT q.submission_id) FROM questions q "
            "JOIN submissions s ON s.id=q.submission_id "
            "WHERE s.lecture_id=? AND q.verdict<>''", (hid,)).fetchone()[0]
        weak_tags = [row["tag"] for row in stats if row["n_wrong"] or row["n_partial"]]
        kg_chains = svc["kg_weakness_chains"](db, lecture["course_id"], weak_tags)
        context = {
            "subject_and_course": svc["course_label"](course),
            "lecture_name": lecture["title"],
            "total_students": total_students,
            "aggregated_question_stats": question_stats,
            "kg_weakness_chains": kg_chains or "本课程未挂载知识图谱，或薄弱标签未能匹配图谱节点。",
        }
        prompt = svc["prompt_content"]("tag_horizontal", course["tag_horizontal_prompt_id"])
        api_url, api_key, model, error = svc["ai_endpoint"](g.user["id"])
        if error:
            flash(f"知识点分析未生成：{error}")
            return redirect(url_for("lecture_detail", hid=hid))
        max_tokens = svc["get_max_tokens"](g.user["id"], "max_tokens_horizontal")
        teacher_id, course_id = g.user["id"], lecture["course_id"]
        stats_json = json.dumps(question_stats, ensure_ascii=False)

        def runner(database, operation):
            try:
                result = svc["ai_horizontal_analysis"](
                    context, api_url, api_key, model, prompt=prompt,
                    usage_hook=operation["usage_hook"], max_tokens=max_tokens)
            except Exception as exc:  # noqa: BLE001
                svc["finish_operation"](operation, "failed", str(exc))
                log.exception("横向知识点分析异常 lecture=%s", hid)
                return
            if not result:
                svc["finish_operation"](operation, "failed", "AI 未返回可用的分析结果，请稍后重试")
                return
            markdown = svc["render_horizontal_md"](result, question_stats)
            database.execute("DELETE FROM tag_analyses WHERE kind='horizontal' AND lecture_id=?",
                             (hid,))
            database.execute(
                "INSERT INTO tag_analyses(teacher_id,course_id,lecture_id,kind,content_md,stats_json) "
                "VALUES(?,?,?,'horizontal',?,?)", (teacher_id, course_id, hid, markdown, stats_json))
            database.commit()
            svc["finish_operation"](operation, "success")
            log.info("横向知识点分析完成 lecture=%s", hid)

        _operation, queue_error = svc["submit_task"](
            g.user["id"], "tag_horizontal", model=model, runner=runner,
            course_id=course_id, lecture_id=hid, dedup_key=f"tag_horizontal|{hid}")
        flash(queue_error or "全班知识点分析已加入后台队列，可离开当前页面。")
        return redirect(url_for("lecture_detail", hid=hid))

    @registry.route("/lecture/<oid:hid>/summary/generate", methods=["POST"])
    @role_required("teacher")
    def lecture_summary_generate(hid):
        """Queue the class-wide summary of reviewed question outcomes."""
        svc = services()
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        question_count = db.execute(
            "SELECT COUNT(*) FROM questions q JOIN submissions s ON s.id=q.submission_id "
            "WHERE s.lecture_id=? AND s.status='已批改' AND q.verdict != ''", (hid,)).fetchone()[0]
        if question_count == 0:
            flash("还没有批改完成的作业，无法生成作业汇总")
            return redirect(url_for("lecture_detail", hid=hid))
        rows = db.execute("""
            SELECT q.no,
              SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,
              SUM(CASE WHEN q.verdict='半对' THEN 1 ELSE 0 END) AS n_partial,
              SUM(CASE WHEN q.verdict='错' THEN 1 ELSE 0 END) AS n_wrong,
              SUM(CASE WHEN q.verdict='无法判定' THEN 1 ELSE 0 END) AS n_unknown,
              GROUP_CONCAT(CASE WHEN q.ai_comment THEN q.ai_comment ELSE NULL END, '||SPLIT||') AS all_comments
            FROM questions q JOIN submissions s ON s.id=q.submission_id
            WHERE s.lecture_id=? GROUP BY q.no""", (hid,)).fetchall()
        rows.sort(key=lambda row: svc["question_no_key"](row["no"]))
        difficulty_by_no = svc["question_difficulty_map"](db, hid)["by_no"]
        question_stats = [{**dict(row),
                           "difficulty": (difficulty_by_no.get(str(row["no"] or "")) or {}).get("rating")}
                          for row in rows]

        if svc["get_setting"](g.user["id"], "ai_demo") == "1":
            flash("演示模式不会调用 AI，无法生成作业汇总。")
            return redirect(url_for("lecture_detail", hid=hid))
        block = svc["offpeak_block"](g.user["id"])
        if block:
            flash(block)
            return redirect(url_for("lecture_detail", hid=hid))
        api_url = svc["get_setting"](g.user["id"], "ai_api_url")
        api_key = svc["get_setting"](g.user["id"], "ai_api_key")
        model = svc["get_setting"](g.user["id"], "ai_model")
        max_tokens = svc["get_max_tokens"](g.user["id"], "max_tokens_summary")
        lecture_stats = svc["lecture_stats"](db, hid)
        weak_tags = [row["tag"] for row in lecture_stats if row["n_wrong"] or row["n_partial"]]
        kg_chains = svc["kg_weakness_chains"](db, lecture["course_id"], weak_tags)
        question_stats = [dict(row) for row in question_stats]
        course_id = lecture["course_id"]

        def runner(database, operation):
            try:
                result = svc["ai_lecture_summary"](
                    question_stats, api_url, api_key, model, max_tokens=max_tokens,
                    kg_chains=kg_chains, usage_hook=operation["usage_hook"])
            except Exception as exc:  # noqa: BLE001
                svc["finish_operation"](operation, "failed", f"生成异常：{exc}")
                log.exception("作业汇总异常 lecture=%s", hid)
                return
            ai_error = result.get("error", "") if result else ""
            if ai_error:
                error_type = result.get("error_type", "")
                hints = {
                    "truncated": "请联系管理员调大统一 AI 配置的「作业汇总」输出上限后重试",
                    "network": "请联系管理员检查统一 AI 接口地址、密钥和网络",
                }
                hint = hints.get(error_type, "请重试，或联系管理员检查统一 AI 配置")
                svc["finish_operation"](operation, "failed", f"{ai_error}。{hint}")
                return
            if not result or not result.get("overall"):
                svc["finish_operation"](operation, "failed", "AI 返回内容为空")
                return
            per_question = result.get("per_question") or {}
            lines = ["## 每题要点\n"]
            for number in sorted(per_question.keys(),
                                 key=lambda value: (0 if str(value).replace(".", "").isdigit() else 1,
                                                    str(value))):
                lines.append(f"- **第 {number} 题**：{per_question[number]}")
            lines.extend(("\n## 整体总结\n", result.get("overall", "")))
            markdown = "\n".join(lines)
            now = svc["now"]().isoformat(sep=" ", timespec="minutes")
            database.execute("UPDATE lectures SET summary_md=?,summary_at=? WHERE id=?",
                             (markdown, now, hid))
            database.commit()
            svc["finish_operation"](operation, "success")
            log.info("作业 summary 生成成功 lecture=%s", hid)

        _operation, queue_error = svc["submit_task"](
            g.user["id"], "lecture_summary", model=model, runner=runner,
            course_id=course_id, lecture_id=hid, dedup_key=f"lecture_summary|{hid}")
        if queue_error:
            if request.headers.get("Accept") == "application/json":
                return jsonify(ok=False, error=queue_error)
            flash(queue_error)
        elif request.headers.get("Accept") == "application/json":
            return jsonify(ok=True, queued=True)
        else:
            flash("作业汇总已加入后台队列，可离开当前页面。")
        return redirect(url_for("lecture_detail", hid=hid))
