# -*- coding: utf-8 -*-
"""AI 设置与用量路由。

管理员统一 AI 配置/连接测试、教师本人用量与管理员全局用量集中在这里。
教师连接配置入口已移除，旧密钥仅保留在数据库中，不参与当前连接选择。
依赖由 app.py 在 register() 时注入，避免与 app.py 形成循环导入。

app.py 注入的依赖是惰性包装，调用时才去取模块全局，因此测试中
patch app.get_setting / app._probe_ai_config 依旧会作用到这些路由。
"""

import json
import os
import tempfile
from datetime import date, datetime, timedelta

from flask import (Response, abort, flash, g, redirect, render_template, request,
                   send_file, stream_with_context, url_for)

from ai_config import (BINDING_SETTING_KEYS, KEY_SLOTS, MAX_TOKENS_SETTINGS,
                       binding_key_id, delete_key, get_key, get_system_setting,
                       list_keys, resolve_ocr, resolve_review, save_bindings,
                       save_key, save_system_setting)
from utilities import ai_debug
from utilities.time_utils import beijing_wall_now

_REQUIRED = (
    "role_required", "get_db", "get_setting", "now_text", "beijing_iso",
    "probe_ai_config", "ai_dashboard_data", "env_ai_settings",
    "ai_operation_label", "ai_status_label",
)


