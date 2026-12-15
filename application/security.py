"""Framework-level authentication and CSRF helpers with injected app policy."""
import secrets
from functools import wraps

from flask import abort, flash, g, jsonify, redirect, request, session, url_for


def csrf_token():
    """Return the session token used by forms and browser JSON requests."""
    token = session.get("_csrf")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf"] = token
    return token


def ajax_request():
    """Distinguish fetch/XHR from a browser document navigation."""
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return True
    return request.accept_mimetypes.best_match(
        ["application/json", "text/html"]) == "application/json"


def browser_document_request():
    """Recognize a top-level HTML navigation without treating fetch as a page."""
    if request.method not in ("GET", "HEAD"):
        return False
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return False
    destination = request.headers.get("Sec-Fetch-Dest")
    if destination:
        return destination == "document"
    return "text/html" in request.headers.get("Accept", "").lower()


def unauthenticated_response(expired=False):
    """Return an API 401 or a login redirect, keeping document navigation intact."""
    if expired:
        flash("登录状态已失效，请重新登录。")
    target = url_for("login")
    if request.method in ("GET", "HEAD") and request.path:
        target = url_for("login", next=request.path)
    if browser_document_request():
        return redirect(target)
    if ajax_request():
        response = jsonify(ok=False, error="登录已失效，请重新登录。")
        response.status_code = 401
        if expired:
            response.headers["X-Session-Expired"] = "1"
        return response
    return redirect(target)


def make_login_required(unauthenticated_response):
    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not g.get("user"):
                return unauthenticated_response(expired=getattr(g, "session_expired", False))
            return fn(*args, **kwargs)
        return wrapper
    return login_required


def make_role_required(unauthenticated_response):
    def role_required(*roles):
        def decorate(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                user = g.get("user")
                if not user:
                    return unauthenticated_response(expired=getattr(g, "session_expired", False))
                if user["role"] not in roles:
                    abort(403)
                return fn(*args, **kwargs)
            return wrapper
        return decorate
    return role_required


def make_csrf_protect(*, unauthenticated_response, csrf_exempt, get_db,
                      touch_auth_session, security_logger):
    """Create the request hook; app-specific auth/session services are injected."""
    def csrf_protect():
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if getattr(g, "session_expired", False):
            return unauthenticated_response(expired=True)
        if request.endpoint in csrf_exempt:
            return None
        if request.endpoint == "session_activity" and not g.get("user"):
            return unauthenticated_response(expired=True)
        expected = session.get("_csrf") or ""
        actual = request.headers.get("X-CSRF-Token") or request.form.get("_csrf") or ""
        if not expected or not actual or not secrets.compare_digest(expected, actual):
            security_logger.warning("CSRF 校验失败 method=%s path=%s ip=%s",
                                    request.method, request.path, request.remote_addr)
            if g.get("user"):
                if ajax_request():
                    response = jsonify(ok=False, error="页面已过期，请刷新页面后重试。")
                    response.status_code = 401
                    response.headers["X-Session-Expired"] = "1"
                    return response
                return redirect("/")
            return unauthenticated_response(expired=True)

        user = g.get("user")
        if user and request.endpoint != "session_activity":
            last_activity = touch_auth_session(get_db(), session.get("sid"), user["id"])
            if last_activity is None:
                session.clear()
                g.user = None
                g.session_expired = True
                return unauthenticated_response(expired=True)
            g.session_last_activity_at = last_activity
            session.modified = True
        return None
    return csrf_protect


def security_headers(response):
    """Apply common browser security headers after every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "frame-src 'self'; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response
