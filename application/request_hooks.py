"""Shared HTTP/session hooks assembled with application-specific services."""
import time

from flask import abort, current_app, flash, g, request, session, redirect, url_for

from application.security import (make_csrf_protect, security_headers,
                                  unauthenticated_response)


def register_request_hooks(registry, *, get_db, session_epoch, auth_session_activity,
                           create_auth_session, touch_auth_session, idle_timeout_default,
                           is_document_navigation, csrf_exempt, settings, package_max_bytes,
                           log, user_log, kg_log, security_log, record_student_request):
    """Register cross-cutting hooks; domain-specific access policy stays at the edge."""

    @registry.before_request
    def mark_request_start():
        g.request_started = time.perf_counter()

    @registry.after_request
    def access_log(response):
        if request.endpoint == "knowledge_graph_status":
            kg_log.debug("KG 状态轮询 path=%s status=%s ip=%s",
                         request.path, response.status_code, request.remote_addr or "-")
            return response
        if request.endpoint in ("static", "healthz", "admin_logs_tail", "assistant_chat",
                                "session_status", "session_activity"):
            return response
        started = getattr(g, "request_started", None)
        cost_ms = (time.perf_counter() - started) * 1000 if started else 0.0
        user = g.get("user")
        who = f"{user['username']}#{user['id']}" if user else "-"
        log.info("HTTP %s %s %s %.0fms user=%s ip=%s", request.method,
                 request.path, response.status_code, cost_ms, who, request.remote_addr or "-")
        if (request.method in ("POST", "PUT", "PATCH", "DELETE") and user
                and 200 <= response.status_code < 400):
            objects = ",".join(f"{key}={value}" for key, value in
                               sorted((request.view_args or {}).items())) or "-"
            user_log.info(
                "用户写操作 user=%s#%s role=%s method=%s endpoint=%s path=%s "
                "objects=%s status=%s ip=%s",
                user["username"], user["id"], user["role"], request.method,
                request.endpoint, request.path, objects, response.status_code,
                request.remote_addr or "-")
        if user and user["role"] == "student":
            record_student_request(response, cost_ms)
        if cost_ms >= 3000 and request.endpoint != "submission_grade":
            log.warning("慢请求 %s %s %.0fms", request.method, request.path, cost_ms)
        return response

    registry.after_request(security_headers)

    @registry.before_request
    def load_user():
        g.session_expired = False
        g.session_last_activity_at = None
        uid = session.get("uid")
        g.user = None
        if not uid:
            return None
        if session.get("auth_epoch", "0") != session_epoch(settings.get("DATA_DIR")):
            session.clear()
            g.session_expired = True
            return None
        g.user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if g.user is None or not g.user["active"]:
            session.clear()
            g.user = None
            g.session_expired = True
            return None

        db = get_db()
        sid = session.get("sid")
        timeout = int(current_app.config.get(
            "SESSION_IDLE_TIMEOUT_SECONDS", idle_timeout_default))
        if sid:
            last_activity = auth_session_activity(db, sid, uid, idle_timeout=timeout)
            if last_activity is None:
                session.clear()
                g.user = None
                g.session_expired = True
                return None
        else:
            sid, last_activity = create_auth_session(db, uid, idle_timeout=timeout)
            db.commit()
            session["sid"] = sid
            session.modified = True

        if is_document_navigation():
            last_activity = touch_auth_session(db, sid, uid)
            if last_activity is None:
                session.clear()
                g.user = None
                g.session_expired = True
                return None
            session.modified = True
        g.session_last_activity_at = last_activity
        return None

    @registry.before_request
    def limit_body_size():
        """Apply per-endpoint limits before CSRF can parse multipart form data."""
        if request.endpoint == "exam_workspace_import":
            cap = min(settings.get("MAX_RESTORE_MB"), package_max_bytes // (1024 * 1024))
        elif request.endpoint in ("admin_restore", "knowledge_graph_import"):
            cap = settings.get("MAX_RESTORE_MB")
        elif request.endpoint == "knowledge_graph_upload":
            cap = settings.get("KG_MAX_UPLOAD_MB")
        elif request.endpoint == "system_bank_import":
            cap = settings.get("SYSTEM_BANK_MAX_UPLOAD_MB")
        elif request.endpoint in ("student_assistant_image_solve",
                                 "student_assistant_image_solve_save"):
            # 题图单独放宽上限：超大原图交给服务端压缩，不再让学生先裁剪。
            cap = max(settings.get("MAX_UPLOAD_MB"),
                      current_app.config.get("STUDENT_IMAGE_SOLVE_MAX_UPLOAD_MB",
                                             settings.get("MAX_UPLOAD_MB")))
            if request.endpoint == "student_assistant_image_solve_save":
                # The signed temporary draft may contain a long, validated solution;
                # allow its bounded form field without increasing the upload limit.
                request.max_form_memory_size = 1024 * 1024
        elif (request.endpoint or "").startswith("anki."):
            cap = 16
            request.max_form_memory_size = cap * 1024 * 1024
            request.max_form_parts = 8000
        else:
            cap = settings.get("MAX_UPLOAD_MB")
        request.max_content_length = cap * 1024 * 1024
        if (request.content_length or 0) > cap * 1024 * 1024:
            abort(413, description=f"上传内容超过 {cap}MB 限制。")

    csrf_protect = make_csrf_protect(
        unauthenticated_response=unauthenticated_response,
        csrf_exempt=csrf_exempt,
        get_db=get_db,
        touch_auth_session=touch_auth_session,
        security_logger=security_log)

    registry.before_request(csrf_protect)

    @registry.before_request
    def require_password_change():
        user = g.get("user")
        if not user or not user["must_change_password"]:
            return None
        if request.endpoint in {"change_password", "logout", "static", "login", "healthz"}:
            return None
        flash("当前账号使用一次性临时密码，请先设置新密码后再继续。")
        return redirect(url_for("change_password"))

    return {"limit_body_size": limit_body_size}