def register(registry, deps):
    """把 AI 相关路由登记到 registry（endpoint 仍取视图函数名）。"""
    missing = [name for name in _REQUIRED if name not in deps]
    if missing:
        raise RuntimeError(f"ai_routes 缺少依赖：{', '.join(missing)}")

    role_required = deps["role_required"]
    get_db = deps["get_db"]
    get_setting = deps["get_setting"]
    now_text = deps["now_text"]
    beijing_iso = deps["beijing_iso"]
    probe_ai_config = deps["probe_ai_config"]
    ai_dashboard_data = deps["ai_dashboard_data"]
    env_ai_settings = deps["env_ai_settings"]
    ai_operation_label = deps["ai_operation_label"]
    ai_status_label = deps["ai_status_label"]

    @registry.route("/admin/ai-settings", methods=["GET", "POST"])
    @role_required("admin")
    def admin_ai_settings():
        """密钥库 + 场景绑定：配置密钥与把密钥用于某场景分开维护。"""
        db = get_db()
        env_managed = bool(env_ai_settings.get("ai_api_key"))
        if request.method == "POST":
            action = request.form.get("action", "save_settings")
            if action == "save_key":
                raw_key_id = (request.form.get("key_id") or "").strip()
                try:
                    save_key(db, key_id=int(raw_key_id) if raw_key_id else None,
                             name=request.form.get("key_name"),
                             api_url=request.form.get("key_api_url"),
                             api_key=request.form.get("key_api_key"),
                             model=request.form.get("key_model"))
                except (TypeError, ValueError) as exc:
                    db.rollback()
                    flash(str(exc) or "密钥保存失败，请检查填写内容。")
                    return redirect(url_for("admin_ai_settings"))
                db.commit()
                flash("已保存密钥；到「场景绑定」中选择它才会生效。")
                return redirect(url_for("admin_ai_settings"))
            if action == "delete_key":
                try:
                    key_id = int(request.form.get("key_id") or "")
                except (TypeError, ValueError):
                    abort(400)
                delete_key(db, key_id)
                db.commit()
                flash("已删除密钥；引用它的场景绑定已清空。")
                return redirect(url_for("admin_ai_settings"))
            if action != "save_settings":
                abort(400)
            try:
                save_bindings(db, {slot: request.form.get(BINDING_SETTING_KEYS[slot])
                                   for slot in KEY_SLOTS
                                   if BINDING_SETTING_KEYS[slot] in request.form},
                              updated_by=g.user["id"])
            except ValueError as exc:
                db.rollback()
                flash(str(exc))
                return redirect(url_for("admin_ai_settings"))
            try:
                for key, item in MAX_TOKENS_SETTINGS.items():
                    if key not in request.form:
                        continue
                    value = int(request.form.get(key) or item["default"])
                    if not 1 <= value <= 262144:
                        raise ValueError()
                    save_system_setting(db, key, str(value), updated_by=g.user["id"])
                attempts = int(request.form.get("ai_auto_grade_attempts") or 3)
                if not 1 <= attempts <= 100:
                    raise ValueError()
            except ValueError:
                db.rollback()
                flash("输出上限须为 1–262144 的整数，自动批阅次数须为 1–100。")
                return redirect(url_for("admin_ai_settings"))
            for key, value in (("ai_auto_grade_attempts", str(attempts)),
                               ("ai_demo", "1" if request.form.get("ai_demo") else ""),
                               ("ai_offpeak_only", "1" if request.form.get("ai_offpeak_only") else "")):
                save_system_setting(db, key, value, updated_by=g.user["id"])
            db.commit()
            flash("已保存场景绑定与运行开关；密钥本身未修改。")
            return redirect(url_for("admin_ai_settings"))

        bindings = {slot: binding_key_id(db, slot) or "" for slot in KEY_SLOTS}
        edit_id = (request.args.get("edit") or "").strip()
        return render_template(
            "admin_ai_settings.html",
            keys=list_keys(db),
            editing=get_key(db, int(edit_id)) if edit_id.isdigit() else None,
            bindings=bindings,
            env_managed=env_managed,
            main_configured=bool(env_managed or bindings["main"]
                                 or get_system_setting(db, "ai_api_key")),
            ocr_env_managed=bool(os.environ.get("OCR_AI_API_KEY")),
            review_env_managed=bool(os.environ.get("REVIEW_AI_API_KEY")),
            ocr_configured=bool(resolve_ocr(db)),
            review_configured=bool(resolve_review(db)),
            ai_demo=get_system_setting(db, "ai_demo") == "1",
            ai_offpeak_only=get_system_setting(db, "ai_offpeak_only") == "1",
            auto_grade_attempts=get_system_setting(db, "ai_auto_grade_attempts", "3"),
            max_tokens_settings=MAX_TOKENS_SETTINGS,
            max_tokens={key: get_system_setting(db, key, str(item["default"]))
                        for key, item in MAX_TOKENS_SETTINGS.items()},
        )

    @registry.route("/admin/ai-settings/test", methods=["POST"])
    @role_required("admin")
    def admin_ai_settings_test():
        """按密钥 id 测试库中某一套连接；不带 id 时测试当前通用连接。"""
        db = get_db()
        raw_key_id = (request.form.get("key_id") or "").strip()
        if raw_key_id:
            try:
                key_id = int(raw_key_id)
            except (TypeError, ValueError):
                abort(400)
            row = get_key(db, key_id)
            if row is None:
                flash("测试失败：所选密钥不存在，请刷新页面。")
                return redirect(url_for("admin_ai_settings"))
            flash(probe_ai_config(row["api_url"], row["api_key"], row["model"]))
            return redirect(url_for("admin_ai_settings"))
        flash(probe_ai_config(get_setting(g.user["id"], "ai_api_url"),
                              get_setting(g.user["id"], "ai_api_key"),
                              get_setting(g.user["id"], "ai_model")))
        return redirect(url_for("admin_ai_settings"))

    # ---------- 管理员：AI 用量 ----------
    @registry.route("/admin/ai-usage")
    @role_required("admin")
    def admin_ai_usage():
        period = request.args.get("period", "30")
        period_labels = {"1": "今天", "7": "近 7 天", "30": "近 30 天",
                         "90": "近 90 天", "all": "全部时间"}
        if period not in period_labels:
            period = "30"

        def optional_id(name):
            try:
                value = int(request.args.get(name, ""))
                return value if value > 0 else ""
            except (TypeError, ValueError):
                return ""

        operation_type = request.args.get("operation_type", "")
        if operation_type not in ai_operation_label:
            operation_type = ""
        status = request.args.get("status", "")
        if status not in ai_status_label:
            status = ""
        dimension_labels = {"operation_type": "使用场景", "teacher": "用户",
                            "course": "课程", "model": "模型"}
        dimension = request.args.get("dimension", "operation_type")
        if dimension not in dimension_labels:
            dimension = "operation_type"
        filters = {
            "period": period,
            "teacher_id": optional_id("teacher_id"),
            "course_id": optional_id("course_id"),
            "operation_type": operation_type,
            "model": request.args.get("model", "").strip()[:200],
            "status": status,
            "q": request.args.get("q", "").strip()[:200],
            "dimension": dimension,
        }
        period_links = {value: url_for("admin_ai_usage", **{**filters, "period": value})
                        for value in period_labels}
        dimension_links = {value: url_for("admin_ai_usage", **{**filters, "dimension": value})
                           for value in dimension_labels}
        return render_template("admin_ai_usage.html", filters=filters,
                               period_labels=period_labels, period_links=period_links,
                               dimension_labels=dimension_labels,
                               dimension_links=dimension_links,
                               **ai_dashboard_data(filters))

    @registry.route("/admin/ai-usage/clear-stuck", methods=["POST"])
    @role_required("admin")
    def admin_clear_stuck_tasks():
        """清空卡住的 AI 任务队列（将 queued/running 状态的任务标记为失败）。"""
        db = get_db()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result = db.execute(
            "UPDATE ai_operations SET status='failed', finished_at=?, "
            "error='管理员手动取消：任务卡住或超时' "
            "WHERE status IN ('queued', 'running')", (now,))
        count = result.rowcount
        # 同时重置关联考试的解析状态
        db.execute(
            "UPDATE exams SET parse_status='failed', parse_error='任务被管理员取消' "
            "WHERE parse_status IN ('queued', 'running')")
        db.commit()
        flash(f"已清空 {count} 个卡住的任务", "success" if count else "info")
        return redirect(url_for("admin_ai_usage"))

    @registry.route("/ai-usage/clear-my-stuck", methods=["POST"])
    @role_required("teacher")
    def teacher_clear_stuck_tasks():
        """教师清空自己卡住的 AI 任务队列。"""
        db = get_db()
        teacher_id = g.user["id"]
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result = db.execute(
            "UPDATE ai_operations SET status='failed', finished_at=?, "
            "error='用户手动取消：任务卡住或超时' "
            "WHERE teacher_id=? AND status IN ('queued', 'running')", (now, teacher_id))
        count = result.rowcount
        # 同时重置关联考试的解析状态
        db.execute("""
            UPDATE exams SET parse_status='failed', parse_error='任务被用户取消' 
            WHERE parse_status IN ('queued', 'running')
            AND course_id IN (SELECT course_id FROM course_teachers WHERE teacher_id=?)
        """, (teacher_id,))
        db.commit()
        flash(f"已清空 {count} 个卡住的任务", "success" if count else "info")
        return redirect(url_for("teacher_ai_usage"))

    @registry.route("/ai-usage")
    @role_required("teacher")
    def teacher_ai_usage():
        """教师查看自己的模型请求与逐请求用量明细。"""
        db = get_db()
        teacher_id = g.user["id"]
        period_labels = {
            "all": "全部时间", "3": "最近 3 天", "7": "最近 7 天",
            "30": "最近 30 天", "custom": "指定时间段",
        }
        period = request.args.get("period", "all")
        if period not in period_labels:
            period = "all"

        scenes = [{"value": row["operation_type"],
                   "label": ai_operation_label.get(row["operation_type"], row["operation_type"])}
                  for row in db.execute(
                      "SELECT DISTINCT operation_type FROM ai_operations "
                       "WHERE teacher_id=? AND operation_type<>'exam_grading' ORDER BY operation_type", (teacher_id,))]
        scene = request.args.get("scene", "")
        if scene not in {item["value"] for item in scenes}:
            scene = ""

        courses = [dict(row) for row in db.execute(
            "SELECT DISTINCT c.id,c.name FROM courses c JOIN course_teachers ct "
            "ON ct.course_id=c.id WHERE ct.teacher_id=? ORDER BY c.name COLLATE NOCASE",
            (teacher_id,))]
        course_ids = {row["id"] for row in courses}
        try:
            course_id = int(request.args.get("course_id", ""))
            if course_id not in course_ids:
                course_id = ""
        except (TypeError, ValueError):
            course_id = ""

        start_value = request.args.get("start_date", "").strip()[:10]
        end_value = request.args.get("end_date", "").strip()[:10]
        start_date = end_date = None
        filter_error = ""
        try:
            start_date = date.fromisoformat(start_value) if start_value else None
            end_date = date.fromisoformat(end_value) if end_value else None
        except ValueError:
            filter_error = "日期格式无效，请重新选择。"
        if not filter_error and start_date and end_date and start_date > end_date:
            filter_error = "开始日期不能晚于结束日期。"
        if (not filter_error and period == "custom"
                and not start_date and not end_date):
            filter_error = "指定时间段请至少选择开始日期或结束日期。"

        where = ["o.teacher_id=?", "o.operation_type<>'exam_grading'"]
        params = [teacher_id]
        if scene:
            where.append("o.operation_type=?")
            params.append(scene)
        if course_id:
            where.append("o.course_id=?")
            params.append(course_id)
        if period in ("3", "7", "30"):
            since = beijing_wall_now().date() - timedelta(days=int(period) - 1)
            where.append("o.started_at>=?")
            params.append(datetime.combine(since, datetime.min.time()).isoformat(
                sep=" ", timespec="seconds"))
        elif period == "custom" and not filter_error:
            if start_date:
                where.append("o.started_at>=?")
                params.append(datetime.combine(start_date, datetime.min.time()).isoformat(
                    sep=" ", timespec="seconds"))
            if end_date:
                after_end = end_date + timedelta(days=1)
                where.append("o.started_at<?")
                params.append(datetime.combine(after_end, datetime.min.time()).isoformat(
                    sep=" ", timespec="seconds"))
        where_sql = " AND ".join(where)

        summary = db.execute("""
            SELECT COUNT(e.id) AS request_count,
              COUNT(DISTINCT CASE WHEN e.id IS NOT NULL THEN o.id END) AS request_operation_count,
              SUM(e.prompt_tokens) AS prompt_tokens,
              SUM(e.completion_tokens) AS completion_tokens,
              SUM(e.total_tokens) AS total_tokens,
              SUM(e.cached_tokens) AS cached_tokens,
              SUM(e.reasoning_tokens) AS reasoning_tokens,
              SUM(e.estimated_cost) AS estimated_cost
            FROM ai_operations o
            LEFT JOIN ai_usage_events e ON e.operation_id=o.id
            WHERE """ + where_sql, params).fetchone()
        operations = db.execute(
            "SELECT COUNT(*) FROM ai_operations o WHERE " + where_sql, params).fetchone()[0]
        page_size = 100
        request_operation_count = summary["request_operation_count"] or 0
        pages = max(1, (request_operation_count + page_size - 1) // page_size)
        page = request.args.get("page", 1, type=int) or 1
        page = max(1, min(page, pages))
        operation_rows = db.execute("""
            SELECT o.id AS operation_id,o.operation_type,o.status AS operation_status,
              o.started_at,o.finished_at,o.error AS operation_error,
              c.name AS course_name,l.title AS lecture_title,u.display_name AS student_name,
              MAX(e.created_at) AS latest_request_at,COUNT(e.id) AS request_count,
              SUM(CASE WHEN e.status='success' THEN 1 ELSE 0 END) AS success_count,
              SUM(CASE WHEN e.status='error' THEN 1 ELSE 0 END) AS error_count,
              CASE WHEN COUNT(e.total_tokens)>0 THEN SUM(e.total_tokens) END AS total_tokens,
              CASE WHEN COUNT(e.prompt_tokens)>0 THEN SUM(e.prompt_tokens) END AS prompt_tokens,
              CASE WHEN COUNT(e.completion_tokens)>0 THEN SUM(e.completion_tokens) END AS completion_tokens,
              CASE WHEN COUNT(e.latency_ms)>0 THEN SUM(e.latency_ms) END AS latency_ms,
              CASE WHEN COUNT(e.estimated_cost)>0 THEN SUM(e.estimated_cost) END AS estimated_cost
            FROM ai_usage_events e
            JOIN ai_operations o ON o.id=e.operation_id
            LEFT JOIN courses c ON c.id=o.course_id
            LEFT JOIN submissions s ON s.id=o.submission_id
            LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id,s.lecture_id)
            LEFT JOIN users u ON u.id=s.student_id
            WHERE """ + where_sql + """
            GROUP BY o.id ORDER BY MAX(e.id) DESC LIMIT ? OFFSET ?""",
            (*params, page_size, (page - 1) * page_size)).fetchall()
        request_groups = [dict(row) for row in operation_rows]
        if request_groups:
            operation_ids = [row["operation_id"] for row in request_groups]
            placeholders = ",".join("?" for _ in operation_ids)
            events = db.execute("""
                SELECT e.id,e.operation_id,e.chunk_id,e.attempt,e.provider_request_id,
                  COALESCE(NULLIF(e.model,''),NULLIF(o.model,''),'未指定模型') AS model,
                  e.prompt_tokens,e.completion_tokens,e.total_tokens,e.cached_tokens,
                  e.reasoning_tokens,e.latency_ms,e.estimated_cost,e.finish_reason,
                  e.pricing_json,e.usage_json,e.status AS event_status,e.error AS event_error,
                  e.debug_error,(e.request_path<>'' OR e.response_path<>'') AS has_payload,
                  e.created_at,o.operation_type,o.status AS operation_status,
                  o.started_at,o.finished_at,o.error AS operation_error,c.name AS course_name,
                  l.title AS lecture_title,u.display_name AS student_name
                FROM ai_usage_events e
                JOIN ai_operations o ON o.id=e.operation_id
                LEFT JOIN courses c ON c.id=o.course_id
                LEFT JOIN submissions s ON s.id=o.submission_id
                LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id,s.lecture_id)
                LEFT JOIN users u ON u.id=s.student_id
                WHERE e.operation_id IN (""" + placeholders + ") ORDER BY e.id DESC",
                operation_ids).fetchall()
            requests_by_operation = {operation_id: [] for operation_id in operation_ids}
            for event in events:
                requests_by_operation[event["operation_id"]].append(dict(event))
            for group in request_groups:
                group["requests"] = requests_by_operation[group["operation_id"]]
                group["models"] = list(dict.fromkeys(
                    row["model"] for row in group["requests"]))

        filters = {
            "period": period, "scene": scene, "course_id": course_id,
            "start_date": start_value, "end_date": end_value,
        }
        page_links = {
            "previous": (url_for("teacher_ai_usage", **filters, page=page - 1)
                         if page > 1 else ""),
            "next": (url_for("teacher_ai_usage", **filters, page=page + 1)
                     if page < pages else ""),
        }
        return render_template("teacher_ai_usage.html", summary=summary,
                               operations=operations,
                               request_groups=request_groups,
                               request_operation_count=request_operation_count,
                               page=page, pages=pages, page_size=page_size,
                               filters=filters, period_labels=period_labels,
                               scenes=scenes, courses=courses,
                               filter_error=filter_error, page_links=page_links,
                               ai_operation_label=ai_operation_label,
                               ai_status_label=ai_status_label)

    @registry.route("/ai-usage/chart-data")
    @role_required("teacher")
    def teacher_ai_usage_chart_data():
        """返回 AI 用量图表数据：每日 Token 消耗和场景分布。"""
        from flask import jsonify
        db = get_db()
        teacher_id = g.user["id"]
        
        period = request.args.get("period", "7")
        scene = request.args.get("scene", "")
        course_id = request.args.get("course_id", "")
        start_value = request.args.get("start_date", "").strip()[:10]
        end_value = request.args.get("end_date", "").strip()[:10]
        
        # 构建基础筛选条件
        where = ["o.teacher_id=?"]
        params = [teacher_id]
        
        if scene:
            where.append("o.operation_type=?")
            params.append(scene)
        if course_id:
            try:
                where.append("o.course_id=?")
                params.append(int(course_id))
            except (TypeError, ValueError):
                pass
        
        # 时间范围
        if period in ("3", "7", "30"):
            days = int(period)
            since = beijing_wall_now().date() - timedelta(days=days - 1)
            where.append("o.started_at>=?")
            params.append(datetime.combine(since, datetime.min.time()).isoformat(sep=" ", timespec="seconds"))
        elif period == "custom":
            try:
                if start_value:
                    start_date = date.fromisoformat(start_value)
                    where.append("o.started_at>=?")
                    params.append(datetime.combine(start_date, datetime.min.time()).isoformat(sep=" ", timespec="seconds"))
                if end_value:
                    end_date = date.fromisoformat(end_value)
                    after_end = end_date + timedelta(days=1)
                    where.append("o.started_at<?")
                    params.append(datetime.combine(after_end, datetime.min.time()).isoformat(sep=" ", timespec="seconds"))
            except ValueError:
                pass
        
        where_sql = " AND ".join(where)
        
        # 每日汇总
        daily_data = db.execute("""
            SELECT DATE(o.started_at) AS day,
                   SUM(e.prompt_tokens) AS prompt_tokens,
                   SUM(e.completion_tokens) AS completion_tokens,
                   SUM(e.total_tokens) AS total_tokens,
                   SUM(e.cached_tokens) AS cached_tokens,
                   SUM(e.reasoning_tokens) AS reasoning_tokens,
                   SUM(e.estimated_cost) AS estimated_cost,
                   COUNT(e.id) AS request_count
            FROM ai_operations o
            LEFT JOIN ai_usage_events e ON e.operation_id=o.id
            WHERE """ + where_sql + """
            GROUP BY DATE(o.started_at)
            ORDER BY day
        """, params).fetchall()
        
        # 场景分布
        scene_data = db.execute("""
            SELECT o.operation_type,
                   SUM(e.prompt_tokens) AS prompt_tokens,
                   SUM(e.completion_tokens) AS completion_tokens,
                   SUM(e.total_tokens) AS total_tokens,
                   SUM(e.cached_tokens) AS cached_tokens,
                   SUM(e.reasoning_tokens) AS reasoning_tokens,
                   SUM(e.estimated_cost) AS estimated_cost,
                   COUNT(e.id) AS request_count
            FROM ai_operations o
            LEFT JOIN ai_usage_events e ON e.operation_id=o.id
            WHERE """ + where_sql + """
            GROUP BY o.operation_type
            ORDER BY total_tokens DESC
        """, params).fetchall()
        
        # 单日场景分布（如果指定了日期）
        selected_date = request.args.get("selected_date", "")
        daily_scene_data = []
        if selected_date:
            daily_params = list(params)
            daily_where = where.copy()
            daily_where.append("DATE(o.started_at)=?")
            daily_params.append(selected_date)
            daily_where_sql = " AND ".join(daily_where)
            
            daily_scene_data = db.execute("""
                SELECT o.operation_type,
                       SUM(e.prompt_tokens) AS prompt_tokens,
                       SUM(e.completion_tokens) AS completion_tokens,
                       SUM(e.total_tokens) AS total_tokens,
                       SUM(e.cached_tokens) AS cached_tokens,
                       SUM(e.reasoning_tokens) AS reasoning_tokens,
                       SUM(e.estimated_cost) AS estimated_cost,
                       COUNT(e.id) AS request_count
                FROM ai_operations o
                LEFT JOIN ai_usage_events e ON e.operation_id=o.id
                WHERE """ + daily_where_sql + """
                GROUP BY o.operation_type
                ORDER BY total_tokens DESC
            """, daily_params).fetchall()
        
        # 区间内没有请求的日期补 0，图表不能跳日
        day_totals = {row["day"]: row for row in daily_data if row["day"]}
        observed = sorted(day_totals)
        today = beijing_wall_now().date()
        try:
            range_start = date.fromisoformat(start_value) if start_value else None
            range_end = date.fromisoformat(end_value) if end_value else None
        except ValueError:
            range_start = range_end = None
        if period in ("3", "7", "30"):
            range_start = today - timedelta(days=int(period) - 1)
            range_end = today
        elif period == "custom":
            range_start = range_start or (
                date.fromisoformat(observed[0]) if observed else None)
            range_end = range_end or today
        else:
            range_start = date.fromisoformat(observed[0]) if observed else None
            range_end = today

        daily_payload = []
        cursor = range_start
        while cursor and range_end and cursor <= range_end:
            key = cursor.isoformat()
            row = day_totals.get(key)
            daily_payload.append({
                "day": key,
                "prompt_tokens": (row["prompt_tokens"] or 0) if row else 0,
                "completion_tokens": (row["completion_tokens"] or 0) if row else 0,
                "total_tokens": (row["total_tokens"] or 0) if row else 0,
                "cached_tokens": (row["cached_tokens"] or 0) if row else 0,
                "reasoning_tokens": (row["reasoning_tokens"] or 0) if row else 0,
                "estimated_cost": (row["estimated_cost"] or 0) if row else 0,
                "request_count": (row["request_count"] or 0) if row else 0,
            })
            cursor += timedelta(days=1)

        return jsonify({
            "daily": daily_payload,
            "scenes": [
                {
                    "operation_type": row["operation_type"],
                    "label": ai_operation_label.get(row["operation_type"], row["operation_type"]),
                    "prompt_tokens": row["prompt_tokens"] or 0,
                    "completion_tokens": row["completion_tokens"] or 0,
                    "total_tokens": row["total_tokens"] or 0,
                    "cached_tokens": row["cached_tokens"] or 0,
                    "reasoning_tokens": row["reasoning_tokens"] or 0,
                    "estimated_cost": row["estimated_cost"] or 0,
                    "request_count": row["request_count"] or 0,
                }
                for row in scene_data
            ],
            "daily_scenes": [
                {
                    "operation_type": row["operation_type"],
                    "label": ai_operation_label.get(row["operation_type"], row["operation_type"]),
                    "prompt_tokens": row["prompt_tokens"] or 0,
                    "completion_tokens": row["completion_tokens"] or 0,
                    "total_tokens": row["total_tokens"] or 0,
                    "cached_tokens": row["cached_tokens"] or 0,
                    "reasoning_tokens": row["reasoning_tokens"] or 0,
                    "estimated_cost": row["estimated_cost"] or 0,
                    "request_count": row["request_count"] or 0,
                }
                for row in daily_scene_data
            ] if selected_date else None,
            "selected_date": selected_date or None,
        })

    # ---------- 老师：AI 操作调试日志 ----------
    def owned_debug_operation(operation_id):
        row = get_db().execute("""
            SELECT o.*,c.name AS course_name,l.title AS lecture_title,
              u.display_name AS student_name
            FROM ai_operations o
            LEFT JOIN courses c ON c.id=o.course_id
            LEFT JOIN submissions s ON s.id=o.submission_id
            LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id,s.lecture_id)
            LEFT JOIN users u ON u.id=s.student_id
            WHERE o.id=? AND o.teacher_id=? AND o.operation_type<>'exam_grading'
        """, (operation_id, g.user["id"])).fetchone()
        if row is None:
            abort(404)
        return row

    def debug_events(operation_id):
        return get_db().execute(
            "SELECT * FROM ai_usage_events WHERE operation_id=? "
            "ORDER BY COALESCE(call_index,id),attempt,id", (operation_id,)).fetchall()

    @registry.route("/ai-usage/operations/<oid:operation_id>/debug")
    @role_required("teacher")
    def teacher_ai_operation_debug(operation_id):
        """新窗口查看一次操作的全部已保存请求、响应和最终业务结果。"""
        operation = owned_debug_operation(operation_id)
        events = debug_events(operation_id)
        result_pretty = ""
        if operation["result_json"]:
            try:
                result_pretty = json.dumps(json.loads(operation["result_json"]),
                                           ensure_ascii=False, indent=2)
            except (TypeError, ValueError):
                result_pretty = operation["result_json"]
        return render_template(
            "teacher_ai_debug.html", operation=operation, events=events,
            result_pretty=result_pretty,
            ai_operation_label=ai_operation_label, ai_status_label=ai_status_label)

    @registry.route("/ai-usage/events/<oid:event_id>/raw/<kind>")
    @role_required("teacher")
    def teacher_ai_event_raw(event_id, kind):
        """原文预览限 256 KiB；download=1 时流式下载完整安全副本。"""
        if kind not in ("request", "response"):
            abort(404)
        event = get_db().execute("""
            SELECT e.* FROM ai_usage_events e
            JOIN ai_operations o ON o.id=e.operation_id
            WHERE e.id=? AND o.teacher_id=?
        """, (event_id, g.user["id"])).fetchone()
        if event is None or not event[f"{kind}_path"]:
            abort(404)
        operation_id = event["operation_id"]
        relative_path = event[f"{kind}_path"]
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        try:
            if request.args.get("download") == "1":
                ai_debug.resolve_payload(operation_id, relative_path)
                extension = ".json" if relative_path.endswith(".json.gz") else ".bin"
                filename = f"ai_event_{event_id}_{kind}{extension}"
                headers["Content-Disposition"] = f'attachment; filename="{filename}"'
                return Response(
                    stream_with_context(ai_debug.iter_payload(operation_id, relative_path)),
                    content_type="application/octet-stream", headers=headers,
                    direct_passthrough=True)
            data, truncated = ai_debug.read_preview(operation_id, relative_path)
        except (OSError, FileNotFoundError):
            abort(404)
        text = data.decode("utf-8", "replace")
        if truncated:
            text += "\n\n[预览已截断；请下载此原文或完整 ZIP 查看剩余内容。]"
        return Response(text, content_type="text/plain; charset=utf-8", headers=headers)

    @registry.route("/ai-usage/operations/<oid:operation_id>/debug.zip")
    @role_required("teacher")
    def teacher_ai_operation_debug_zip(operation_id):
        """流式生成完整 ZIP，不把 base64 等大载荷塞入数据库或详情 HTML。"""
        operation = owned_debug_operation(operation_id)
        events = debug_events(operation_id)
        operation_data = dict(operation)
        for field in ("started_at", "finished_at"):
            if operation_data.get(field):
                operation_data[field] = beijing_iso(operation_data[field], "legacy")
        if operation_data.get("result_json"):
            try:
                operation_data["result"] = json.loads(operation_data["result_json"])
            except (TypeError, ValueError):
                pass
        event_data = []
        for row in events:
            item = dict(row)
            if item.get("created_at"):
                item["created_at"] = beijing_iso(item["created_at"], "UTC")
            for source, target in (("usage_json", "usage"),
                                   ("pricing_json", "pricing"),
                                   ("debug_json", "debug")):
                if not item.get(source):
                    continue
                try:
                    item[target] = json.loads(item[source])
                except (TypeError, ValueError):
                    pass
            event_data.append(item)
        debug_failed = bool(operation["debug_error"] or any(
            row["debug_error"] for row in events))
        manifest = {
            "format": "gradelogy-ai-debug-v1",
            "generated_at": now_text(),
            "timezone": "Asia/Shanghai",
            "operation_id": operation_id,
            "event_count": len(events),
            "complete": not debug_failed,
            "missing_files": [],
            "notes": [
                "导出包中的操作、请求和事件时间均为北京时间（UTC+08:00）。",
                "请求和响应为安全副本：仅将配置 API Key 的精确出现替换为 [REDACTED]。",
                "非流式请求不存在可伪造的逐 token 中间状态；每轮完整响应均保存在对应事件中。",
                "历史操作可能没有原始载荷；网络失败时没有服务商响应正文属于正常情况。",
                "日志包含真实提示词、学生作答与图片 base64，仅应发给可信开发人员。",
            ],
        }
        if debug_failed:
            manifest["notes"].append("部分调试载荷写入失败，详见 operation/event 的 debug_error。")
        bundle = tempfile.TemporaryFile()
        try:
            ai_debug.export_package(bundle, manifest, operation_data, event_data)
            bundle.seek(0)
        except Exception:
            bundle.close()
            raise
        response = send_file(
            bundle, mimetype="application/zip", as_attachment=True,
            download_name=f"ai_operation_{operation_id}_debug.zip", max_age=0)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.call_on_close(bundle.close)
        return response
