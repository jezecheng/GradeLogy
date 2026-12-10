# -*- coding: utf-8 -*-
"""教学管理平台
结构：课程 → 作业（作业 + AI 批阅）/ 考试（只录分数）
角色：admin（用户管理）/ teacher（课程、作业、考试、批改、AI 设置）/ student（提交与查看批改）
"""
import difflib
import fcntl
import hashlib
import io
import json
import logging
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import fcntl  # 仅类 Unix 可用，用于保证自动备份只在一个进程里跑
except ImportError:  # pragma: no cover
    fcntl = None

from flask import (Flask, Request as FlaskRequest, Response, abort, current_app, flash, g, has_app_context, has_request_context, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session, url_for)
from itsdangerous import BadSignature, URLSafeSerializer
from markupsafe import Markup
from werkzeug.routing import BaseConverter, ValidationError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename as _secure_filename
from werkzeug.local import LocalProxy

import ai_routes
import system_bank_routes
import anki_routes
import student_bank_routes
import student_school_routes
import practice_routes
import config as cfg
import db as database
from ai_config import AI_SETTING_KEYS, ENV_AI_SETTINGS, MAX_TOKENS_SETTINGS, get_ai_setting
from ai_usage import (AI_OPERATION_LABEL, AI_STATUS_LABEL, _ai_dashboard_data,
                      _ai_operation_history, _ai_usage_text, _compact_number,
                      _finish_ai_operation, _log_ai_progress, _record_eta_history,
                      _estimate_eta, _now_in_peak, _start_ai_operation)
from db import DB_PATH, close_db, get_db
from utilities import student_bank as student_bank_service
from grading_service import GradingQueue, latest_operation, tag_scope_signature
from model_catalog import (EST_TOKENS_INPUT, EST_TOKENS_OUTPUT, MODEL_CATALOG,
                           _now_text, build_model_rows, fetch_available_models,
                           fetch_tokenhub_prices, model_entry_for_url, parse_tokenhub_prices,
                           start_model_sync, tokenhub_suitable_model_ids, normalize_ai_attribution)
from model_catalog import sync_models_for_teacher as _sync_models_for_teacher
from utilities import ai_marks
from utilities import anki as anki_utils
from utilities import anki_dedup
from utilities import assistant, course_export, deletion, llm, logview, roster, storage
from utilities import activity_log
from utilities import ai_task_queue
from utilities.ai_task_runtime import AI_EXECUTION_LOCK
from utilities import knowledge_graph as kg_utils
from utilities import kg_text
from utilities import exam_workspace
from utilities import flashcards as flashcard_utils
from utilities import card_decks
from utilities import article_search
from utilities import card_suggestions
from utilities.card_library_migration import MIGRATION_NAME as PUBLIC_ANKI_MIGRATION_NAME
from utilities import paper_generator as paper_generator_utils
from utilities import prompts_paper
from utilities import kg_transfer
from utilities import kg_archive
from utilities import kg_dedup as kg_dedup_utils
from utilities import kg_relevance as kg_relevance_utils
from utilities import kg_seed
from utilities import tags as tag_utils
from utilities.time_utils import BEIJING_TZ, beijing_wall_now, now_beijing
from utilities.teacher_views import workload
from utilities.report import active_weak_points, build_report_md, render_markdown
from utilities.sessions import (
    IDLE_TIMEOUT_SECONDS, auth_session_activity, create_auth_session,
    revoke_auth_session, revoke_sessions, session_epoch, touch_auth_session)
from utilities.uploads import (_student_files, _validate_upload, _safe_upload_name, allowed_file, file_list,
                               save_upload, can_read_file, save_correction_image,
                               save_student_manual_upload)
from utilities.pdfgrade import (DEFAULT_GRADE_PROMPT, DEFAULT_REPORT_PROMPT,
                                DEFAULT_TAG_HORIZONTAL_PROMPT,
                                DEFAULT_TAG_VERTICAL_PROMPT, LECTURE_SUMMARY_PROMPT,
                                QUICK_NOTE_PROMPT, SCOPE_PROMPT, TAG_PROMPT,
                                ai_horizontal_analysis, ai_lecture_summary,
                                ai_quick_note, ai_report_comment, ai_vertical_analysis,
                                analyze_answer_pdf, analyze_question_tags,
                                grade_pdf_submission, pdf_page_count,
                                render_page_jpeg)

BASE_DIR = cfg.BASE_DIR
UPLOAD_DIR = cfg.get("STORAGE_DIR")
BACKUP_DIR = cfg.get("BACKUP_DIR")
BACKUP_RE = re.compile(r"gradelogy_\d{8}_\d{6}\.zip")
# 课程备份包：course_<课程ID>_<生成时间>[_序号].zip，保留 24 小时
COURSE_EXPORT_RE = re.compile(r"course_(\d+)_(\d{8}_\d{6})(?:_(\d+))?\.zip")
COURSE_EXPORT_KEEP_HOURS = 24

# macOS 自带 Python 往往没有 CA 证书链，用 certifi 兜底，避免 HTTPS 调用 AI 时报 SSL 错误
try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
except ImportError:
    pass

ROLE_LABEL = {"admin": "管理员", "teacher": "老师", "student": "学生"}
DISPLAY_TIMEZONE_OPTIONS = ("Asia/Shanghai",)

DEFAULT_PASSWORDS = ("admin123", "123456")


# ---------- 闲时批阅：TokenHub 高峰时段价格翻倍 ----------
# 高峰定义（参考腾讯云公开价目说明）：工作日 9:00-12:00, 14:00-18:00
# 闲时窗口：非高峰（包括所有夜间、早高峰前、午间午休、以及周六周日全天）
# 如果当前不在闲时且老师开启了「仅闲时批阅」，则拦截 AI 调用
def _offpeak_block_if_enabled(teacher_id):
    """如果老师开启了「仅闲时批阅」且当前是高峰，返回提示文案；否则返回 None。"""
    if get_setting(teacher_id, "ai_offpeak_only") != "1":
        return None
    peak, end_hint = _now_in_peak()
    if not peak:
        return None
    return (f"当前是腾讯云 TokenHub 高峰时段（价格约翻倍），"
            f"已开启「仅闲时批阅」。建议 {end_hint} 之后再调用 AI。")

def load_secret_key():
    """密钥持久化，避免每次重启把所有人都登出（容器里通过 SECRET_KEY 环境变量注入）。"""
    path = cfg.get("SECRET_KEY_FILE")
    if os.path.exists(path):
        with open(path) as f:
            key = f.read().strip()
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return key
    key = secrets.token_hex(32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(key)
    try:
        os.chmod(path, 0o600)  # 密钥只允许当前用户读写
    except OSError:
        pass
    return key


def _db_path():
    return current_app.config.get("DB_PATH", DB_PATH) if has_app_context() else DB_PATH


def _upload_dir():
    return current_app.config.get("GRADELOGY_SETTINGS", {}).get("STORAGE_DIR", UPLOAD_DIR) if has_app_context() else UPLOAD_DIR


def _backup_dir():
    return current_app.config.get("GRADELOGY_SETTINGS", {}).get("BACKUP_DIR", BACKUP_DIR) if has_app_context() else BACKUP_DIR


def _setup_tmp_root():
    return os.path.join(cfg.get("DATA_DIR"), "tmp_setup")


class GradeLogyRequest(FlaskRequest):
    """端点级上限兼容 Flask 3.0/3.1，不用扩大所有请求的全局配置。"""

    @property
    def max_content_length(self):
        limit = getattr(self, "_gradelogy_max_content_length", None)
        return limit if limit is not None else super().max_content_length

    @max_content_length.setter
    def max_content_length(self, value):
        self._gradelogy_max_content_length = value


class AppRoutes:
    """延迟注册路由与请求钩子，由 create_app() 绑定到具体的 app 实例。

    endpoint 一律取视图函数名，因此 url_for("...") 的写法与拆分前完全一致。
    """

    def __init__(self):
        self._items = []

    def route(self, rule, **options):
        def decorator(fn):
            self._items.append(("route", (rule,), options, fn))
            return fn
        return decorator

    def before_request(self, fn):
        self._items.append(("before_request", (), {}, fn))
        return fn

    def after_request(self, fn):
        self._items.append(("after_request", (), {}, fn))
        return fn

    def errorhandler(self, code):
        def decorator(fn):
            self._items.append(("errorhandler", (code,), {}, fn))
            return fn
        return decorator

    def context_processor(self, fn):
        self._items.append(("context_processor", (), {}, fn))
        return fn

    def template_filter(self, name):
        def decorator(fn):
            self._items.append(("template_filter", (name,), {}, fn))
            return fn
        return decorator

    def apply(self, app):
        for kind, args, options, fn in self._items:
            if kind == "route":
                app.add_url_rule(args[0], endpoint=fn.__name__, view_func=fn, **options)
            elif kind == "before_request":
                app.before_request(fn)
            elif kind == "after_request":
                app.after_request(fn)
            elif kind == "errorhandler":
                app.register_error_handler(args[0], fn)
            elif kind == "context_processor":
                app.context_processor(fn)
            elif kind == "template_filter":
                app.template_filter(args[0])(fn)


_routes = AppRoutes()


class SignedIdConverter(BaseConverter):
    """把内部自增 ID 签名为不可读的 URL 片段，路由内仍拿到 int。

    只做「不暴露可枚举 ID + 防篡改」，鉴权仍由各路由的归属校验负责；
    伪造或过期的 URL 直接 404。
    """

    def __init__(self, url_map):
        super().__init__(url_map)
        self.regex = r"[A-Za-z0-9_\-\.]+"
        self.signer = url_map.gradelogy_signer

    def to_python(self, value):
        try:
            return int(self.signer.loads(value))
        except BadSignature:
            raise ValidationError()

    def to_url(self, value):
        return self.signer.dumps(int(value))


log = logging.getLogger("gradelogy.system")
user_log = logging.getLogger("gradelogy.user")
kg_log = logging.getLogger("gradelogy.kg")
grading_log = logging.getLogger("gradelogy.grading")
security_log = logging.getLogger("gradelogy.security")

APP_STARTED_AT = now_beijing()


def _read_git_info():
    """读取版本库信息：容器依赖构建参数，本地开发直接读 .git 和提交时间。"""
    commit, branch = cfg.GIT_COMMIT, cfg.GIT_BRANCH
    commit_date = cfg.GIT_COMMIT_DATE
    if commit:
        return commit[:7], branch, commit_date
    try:
        git_dir = os.path.join(BASE_DIR, ".git")
        with open(os.path.join(git_dir, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            branch = branch or ref.rsplit("/", 1)[-1]
            with open(os.path.join(git_dir, ref), encoding="utf-8") as f:
                commit = f.read().strip()
        else:
            commit = head
        if commit and not commit_date:
            try:
                commit_date = subprocess.check_output(
                    ["git", "-C", BASE_DIR, "show", "-s", "--format=%cd",
                     "--date=format:%Y-%m-%d %H:%M", "HEAD"],
                    text=True, stderr=subprocess.DEVNULL, timeout=3,
                ).strip()
            except (OSError, subprocess.SubprocessError):
                pass
    except OSError:
        pass
    return commit[:7], branch, commit_date


APP_GIT_COMMIT, APP_GIT_BRANCH, APP_GIT_DATE = _read_git_info()

# 「帮助」弹窗里的本地文档：按角色控制可见范围，避免学生看到管理员操作说明
HELP_DOCS = {
    "student": ("学生手册", ("student", "teacher", "admin")),
    "teacher": ("老师手册", ("teacher", "admin")),
    "admin": ("管理员手册", ("admin",)),
}


@_routes.context_processor
def _inject_app_meta():
    user = getattr(g, "user", None)
    current_time = now_beijing()
    display_timezone = _display_timezone_name()
    public_anki_cutover = bool(user and (
        cfg.get("UNIFIED_CARD_LIBRARY_ENTRY", True) or get_db().execute(
            "SELECT 1 FROM flashcard_migrations WHERE name=?",
            (PUBLIC_ANKI_MIGRATION_NAME,)).fetchone()))
    return {
        "app_version": cfg.APP_VERSION,
        "app_commit": APP_GIT_COMMIT,
        "app_branch": APP_GIT_BRANCH,
        "app_version_updated": _legacytime(APP_GIT_DATE),
        "app_python": platform.python_version(),
        "app_started": _legacytime(APP_STARTED_AT),
        "display_current_time": _format_display_time(
            current_time, "UTC", "%Y-%m-%d %H:%M:%S"),
        "current_time_epoch_ms": int(current_time.timestamp() * 1000),
        "display_timezone": display_timezone,
        "display_timezone_options": DISPLAY_TIMEZONE_OPTIONS,
        "public_anki_cutover": public_anki_cutover,
    }


def _json_or_none(value):
    """模板里把 ai_summary 的 JSON 字符串转成 dict；空值或坏数据一律返回 None。"""
    try:
        return json.loads(value) if value else None
    except (TypeError, ValueError):
        return None


def accuracy_text(n_right, n_partial, n_wrong, n_total=None):
    """正确率 = 完全答对的独立批改项 / 独立批改项总数（含无法判定）。"""
    total = ((n_right or 0) + (n_partial or 0) + (n_wrong or 0)
             if n_total is None else n_total)
    if not total:
        return ""
    return f"{round((n_right or 0) * 100 / total)}%"


def _question_no_key(value):
    """题号按自然顺序排序，让例2排在例10前，同时兼容小问与文字前缀。"""
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", str(value or ""))]


def _accuracy_by_submission(db, sub_ids):
    """按提交 ID 批量计算正确率，返回 {submission_id: '75%'}。"""
    ids = [int(i) for i in sub_ids if i]
    if not ids:
        return {}
    rows = db.execute(
        "SELECT submission_id, "
        "SUM(CASE WHEN verdict='对' THEN 1 ELSE 0 END) AS n_right, "
        "SUM(CASE WHEN verdict='半对' THEN 1 ELSE 0 END) AS n_partial, "
        "SUM(CASE WHEN verdict='错' THEN 1 ELSE 0 END) AS n_wrong, "
        "COUNT(*) AS n_total "
        f"FROM questions WHERE submission_id IN ({','.join('?' * len(ids))}) "
        "GROUP BY submission_id", ids).fetchall()
    return {r["submission_id"]: accuracy_text(r["n_right"], r["n_partial"],
                                               r["n_wrong"], r["n_total"])
            for r in rows}


def _md_safe(md):
    """模板里直接用 {{ hw.summary_md|markdown_safe }} 渲染 Markdown 片段。
    返回 Markup 对象，防止 Jinja2 自动转义 HTML 标签。"""
    if not md:
        return ""
    return Markup(render_markdown(md))


def _is_valid_timezone(name):
    if not name:
        return False
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def _zone(name):
    return ZoneInfo(name if _is_valid_timezone(name) else "Asia/Shanghai")


def _display_timezone_name():
    """系统统一使用北京时间；忽略历史用户偏好和部署环境时区。"""
    return "Asia/Shanghai"


def _parse_display_time(value, source):
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        except ValueError:
            return None
    if dt.tzinfo is None:
        if source == "UTC":
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.replace(tzinfo=_zone(cfg.get("LEGACY_TIMEZONE") if source == "legacy" else source))
    return dt


def _format_display_time(value, source="UTC", fmt="%Y-%m-%d %H:%M"):
    if not value:
        return ""
    dt = _parse_display_time(value, source)
    if dt is None:
        return str(value)
    return dt.astimezone(_zone(_display_timezone_name())).strftime(fmt)


@_routes.template_filter("localtime")
def _localtime(value, source="UTC"):
    """UTC 或明确来源的时间统一转为当前用户显示时区。"""
    return _format_display_time(value, source)


@_routes.template_filter("legacytime")
def _legacytime(value):
    """旧应用本地 naive 时间按部署来源时区解释，避免二次加 8。"""
    return _format_display_time(value, "legacy")


@_routes.template_filter("datetime_local")
def _datetime_local(value):
    return _format_display_time(value, "legacy", "%Y-%m-%dT%H:%M")


@_routes.template_filter("ai_marks")
def _ai_marks_filter(value):
    """把数据库里的 JSON 标记文本转成模板可渲染的标记列表。"""
    return ai_marks.normalize(value)


def _deadline_storage(value):
    """把 datetime-local 中的北京时间写成带 +08:00 的明确时间戳。"""
    if not value:
        return ""
    dt = _parse_display_time(value, "Asia/Shanghai")
    if dt is None:
        return value
    return dt.astimezone(BEIJING_TZ).isoformat(timespec="minutes")


def _beijing_iso(value, source="UTC"):
    """将时间转为带 +08:00 偏移的 ISO 时间，供导出日志使用。"""
    dt = _parse_display_time(value, source)
    return dt.astimezone(BEIJING_TZ).isoformat(timespec="seconds") if dt else ""


def csrf_token():
    """为当前会话生成并复用 CSRF token；模板里用 csrf_token() 写入表单隐藏域。"""
    token = session.get("_csrf")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf"] = token
    return token


# 无需 CSRF 校验的端点：健康检查（只读）、静态资源、MCP 与草稿 HTTP 接口、debug DB API（admin-only 已保证权限）
CSRF_EXEMPT = {"healthz", "static", "mcp_http",
               "api_exam_draft_updates", "api_exam_draft_enrich",
               "debug_db_query", "debug_db_tables", "debug_db_schema", "debug_db_status"}


def _ajax_request():
    """判断请求是否来自 fetch/XHR 客户端，而非浏览器页面导航。

    不能仅凭 Accept 头中 ``*/*`` 导致的 ``application/json`` 质量值大于 0
    就判定为 AJAX——Chrome 等浏览器的正常表单 POST 也会发送 ``*/*;q=0.8``，
    此时 ``accept_mimetypes["application/json"]`` 返回 0.8，会误判。
    改用 ``best_match`` 比较 JSON 与 HTML 的优先级，只有 JSON 明确胜出时
    （或带有 X-Requested-With / is_json 标志）才认定为 AJAX 请求。
    """
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    if request.is_json:
        return True
    accept = request.accept_mimetypes
    return accept.best_match(["application/json", "text/html"]) == "application/json"


def _browser_document_request():
    """Distinguish a real page navigation from fetch/XHR, even with JSON in Accept."""
    if request.method not in ("GET", "HEAD"):
        return False
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return False
    destination = request.headers.get("Sec-Fetch-Dest")
    if destination:
        return destination == "document"
    return "text/html" in request.headers.get("Accept", "").lower()


def _unauthenticated_response(expired=False):
    """Give fetch clients a detectable 401, while preserving normal page redirects."""
    if expired:
        flash("登录状态已失效，请重新登录。")
    # 写操作无法重放（表单数据已随请求丢失），只带 GET 页面的 next；
    # 登录后按角色回到各自首页，避免跳到只接受 POST 的地址导致 405。
    target = url_for("login")
    if request.method in ("GET", "HEAD") and request.path:
        target = url_for("login", next=request.path)
    # Browser navigations must never render the JSON auth error as a page. Check
    # navigation headers before Accept: application/json, which some browsers
    # include alongside text/html even for a normal document request.
    if _browser_document_request():
        return redirect(target)
    if _ajax_request():
        response = jsonify(ok=False, error="登录已失效，请重新登录。")
        response.status_code = 401
        if expired:
            response.headers["X-Session-Expired"] = "1"
        return response
    return redirect(target)


def _is_document_navigation():
    if request.endpoint in {"static", "healthz", "session_status", "admin_logs_tail",
                            "grading_queue", "lecture_grading_status",
                            "submission_grading_status", "knowledge_graph_status"}:
        return False
    # Fetch's default Accept is */* (which is compatible with HTML but is not a
    # document navigation); _browser_document_request requires explicit HTML.
    return _browser_document_request()

# ---------- 数据库 ----------
def _migrate_upload_layout(con):
    """把旧版平铺在 uploads/ 下的附件迁入分层目录，并更新数据库引用。

    新结构：
      course_<课程>/lecture_<作业>/              教师版、学生版讲义
      course_<课程>/lecture_<作业>/student_<学号>/ 学生提交的作业
    已是新结构（含 "/"）或磁盘上找不到的文件保持原样，交给一致性检查报告。
    该函数幂等：重复执行不会重复移动文件。
    """
    def move(name, course_id, lecture_id, student_id=0):
        rel = str(name or "").replace("\\", "/").strip("/")
        if not rel or "/" in rel:
            return name
        src = os.path.join(_upload_dir(), rel)
        if not os.path.isfile(src):
            return name
        parts = [f"course_{course_id}", f"lecture_{lecture_id}"]
        if student_id:
            parts.append(f"student_{student_id}")
        target_dir = os.path.join(_upload_dir(), *parts)
        os.makedirs(target_dir, exist_ok=True)
        stem, ext = os.path.splitext(rel)
        dst_name, n = rel, 1
        while os.path.exists(os.path.join(target_dir, dst_name)):
            dst_name = f"{stem}_{n}{ext}"
            n += 1
        shutil.move(src, os.path.join(target_dir, dst_name))
        return f"{'/'.join(parts)}/{dst_name}"

    moved = 0
    for r in con.execute("SELECT id, course_id, answer_pdf, student_pdf FROM lectures"):
        lid, cid = r[0], r[1]
        answer, student = move(r[2], cid, lid), move(r[3], cid, lid)
        if answer != r[2] or student != r[3]:
            con.execute("UPDATE lectures SET answer_pdf=?, student_pdf=? WHERE id=?",
                        (answer, student, lid))
            moved += 1
    for r in con.execute("""
            SELECT s.id, s.file_path, s.student_id, h.course_id, h.id
            FROM submissions s JOIN lectures h ON h.id=s.lecture_id"""):
        paths = file_list(r[1])
        new_paths = [move(p, r[3], r[4], r[2]) for p in paths]
        if new_paths != paths:
            stored = (new_paths[0] if len(new_paths) == 1
                      else json.dumps(new_paths, ensure_ascii=False))
            con.execute("UPDATE submissions SET file_path=? WHERE id=?", (stored, r[0]))
            moved += 1
    if moved:
        log.info("附件目录结构迁移：更新 %s 条记录", moved)


def init_db(recover_interrupted=False):
    """兼容入口：建表与迁移已收敛到 db.py，附件目录与提示词仍由本层提供。"""
    database.init_db(
        upload_migrator=_migrate_upload_layout,
        default_prompts=tuple((entry["kind"], entry["name"], entry["content"])
                              for entry in SYSTEM_PROMPT_CATALOG),
        recover_interrupted=recover_interrupted)





def get_setting(teacher_id, key, default=""):
    # AI 配置的优先级（环境变量 / 多套 Key / 旧版 settings）统一由 ai_config 解析
    if key in AI_SETTING_KEYS:
        return get_ai_setting(teacher_id, key, default, db=get_db())
    row = get_db().execute("SELECT value FROM settings WHERE teacher_id=? AND key=?",
                           (teacher_id, key)).fetchone()
    return row["value"] if row else default


def save_setting(teacher_id, key, value):
    get_db().execute(
        "INSERT INTO settings(teacher_id,key,value) VALUES(?,?,?) "
        "ON CONFLICT(teacher_id,key) DO UPDATE SET value=excluded.value",
        (teacher_id, key, value))


def _get_max_tokens(teacher_id, key):
    """读取老师为某 AI 场景配置的 max_tokens；未设置或非法时回落到注册表默认值。"""
    default = MAX_TOKENS_SETTINGS[key]["default"]
    raw = get_setting(teacher_id, key)
    if raw == "":
        return default
    try:
        value = int(raw)
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


# ---------- 老师：多组 AI API Key ----------
def _mask_api_key(value):
    """列表里只展示 Key 首尾，避免明文出现在页面和截图里。"""
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"{value[:4]}…{value[-4:]}"


def _api_key_rows(teacher_id):
    rows = get_db().execute(
        "SELECT id,name,base_url,api_key,model,is_active,created_at FROM ai_api_keys "
        "WHERE teacher_id=? ORDER BY is_active DESC, id DESC", (teacher_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["masked_key"] = _mask_api_key(item["api_key"])
        result.append(item)
    return result


def _activate_api_key(teacher_id, key_id):
    """指定当前使用的 Key：同步写回 settings，让批改、同步、测试连接沿用同一份配置。"""
    db = get_db()
    row = db.execute("SELECT base_url,api_key,model FROM ai_api_keys "
                     "WHERE id=? AND teacher_id=?", (key_id, teacher_id)).fetchone()
    if row is None:
        return False
    db.execute("UPDATE ai_api_keys SET is_active=0 WHERE teacher_id=?", (teacher_id,))
    db.execute("UPDATE ai_api_keys SET is_active=1, updated_at=CURRENT_TIMESTAMP "
               "WHERE id=?", (key_id,))
    save_setting(teacher_id, "ai_api_url", row["base_url"] or "")
    save_setting(teacher_id, "ai_api_key", row["api_key"])
    if row["model"]:
        save_setting(teacher_id, "ai_model", row["model"])
    return True


# ---------- 提示词（批改 / 报告 / 知识点分析）----------
PROMPT_KINDS = ("grade", "report", "tag_horizontal", "tag_vertical")
PROMPT_KIND_LABEL = {"grade": "批改", "report": "报告",
                     "tag_horizontal": "横向分析", "tag_vertical": "纵向分析"}
PROMPT_PLACEHOLDER_HINTS = {
    "grade": "",
    "report": "",
    "tag_horizontal": ("可用占位符：{subject_and_course}、{lecture_name}、"
                       "{total_students}、{aggregated_question_stats}"),
    "tag_vertical": ("可用占位符：{lecture_count}、{subject_and_course}、"
                     "{student_name}、{lecture_range}、{module_mastery_stats}、"
                     "{kg_weakness_chains}、{error_habit_stats}、{trend_data}"),
}

# 所有系统内置 Prompt 的统一清单：kind、展示名、分类、是否可被课程配置替换、正文。
# 可替换的 4 类（PROMPT_KINDS）会写入 prompts 表并可在课程设置中选用；
# 其余 Prompt 由固定流程调用，仅供教师在「我的提示词」中浏览其规则。
SYSTEM_PROMPT_CATEGORIES = ("批改与评语", "知识点分析", "AI 助手", "知识图谱治理", "系统维护")
SYSTEM_PROMPT_CATALOG = (
    {"kind": "grade", "name": "默认批改提示词", "category": "批改与评语",
     "replaceable": True, "content": DEFAULT_GRADE_PROMPT, "hint": ""},
    {"kind": "report", "name": "默认报告提示词", "category": "批改与评语",
     "replaceable": True, "content": DEFAULT_REPORT_PROMPT, "hint": ""},
    {"kind": "tag_horizontal", "name": "默认横向知识点分析提示词", "category": "知识点分析",
     "replaceable": True, "content": DEFAULT_TAG_HORIZONTAL_PROMPT,
     "hint": PROMPT_PLACEHOLDER_HINTS["tag_horizontal"]},
    {"kind": "tag_vertical", "name": "默认纵向知识点分析提示词", "category": "知识点分析",
     "replaceable": True, "content": DEFAULT_TAG_VERTICAL_PROMPT,
     "hint": PROMPT_PLACEHOLDER_HINTS["tag_vertical"]},
    {"kind": "quick_note", "name": "单题评语提示词", "category": "批改与评语",
     "replaceable": False, "content": QUICK_NOTE_PROMPT,
     "hint": "人工复核时点「自动更新评语」调用；判定与合理误差由系统补充。"},
    {"kind": "scope", "name": "答案页与批改范围识别提示词", "category": "批改与评语",
     "replaceable": False, "content": SCOPE_PROMPT,
     "hint": "解析标准答案 PDF 时调用，用于生成题目/小问清单与题干。"},
    {"kind": "question_tags", "name": "题目知识点打标提示词", "category": "知识点分析",
     "replaceable": False, "content": TAG_PROMPT,
     "hint": "为本次作业题目匹配知识点标签时调用。"},
    {"kind": "lecture_summary", "name": "作业小结提示词", "category": "批改与评语",
     "replaceable": False, "content": LECTURE_SUMMARY_PROMPT,
     "hint": "批改完成后生成作业级教学小结时调用。"},
    {"kind": "assistant_teacher", "name": "教师助手系统提示词", "category": "AI 助手",
     "replaceable": False, "content": assistant.SYSTEM_PROMPT,
     "hint": "教师端 AI 助手对话的系统角色设定。"},
    {"kind": "assistant_student", "name": "学生助手系统提示词", "category": "AI 助手",
     "replaceable": False, "content": assistant.STUDENT_SYSTEM_PROMPT,
     "hint": "学生端 AI 助手对话的系统角色设定。"},
    {"kind": "assistant_admin", "name": "管理员助手系统提示词", "category": "AI 助手",
     "replaceable": False, "content": assistant.ADMIN_SYSTEM_PROMPT,
     "hint": "管理员端 AI 助手对话的系统角色设定。"},
    {"kind": "kg_build", "name": "知识图谱构建提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_utils.KG_BUILD_PROMPT,
     "hint": "从学科资料抽取概念与关系、构建知识图谱时调用。"},
    {"kind": "kg_audit", "name": "知识图谱审校提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_utils.AUDIT_PROMPT,
     "hint": "检查概念与关系、给出修正建议时调用。"},
    {"kind": "kg_category", "name": "知识图谱分类整理提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_utils.CATEGORY_PROMPT,
     "hint": "整理知识图谱分类标签时调用。"},
    {"kind": "kg_dedup", "name": "知识图谱去重提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_dedup_utils.DEDUP_PROMPT,
     "hint": "判定候选概念是否重复、给出合并建议时调用。"},
    {"kind": "kg_relevance", "name": "知识图谱无关性分析提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_relevance_utils.RELEVANCE_PROMPT,
     "hint": "分批分析概念与本学科是否无关时调用。"},
    {"kind": "kg_cycle", "name": "知识图谱成环修复提示词", "category": "知识图谱治理",
     "replaceable": False, "content": kg_utils.CYCLE_PROMPT,
     "hint": "前置关系成环时，给出反向/删除关系的修复建议。"},
    {"kind": "price_ocr", "name": "价目截图识别提示词", "category": "系统维护",
     "replaceable": False, "content": ai_routes.PRICE_IMAGE_PROMPT,
     "hint": "管理员上传模型价目截图、自动识别价格时调用。"},
)


def _prompt_content(kind, prompt_id):
    """取提示词正文；0 或已失效时返回空串，由调用方回落到系统内置默认提示词。"""
    if not prompt_id:
        return ""
    row = get_db().execute("SELECT content FROM prompts WHERE id=? AND kind=?",
                           (prompt_id, kind)).fetchone()
    return (row["content"] or "").strip() if row else ""


def _prompt_options(course_id, kind):
    """课程可选的提示词：系统内置 + 本课程所有管理老师自建的。"""
    return get_db().execute("""
        SELECT p.id, p.name, p.is_default, u.display_name AS owner
        FROM prompts p LEFT JOIN users u ON u.id=p.teacher_id
        WHERE p.kind=? AND (p.is_default=1 OR p.teacher_id IN
              (SELECT teacher_id FROM course_teachers WHERE course_id=?))
        ORDER BY p.is_default DESC, p.id""", (kind, course_id)).fetchall()


# ---------- 访问日志 ----------
@_routes.before_request
def _mark_request_start():
    g.request_started = time.perf_counter()


@_routes.after_request
def _access_log(resp):
    """每个请求写入一条访问日志；静态资源与健康检查跳过，避免轮询刷屏。"""
    if request.endpoint == "knowledge_graph_status":
        kg_log.debug("KG 状态轮询 path=%s status=%s ip=%s",
                     request.path, resp.status_code, request.remote_addr or "-")
        return resp
    if request.endpoint in ("static", "healthz", "admin_logs_tail", "assistant_chat",
                            "session_status", "session_activity"):
        return resp
    started = getattr(g, "request_started", None)
    cost_ms = (time.perf_counter() - started) * 1000 if started else 0.0
    user = g.get("user")
    who = f"{user['username']}#{user['id']}" if user else "-"
    log.info("HTTP %s %s %s %.0fms user=%s ip=%s", request.method,
             request.path, resp.status_code, cost_ms, who, request.remote_addr or "-")
    if (request.method in ("POST", "PUT", "PATCH", "DELETE") and user
            and 200 <= resp.status_code < 400):
        objects = ",".join(f"{key}={value}" for key, value in
                           sorted((request.view_args or {}).items())) or "-"
        user_log.info(
            "用户写操作 user=%s#%s role=%s method=%s endpoint=%s path=%s "
            "objects=%s status=%s ip=%s",
            user["username"], user["id"], user["role"], request.method,
            request.endpoint, request.path, objects, resp.status_code,
            request.remote_addr or "-")
    # 学生行为全部落到结构化日志表，供分析真实使用路径与改进 MCP 工具。
    if user and user["role"] == "student":
        activity_log.record_student_request(resp, cost_ms)
    # 批改是长任务，单独看；其余接口超过 3 秒视为慢请求
    if cost_ms >= 3000 and request.endpoint != "submission_grade":
        log.warning("慢请求 %s %s %.0fms", request.method, request.path, cost_ms)
    return resp


@_routes.after_request
def security_headers(resp):
    """统一补安全响应头：防 MIME 嗅探、防被第三方站点 iframe 嵌套、限制外链与内联资源来源。"""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "frame-src 'self'; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
    if request.is_secure:
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    return resp


# ---------- 登录与权限 ----------
@_routes.before_request
def load_user():
    g.session_expired = False
    g.session_last_activity_at = None
    uid = session.get("uid")
    g.user = None
    if uid:
        if session.get("auth_epoch", "0") != session_epoch(cfg.get("DATA_DIR")):
            session.clear()
            g.session_expired = True
            return
        g.user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if g.user is None or not g.user["active"]:
            # 账号被删除或停用后，已登录的会话立即失效
            session.clear()
            g.user = None
            g.session_expired = True
            return

        db = get_db()
        sid = session.get("sid")
        timeout = int(current_app.config.get(
            "SESSION_IDLE_TIMEOUT_SECONDS", IDLE_TIMEOUT_SECONDS))
        if sid:
            last_activity = auth_session_activity(db, sid, uid, idle_timeout=timeout)
            if last_activity is None:
                session.clear()
                g.user = None
                g.session_expired = True
                return
        else:
            # 一次性兼容旧版签名 Cookie：升级后的首个有效请求开始记录服务端空闲时间。
            # 之后每个会话都必须有服务端记录；缺失/撤销的 sid 不会被重新签发。
            sid, last_activity = create_auth_session(db, uid, idle_timeout=timeout)
            db.commit()
            session["sid"] = sid
            session.modified = True

        if _is_document_navigation():
            last_activity = touch_auth_session(db, sid, uid)
            if last_activity is None:
                session.clear()
                g.user = None
                g.session_expired = True
                return
            session.modified = True
        g.session_last_activity_at = last_activity


@_routes.before_request
def limit_body_size():
    """按端点限制请求体大小：恢复、考试包、系统题库与图谱资料走各自上限。

    必须排在 CSRF 校验之前：CSRF 会解析表单，超大请求应在解析前就拒绝。
    """
    if request.endpoint == "exam_package_import":
        from utilities.exam_package import MAX_PACKAGE_BYTES
        cap = min(cfg.get("MAX_RESTORE_MB"), MAX_PACKAGE_BYTES // (1024 * 1024))
    elif request.endpoint in ("admin_restore", "knowledge_graph_import"):
        cap = cfg.get("MAX_RESTORE_MB")
    elif request.endpoint == "knowledge_graph_upload":
        cap = cfg.get("KG_MAX_UPLOAD_MB")
    elif request.endpoint == "system_bank_import":
        cap = cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB")
    elif (request.endpoint or "").startswith("anki."):
        cap = 16
        request.max_form_memory_size = cap * 1024 * 1024
        request.max_form_parts = 8000
    else:
        cap = cfg.get("MAX_UPLOAD_MB")
    # 包括没有 Content-Length 的流式请求：限制要在解析 CSRF/表单前生效。
    request.max_content_length = cap * 1024 * 1024
    if (request.content_length or 0) > cap * 1024 * 1024:
        abort(413, description=f"上传内容超过 {cap}MB 限制。")


@_routes.before_request
def csrf_protect():
    """所有写操作必须带本次会话的 CSRF token（表单隐藏域 _csrf 或请求头 X-CSRF-Token）。"""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if getattr(g, "session_expired", False):
        return _unauthenticated_response(expired=True)
    if request.endpoint in CSRF_EXEMPT:
        return None
    if request.endpoint == "session_activity" and not g.user:
        return _unauthenticated_response(expired=True)
    expect = session.get("_csrf") or ""
    got = request.headers.get("X-CSRF-Token") or request.form.get("_csrf") or ""
    if not expect or not got or not secrets.compare_digest(expect, got):
        # 本次请求不会被执行；不渲染 400 错误页，跳回首页（登录后由角色决定）。
        security_log.warning("CSRF 校验失败 method=%s path=%s ip=%s",
                             request.method, request.path, request.remote_addr)
        if g.user:
            # 会话仍有效，但页面里的令牌已过期（空闲超时后重新登录、浏览器后退提交旧页面）。
            if _ajax_request():
                response = jsonify(ok=False, error="页面已过期，请刷新页面后重试。")
                response.status_code = 401
                response.headers["X-Session-Expired"] = "1"
                return response
            return redirect(url_for("index"))
        return _unauthenticated_response(expired=True)
    # 只有通过 CSRF 验证的用户写操作才续期；匿名登录和无效请求不算用户活动。
    if g.user and request.endpoint != "session_activity":
        last_activity = touch_auth_session(get_db(), session.get("sid"), g.user["id"])
        if last_activity is None:
            session.clear()
            g.user = None
            g.session_expired = True
            return _unauthenticated_response(expired=True)
        g.session_last_activity_at = last_activity
        session.modified = True
    return None


@_routes.before_request
def require_password_change():
    """只拦截被明确标记为必须更换的一次性临时密码。"""
    if not g.user or not g.user["must_change_password"]:
        return None
    if request.endpoint in {"change_password", "logout", "static", "login", "healthz"}:
        return None
    flash("当前账号使用一次性临时密码，请先设置新密码后再继续。")
    return redirect(url_for("change_password"))


# 图谱治理中会修改数据或再次调用 AI 的入口；有任务进行时统一拒绝。
_KG_GOVERNANCE_ENDPOINTS = {
    "knowledge_graph_audit_run", "knowledge_graph_audit_apply",
    "knowledge_graph_audit_rollback", "knowledge_graph_audit_discard",
    "knowledge_graph_dedup_run", "knowledge_graph_dedup_resume",
    "knowledge_graph_dedup_check", "knowledge_graph_dedup_apply",
    "knowledge_graph_dedup_rollback", "knowledge_graph_dedup_discard",
    "knowledge_graph_relevance_run", "knowledge_graph_relevance_resume",
    "knowledge_graph_relevance_apply", "knowledge_graph_relevance_discard",
    "knowledge_graph_relevance_rollback",
    "knowledge_graph_cycle_run", "knowledge_graph_cycle_apply",
    "knowledge_graph_cycle_discard", "knowledge_graph_cycle_rollback",
    "knowledge_graph_category_run", "knowledge_graph_category_apply",
    "knowledge_graph_category_rollback", "knowledge_graph_category_discard",
}


@_routes.before_request
def block_kg_governance_while_busy():
    """同一图谱有任务排队或执行时，不允许再发起或应用其他治理操作。"""
    if not g.user or request.endpoint not in _KG_GOVERNANCE_ENDPOINTS:
        return None
    gid = (request.view_args or {}).get("gid")
    if not gid:
        return None
    return _kg_busy_redirect(get_db(), gid)


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not g.user:
            return _unauthenticated_response(expired=getattr(g, "session_expired", False))
        return f(*a, **kw)
    return wrapper


def role_required(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **kw):
            if not g.user:
                return _unauthenticated_response(expired=getattr(g, "session_expired", False))
            if g.user["role"] not in roles:
                abort(403)
            return f(*a, **kw)
        return wrapper
    return deco


@_routes.errorhandler(400)
def bad_request(e):
    msg = getattr(e, "description", "") or "请求无效。"
    return render_template("error.html", code=400, msg=msg), 400


@_routes.errorhandler(413)
def too_large(e):
    security_log.warning("上传内容过大 method=%s path=%s size=%s ip=%s",
                         request.method, request.path, request.content_length or 0,
                         request.remote_addr or "-")
    msg = getattr(e, "description", "") or "上传内容过大。"
    return render_template("error.html", code=413, msg=msg), 413


@_routes.errorhandler(403)
def forbidden(_):
    user = g.get("user")
    security_log.warning("访问拒绝 user=%s method=%s path=%s ip=%s",
                         f"{user['username']}#{user['id']}" if user else "-",
                         request.method, request.path, request.remote_addr or "-")
    return render_template("error.html", code=403, msg="你没有访问该页面的权限。"), 403


@_routes.errorhandler(404)
def not_found(_):
    return render_template("error.html", code=404, msg="页面或资源不存在。"), 404


@_routes.errorhandler(500)
def internal_error(e):
    log.exception("500 Internal Server Error")
    # 生产环境不显示详细堆栈，仅记录日志
    return render_template("error.html", code=500, 
                           msg="服务器遇到内部错误，请稍后重试或联系管理员。"), 500


def _safe_next(target):
    """只接受站内绝对路径，挡掉 //evil.com 与 /\\evil.com 这类外跳。"""
    target = (target or "").strip()
    if not target.startswith("/") or target.startswith(("//", "/\\")):
        return ""
    if any(ch in target for ch in "\r\n\t"):
        return ""
    return target


@_routes.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and not user["active"]:
            flash("该账号已停用，请联系管理员")
        elif user and check_password_hash(user["password_hash"], password):
            # 系统初始密码仍可使用；若旧账号曾被标记为强制改密，使用系统初始密码成功登录后解除旧标记。
            using_system_default = password in DEFAULT_PASSWORDS
            must_change_password = bool(user["must_change_password"] and not using_system_default)
            session.clear()
            db = get_db()
            if using_system_default and user["must_change_password"]:
                db.execute("UPDATE users SET must_change_password=0 WHERE id=?", (user["id"],))
            sid, last_activity = create_auth_session(
                db, user["id"],
                idle_timeout=int(current_app.config["SESSION_IDLE_TIMEOUT_SECONDS"]))
            session["uid"] = user["id"]
            session["auth_epoch"] = session_epoch(cfg.get("DATA_DIR"))
            session["sid"] = sid
            session.permanent = True
            db.execute("UPDATE users SET last_login_at=CURRENT_TIMESTAMP WHERE id=?", (user["id"],))
            db.commit()
            g.session_last_activity_at = last_activity
            user_log.info("登录成功 user=%s#%s role=%s ip=%s",
                          username, user["id"], user["role"], request.remote_addr or "-")
            if user["role"] == "student":
                activity_log.record(
                    user["id"], "login", action_label=activity_log.action_label("login"),
                    method="POST", path=request.path, status_code=302, success=True,
                    detail={"username": username},
                    ip=request.remote_addr or "",
                    user_agent=request.user_agent.string if request.user_agent else "",
                    referer=request.referrer or "")
            if must_change_password:
                return redirect(url_for("change_password"))
            nxt = _safe_next(request.args.get("next"))
            return redirect(nxt or url_for("index"))
        security_log.warning("登录失败 user=%s ip=%s", username or "-", request.remote_addr or "-")
        flash("用户名或密码错误")
    return render_template("login.html")


@_routes.route("/session/status", methods=["GET"])
@login_required
def session_status():
    """恢复前台/休眠标签时校验会话，不把状态轮询视为用户活动。"""
    return jsonify(ok=True,
                   lastActivityAt=g.session_last_activity_at,
                   idleTimeoutSeconds=current_app.config["SESSION_IDLE_TIMEOUT_SECONDS"],
                   warningSeconds=current_app.config["SESSION_IDLE_WARNING_SECONDS"])


@_routes.route("/session/activity", methods=["POST"])
@login_required
def session_activity():
    """仅由用户输入事件或“继续使用”操作调用，服务器确认后续期。"""
    last_activity = touch_auth_session(get_db(), session.get("sid"), g.user["id"])
    if last_activity is None:
        session.clear()
        g.user = None
        g.session_expired = True
        return _unauthenticated_response(expired=True)
    session.modified = True
    g.session_last_activity_at = last_activity
    return jsonify(ok=True,
                   lastActivityAt=last_activity,
                   idleTimeoutSeconds=current_app.config["SESSION_IDLE_TIMEOUT_SECONDS"],
                   warningSeconds=current_app.config["SESSION_IDLE_WARNING_SECONDS"])


@_routes.route("/logout")
def logout():
    if g.user:
        user_log.info("退出登录 user=%s#%s ip=%s",
                      g.user["username"], g.user["id"], request.remote_addr or "-")
        revoke_auth_session(get_db(), session.get("sid"))
    if request.args.get("reason") == "idle":
        flash("因连续无操作，已自动退出登录。")
    session.clear()
    return redirect(url_for("login"))


@_routes.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        old = request.form.get("old", "")
        new = request.form.get("new", "")
        if not check_password_hash(g.user["password_hash"], old):
            flash("原密码不正确")
        elif len(new) < 6:
            flash("新密码至少 6 位")
        elif check_password_hash(g.user["password_hash"], new):
            flash("新密码不能与当前密码相同")
        else:
            db = get_db()
            db.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                       (generate_password_hash(new), g.user["id"]))
            db.commit()
            user_log.info("修改密码 user=%s#%s ip=%s", g.user["username"], g.user["id"],
                          request.remote_addr or "-")
            flash("密码已更新")
            return redirect(url_for("index"))
    return render_template("password.html")


@_routes.route("/preferences/timezone", methods=["POST"])
@login_required
def display_timezone_save():
    # 兼容旧版书签/表单，但不再允许单用户覆盖系统时区。
    flash("系统时间统一使用北京时间（Asia/Shanghai，UTC+08:00）")
    return redirect(url_for("change_password"))


@_routes.route("/")
def index():
    if not g.user:
        return redirect(url_for("login"))
    return redirect(url_for({"admin": "admin_users", "teacher": "courses",
                             "student": "student_home"}[g.user["role"]]))


@_routes.route("/help")
@login_required
def help_home():
    """Open the signed-in user's role-specific manual."""
    return redirect(url_for("help_doc", name=g.user["role"]))


@_routes.route("/help/<name>")
@login_required
def help_doc(name):
    """站内渲染 docs/*.md，内网/离线部署也能看使用说明。"""
    meta = HELP_DOCS.get(name)
    if not meta or g.user["role"] not in meta[1]:
        abort(404)
    path = os.path.join(BASE_DIR, "docs", f"{name}.md")
    try:
        with open(path, encoding="utf-8") as f:
            body = render_markdown(f.read())
    except OSError:
        abort(404)
    return render_template("help.html", doc_title=meta[0], body=body)


@_routes.route("/student_home")
@_routes.route("/teacher_home")
@_routes.route("/teacher")
def home_alias():
    """兼容手输的首页地址，统一按角色跳转到各自首页。"""
    return redirect(url_for("index"))


# ---------- 管理员：用户管理 ----------
USER_SORT_COLUMNS = {"username": "u.username", "role": "u.role", "active": "u.active",
                     "created_at": "u.created_at", "last_login_at": "u.last_login_at"}
USER_SORT_DEFAULT = "created_at"


def _admin_user_query():
    """按查询参数筛选 / 排序账号列表，返回 (users, filters)。"""
    args = request.args
    q = (args.get("q") or "").strip()
    role = args.get("role") if args.get("role") in ("admin", "teacher", "student") else ""
    active = args.get("active") if args.get("active") in ("0", "1") else ""
    created = args.get("created") if args.get("created") in ("today", "7d", "30d") else ""
    login = args.get("login") if args.get("login") in ("today", "7d", "30d", "never") else ""
    sort = args.get("sort") if args.get("sort") in USER_SORT_COLUMNS else USER_SORT_DEFAULT
    order = "asc" if args.get("order") == "asc" else "desc"

    where, params = [], []
    if q:
        where.append("u.username LIKE ?")
        params.append(f"%{q}%")
    if role:
        where.append("u.role=?")
        params.append(role)
    if active:
        where.append("u.active=?")
        params.append(int(active))
    if created == "today":
        where.append("date(u.created_at,'+8 hours')=date('now','+8 hours')")
    elif created in ("7d", "30d"):
        where.append("u.created_at >= datetime('now', ?)")
        params.append("-7 day" if created == "7d" else "-30 day")
    if login == "never":
        where.append("COALESCE(u.last_login_at,'')=''")
    elif login == "today":
        where.append("date(u.last_login_at,'+8 hours')=date('now','+8 hours')")
    elif login in ("7d", "30d"):
        where.append("u.last_login_at >= datetime('now', ?)")
        params.append("-7 day" if login == "7d" else "-30 day")

    sql = ["SELECT u.*,",
           "(SELECT COUNT(*) FROM course_teachers ct WHERE ct.teacher_id=u.id) AS n_courses,",
           "(SELECT COUNT(*) FROM enrollments e WHERE e.student_id=u.id) AS n_enrolled",
           "FROM users u"]
    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append(f"ORDER BY {USER_SORT_COLUMNS[sort]} {order.upper()}, u.id {order.upper()}")
    users = get_db().execute(" ".join(sql), params).fetchall()
    filters = {"q": q, "role": role, "active": active, "created": created,
               "login": login, "sort": sort, "order": order}
    return users, filters


@_routes.route("/admin/users")
@role_required("admin")
def admin_users():
    users, filters = _admin_user_query()
    return render_template("admin_users.html", users=users, filters=filters,
                           pristine=_is_pristine())


@_routes.route("/admin/logs")
@role_required("admin")
def admin_logs_page():
    files = []
    for item in logview.list_logs(cfg.get("LOG_DIR")):
        item = dict(item)
        item["size_text"] = storage.human_size(item["size"])
        item["mtime_text"] = datetime.fromtimestamp(item["mtime"], BEIJING_TZ).isoformat(
            sep=" ", timespec="seconds")
        files.append(item)
    selected = request.args.get("name", "app.log")
    names = {item["name"] for item in files}
    if selected not in names:
        selected = files[0]["name"] if files else ""
    resp = render_template("admin_logs.html", files=files, selected=selected)
    return resp, 200, {"Cache-Control": "no-store"}


@_routes.route("/admin/logs/tail")
@role_required("admin")
def admin_logs_tail():
    name = request.args.get("name", "app.log")
    cursor = None
    if "offset" in request.args:
        try:
            cursor = {key: int(request.args[key]) for key in ("offset", "dev", "ino")}
        except (KeyError, TypeError, ValueError):
            abort(400, description="日志游标无效。")
        if cursor["offset"] < 0:
            abort(400, description="日志游标无效。")
    try:
        result = logview.read_chunk(cfg.get("LOG_DIR"), name, cursor)
    except FileNotFoundError:
        abort(404)
    resp = jsonify(result)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@_routes.route("/admin/logs/download/<name>")
@role_required("admin")
def admin_logs_download(name):
    try:
        path = logview.resolve_log(cfg.get("LOG_DIR"), name)
    except FileNotFoundError:
        security_log.warning("非法日志下载 user=%s#%s name=%s ip=%s",
                             g.user["username"], g.user["id"], name,
                             request.remote_addr or "-")
        abort(404)
    resp = send_file(path, as_attachment=True, download_name=name,
                     mimetype="text/plain; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@_routes.route("/admin_users")
def admin_users_alias():
    """兼容手输下划线的地址。"""
    return redirect(url_for("admin_users"))


@_routes.route("/admin/users/create", methods=["POST"])
@role_required("admin")
def admin_user_create():
    username = request.form.get("username", "").strip()
    name = request.form.get("display_name", "").strip() or username
    student_no = request.form.get("student_no", "").strip()
    role = request.form.get("role", "student")
    password = request.form.get("password", "") or "123456"
    if not username:
        flash("用户名不能为空")
    elif role not in ("teacher", "student", "admin"):
        flash("角色不合法")
    elif student_no and not roster.STUDENT_NO_RE.match(student_no):
        flash("学籍号不合法（1-32 位字母、数字或 _ . -）")
    elif len(name) > 32:
        flash("姓名最多 32 字")
    else:
        try:
            db = get_db()
            db.execute("INSERT INTO users(username,password_hash,display_name,role,"
                       "student_no,must_change_password) VALUES(?,?,?,?,?,0)",
                       (username, generate_password_hash(password), name, role,
                         student_no))
            db.commit()
            log.info("创建账号 operator=%s#%s user=%s role=%s",
                     g.user["username"], g.user["id"], username, role)
            flash(f"已创建{ROLE_LABEL[role]}账号 {username}，初始密码 {password}")
        except sqlite3.IntegrityError:
            flash(f"用户名 {username} 已存在")
    return redirect(url_for("admin_users"))


def _unique_username(db, base, used):
    """按拼音基名生成不重复用户名：已存在则依次追加 2、3、4…"""
    candidate, n = base, 1
    while candidate in used or db.execute(
            "SELECT 1 FROM users WHERE username=?", (candidate,)).fetchone():
        n += 1
        candidate = f"{base}{n}"
    used.add(candidate)
    return candidate


@_routes.route("/admin/users/import", methods=["POST"])
@role_required("admin")
def admin_users_import():
    """批量建号：支持两种 CSV 格式。

    1) 三列表头：用户名,姓名,学籍号 — 直接使用给定用户名和学籍号
    2) 单列姓名：按拼音自动生成用户名（兼容旧用法）
    """
    role = request.form.get("role", "student")
    if role not in ("teacher", "student"):
        flash("批量导入只支持老师或学生账号")
        return redirect(url_for("admin_users"))
    f = request.files.get("file")
    if not f or not f.filename:
        flash("请选择 CSV 文件")
        return redirect(url_for("admin_users"))
    if not f.filename.lower().endswith((".csv", ".txt")):
        flash("只支持 .csv 文件（Excel 可另存为 CSV）")
        return redirect(url_for("admin_users"))
    raw = f.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        flash("文件超过 1MB，请拆分后再导入")
        return redirect(url_for("admin_users"))
    try:
        # 优先尝试三列格式（含用户名/学籍号）
        rows, parse_errors = roster.parse_csv(raw)
        if not rows:
            # 回退：单列姓名模式
            names, name_errors = roster.parse_name_csv(raw)
            parse_errors = list(parse_errors) + list(name_errors)
            rows = [{"username": None, "name": n, "student_no": ""} for n in names]
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("admin_users"))
    if not rows:
        flash("没有可导入的行：" + ("；".join(parse_errors[:3]) if parse_errors else "文件为空"))
        return redirect(url_for("admin_users"))

    db = get_db()
    used, created = set(), []
    password = "123456"
    for r in rows:
        name = r["name"]
        if r["username"]:
            username = r["username"]
        else:
            base = roster.username_from_name(name) or "user"
            username = _unique_username(db, base, used)
        student_no = r.get("student_no") or ""
        db.execute("INSERT INTO users(username,password_hash,display_name,role,"
                   "student_no,must_change_password) VALUES(?,?,?,?,?,0)",
                   (username, generate_password_hash(password), name, role, student_no))
        used.add(username.lower())
        created.append({"name": name, "username": username, "student_no": student_no})
    db.commit()
    log.info("批量建号 operator=%s#%s role=%s count=%s",
             g.user["username"], g.user["id"], role, len(created))
    return render_template("admin_users_import_result.html", created=created,
                           errors=parse_errors, role=role, password=password)



@_routes.route("/admin/users/<int:uid>/reset", methods=["POST"])
@role_required("admin")
def admin_user_reset(uid):
    password = request.form.get("password", "").strip() or "123456"
    db = get_db()
    db.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
               (generate_password_hash(password), uid))
    db.commit()
    log.info("重置密码 operator=%s#%s uid=%s", g.user["username"], g.user["id"], uid)
    flash(f"密码已重置为 {password}")
    return redirect(url_for("admin_users"))


@_routes.route("/admin/users/<int:uid>/edit", methods=["POST"])
@role_required("admin")
def admin_user_edit(uid):
    """修改账号主数据（姓名、学籍号），由管理员统一维护。"""
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not user:
        abort(404)
    display_name = request.form.get("display_name", "").strip()
    student_no = request.form.get("student_no", "").strip()
    if not display_name:
        flash("姓名不能为空")
    elif len(display_name) > 32:
        flash("姓名最多 32 字")
    elif student_no and not roster.STUDENT_NO_RE.match(student_no):
        flash("学籍号不合法（1-32 位字母、数字或 _ . -）")
    else:
        db.execute("UPDATE users SET display_name=?, student_no=? WHERE id=?",
                   (display_name, student_no, uid))
        db.commit()
        log.info("修改账号资料 operator=%s#%s uid=%s", g.user["username"], g.user["id"], uid)
        flash(f"已更新 {user['username']} 的资料")
    return redirect(url_for("admin_users"))


@_routes.route("/admin/users/<int:uid>/toggle", methods=["POST"])
@role_required("admin")
def admin_user_toggle(uid):
    """启用 / 停用账号。停用后无法登录，也不会出现在课程的可选学生里。"""
    if uid == g.user["id"]:
        flash("不能停用当前登录的管理员账号")
        return redirect(url_for("admin_users"))
    db = get_db()
    user = db.execute("SELECT username, role, active FROM users WHERE id=?", (uid,)).fetchone()
    if not user:
        abort(404)
    active = 0 if user["active"] else 1
    db.execute("UPDATE users SET active=? WHERE id=?", (active, uid))
    db.commit()
    log.info("切换账号状态 operator=%s#%s user=%s active=%s",
             g.user["username"], g.user["id"], user["username"], active)
    if active:
        flash(f"已启用 {user['username']}，该账号可以重新登录")
    elif user["role"] == "teacher":
        n = db.execute("SELECT COUNT(*) FROM course_teachers WHERE teacher_id=?", (uid,)).fetchone()[0]
        flash(f"已停用 {user['username']}，该老师已登录的会话会立即失效；"
              f"其参与的 {n} 门课程数据保留，可在课程里移除或转交")
    else:
        flash(f"已停用 {user['username']}，该账号无法登录，课程名单与选课候选中不再显示")
    return redirect(url_for("admin_users"))


@_routes.route("/admin/users/<int:uid>/delete", methods=["POST"])
@role_required("admin")
def admin_user_delete(uid):
    if uid == g.user["id"]:
        flash("不能删除当前登录的管理员账号")
        return redirect(url_for("admin_users"))
    db = get_db()
    target = db.execute("SELECT username, role FROM users WHERE id=?", (uid,)).fetchone()
    deletion.delete_user(db, uid, g.user["id"])
    db.commit()
    log.info("删除账号 operator=%s#%s user=%s role=%s uid=%s",
             g.user["username"], g.user["id"],
             target["username"] if target else "-",
             target["role"] if target else "-", uid)
    flash("账号已删除")
    return redirect(url_for("admin_users"))


@_routes.route("/admin/prompts")
@role_required("admin")
def admin_prompts():
    """提示词管理页面：展示系统所有提示词。"""
    from utilities import prompts_catalog as catalog
    
    categories = catalog.get_categories()
    prompts = catalog.get_all_prompts()
    subjects = catalog.get_available_subjects()
    
    # 按分类分组
    by_category = {}
    for cat in categories:
        by_category[cat] = catalog.get_prompts_by_category(cat)
    
    return render_template("admin_prompts.html", categories=categories,
                           prompts_by_category=by_category, subjects=subjects)


@_routes.route("/admin/prompts/<key>")
@role_required("admin")
def admin_prompt_detail(key):
    """获取单个提示词的完整内容（支持学科选择）。"""
    from utilities import prompts_catalog as catalog
    
    subject = request.args.get("subject", "")
    item = catalog.get_prompt_by_key(key)
    if not item:
        abort(404)
    
    content = catalog.get_prompt_content(key, subject if subject else None)
    subjects = catalog.get_available_subjects() if item["has_subject_variant"] else []
    
    if request.headers.get("Accept") == "application/json":
        return jsonify({
            "key": key,
            "name": item["name"],
            "description": item["description"],
            "category": item["category"],
            "has_subject_variant": item["has_subject_variant"],
            "subject": subject,
            "content": content,
            "subjects": subjects,
        })
    
    return render_template("admin_prompt_detail.html", item=item, content=content,
                           subject=subject, subjects=subjects)


# ---------- 老师：课程 ----------
def own_course(cid):
    """课程归属校验；临时全局开放时任何老师可访问所有课程。"""
    db = get_db()
    course = db.execute("SELECT * FROM courses WHERE id=?", (cid,)).fetchone()
    if not course:
        abort(404)
    if (g.user["role"] != "admin"
            and not (g.user["role"] == "teacher"
                     and cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True))):
        member = db.execute("SELECT 1 FROM course_teachers WHERE course_id=? AND teacher_id=?",
                            (cid, g.user["id"])).fetchone()
        if not member:
            abort(403)
    return course


def is_course_owner(course):
    """课程创建者（或管理员）才能增删共同管理老师。"""
    return g.user["role"] == "admin" or course["teacher_id"] == g.user["id"]


@_routes.route("/courses")
@role_required("teacher")
def courses():
    from utilities.prompts_subjects import supported_subjects
    scope = "" if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True) else (
        "JOIN course_teachers ct ON ct.course_id=c.id AND ct.teacher_id=?")
    params = () if not scope else (g.user["id"],)
    rows = get_db().execute(f"""
        SELECT c.*,
          (SELECT COUNT(*) FROM enrollments e JOIN users u ON u.id=e.student_id
            WHERE e.course_id=c.id AND u.active=1) AS n_students,
          (SELECT COUNT(*) FROM lectures h WHERE h.course_id=c.id) AS n_lectures,
          (SELECT COUNT(*) FROM exams x WHERE x.course_id=c.id) AS n_exams,
          (SELECT COUNT(*) FROM course_teachers t WHERE t.course_id=c.id) AS n_teachers,
          (c.teacher_id=?) AS is_owner
        FROM courses c {scope}
        WHERE COALESCE(c.workspace_owner_id,0)=0
        ORDER BY c.id DESC""", (g.user["id"], *params)).fetchall()
    work = workload(get_db(), [row["id"] for row in rows])
    return render_template("courses.html", courses=rows, work=work,
                           available_subjects=supported_subjects())


@_routes.route("/exam-workspace")
@role_required("teacher")
def exam_workspace_page():
    """考试包工作台：上传 DOCX/PDF、编辑、补全并分发考试包。"""
    from utilities.prompts_subjects import supported_subjects
    db = get_db()
    return render_template("exam_workspace.html",
                           drafts=exam_workspace.list_drafts(db, g.user["id"], _upload_dir()),
                           available_subjects=supported_subjects())


@_routes.route("/exam-workspace/create", methods=["POST"])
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
    db = get_db()
    course = exam_workspace.ensure_course(db, g.user["id"], subject)
    eid = db.execute(
        "INSERT INTO exams(course_id,title,description,exam_date,full_score) VALUES(?,?,?,?,?)",
        (course["id"], title, request.form.get("description", "").strip(),
         request.form.get("exam_date", "").strip(), full_score)).lastrowid
    db.commit()
    return redirect(url_for("exam_detail", eid=eid))


def _workspace_exam(eid):
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    if not exam_workspace.is_workspace_course(course):
        abort(404)
    return exam, course


@_routes.route("/exam-workspace/<int:eid>/generate", methods=["POST"])
@role_required("teacher")
def exam_workspace_generate(eid):
    """对草稿中尚未补全的题目重新跑 AI 分析（有答案作参考，无答案自动生成）。"""
    exam, _course = _workspace_exam(eid)
    if not json.loads(exam["scope_candidates"] or "[]"):
        flash("请先上传试卷并完成题目识别")
        return redirect(url_for("exam_detail", eid=eid))
    result = _queue_exam_analysis(eid, auto_answer=True)
    if result.get("error"):
        flash(result["error"])
    elif result.get("queued"):
        flash("已开始生成剩余分析内容，可在页面查看进度")
    else:
        flash(result.get("reason") or "没有需要补全的题目")
    return redirect(url_for("exam_detail", eid=eid))


@_routes.route("/exam-workspace/<int:eid>/transfer", methods=["POST"])
@role_required("teacher")
def exam_workspace_transfer(eid):
    """把草稿作为考试包导入到普通课程。"""
    exam, _course = _workspace_exam(eid)
    if not (exam["exam_pdf"] or "").strip():
        flash("该草稿还没有试卷 PDF（DOCX 仅能文字解析）。请先在考试详情中补传 PDF，再传输到课程。")
        return redirect(url_for("exam_detail", eid=eid))
    course_id = request.form.get("course_id", type=int)
    if not course_id:
        flash("请选择目标课程")
        return redirect(url_for("exam_detail", eid=eid))
    target = own_course(course_id)
    if exam_workspace.is_workspace_course(target):
        flash("请选择普通课程作为目标")
        return redirect(url_for("exam_detail", eid=eid))
    db = get_db()
    from utilities.exam_package import import_exam_package
    try:
        bundle = exam_workspace.export_bundle(exam, exam["scope_candidates"] or "[]",
                                              _upload_dir(), db=db, teacher_id=g.user["id"])
    except (ValueError, OSError) as exc:
        flash(f"导出失败：{exc}")
        return redirect(url_for("exam_detail", eid=eid))
    new_id, error = import_exam_package(bundle, _upload_dir(), course_id, db,
                                        teacher_id=g.user["id"])
    if error:
        db.rollback()
        flash(error)
        return redirect(url_for("exam_detail", eid=eid))
    db.commit()
    db.execute("UPDATE exams SET pushed_at=datetime('now','+8 hours'),pushed_kind='transfer' WHERE id=?",
               (eid,))
    db.commit()
    flash("已传输到课程")
    return redirect(url_for("exam_detail", eid=new_id))


@_routes.route("/exam-workspace/<int:eid>/publish-bank", methods=["POST"])
@role_required("teacher")
def exam_workspace_publish_bank(eid):
    """把草稿发布到系统题库；发布时补充学科、年份与考试类型。"""
    exam, _course = _workspace_exam(eid)
    if not (exam["exam_pdf"] or "").strip():
        flash("该草稿还没有试卷 PDF（DOCX 仅能文字解析）。请先在考试详情中补传 PDF，再发布到系统题库。")
        return redirect(url_for("exam_detail", eid=eid))
    subject = request.form.get("subject", "").strip()
    year = request.form.get("year", "").strip()
    exam_type = request.form.get("exam_type", "").strip()
    if not subject or not year or not exam_type:
        flash("发布到系统题库需要补充学科、年份和考试类型")
        return redirect(url_for("exam_detail", eid=eid))
    db = get_db()
    try:
        bundle = exam_workspace.export_bundle(exam, exam["scope_candidates"] or "[]",
                                              _upload_dir(), db=db, teacher_id=g.user["id"])
    except (ValueError, OSError) as exc:
        flash(f"导出失败：{exc}")
        return redirect(url_for("exam_detail", eid=eid))
    db.commit()
    from utilities import system_bank
    metadata = {"subject": subject, "year": year, "exam_type": exam_type,
                "title": exam["title"], "description": exam["description"] or ""}
    try:
        result = system_bank.import_zip_package(
            db, _upload_dir(), bundle, package_name=f"{exam['title']}.zip",
            imported_by=g.user["id"], metadata=metadata)
    except Exception as exc:
        flash(f"发布到系统题库失败：{exc}")
        return redirect(url_for("exam_detail", eid=eid))
    item = result.items[0] if result.items else None
    if item and item.status in ("imported", "duplicate"):
        db.execute("UPDATE exams SET pushed_at=datetime('now','+8 hours'),pushed_kind='publish' "
                   "WHERE id=?", (eid,))
        db.commit()
    if item and item.status == "duplicate":
        flash("该考试包已存在于系统题库（内容重复），未重复导入")
    elif item and item.status == "imported":
        flash(f"已发布到系统题库：{item.subject} · {item.year} · {item.exam_type}，"
              f"共 {item.question_count} 题")
    else:
        flash(f"发布失败：{item.error if item else '系统题库未返回结果'}")
    return redirect(url_for("exam_detail", eid=eid))


@_routes.route("/course/create", methods=["POST"])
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
    db = get_db()
    cid = db.execute("INSERT INTO courses(name,subject,description,teacher_id) VALUES(?,?,?,?)",
                     (name, subject, request.form.get("description", "").strip(),
                      g.user["id"])).lastrowid
    db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
               (cid, g.user["id"]))
    db.commit()
    return redirect(url_for("courses"))


@_routes.route("/course/<oid:cid>/edit", methods=["POST"])
@role_required("teacher", "admin")
def course_edit(cid):
    course = own_course(cid)
    if (not is_course_owner(course)
            and not cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True)):
        abort(403)
    name = request.form.get("name", "").strip()
    if not name:
        flash("课程名称不能为空")
        return redirect(url_for("course_detail", cid=cid))
    subject = request.form.get("subject", "").strip() or course["subject"]
    db = get_db()
    db.execute("UPDATE courses SET name=?, description=?, subject=? WHERE id=?",
               (name, request.form.get("description", "").strip(), subject, cid))
    # 科目变更：清理不再匹配新科目的知识图谱关联
    if subject != course["subject"]:
        db.execute("""
            DELETE FROM course_knowledge_graphs WHERE course_id=? AND graph_id IN (
              SELECT g.id FROM knowledge_graphs g
              WHERE g.id IN (SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?)
                AND g.subject != ?)""",
                   (cid, cid, subject))
        flash(f"课程信息已更新（科目已由「{course['subject']}」改为「{subject}」，"
              f"不匹配的知识图谱关联已自动清理）")
    else:
        flash("课程信息已更新")
    db.commit()
    return redirect(url_for("course_detail", cid=cid))


def _prune_course_exports():
    """清理超过 24 小时的课程备份包。"""
    if not os.path.isdir(cfg.get("EXPORT_DIR")):
        return
    cutoff = time.time() - COURSE_EXPORT_KEEP_HOURS * 3600
    for name in os.listdir(cfg.get("EXPORT_DIR")):
        path = os.path.join(cfg.get("EXPORT_DIR"), name)
        if COURSE_EXPORT_RE.fullmatch(name) and os.path.isfile(path) \
                and os.path.getmtime(path) < cutoff:
            try:
                os.remove(path)
            except OSError:
                log.warning("课程备份清理失败：%s", path)


def _course_exports(cid):
    """列出本课程仍可下载的备份包，新的在前，最多 10 个。"""
    _prune_course_exports()
    items = []
    if not os.path.isdir(cfg.get("EXPORT_DIR")):
        return items
    for name in sorted(os.listdir(cfg.get("EXPORT_DIR")), reverse=True):
        match = COURSE_EXPORT_RE.fullmatch(name)
        path = os.path.join(cfg.get("EXPORT_DIR"), name)
        if not match or int(match.group(1)) != cid or not os.path.isfile(path):
            continue
        items.append({
            "name": name,
            "size": storage.human_size(os.path.getsize(path)),
            "created": datetime.strptime(match.group(2), "%Y%m%d_%H%M%S")
            .replace(tzinfo=BEIJING_TZ).isoformat(sep=" ", timespec="seconds")})
    return items[:10]


def _course_export_lectures(cid):
    """整理课程备份所需的作业、学生提交与批改报告。"""
    db = get_db()
    lectures = db.execute(
        "SELECT id,title,student_pdf,answer_pdf FROM lectures WHERE course_id=? "
        "ORDER BY title COLLATE NOCASE, id", (cid,)).fetchall()
    rows = db.execute("""
        SELECT s.lecture_id, s.student_id, s.file_path, s.report_md,
               u.username, u.display_name
        FROM submissions s
        JOIN users u ON u.id=s.student_id
        JOIN lectures h ON h.id=s.lecture_id
        WHERE h.course_id=? ORDER BY s.id""", (cid,)).fetchall()
    by_lecture = {}
    for row in rows:
        students = by_lecture.setdefault(row["lecture_id"], {})
        student = students.setdefault(row["student_id"], {
            "username": row["username"], "display_name": row["display_name"],
            "files": [], "report_md": ""})
        student["files"].extend(file_list(row["file_path"]))
        if row["report_md"]:
            student["report_md"] = row["report_md"]  # 多次提交时取最新报告
    return [{"title": lecture["title"], "student_pdf": lecture["student_pdf"],
             "answer_pdf": lecture["answer_pdf"],
             "students": list(by_lecture.get(lecture["id"], {}).values())}
            for lecture in lectures]


@_routes.route("/course/<oid:cid>")
@role_required("teacher", "admin")
def course_detail(cid):
    from utilities.prompts_subjects import supported_subjects
    db = get_db()
    course = own_course(cid)
    students = db.execute("""
        SELECT u.id, u.username, u.display_name, u.student_no FROM enrollments e
        JOIN users u ON u.id=e.student_id
        WHERE e.course_id=? AND u.active=1 ORDER BY u.display_name""",
        (cid,)).fetchall()
    candidates = db.execute("""
        SELECT u.id, u.username, u.display_name, u.student_no FROM users u
        WHERE u.role='student' AND u.active=1 AND u.id NOT IN
              (SELECT student_id FROM enrollments WHERE course_id=?)
        ORDER BY u.display_name""", (cid,)).fetchall()
    lectures = db.execute("""
        SELECT h.*,
          (SELECT COUNT(*) FROM submissions s WHERE s.lecture_id=h.id) AS n_subs,
          (SELECT COUNT(*) FROM enrollments e JOIN users u ON u.id=e.student_id
            WHERE e.course_id=h.course_id AND u.active=1) AS n_students
        FROM lectures h WHERE h.course_id=?
        ORDER BY h.title COLLATE NOCASE, h.id""", (cid,)).fetchall()
    plans = db.execute("SELECT * FROM lesson_plans WHERE course_id=? ORDER BY updated_at DESC",
                       (cid,)).fetchall()
    exams = db.execute("""
        SELECT e.*,
          (SELECT COUNT(*) FROM exam_scores s WHERE s.exam_id=e.id AND s.score!='') AS n_scores
        FROM exams e WHERE e.course_id=? ORDER BY e.id DESC""", (cid,)).fetchall()
    teachers = db.execute("""
        SELECT u.id, u.username, u.display_name,
               (u.id=c.teacher_id) AS is_owner
        FROM course_teachers ct JOIN users u ON u.id=ct.teacher_id
        JOIN courses c ON c.id=ct.course_id
        WHERE ct.course_id=? ORDER BY is_owner DESC, u.display_name""", (cid,)).fetchall()
    teacher_candidates = db.execute("""
        SELECT u.id, u.username, u.display_name FROM users u
        WHERE u.role='teacher' AND u.active=1 AND u.id NOT IN
              (SELECT teacher_id FROM course_teachers WHERE course_id=?)
        ORDER BY u.display_name""", (cid,)).fetchall()
    kg_options = [row for row in db.execute("""
        SELECT g.id, g.subject, g.name, g.grade_level,
          (SELECT COUNT(*) FROM kg_nodes n WHERE n.graph_id=g.id) AS n_nodes
        FROM knowledge_graphs g ORDER BY g.subject, g.name COLLATE NOCASE""")
        if row["id"] in _kg_accessible_ids(db, g.user)]
    assigned_kg_ids = {r["graph_id"] for r in db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?", (cid,))}
    return render_template("course.html", course=course, students=students,
                           work=workload(db, [cid], by_lecture=True),
                           candidates=candidates, lectures=lectures, exams=exams,
                           plans=plans, teachers=teachers,
                           teacher_candidates=teacher_candidates,
                           kg_options=kg_options, assigned_kg_ids=assigned_kg_ids,
                           grade_prompts=_prompt_options(cid, "grade"),
                           report_prompts=_prompt_options(cid, "report"),
                           tag_horizontal_prompts=_prompt_options(cid, "tag_horizontal"),
                           tag_vertical_prompts=_prompt_options(cid, "tag_vertical"),
                            exports=_course_exports(cid),
                            can_edit_course=(is_course_owner(course) or cfg.get(
                                "TEMPORARY_GLOBAL_TEACHER_ACCESS", True)),
                            can_manage_teachers=is_course_owner(course),
                            available_subjects=supported_subjects())


@_routes.route("/course/<oid:cid>/radar.json")
@role_required("teacher", "admin")
def course_radar_json(cid):
    """课程学情雷达图数据：按知识模块聚合各作业的正确率。

    返回 {dimensions, class_avg, student?, student_name?}；
    维度是知识点标签的第一级分类，正确率 = 对 / (对 + 半对 + 错)。
    """
    own_course(cid)
    db = get_db()
    student_id = request.args.get("student_id", type=int)

    # 获取所有已发布报告的提交（有知识点标签且已批阅）
    # 按知识模块（标签第一级分类或标签本身）聚合
    rows = db.execute("""
        SELECT qt.tag, q.verdict, s.student_id
        FROM question_tags qt
        JOIN lectures l ON l.id = qt.lecture_id
        JOIN submissions s ON s.lecture_id = l.id AND s.report_published = 1
        JOIN questions q ON q.submission_id = s.id
            AND (q.no = qt.question_no
                 OR CAST(q.no AS TEXT) = CAST(qt.question_no AS TEXT)
                 OR INSTR(qt.question_no, q.no) > 0
                 OR INSTR(q.no, qt.question_no) > 0)
        WHERE l.course_id = ? AND q.verdict IN ('对', '半对', '错')
          AND TRIM(qt.tag) <> ''
    """, (cid,)).fetchall()

    if not rows:
        return jsonify(dimensions=[], class_avg=[], student=None, student_name=None)

    # 按标签聚合（将标签作为模块）
    module_stats = {}  # {module: {class: {right, total}, student: {right, total}}}
    for row in rows:
        tag = str(row["tag"] or "").strip()
        if not tag:
            continue
        # 取标签第一级作为模块（如果标签含有分隔符）
        module = tag.split("/")[0].split("-")[0].split("·")[0].strip()
        if not module:
            module = tag

        if module not in module_stats:
            module_stats[module] = {
                "class": {"right": 0, "total": 0},
                "student": {"right": 0, "total": 0}
            }

        stats = module_stats[module]
        verdict = row["verdict"]
        is_right = 1 if verdict == "对" else 0

        # 班级统计
        stats["class"]["total"] += 1
        stats["class"]["right"] += is_right

        # 学生统计（如果指定了学生）
        if student_id and row["student_id"] == student_id:
            stats["student"]["total"] += 1
            stats["student"]["right"] += is_right

    # 过滤掉样本太少的模块，并限制维度数量 3-8 个
    MIN_SAMPLES = 3
    filtered = [(m, s) for m, s in module_stats.items()
                if s["class"]["total"] >= MIN_SAMPLES]
    filtered.sort(key=lambda x: -x[1]["class"]["total"])

    if len(filtered) < 3:
        return jsonify(dimensions=[], class_avg=[], student=None, student_name=None)

    # 限制为 3-8 个维度
    if len(filtered) > 8:
        filtered = filtered[:8]

    dimensions = [m for m, _ in filtered]
    class_avg = [
        round(s["class"]["right"] / max(s["class"]["total"], 1), 2)
        for _, s in filtered
    ]

    student_data = None
    student_name = None
    if student_id:
        user = db.execute("SELECT display_name FROM users WHERE id = ?",
                          (student_id,)).fetchone()
        if user:
            student_name = user["display_name"]
            student_data = [
                round(s["student"]["right"] / max(s["student"]["total"], 1), 2)
                if s["student"]["total"] > 0 else None
                for _, s in filtered
            ]

    return jsonify(
        dimensions=dimensions,
        class_avg=class_avg,
        student=student_data,
        student_name=student_name
    )


@_routes.route("/course/<oid:cid>/export", methods=["POST"])
@role_required("teacher", "admin")
def course_export_start(cid):
    """生成整个课程的备份 zip 并直接下载，服务器保留 24 小时。"""
    course = own_course(cid)
    _prune_course_exports()
    os.makedirs(cfg.get("EXPORT_DIR"), exist_ok=True)
    stamp = now_beijing().strftime("%Y%m%d_%H%M%S")
    name, n = f"course_{cid}_{stamp}.zip", 2
    path = os.path.join(cfg.get("EXPORT_DIR"), name)
    while os.path.exists(path):
        name = f"course_{cid}_{stamp}_{n}.zip"
        path = os.path.join(cfg.get("EXPORT_DIR"), name)
        n += 1
    try:
        written, missing = course_export.build_course_zip(
            path, course["name"], _course_export_lectures(cid), _upload_dir())
    except Exception:  # noqa: BLE001 导出失败不应留下半截文件
        log.exception("课程备份导出失败 course=%s", cid)
        try:
            os.remove(path)
        except OSError:
            pass
        flash("导出失败，请稍后重试")
        return redirect(url_for("course_detail", cid=cid))
    log.info("课程备份导出 course=%s files=%s missing=%s operator=%s",
             cid, written, missing, g.user["username"])
    download = f"{course_export.safe_component(course['name'], '课程')}_课程备份_{stamp}.zip"
    return send_file(path, as_attachment=True, download_name=download)


@_routes.route("/course/<oid:cid>/export/<name>")
@role_required("teacher", "admin")
def course_export_file(cid, name):
    """下载 24 小时内生成的课程备份包，仅限本课程老师。"""
    course = own_course(cid)
    match = COURSE_EXPORT_RE.fullmatch(name or "")
    if not match or int(match.group(1)) != cid:
        abort(404)
    path = os.path.join(cfg.get("EXPORT_DIR"), name)
    if not os.path.isfile(path):
        abort(404)
    download = (f"{course_export.safe_component(course['name'], '课程')}"
                f"_课程备份_{match.group(2)}.zip")
    return send_file(path, as_attachment=True, download_name=download)


@_routes.route("/course/<oid:cid>/teachers", methods=["POST"])
@role_required("teacher")
def course_teacher_add(cid):
    """把另一名老师加入课程共同管理（仅创建者或管理员可操作）。"""
    course = own_course(cid)
    if not is_course_owner(course):
        abort(403)
    tid = request.form.get("teacher_id", "")
    db = get_db()
    target = db.execute("SELECT id, display_name FROM users WHERE id=? AND role='teacher'",
                        (tid,)).fetchone()
    if not target:
        flash("请选择有效的老师账号")
    else:
        db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
                   (cid, target["id"]))
        db.commit()
        log.info("课程加老师 operator=%s#%s course=%s teacher=%s#%s",
                 g.user["username"], g.user["id"], cid, target["display_name"], target["id"])
        flash(f"已把 {target['display_name']} 加入课程共同管理")
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/course/<oid:cid>/teachers/<oid:tid>/delete", methods=["POST"])
@role_required("teacher")
def course_teacher_remove(cid, tid):
    course = own_course(cid)
    if not is_course_owner(course):
        abort(403)
    if int(tid) == course["teacher_id"]:
        flash("不能移除课程创建者")
        return redirect(url_for("course_detail", cid=cid))
    db = get_db()
    db.execute("DELETE FROM course_teachers WHERE course_id=? AND teacher_id=?", (cid, tid))
    db.commit()
    flash("已移除该共同管理老师")
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/course/<oid:cid>/delete", methods=["POST"])
@role_required("teacher")
def course_delete(cid):
    course = own_course(cid)
    if not is_course_owner(course):
        flash("只有课程创建者可以删除课程")
        return redirect(url_for("course_detail", cid=cid))
    db = get_db()
    deletion.delete_course(db, cid)
    db.commit()
    return redirect(url_for("courses"))


@_routes.route("/course/<oid:cid>/enroll", methods=["POST"])
@role_required("teacher")
def course_enroll(cid):
    db = get_db()
    student_ids = request.form.getlist("student_ids")
    # 保留旧版单值表单，避免现存书签、集成或旧客户端失效。
    if "student_ids" not in request.form:
        student_ids = request.form.getlist("student_id")

    added = already_enrolled = unavailable = 0
    # 锁住选课关系和课程教师关系的写入窗口，避免权限撤销或重复 POST
    # 在验证与插入之间造成越权/重复计数。
    db.execute("BEGIN IMMEDIATE")
    own_course(cid)
    for sid in student_ids:
        try:
            student_id = int(sid)
        except (TypeError, ValueError):
            unavailable += 1
            continue
        target = db.execute(
            "SELECT 1 FROM users WHERE id=? AND role='student' AND active=1",
            (student_id,)).fetchone()
        if not target:
            # 不区分不存在、停用或不是学生，避免泄漏账号状态。
            unavailable += 1
            continue
        if db.execute("SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
                      (cid, student_id)).fetchone():
            already_enrolled += 1
            continue
        inserted = db.execute(
            "INSERT OR IGNORE INTO enrollments(course_id,student_id) VALUES(?,?)",
            (cid, student_id)).rowcount
        if inserted:
            added += 1
        else:
            # 主键约束让并发/重复提交仍然幂等；冲突只计为已存在。
            already_enrolled += 1
    db.commit()
    summary = (f"批量加入结果：新增 {added} 人，已在课程中 {already_enrolled} 人，"
               f"不可用 {unavailable} 项。")
    if not student_ids:
        summary += "请选择至少一名学生后重试。"
    flash(summary)
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/course/<oid:cid>/unenroll/<oid:sid>", methods=["POST"])
@role_required("teacher")
def course_unenroll(cid, sid):
    """把学生移出课程：数据库层面删除该生在本课程内的全部记录（不可恢复）。"""
    own_course(cid)
    db = get_db()
    student = db.execute("SELECT username, display_name FROM users WHERE id=?", (sid,)).fetchone()
    if not student:
        abort(404)
    n_subs, n_questions, n_scores = deletion.unenroll(db, cid, sid)
    db.commit()
    log.info("移出学生 course=%s operator=%s#%s student=%s#%s 提交=%s 题目=%s 成绩=%s",
             cid, g.user["username"], g.user["id"], student["username"], sid,
             n_subs, n_questions, n_scores)
    flash(f"已把 {student['display_name']} 移出课程，"
          f"并删除其在本课程的 {n_subs} 份提交、{n_scores} 条考试成绩（不可恢复）")
    return redirect(url_for("course_detail", cid=cid))


# ---------- 老师：作业 ----------
@_routes.route("/course/<oid:cid>/lecture/create", methods=["POST"])
@role_required("teacher")
def lecture_create(cid):
    own_course(cid)
    title = request.form.get("title", "").strip()
    if not title:
        return redirect(url_for("course_detail", cid=cid))
    # 作业 id 决定附件目录，先校验文件，建好作业后再落盘
    pending = {}
    try:
        for field in ("answer_pdf", "student_pdf"):
            f = request.files.get(field)
            if f and f.filename and allowed_file(f.filename):
                pending[field] = (f, _validate_upload(f))
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("course_detail", cid=cid))

    db = get_db()
    hid = db.execute("INSERT INTO lectures(course_id,title,description,deadline) "
                     "VALUES(?,?,?,?)",
                     (cid, title, request.form.get("description", "").strip(),
                      _deadline_storage(request.form.get("deadline", "")))).lastrowid
    paths = {"answer_pdf": "", "student_pdf": ""}
    for field, (f, fname) in pending.items():
        paths[field] = save_upload(f, cid, hid, filename=fname)
    db.execute("UPDATE lectures SET answer_pdf=?, student_pdf=? WHERE id=?",
               (paths["answer_pdf"], paths["student_pdf"], hid))
    db.commit()
    return redirect(url_for("course_detail", cid=cid))


def _page_list(value):
    """把 "1,3,5-7" 形式的页码串解析成升序页码列表；空值返回 []（表示整份文件）。"""
    out = set()
    for part in re.split(r"[,，、\s]+", str(value or "")):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-~－]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            out.update(range(a, b + 1))
        elif part.isdigit():
            out.add(int(part))
    return sorted(p for p in out if p >= 1)


@_routes.route("/lecture/<oid:hid>")
@role_required("teacher")
def lecture_detail(hid):
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    course = own_course(hw["course_id"])
    try:
        scope_candidates = json.loads(hw["scope_candidates"] or "[]")
        scope_selected = json.loads(hw["scope_selected"] or "[]")
    except (TypeError, ValueError):
        scope_candidates, scope_selected = [], []
    scope_item_count = (len(_scope_items(scope_candidates, scope_selected))
                        if scope_selected else len(_scope_items(scope_candidates)))
    scope_reset_impact = _lecture_scope_reset_impact(db, hid)
    scope_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE lecture_id=? "
        "AND operation_type='scope_analyze' ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
    tag_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE lecture_id=? "
        "AND operation_type='question_tagging' ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
    summary_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE lecture_id=? "
        "AND operation_type='lecture_summary' ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
    horizontal_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE lecture_id=? "
        "AND operation_type='tag_horizontal' ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
    subs = db.execute("""
        SELECT s.*, u.display_name, u.username,
          (SELECT COUNT(*) FROM questions q WHERE q.submission_id=s.id) AS n_questions,
          (SELECT COUNT(*) FROM questions q WHERE q.submission_id=s.id AND q.reviewed=1) AS n_reviewed,
          (SELECT AVG(q.confidence) FROM questions q WHERE q.submission_id=s.id
             AND q.confidence IS NOT NULL) AS ai_confidence,
          (SELECT status FROM ai_operations o WHERE o.submission_id=s.id
             AND o.operation_type='report_generate' ORDER BY o.id DESC LIMIT 1) AS report_job_status
        FROM submissions s
        JOIN users u ON u.id=s.student_id
        WHERE s.lecture_id=? ORDER BY s.created_at DESC""", (hid,)).fetchall()
    students = db.execute("""
        SELECT u.id,u.display_name,u.username,
          (SELECT COUNT(*) FROM submissions s WHERE s.lecture_id=? AND s.student_id=u.id)
            AS submission_count
        FROM enrollments e JOIN users u ON u.id=e.student_id
        WHERE e.course_id=? AND u.active=1 ORDER BY u.display_name""",
                          (hid, course["id"])).fetchall()

    # ---------- 每题统计：对/半对/错/未作答/总人数 ----------
    qstats = db.execute("""
        SELECT q.no,
          SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END)   AS n_right,
          SUM(CASE WHEN q.verdict='半对' THEN 1 ELSE 0 END) AS n_partial,
          SUM(CASE WHEN q.verdict='错' THEN 1 ELSE 0 END)   AS n_wrong,
          SUM(CASE WHEN q.verdict='无法判定' THEN 1 ELSE 0 END) AS n_unknown,
          (SELECT COUNT(*) FROM submissions s WHERE s.lecture_id=? AND
            EXISTS(SELECT 1 FROM questions q2 WHERE q2.submission_id=s.id)) AS n_total_subs,
          GROUP_CONCAT(CASE WHEN q.ai_comment THEN q.ai_comment ELSE NULL END, '||SPLIT||') AS all_comments
        FROM questions q
        JOIN submissions s ON s.id=q.submission_id
        WHERE s.lecture_id=?
        GROUP BY q.no
    """, (hid, hid)).fetchall()
    qstats.sort(key=lambda row: _question_no_key(row["no"]))
    difficulty_by_no = tag_utils.question_difficulty_map(db, hid)["by_no"]
    qstats = [{**dict(row), "difficulty": (difficulty_by_no.get(str(row["no"] or "")) or {}).get("rating")}
              for row in qstats]

    # 顶层汇总
    n_subs = len(subs)
    n_graded = sum(1 for s in subs if s["n_questions"] and s["n_questions"] > 0)
    n_reviewed = sum(1 for s in subs if s["n_questions"] and s["n_reviewed"] >= s["n_questions"])

    # 教师版 PDF 页数与已选页码：只把这些页发给模型，避免整份答案浪费 token
    answer_total = pdf_page_count(os.path.join(_upload_dir(), hw["answer_pdf"])) if hw["answer_pdf"] else 0
    answer_picked = _page_list(hw["answer_pages"])

    acc_by = _accuracy_by_submission(db, [s["id"] for s in subs])
    grade_jobs = {r["submission_id"]: r for r in db.execute(
        "SELECT o.submission_id,o.status,o.error FROM ai_operations o "
        "JOIN (SELECT submission_id,MAX(id) AS max_id FROM ai_operations "
        "WHERE operation_type='grade' GROUP BY submission_id) m ON m.max_id=o.id "
        "JOIN submissions s ON s.id=o.submission_id WHERE s.lecture_id=?", (hid,))}
    tag_by_key = tag_utils.lecture_tags_by_key(db, hid)
    difficulty_by_key = tag_utils.question_difficulty_map(db, hid)["by_key"]
    tag_stats = tag_utils.lecture_stats(db, hid)
    ai_tag_count = db.execute(
        "SELECT COUNT(*) FROM question_tags WHERE lecture_id=? AND source='ai'", (hid,)).fetchone()[0]
    lecture_weak_tags = [s["tag"] for s in tag_stats
                         if s.get("n_wrong", 0) > 0 or s.get("n_partial", 0) > 0]
    lecture_kg_chains = _kg_weakness_chains(db, course["id"], lecture_weak_tags)
    has_kg = bool(_course_graph_ids(db, course["id"]))
    return render_template(
        "lecture.html", hw=hw, course=course, subs=subs, students=students,
        qstats=qstats, n_subs=n_subs, n_graded=n_graded, n_reviewed=n_reviewed,
        answer_total=answer_total, answer_picked=answer_picked,
        scope_item_count=scope_item_count, scope_reset_impact=scope_reset_impact,
        scope_operation=scope_operation, tag_operation=tag_operation,
        summary_operation=summary_operation,
        horizontal_operation=horizontal_operation,
        grade_jobs=grade_jobs,
        grading_active=any(j["status"] in ("queued", "running")
                           for j in grade_jobs.values()),
        acc_by=acc_by, tag_by_key=tag_by_key, tag_stats=tag_stats,
        difficulty_by_key=difficulty_by_key,
        ai_tag_count=ai_tag_count,
        lecture_kg_chains=lecture_kg_chains,
        has_kg=has_kg,
        tag_analysis=tag_utils.latest_analysis(db, "horizontal", lecture_id=hid),
        ai_operations=_ai_operation_history(lecture_id=hid, limit=8))


# ---------- 批量复核 ----------
@_routes.route("/lecture/<oid:hid>/batch-review")
@role_required("teacher")
def lecture_batch_review(hid):
    """按题批量复核页面：同一道题显示全班所有学生的作答。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    course = own_course(hw["course_id"])
    try:
        scope_candidates = json.loads(hw["scope_candidates"] or "[]")
        scope_selected = json.loads(hw["scope_selected"] or "[]")
    except (TypeError, ValueError):
        scope_candidates, scope_selected = [], []
    # 获取所有题号列表
    questions_list = _scope_items(scope_candidates, scope_selected) if scope_selected else _scope_items(scope_candidates)
    if not questions_list:
        flash("请先上传答案 PDF 并划定作业范围")
        return redirect(url_for("lecture_detail", hid=hid))
    # 统计已批改的提交数
    n_graded = db.execute("""
        SELECT COUNT(DISTINCT s.id) FROM submissions s
        JOIN questions q ON q.submission_id = s.id
        WHERE s.lecture_id = ?
    """, (hid,)).fetchone()[0]
    if not n_graded:
        flash("还没有完成 AI 批阅的作业，无法进行批量复核")
        return redirect(url_for("lecture_detail", hid=hid))
    return render_template(
        "batch_review.html", hw=hw, course=course,
        questions_list=questions_list,
        n_graded=n_graded,
        tag_by_key=tag_utils.lecture_tags_by_key(db, hid))


@_routes.route("/lecture/<oid:hid>/batch-review/question/<path:qno>")
@role_required("teacher")
def lecture_batch_review_question(hid, qno):
    """获取某题全班作答数据（JSON API）。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        return {"ok": False, "error": "作业不存在"}, 404
    own_course(hw["course_id"])
    # 获取所有学生对该题的作答
    rows = db.execute("""
        SELECT q.id AS question_id, q.no, q.ocr_text, q.standard_answer, q.verdict,
               q.note, q.reviewed, q.confidence, q.ai_comment, q.calc_in_range,
               s.id AS submission_id, s.student_id, s.file_path,
               u.display_name, u.username
        FROM questions q
        JOIN submissions s ON s.id = q.submission_id
        JOIN users u ON u.id = s.student_id
        WHERE s.lecture_id = ? AND q.no = ?
        ORDER BY u.display_name
    """, (hid, qno)).fetchall()
    # 获取该题的题干（从 scope_candidates 中提取）
    try:
        scope_candidates = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        scope_candidates = []
    stem = ""
    standard_answer = ""
    for q in scope_candidates:
        if q.get("no") == qno or q.get("key") == qno:
            stem = q.get("stem", "")
            break
        # 检查子题
        for part in (q.get("subquestions") or []):
            part_key = part.get("key") or f"{q.get('key', q.get('no'))}.{scope_candidates.index(q) + 1}"
            if part.get("no") == qno or part_key == qno:
                stem = part.get("stem", "")
                break
    # 计算统计信息
    total = len(rows)
    reviewed_count = sum(1 for r in rows if r["reviewed"])
    high_confidence_count = sum(1 for r in rows if r["confidence"] is not None and r["confidence"] >= 0.8)
    avg_confidence = None
    confidences = [r["confidence"] for r in rows if r["confidence"] is not None]
    if confidences:
        avg_confidence = sum(confidences) / len(confidences)
    # 判定统计
    verdict_stats = {"对": 0, "半对": 0, "错": 0, "无法判定": 0, "": 0}
    for r in rows:
        v = r["verdict"] or ""
        if v in verdict_stats:
            verdict_stats[v] += 1
        else:
            verdict_stats[""] += 1
    # 获取标准答案（从第一个有标准答案的记录中取）
    for r in rows:
        if r["standard_answer"]:
            standard_answer = r["standard_answer"]
            break
    students = []
    for r in rows:
        students.append({
            "question_id": r["question_id"],
            "submission_id": r["submission_id"],
            "student_id": r["student_id"],
            "display_name": r["display_name"],
            "username": r["username"],
            "ocr_text": r["ocr_text"] or "",
            "verdict": r["verdict"] or "",
            "note": r["note"] or "",
            "reviewed": bool(r["reviewed"]),
            "confidence": r["confidence"],
            "ai_comment": r["ai_comment"] or "",
            "calc_in_range": bool(r["calc_in_range"]),
        })
    return {
        "ok": True,
        "question_no": qno,
        "stem": stem,
        "standard_answer": standard_answer,
        "total": total,
        "reviewed_count": reviewed_count,
        "high_confidence_count": high_confidence_count,
        "avg_confidence": avg_confidence,
        "verdict_stats": verdict_stats,
        "students": students,
    }


@_routes.route("/lecture/<oid:hid>/batch-review/confirm", methods=["POST"])
@role_required("teacher")
def lecture_batch_review_confirm(hid):
    """批量确认：将指定题目的所有未复核记录标记为已复核。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        return {"ok": False, "error": "作业不存在"}, 404
    own_course(hw["course_id"])
    payload = request.get_json(silent=True) or {}
    qno = payload.get("question_no", "")
    # 仅确认高信心题目
    high_confidence_only = payload.get("high_confidence_only", False)
    confidence_threshold = float(payload.get("confidence_threshold", 0.8))
    if not qno:
        return {"ok": False, "error": "缺少题号"}
    # 构建查询条件
    if high_confidence_only:
        affected = db.execute("""
            UPDATE questions SET reviewed = 1
            WHERE id IN (
                SELECT q.id FROM questions q
                JOIN submissions s ON s.id = q.submission_id
                WHERE s.lecture_id = ? AND q.no = ? AND q.reviewed = 0
                AND q.confidence IS NOT NULL AND q.confidence >= ?
            )
        """, (hid, qno, confidence_threshold)).rowcount
    else:
        affected = db.execute("""
            UPDATE questions SET reviewed = 1
            WHERE id IN (
                SELECT q.id FROM questions q
                JOIN submissions s ON s.id = q.submission_id
                WHERE s.lecture_id = ? AND q.no = ? AND q.reviewed = 0
            )
        """, (hid, qno)).rowcount
    # 同时更新 submission 的 review_skipped 状态
    db.execute("""
        UPDATE submissions SET review_skipped = 0
        WHERE id IN (
            SELECT DISTINCT s.id FROM submissions s
            JOIN questions q ON q.submission_id = s.id
            WHERE s.lecture_id = ? AND q.no = ?
        )
    """, (hid, qno))
    db.commit()
    log.info("批量确认复核 lecture=%s question=%s affected=%s high_confidence_only=%s",
             hid, qno, affected, high_confidence_only)
    return {"ok": True, "affected": affected}


@_routes.route("/lecture/<oid:hid>/batch-review/update", methods=["POST"])
@role_required("teacher")
def lecture_batch_review_update(hid):
    """批量修改判定：将指定题目的所有记录修改为某个判定。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        return {"ok": False, "error": "作业不存在"}, 404
    own_course(hw["course_id"])
    payload = request.get_json(silent=True) or {}
    qno = payload.get("question_no", "")
    verdict = payload.get("verdict", "")
    mark_reviewed = payload.get("mark_reviewed", False)
    # 可选：仅更新特定学生的记录
    question_ids = payload.get("question_ids", [])
    if not qno:
        return {"ok": False, "error": "缺少题号"}
    if verdict not in ("", "对", "半对", "错", "无法判定"):
        return {"ok": False, "error": "无效的判定值"}
    if not isinstance(question_ids, list):
        return {"ok": False, "error": "题目记录必须是列表"}, 400
    if question_ids:
        try:
            if any(isinstance(value, bool) or not isinstance(value, (int, str))
                   or not str(value).strip().isdecimal() for value in question_ids):
                raise ValueError
            ids = sorted({int(value) for value in question_ids})
            if not ids or ids[0] <= 0 or len(ids) > 500:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "error": "题目记录编号无效"}, 400
        placeholders = ",".join("?" * len(ids))
        # 教师可以全局操作，但一次请求仍只能修改 URL 指定讲次/题号的记录。
        scoped = db.execute(
            f"SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            f"WHERE s.lecture_id=? AND q.no=? AND q.id IN ({placeholders})",
            (hid, qno, *ids)).fetchall()
        if len(scoped) != len(ids):
            return {"ok": False, "error": "所选记录不属于本讲次的当前题目"}, 400
        reviewed_sql = ", reviewed=1" if mark_reviewed else ""
        affected = db.execute(
            f"UPDATE questions SET verdict=?{reviewed_sql} WHERE id IN "
            f"(SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            f"WHERE s.lecture_id=? AND q.no=? AND q.id IN ({placeholders}))",
            (verdict, hid, qno, *ids)).rowcount
    else:
        # 更新该题所有记录
        if mark_reviewed:
            affected = db.execute("""
                UPDATE questions SET verdict = ?, reviewed = 1
                WHERE id IN (
                    SELECT q.id FROM questions q
                    JOIN submissions s ON s.id = q.submission_id
                    WHERE s.lecture_id = ? AND q.no = ?
                )
            """, (verdict, hid, qno)).rowcount
        else:
            affected = db.execute("""
                UPDATE questions SET verdict = ?
                WHERE id IN (
                    SELECT q.id FROM questions q
                    JOIN submissions s ON s.id = q.submission_id
                    WHERE s.lecture_id = ? AND q.no = ?
                )
            """, (verdict, hid, qno)).rowcount
    db.commit()
    log.info("批量修改判定 lecture=%s question=%s verdict=%s affected=%s",
             hid, qno, verdict, affected)
    return {"ok": True, "affected": affected}


@_routes.route("/lecture/<oid:hid>/upload-for", methods=["POST"])
@role_required("teacher")
def lecture_upload_for(hid):
    """老师代学生上传：把扫描件记到指定学生的提交里，后续照样走 AI 批阅。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    course = own_course(hw["course_id"])
    student_id = request.form.get("student_id", type=int)
    enrolled = db.execute("SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
                          (course["id"], student_id)).fetchone()
    if not student_id or not enrolled:
        flash("请选择本课程的学生")
        return redirect(url_for("lecture_detail", hid=hid))
    existing_ids = [row[0] for row in db.execute(
        "SELECT id FROM submissions WHERE lecture_id=? AND student_id=? ORDER BY id",
        (hid, student_id))]
    attempt_offset = _submission_attempt_offset(db, hid, student_id) if existing_ids else 0
    if existing_ids and request.form.get("confirm_replace") != str(student_id):
        flash(f"该学生在本讲已有 {len(existing_ids)} 份提交；请确认覆盖全部历史提交后重新上传。")
        return redirect(url_for("lecture_detail", hid=hid))
    if any(_submission_grade_active(db, sid) for sid in existing_ids):
        flash("该学生的提交仍有批阅或报告任务在后台运行，暂时不能覆盖；请稍后重试。")
        return redirect(url_for("lecture_detail", hid=hid))
    files = [f for f in (request.files.getlist("files") or request.files.getlist("file"))
             if f and f.filename]
    if not files:
        flash("请选择要上传的作业图片或 PDF")
        return redirect(url_for("lecture_detail", hid=hid))
    if len(files) > 20:
        flash("一次最多上传 20 个文件，请合并或分次上传")
        return redirect(url_for("lecture_detail", hid=hid))
    try:
        prepared = [(f, _validate_upload(f)) for f in files]
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("lecture_detail", hid=hid))
    names = [save_upload(f, course["id"], hid, student_id, filename=fname)
             for f, fname in prepared]
    stored = names[0] if len(names) == 1 else json.dumps(names, ensure_ascii=False)
    if existing_ids:
        deletion.delete_submissions(db, "lecture_id=? AND student_id=?", (hid, student_id))
    cur = db.execute("INSERT INTO submissions(lecture_id,student_id,file_path,prior_attempts) "
                     "VALUES(?,?,?,?)", (hid, student_id, stored, attempt_offset))
    db.commit()
    student = db.execute("SELECT display_name FROM users WHERE id=?", (student_id,)).fetchone()
    log.info("老师代传作业 lecture=%s student=%s files=%s operator=%s",
             hid, student_id, len(names), g.user["username"])
    replaced = f"，已覆盖 {len(existing_ids)} 份历史提交" if existing_ids else ""
    if _auto_enqueue_submission(cur.lastrowid):
        flash(f"已替 {student['display_name']} 上传 {len(names)} 个文件{replaced}，已自动进入批改队列。")
    else:
        flash(f"已替 {student['display_name']} 上传 {len(names)} 个文件{replaced}，可点「AI 批阅」开始批改")
    return redirect(url_for("lecture_detail", hid=hid))



@_routes.route("/lecture/<oid:hid>/edit", methods=["POST"])
@role_required("teacher")
def lecture_edit(hid):
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    title = request.form.get("title", "").strip()
    if title:
        db.execute("UPDATE lectures SET title=?, description=?, deadline=? WHERE id=?",
                   (title, request.form.get("description", "").strip(),
                    _deadline_storage(request.form.get("deadline", "")), hid))
        db.commit()
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/answer", methods=["POST"])
@role_required("teacher")
def lecture_answer(hid):
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    f = request.files.get("answer_pdf")
    if f and f.filename and allowed_file(f.filename):
        if _lecture_scope_reset_busy(db, hid, hw["course_id"]):
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再更换教师版答案。")
            return redirect(url_for("lecture_detail", hid=hid))
        impact = _lecture_scope_reset_impact(db, hid)
        if impact["has_derived"] and request.form.get("confirm_scope_reset") != "1":
            flash(f"更换教师版答案将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请重新选择文件并确认。")
            return redirect(url_for("lecture_detail", hid=hid))
        try:
            name = save_upload(f, hw["course_id"], hid)
        except ValueError as e:
            flash(str(e))
            return redirect(url_for("lecture_detail", hid=hid))
        with _scope_analysis_lock:
            _advance_scope_analysis_generation(hid)
            _invalidate_lecture_scope_results(db, hid, hw["course_id"])
            db.execute("UPDATE lectures SET answer_pdf=?, answer_pages='', "
                        "scope_candidates='', scope_selected='' WHERE id=?", (name, hid))
            db.commit()
        flash("教师版答案已更新；旧题目范围与批阅结果已作废，请重新生成题目清单。")
    return redirect(url_for("lecture_detail", hid=hid))


def _answer_pages_note(picked, total):
    """页码保存结果的提示文案，成功生成题目清单后会拼在前面。"""
    if not picked:
        return f"已清除页码限制：将发送教师版 PDF 的全部 {total} 页。"
    if len(picked) == total:
        return f"已保存页码：全部 {total} 页（与不限制相同）。"
    return f"已保存页码：{len(picked)}/{total} 页，只发送这些页。"


def _candidate_parts(candidate):
    parts = candidate.get("subquestions") or []
    return [part for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []


def _scope_items(candidates, selected_keys=None):
    """展平范围里的独立批改项；小问带上母题题干作为匹配/标签上下文。"""
    selected = None if selected_keys is None else {str(key) for key in selected_keys}
    items = []
    for index, parent in enumerate(candidates or [], 1):
        if not isinstance(parent, dict):
            continue
        parent_key = str(parent.get("key") or parent.get("no") or "").strip()
        parent_no = str(parent.get("no") or index).strip()
        parent_stem = str(parent.get("stem") or "").strip()
        parts = _candidate_parts(parent)
        if parts:
            for part_index, part in enumerate(parts, 1):
                key = str(part.get("key") or f"{parent_key}.{part_index}").strip()
                if selected is not None and parent_key not in selected and key not in selected:
                    continue
                child_stem = str(part.get("stem") or "").strip()
                combined = "\n".join(x for x in (parent_stem, child_stem) if x)
                items.append({
                    **part, "key": key,
                    "no": str(part.get("no") or f"{parent_no}.{part_index}"),
                    "parent_key": parent_key, "parent_no": parent_no,
                    "parent_stem": parent_stem, "stem": child_stem,
                    "combined_stem": combined,
                    "hint": str(part.get("hint") or parent.get("hint") or ""),
                    "source_no": str(part.get("source_no") or "").strip(),
                    "parent_source_no": str(parent.get("source_no") or "").strip(),
                })
        elif selected is None or parent_key in selected:
            # Legacy flat scope rows are treated as standalone items until regenerated.
            items.append({**parent, "key": parent_key, "no": parent_no,
                          "parent_key": "", "parent_no": "", "parent_stem": "",
                          "combined_stem": parent_stem,
                          "source_no": str(parent.get("source_no") or "").strip()})
    return items


def _normalize_scope_selection(candidates, raw_keys):
    """保存选择状态：全选子项收敛为母题 key，部分选择保留独立小问 key。"""
    raw = {str(key).strip() for key in raw_keys if str(key).strip()}
    normalized = []
    for parent in candidates or []:
        if not isinstance(parent, dict):
            continue
        parent_key = str(parent.get("key") or parent.get("no") or "").strip()
        parts = _candidate_parts(parent)
        if parts:
            part_keys = [str(part.get("key") or f"{parent_key}.{i}").strip()
                         for i, part in enumerate(parts, 1)]
            chosen_parts = [key for key in part_keys if key in raw]
            if parent_key in raw or (part_keys and len(chosen_parts) == len(part_keys)):
                normalized.append(parent_key)
            else:
                normalized.extend(chosen_parts)
        elif parent_key in raw:
            normalized.append(parent_key)
    return normalized


def _group_submission_questions(questions, candidates, selected_keys=None):
    """按范围里的母题结构把逐题记录分组；没有小问的题仍是独立条目。"""
    scope_by_no = {str(item["no"]): item
                   for item in _scope_items(candidates, selected_keys)}
    groups, grouped = [], {}
    for row in questions:
        question = dict(row)
        item = scope_by_no.get(str(question.get("no") or ""), {})
        parent_no = str(item.get("parent_no") or "")
        question["parent_no"] = parent_no
        question["stem"] = str(item.get("stem") or item.get("combined_stem") or "")
        if parent_no:
            group = grouped.get(parent_no)
            if group is None:
                group = {"parent_no": parent_no,
                         "parent_stem": str(item.get("parent_stem") or ""),
                         "questions": [], "grouped": True}
                grouped[parent_no] = group
                groups.append(group)
            group["questions"].append(question)
        else:
            groups.append({"parent_no": question.get("no") or "",
                           "parent_stem": question["stem"],
                           "questions": [question], "grouped": False})
    return groups


def _lecture_scope_reset_impact(db, lecture_id):
    row = db.execute(
        "SELECT COUNT(*) AS submissions, "
        "SUM(CASE WHEN EXISTS(SELECT 1 FROM questions q WHERE q.submission_id=s.id) "
        "OR COALESCE(s.report_md,'')<>'' OR COALESCE(s.ai_summary,'')<>'' "
        "OR s.report_published=1 OR s.status='已批改' THEN 1 ELSE 0 END) AS graded, "
        "(SELECT COUNT(*) FROM questions q JOIN submissions qs ON qs.id=q.submission_id "
        " WHERE qs.lecture_id=?) AS questions, "
        "(SELECT COUNT(*) FROM question_tags WHERE lecture_id=?) AS tags, "
        "(SELECT COUNT(*) FROM tag_analyses WHERE lecture_id=?) AS analyses, "
        "(SELECT COUNT(*) FROM student_weak_points w WHERE w.status_lecture_id=? "
        " OR EXISTS(SELECT 1 FROM submissions ws WHERE ws.lecture_id=? "
        " AND ws.id=w.source_submission_id)) AS weak_points, "
        "(SELECT summary_md FROM lectures WHERE id=?) AS summary_md "
        "FROM submissions s WHERE s.lecture_id=?",
        (lecture_id, lecture_id, lecture_id, lecture_id, lecture_id, lecture_id,
         lecture_id)).fetchone()
    return {**dict(row), "has_derived": bool(
        row["graded"] or row["tags"] or row["analyses"] or row["weak_points"]
        or row["summary_md"])}


def _lecture_scope_reset_busy(db, lecture_id, course_id):
    """范围重置前阻止后台任务晚到写回旧题目结果或分析。"""
    return db.execute(
        "SELECT operation_type FROM ai_operations WHERE status IN ('queued','running') "
        "AND ((lecture_id=? AND operation_type IN "
        "('grade','report_generate','tag_horizontal','lecture_summary')) "
        "OR (course_id=? AND operation_type='tag_vertical')) LIMIT 1",
        (lecture_id, course_id)).fetchone()


def _invalidate_lecture_scope_results(db, lecture_id, course_id):
    """确认范围变更后清除该讲派生批阅，并按其他已发布作业重算薄弱点。"""
    submissions = db.execute(
        "SELECT s.id,s.student_id,s.status,s.report_md,s.report_detail,s.report_published,s.ai_summary "
        "FROM submissions s WHERE s.lecture_id=?", (lecture_id,)).fetchall()
    submission_ids = [row["id"] for row in submissions]
    graded_rows = [row for row in submissions if
                   row["status"] == "已批改" or row["report_published"] or row["report_md"] or
                   row["report_detail"] or row["ai_summary"] or db.execute(
                       "SELECT 1 FROM questions WHERE submission_id=? LIMIT 1",
                       (row["id"],)).fetchone()]
    graded_ids = [row["id"] for row in graded_rows]
    student_ids = sorted({row["student_id"] for row in graded_rows})
    tags = {row["tag"] for row in db.execute(
        "SELECT DISTINCT tag FROM question_tags WHERE lecture_id=? AND TRIM(tag)<>''",
        (lecture_id,)).fetchall()}
    tags.update(row["tag"] for row in db.execute(
        "SELECT DISTINCT tag FROM student_weak_points w WHERE w.course_id=? "
        "AND TRIM(w.tag)<>'' AND (w.status_lecture_id=? OR "
        "EXISTS(SELECT 1 FROM submissions s WHERE s.lecture_id=? "
        "AND s.id=w.source_submission_id))", (course_id, lecture_id, lecture_id)).fetchall())

    if submission_ids:
        marks = ",".join("?" for _ in submission_ids)
        db.execute(
            f"DELETE FROM student_question_reviews WHERE question_id IN "
            f"(SELECT id FROM questions WHERE submission_id IN ({marks}))", submission_ids)
        db.execute(f"DELETE FROM questions WHERE submission_id IN ({marks})", submission_ids)
        if graded_ids:
            graded_marks = ",".join("?" for _ in graded_ids)
            db.execute(
                f"UPDATE submissions SET status='已提交',score='',feedback='',grader='',ai_summary='',"
                f"report_md='',report_detail='',report_published=0,review_skipped=0,"
                f"updated_at=CURRENT_TIMESTAMP "
                f"WHERE id IN ({graded_marks})", graded_ids)

    # 问题编号/结构改变后，旧的 AI 和手动题目标签、作业/全班分析都不再可靠。
    db.execute("DELETE FROM question_tags WHERE lecture_id=?", (lecture_id,))
    db.execute("DELETE FROM question_assessments WHERE lecture_id=?", (lecture_id,))
    db.execute("DELETE FROM tag_analyses WHERE lecture_id=?", (lecture_id,))
    if student_ids:
        marks = ",".join("?" for _ in student_ids)
        db.execute(
            f"DELETE FROM tag_analyses WHERE kind='vertical' AND course_id=? "
            f"AND student_id IN ({marks})", (course_id, *student_ids))
    db.execute("UPDATE lectures SET summary_md='',summary_at='',tags_generated_scope='' "
               "WHERE id=?", (lecture_id,))

    # 旧提交不再公开；对每位受影响学生，仅清掉这些标签在本课程已无公开来源的卡片，
    # 其余标签依据其他已发布作业重算，保留学生备注和复习状态。
    for student_id in student_ids:
        attempts = _weak_latest_attempts(db, student_id, course_id)
        totals = _weak_tag_totals(attempts)
        latest_source = {}
        for attempt in attempts:
            for tag in attempt["tags"]:
                if attempt["submission_id"] > latest_source.get(tag, 0):
                    latest_source[tag] = attempt["submission_id"]
        for tag in tags:
            existing = db.execute(
                "SELECT * FROM student_weak_points WHERE student_id=? AND course_id=? AND tag=?",
                (student_id, course_id, tag)).fetchone()
            if not existing:
                continue
            right, partial, wrong, total = totals.get(tag, (0, 0, 0, 0))
            if not total:
                db.execute("DELETE FROM student_weak_points WHERE id=?", (existing["id"],))
                continue
            source = latest_source.get(tag, 0)
            source_lecture = db.execute(
                "SELECT lecture_id FROM submissions WHERE id=?", (source,)).fetchone()
            status_lecture_id = existing["status_lecture_id"] or 0
            if status_lecture_id == lecture_id:
                status_lecture_id = source_lecture["lecture_id"] if source_lecture else 0
            db.execute(
                "UPDATE student_weak_points SET source_submission_id=?,wrong_count=?,"
                "partial_count=?,right_count=?,total_count=?,right_streak=0,"
                "status_lecture_id=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (source, wrong, partial, right, total, status_lecture_id, existing["id"]))
    return len(submissions)


# 同一讲的答案/页码每次变更都会推进代次。队列任务写回时同时校验代次和
# 数据库中的答案配置，避免任务迟到，或配置改回原值后仍写入过期清单。
_scope_analysis_lock = threading.RLock()
_scope_analysis_generations = {}


def _advance_scope_analysis_generation(lecture_id):
    _scope_analysis_generations[lecture_id] = (
        _scope_analysis_generations.get(lecture_id, 0) + 1)
    return _scope_analysis_generations[lecture_id]


def _course_label(course):
    """课程名称 + 简介，用作分析提示词里的「学科与课程」。"""
    name = course["name"] or ""
    desc = (course["description"] or "").strip() if "description" in course.keys() else ""
    return f"{name}（{desc}）" if desc else name


def _ai_endpoint(teacher_id):
    """取当前可用的 AI 配置；不可用时返回 (\"\", \"\", \"\", 原因)。"""
    if get_setting(teacher_id, "ai_demo") == "1":
        return "", "", "", "演示模式不会调用 AI"
    block = _offpeak_block_if_enabled(teacher_id)
    if block:
        return "", "", "", block
    api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
    api_key = get_setting(teacher_id, "ai_api_key")
    model = get_setting(teacher_id, "ai_model")
    if not api_url or not api_key or not model:
        return "", "", "", "尚未配置 AI 接口"
    return api_url, api_key, model, ""


def _generate_question_tags(hw, keys):
    """异步给作业范围内勾选的题目生成知识点标签。

    返回 (标签数或 None, 错误提示)；入队成功时返回 (None, None)，
    调用方只需提示「已加入后台队列」。
    """
    db = get_db()
    try:
        cands = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        cands = []
    picked = [{**item, "stem": item.get("combined_stem") or item.get("stem") or ""}
              for item in _scope_items(cands, keys)]
    if not picked:
        return 0, "没有找到勾选的题目，请重新生成题目清单"
    if not hw["answer_pdf"]:
        return 0, "教师版标准答案缺失，无法生成知识点标签"
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        return 0, err
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_tagging")
    answer_pdf = hw["answer_pdf"]
    answer_pages = hw["answer_pages"]
    lecture_id = hw["id"]
    scope_selected = hw["scope_selected"] or ""
    generated_scope = tag_scope_signature(keys)
    generation = _scope_analysis_generations.get(lecture_id, 0)
    course_id = hw["course_id"]
    teacher_id = g.user["id"]
    # 优先沿用课程图谱已有节点名，减少生成后又匹配不上图谱的情况
    kg_node_names = [n["name"] for n in _course_kg_nodes(db, course_id)]

    def runner(database, operation):
        try:
            rows, run_err = analyze_question_tags(
                os.path.join(_upload_dir(), answer_pdf), picked,
                api_url, api_key, model, pages=_page_list(answer_pages),
                usage_hook=operation["usage_hook"], max_tokens=max_tokens,
                candidate_nodes=kg_node_names)
        except Exception as e:  # noqa: BLE001
            _finish_ai_operation(operation, "failed", str(e))
            log.exception("生成知识点标签失败 lecture=%s", lecture_id)
            return
        if run_err:
            _finish_ai_operation(operation, "failed", run_err)
            return
        with _scope_analysis_lock:
            current = database.execute(
                "SELECT answer_pdf,answer_pages,scope_selected FROM lectures WHERE id=?",
                (lecture_id,)).fetchone()
            try:
                current_scope = json.loads(current["scope_selected"] or "[]") if current else []
            except (TypeError, ValueError):
                current_scope = []
            if (not current or _scope_analysis_generations.get(lecture_id, 0) != generation
                    or (current["answer_pdf"] or "") != answer_pdf
                    or (current["answer_pages"] or "") != answer_pages
                    or set(map(str, current_scope)) != set(map(str, keys))
                    or tag_scope_signature(current_scope) != generated_scope):
                _finish_ai_operation(
                    operation, "failed", "答案、页码或作业范围已更改，已忽略过期知识点标签")
                return
            database.execute("DELETE FROM question_tags WHERE lecture_id=? AND source='ai'",
                             (lecture_id,))
            # Refresh AI estimates after a successful run, but preserve any
            # teacher-set manual override in manual_difficulty.
            database.execute("UPDATE question_assessments SET difficulty=NULL "
                             "WHERE lecture_id=?", (lecture_id,))
            database.execute("DELETE FROM question_assessments WHERE lecture_id=? "
                             "AND difficulty IS NULL AND manual_difficulty IS NULL",
                             (lecture_id,))
            # 老师手动维护的标签优先：重新标注时不再重复写入同名标签。
            # 手动标签按题号保存（题目清单重建后 q0/q1 可能指向别的题），所以按题号比对。
            manual = {(str(r["question_no"]), r["tag"]) for r in database.execute(
                "SELECT question_no,tag FROM question_tags"
                " WHERE lecture_id=? AND source='manual'", (lecture_id,))}
            count = 0
            for row in rows:
                if row.get("difficulty") is not None:
                    database.execute(
                        "INSERT INTO question_assessments(lecture_id,question_key,question_no,difficulty) "
                        "VALUES(?,?,?,?) ON CONFLICT(lecture_id,question_key) DO UPDATE SET "
                        "question_no=excluded.question_no,difficulty=excluded.difficulty,"
                        "updated_at=CURRENT_TIMESTAMP",
                        (lecture_id, row["key"], row["no"], row["difficulty"]))
                seen = set()
                for tag in row["tags"]:
                    if tag in seen or (str(row["no"]), tag) in manual:
                        continue
                    seen.add(tag)
                    database.execute(
                        "INSERT INTO question_tags(lecture_id,question_key,question_no,tag,"
                        "category,source) VALUES(?,?,?,?,?,'ai')",
                        (lecture_id, row["key"], row["no"], tag, row["category"]))
                    count += 1
            database.execute("UPDATE lectures SET tags_generated_scope=? WHERE id=?",
                             (generated_scope, lecture_id))
            _finish_ai_operation(operation, "success")
            log.info("生成知识点标签 lecture=%s 题数=%s 标签数=%s", lecture_id, len(rows), count)
        # 先前因缺少标签而等待的学生提交，现在满足条件后立即尝试自动批改。
        _grading_queue.auto_enqueue_lecture(lecture_id)

    operation, queue_err = _ai_task_queue.submit(
        teacher_id, "question_tagging", model=model, runner=runner,
        course_id=course_id, lecture_id=lecture_id,
        dedup_key=f"question_tagging|{lecture_id}")
    if queue_err:
        return 0, queue_err
    return None, None


@_routes.route("/lecture/<oid:hid>/answer/pages", methods=["POST"])
@role_required("teacher")
def lecture_answer_pages(hid):
    """保存教师版页码并重提题目清单；确认后先作废该讲旧批阅。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    total = pdf_page_count(os.path.join(_upload_dir(), hw["answer_pdf"])) if hw["answer_pdf"] else 0
    if not total:
        flash("暂时无法读取教师版 PDF 页数，请刷新页面后重试；若持续失败，请联系管理员查看服务日志。")
        return redirect(url_for("lecture_detail", hid=hid))
    picked = sorted({int(v) for v in request.form.getlist("page")
                     if v.isdigit() and 1 <= int(v) <= total})
    stored_pages = ",".join(str(p) for p in picked)
    with _scope_analysis_lock:
        current = db.execute(
            "SELECT answer_pdf,answer_pages,scope_candidates FROM lectures WHERE id=?",
            (hid,)).fetchone()
        if not current or current["answer_pdf"] != hw["answer_pdf"]:
            flash("教师版答案已更新，请重新选择页码。")
            return redirect(url_for("lecture_detail", hid=hid))
        impact = _lecture_scope_reset_impact(db, hid)
        if _lecture_scope_reset_busy(db, hid, hw["course_id"]):
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再重设范围。")
            return redirect(url_for("lecture_detail", hid=hid))
        if impact["has_derived"] and request.form.get("confirm_scope_reset") != "1":
            flash(f"重新提取题目清单将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请回到本页再次操作并确认。")
            return redirect(url_for("lecture_detail", hid=hid))
        # 每次重提清单都推进代次，晚到的抽取/标签任务不得写回旧结构。
        generation = _advance_scope_analysis_generation(hid)
        _invalidate_lecture_scope_results(db, hid, hw["course_id"])
        db.execute("UPDATE lectures SET answer_pages=?,scope_candidates='',scope_selected='' "
                   "WHERE id=?", (stored_pages, hid))
        db.commit()
    note = _answer_pages_note(picked, total)
    note += " 旧题目范围和批阅结果已作废，待新清单生成后重新选择。"
    teacher_id = g.user["id"]
    if get_setting(teacher_id, "ai_demo") == "1":
        flash(f"{note} 演示模式不会调用 AI，无法生成题目清单。")
        return redirect(url_for("lecture_detail", hid=hid))
    block = _offpeak_block_if_enabled(teacher_id)
    if block:
        flash(f"{note} {block}")
        return redirect(url_for("lecture_detail", hid=hid))
    api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
    api_key = get_setting(teacher_id, "ai_api_key")
    model = get_setting(teacher_id, "ai_model")
    if not api_url or not api_key or not model:
        flash(f"{note} 尚未配置 AI 接口，无法生成题目清单。")
        return redirect(url_for("lecture_detail", hid=hid))
    max_tokens = _get_max_tokens(teacher_id, "max_tokens_answer_pdf")
    answer_pdf = hw["answer_pdf"]
    course_id = hw["course_id"]

    def runner(database, operation):
        try:
            questions, err = analyze_answer_pdf(
                os.path.join(_upload_dir(), answer_pdf), api_url, api_key, model,
                pages=picked, usage_hook=operation["usage_hook"], max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            _finish_ai_operation(operation, "failed", str(e))
            log.exception("生成题目清单失败 lecture=%s", hid)
            return
        if err:
            _finish_ai_operation(operation, "failed", err)
            return
        if not err:
            with _scope_analysis_lock:
                current_generation = _scope_analysis_generations.get(hid, 0)
                cursor = None
                if current_generation == generation:
                    cursor = database.execute(
                        "UPDATE lectures SET scope_candidates=?, scope_selected='' "
                        "WHERE id=? AND COALESCE(answer_pdf,'')=? "
                        "AND COALESCE(answer_pages,'')=?",
                        (json.dumps(questions, ensure_ascii=False), hid,
                         answer_pdf or "", stored_pages))
                if cursor is None or cursor.rowcount != 1:
                    _finish_ai_operation(
                        operation, "failed", "答案文件或页码已更改，已忽略过期题目清单")
                    return
                _finish_ai_operation(operation, "success")
            log.info("作业范围题目清单生成成功 lecture=%s 题目=%s", hid, len(questions))

    log.info("分析作业范围 lecture=%s answer_pdf=%s pages=%s", hid, answer_pdf, picked)
    operation, queue_err = _ai_task_queue.submit(
        teacher_id, "scope_analyze", model=model, runner=runner,
        course_id=course_id, lecture_id=hid,
        dedup_key=f"scope_analyze|{hid}|{generation}")
    if queue_err:
        flash(f"{note} {queue_err}")
    else:
        flash(f"{note} 题目清单生成已加入后台队列，可离开当前页面。")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/scope/status")
@role_required("teacher")
def lecture_scope_status(hid):
    """查询题目清单后台提取状态，页面停留时完成后自动刷新清单。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    operation_id = request.args.get("operation_id", type=int)
    if not operation_id:
        return {"ok": False, "error": "缺少 operation_id"}, 400
    operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE id=? AND lecture_id=? "
        "AND operation_type='scope_analyze'", (operation_id, hid)).fetchone()
    if not operation:
        abort(404)
    try:
        candidates = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    response = jsonify({"ok": True, "status": operation["status"],
                        "error": operation["error"] or "", "ready": bool(candidates)})
    response.headers["Cache-Control"] = "no-store"
    return response


@_routes.route("/lecture/<oid:hid>/answer/page/<int:no>.jpg")
@role_required("teacher")
def lecture_answer_preview(hid, no):
    """页码选择界面的缩略图：按需渲染教师版 PDF 的某一页。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    if not hw["answer_pdf"]:
        abort(404)
    data = render_page_jpeg(os.path.join(_upload_dir(), hw["answer_pdf"]), no)
    if not data:
        abort(404)
    resp = send_file(io.BytesIO(data), mimetype="image/jpeg", max_age=3600)
    return resp


@_routes.route("/lecture/<oid:hid>/student-pdf", methods=["POST"])
@role_required("teacher")
def lecture_student_pdf(hid):
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    f = request.files.get("student_pdf")
    if f and f.filename and allowed_file(f.filename):
        try:
            name = save_upload(f, hw["course_id"], hid)
        except ValueError as e:
            flash(str(e))
            return redirect(url_for("lecture_detail", hid=hid))
        db.execute("UPDATE lectures SET student_pdf=? WHERE id=?", (name, hid))
        db.commit()
        flash("学生版讲义已更新，学生端可预览")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/scope/save", methods=["POST"])
@role_required("teacher")
def lecture_scope_save(hid):
    """保存勾选的作业范围；至少勾选一道题，AI 批阅只处理勾选的题目。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    raw_keys = [k.strip() for k in request.form.getlist("no") if k.strip()]
    tolerance = _parse_calc_tolerance(request.form.get("calc_tolerance"),
                                      _row_calc_tolerance(hw))
    try:
        candidates = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    keys = _normalize_scope_selection(candidates, raw_keys)
    if not keys:
        db.execute("UPDATE lectures SET calc_tolerance=? WHERE id=?", (tolerance, hid))
        db.commit()
        flash("请至少勾选一道题再保存；未划定作业范围时 AI 批阅不会执行。")
        return redirect(url_for("lecture_detail", hid=hid))
    selected_json = json.dumps(keys, ensure_ascii=False)
    with _scope_analysis_lock:
        current = db.execute("SELECT scope_selected FROM lectures WHERE id=?", (hid,)).fetchone()
        try:
            old_keys = json.loads(current["scope_selected"] or "[]") if current else []
        except (TypeError, ValueError):
            old_keys = []
        changed = set(map(str, old_keys)) != set(keys)
        if changed and _lecture_scope_reset_busy(db, hid, hw["course_id"]):
            flash("本讲仍有批阅、报告或知识点分析任务在后台运行；等待任务完成后再改作业范围。")
            return redirect(url_for("lecture_detail", hid=hid))
        impact = _lecture_scope_reset_impact(db, hid)
        if changed and impact["has_derived"] and request.form.get("confirm_scope_reset") != "1":
            flash(f"修改作业范围将清除本讲 {impact['graded'] or 0} 份旧批阅（"
                  f"{impact['questions']} 道逐题结果）、{impact['tags']} 个旧标签及相关分析，"
                  "并重算相关错题/薄弱点。"
                  "学生原始提交文件会保留；请再次保存并确认。")
            return redirect(url_for("lecture_detail", hid=hid))
        if changed:
            _advance_scope_analysis_generation(hid)
            _invalidate_lecture_scope_results(db, hid, hw["course_id"])
        db.execute("UPDATE lectures SET scope_selected=?, calc_tolerance=? WHERE id=?",
                   (selected_json, tolerance, hid))
        db.commit()
    # 范围补齐后，已提交但尚未批改的作业可以立即进入自动批改队列。
    queued = _grading_queue.auto_enqueue_lecture(hid)
    selected_count = len(_scope_items(candidates, keys))
    flash(f"已保存作业范围：{selected_count} 个独立批改项。" +
          (f" 已自动加入批改队列 {queued} 份。" if queued else ""))
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/tags/save", methods=["POST"])
@role_required("teacher")
def lecture_tag_save(hid):
    """按题整体替换知识点标签：新增、改名、删除都在同一张表单里提交。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    try:
        candidates = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    valid = {str(item["key"]): str(item["no"])
             for item in _scope_items(candidates)}
    key = (request.form.get("question_key") or "").strip()
    if key not in valid:
        flash("题目不在当前题目清单中，请刷新页面后重试。")
        return redirect(url_for("lecture_detail", hid=hid))
    saved, err = tag_utils.replace_question_tags(
        db, hid, key, valid[key] or request.form.get("question_no"), request.form.get("tags"))
    if err:
        db.rollback()
        flash(f"标签未保存：{err}")
    else:
        db.commit()
        flash(f"第 {valid[key]} 题已保存 {len(saved)} 个知识点标签"
              if saved else f"第 {valid[key]} 题的标签已清空")
    return redirect(url_for("lecture_detail", hid=hid) + "#scope")


@_routes.route("/lecture/<oid:hid>/difficulty/save", methods=["POST"])
@role_required("teacher")
def lecture_difficulty_save(hid):
    """Manually override/restore a question's AI difficulty assessment."""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    try:
        candidates = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    valid = {str(item["key"]): str(item["no"])
             for item in _scope_items(candidates)}
    key = (request.form.get("question_key") or "").strip()
    if key not in valid:
        abort(404)
    raw = (request.form.get("difficulty") or "").strip()
    manual_difficulty = None
    if raw:
        try:
            manual_difficulty = float(raw)
        except (TypeError, ValueError):
            return jsonify(ok=False, error="难度必须为 1 至 5 星，每半星一个档位。"), 400
        if (not 1 <= manual_difficulty <= 5
                or abs(manual_difficulty * 2 - round(manual_difficulty * 2)) > 1e-8):
            return jsonify(ok=False, error="难度必须为 1 至 5 星，每半星一个档位。"), 400
    with _scope_analysis_lock:
        db.execute(
            "INSERT INTO question_assessments(lecture_id,question_key,question_no,manual_difficulty) "
            "VALUES(?,?,?,?) ON CONFLICT(lecture_id,question_key) DO UPDATE SET "
            "question_no=excluded.question_no,manual_difficulty=excluded.manual_difficulty,"
            "updated_at=CURRENT_TIMESTAMP",
            (hid, key, valid[key], manual_difficulty))
        db.execute("DELETE FROM question_assessments WHERE lecture_id=? AND question_key=? "
                   "AND difficulty IS NULL AND manual_difficulty IS NULL", (hid, key))
        db.commit()
        row = db.execute(
            "SELECT difficulty,manual_difficulty FROM question_assessments "
            "WHERE lecture_id=? AND question_key=?", (hid, key)).fetchone()
    rating = (row["manual_difficulty"] if row and row["manual_difficulty"] is not None
              else row["difficulty"] if row else None)
    response = jsonify(ok=True, rating=rating,
                       manual=bool(row and row["manual_difficulty"] is not None))
    response.headers["Cache-Control"] = "no-store"
    return response


@_routes.route("/lecture/<oid:hid>/tags/generate", methods=["POST"])
@role_required("teacher")
def lecture_tags_generate(hid):
    """重新为当前作业范围生成知识点标签，用于失败重试或更换答案页后刷新。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    try:
        keys = json.loads(hw["scope_selected"] or "[]")
    except (TypeError, ValueError):
        keys = []
    if not keys:
        flash("请先在「作业范围」勾选并保存本讲题目，再生成知识点标签。")
        return redirect(url_for("lecture_detail", hid=hid))
    count, err = _generate_question_tags(hw, keys)
    if err:
        flash(f"知识点标签未生成：{err}")
    elif count is None:
        flash("知识点标签已加入后台队列，可离开当前页面。")
    else:
        flash(f"已重新生成 {count} 个知识点标签")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/tags/status")
@role_required("teacher")
def lecture_tags_status(hid):
    """查询指定作业知识点标签生成任务状态，供作业页完成后自动刷新。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    operation_id = request.args.get("operation_id", type=int)
    if not operation_id:
        return jsonify(ok=False, error="缺少 operation_id"), 400
    operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE id=? AND lecture_id=? "
        "AND operation_type='question_tagging'", (operation_id, hid)).fetchone()
    if not operation:
        abort(404)
    response = jsonify(ok=True, status=operation["status"],
                       error=operation["error"] or "")
    response.headers["Cache-Control"] = "no-store"
    return response


@_routes.route("/lecture/<oid:hid>/tag-analysis", methods=["POST"])
@role_required("teacher")
def lecture_tag_analysis(hid):
    """横向分析：把本讲各知识点标签与全班逐题判定结合，找共性问题。异步执行。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    course = own_course(hw["course_id"])
    stats = tag_utils.lecture_stats(db, hid)
    if not stats:
        flash("本讲还没有知识点标签；请先在「作业范围」保存一次，系统会自动调用 AI 标注。")
        return redirect(url_for("lecture_detail", hid=hid))
    question_stats = tag_utils.lecture_question_stats(db, hid)
    if not question_stats:
        flash("本讲还没有批改完成的作业，暂时无法做知识点分析。")
        return redirect(url_for("lecture_detail", hid=hid))
    total_students = db.execute(
        "SELECT COUNT(DISTINCT q.submission_id) FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "WHERE s.lecture_id=? AND q.verdict<>''", (hid,)).fetchone()[0]
    weak_tag_names = [s["tag"] for s in stats if s["n_wrong"] or s["n_partial"]]
    kg_chains = _kg_weakness_chains(db, hw["course_id"], weak_tag_names)
    context = {
        "subject_and_course": _course_label(course),
        "lecture_name": hw["title"],
        "total_students": total_students,
        "aggregated_question_stats": question_stats,
        "kg_weakness_chains": kg_chains or "本课程未挂载知识图谱，或薄弱标签未能匹配图谱节点。",
    }
    prompt = _prompt_content("tag_horizontal", course["tag_horizontal_prompt_id"])
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        flash(f"知识点分析未生成：{err}")
        return redirect(url_for("lecture_detail", hid=hid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_horizontal")
    teacher_id = g.user["id"]
    course_id = hw["course_id"]
    question_stats_json = json.dumps(question_stats, ensure_ascii=False)

    def runner(database, operation):
        try:
            result = ai_horizontal_analysis(context, api_url, api_key, model,
                                            prompt=prompt,
                                            usage_hook=operation["usage_hook"],
                                            max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            _finish_ai_operation(operation, "failed", str(e))
            log.exception("横向知识点分析异常 lecture=%s", hid)
            return
        error = "" if result else "AI 未返回可用的分析结果，请稍后重试"
        if not result:
            _finish_ai_operation(operation, "failed", error)
            return
        md = tag_utils.render_horizontal_md(result, question_stats)
        database.execute("DELETE FROM tag_analyses WHERE kind='horizontal' AND lecture_id=?",
                         (hid,))
        database.execute("INSERT INTO tag_analyses(teacher_id,course_id,lecture_id,kind,"
                         "content_md,stats_json) VALUES(?,?,?,'horizontal',?,?)",
                         (teacher_id, course_id, hid, md, question_stats_json))
        database.commit()
        _finish_ai_operation(operation, "success")
        log.info("横向知识点分析完成 lecture=%s", hid)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "tag_horizontal", model=model, runner=runner,
        course_id=course_id, lecture_id=hid,
        dedup_key=f"tag_horizontal|{hid}")
    if queue_err:
        flash(queue_err)
    else:
        flash("全班知识点分析已加入后台队列，可离开当前页面。")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/summary/generate", methods=["POST"])
@role_required("teacher")
def lecture_summary_generate(hid):
    """AI 聚合全班逐题判定与评语，生成作业 summary（每题要点 + 整体总结）。异步执行。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    qcheck = db.execute("""
        SELECT COUNT(*) FROM questions q
        JOIN submissions s ON s.id=q.submission_id
        WHERE s.lecture_id=? AND s.status='已批改' AND q.verdict != ''""", (hid,)).fetchone()[0]
    if qcheck == 0:
        flash("还没有批改完成的作业，无法生成作业汇总")
        return redirect(url_for("lecture_detail", hid=hid))
    qstats = db.execute("""
        SELECT q.no,
          SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,
          SUM(CASE WHEN q.verdict='半对' THEN 1 ELSE 0 END) AS n_partial,
          SUM(CASE WHEN q.verdict='错' THEN 1 ELSE 0 END) AS n_wrong,
          SUM(CASE WHEN q.verdict='无法判定' THEN 1 ELSE 0 END) AS n_unknown,
          GROUP_CONCAT(CASE WHEN q.ai_comment THEN q.ai_comment ELSE NULL END, '||SPLIT||') AS all_comments
        FROM questions q
        JOIN submissions s ON s.id=q.submission_id
        WHERE s.lecture_id=?
         GROUP BY q.no""", (hid,)).fetchall()
    qstats.sort(key=lambda row: _question_no_key(row["no"]))
    difficulty_by_no = tag_utils.question_difficulty_map(db, hid)["by_no"]
    qstats = [{**dict(row), "difficulty": (difficulty_by_no.get(str(row["no"] or "")) or {}).get("rating")}
              for row in qstats]
    # 序列化成普通 dict 列表，供后台线程使用
    qstats_plain = [dict(r) for r in qstats]

    if get_setting(g.user["id"], "ai_demo") == "1":
        flash("演示模式不会调用 AI，无法生成作业汇总。")
        return redirect(url_for("lecture_detail", hid=hid))
    block = _offpeak_block_if_enabled(g.user["id"])
    if block:
        flash(block)
        return redirect(url_for("lecture_detail", hid=hid))

    api_url = get_setting(g.user["id"], "ai_api_url")
    api_key = get_setting(g.user["id"], "ai_api_key")
    model = get_setting(g.user["id"], "ai_model")
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_summary")
    lec_stats = tag_utils.lecture_stats(db, hid)
    weak_tag_names = [s["tag"] for s in lec_stats if s["n_wrong"] or s["n_partial"]]
    kg_chains = _kg_weakness_chains(db, hw["course_id"], weak_tag_names)
    course_id = hw["course_id"]

    def runner(database, operation):
        try:
            result = ai_lecture_summary(qstats_plain, api_url, api_key, model,
                                        max_tokens=max_tokens, kg_chains=kg_chains,
                                        usage_hook=operation["usage_hook"])
        except Exception as e:  # noqa: BLE001
            _finish_ai_operation(operation, "failed", f"生成异常：{e}")
            log.exception("作业汇总异常 lecture=%s", hid)
            return
        ai_error = result.get("error", "") if result else ""
        if ai_error:
            error_type = result.get("error_type", "")
            hint = ""
            if error_type == "truncated":
                hint = "请到 AI 设置 → 「作业汇总」max_tokens 调大（如 8192 或 16384）后重试"
            elif error_type == "network":
                hint = "请检查 AI 设置中的 API 地址和密钥是否正确，网络是否通畅"
            else:
                hint = "请重试，或检查 AI 设置"
            _finish_ai_operation(operation, "failed", f"{ai_error}。{hint}")
            return
        if not result or not result.get("overall"):
            _finish_ai_operation(operation, "failed", "AI 返回内容为空")
            return
        per_q = result.get("per_question") or {}
        lines = ["## 每题要点\n"]
        for no in sorted(per_q.keys(), key=lambda x: (0 if str(x).replace(".", "").isdigit() else 1, str(x))):
            lines.append(f"- **第 {no} 题**：{per_q[no]}")
        lines.append("\n## 整体总结\n")
        lines.append(result.get("overall", ""))
        md = "\n".join(lines)
        now = now_beijing().isoformat(sep=" ", timespec="minutes")
        database.execute("UPDATE lectures SET summary_md=?, summary_at=? WHERE id=?",
                         (md, now, hid))
        database.commit()
        _finish_ai_operation(operation, "success")
        log.info("作业 summary 生成成功 lecture=%s", hid)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "lecture_summary", model=model, runner=runner,
        course_id=course_id, lecture_id=hid,
        dedup_key=f"lecture_summary|{hid}")
    if queue_err:
        if request.headers.get("Accept") == "application/json":
            return jsonify(ok=False, error=queue_err)
        flash(queue_err)
    else:
        if request.headers.get("Accept") == "application/json":
            return jsonify(ok=True, queued=True)
        flash("作业汇总已加入后台队列，可离开当前页面。")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/lecture/<oid:hid>/delete", methods=["POST"])
@role_required("teacher")
def lecture_delete(hid):
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    deletion.delete_lecture(db, hid)
    db.commit()
    return redirect(url_for("course_detail", cid=hw["course_id"]))


# ---------- 老师：单个学生在课程内的进度 ----------
def own_student(cid, sid):
    """确认学生在本课程名单内，返回学生记录。"""
    own_course(cid)
    row = get_db().execute("""
        SELECT u.* FROM enrollments e JOIN users u ON u.id=e.student_id
        WHERE e.course_id=? AND e.student_id=?""", (cid, sid)).fetchone()
    if not row:
        abort(404)
    return row


@_routes.route("/course/<oid:cid>/student/<oid:sid>")
@role_required("teacher")
def student_detail(cid, sid):
    db = get_db()
    student = own_student(cid, sid)
    course = own_course(cid)
    lectures = db.execute("""
        SELECT h.id, h.title, h.deadline,
          (SELECT s.id FROM submissions s WHERE s.lecture_id=h.id AND s.student_id=?
            ORDER BY s.id DESC LIMIT 1) AS last_sub_id,
          (SELECT COUNT(*) FROM submissions s WHERE s.lecture_id=h.id AND s.student_id=?) AS n_subs,
          (SELECT s.status FROM submissions s WHERE s.lecture_id=h.id AND s.student_id=?
            ORDER BY s.id DESC LIMIT 1) AS my_status
        FROM lectures h WHERE h.course_id=?
        ORDER BY h.title COLLATE NOCASE, h.id""",
        (sid, sid, sid, cid)).fetchall()
    exams = db.execute("""
        SELECT x.id, x.title, x.exam_date, x.full_score, s.score, s.comment,
               COALESCE(s.status,'pending') AS score_status
        FROM exams x LEFT JOIN exam_scores s ON s.exam_id=x.id AND s.student_id=?
        WHERE x.course_id=? ORDER BY x.id DESC""", (sid, cid)).fetchall()
    acc_by = _accuracy_by_submission(db, [h["last_sub_id"] for h in lectures])
    mastery_stats = tag_utils.student_mastery_stats(db, cid, sid)
    weak_stats = [row for row in mastery_stats if row["n_wrong"] or row["n_partial"]]
    weak_stats.sort(key=lambda row: (-row["n_wrong"], -row["n_partial"],
                                    -row["n_lectures"], row["tag"]))
    vertical_kg_chains = _student_kg_longitudinal_context(db, cid, weak_stats)
    vertical_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE course_id=? AND operation_type='tag_vertical' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (cid, f"student:{sid}")).fetchone()
    return render_template(
        "student_detail.html", course=course, student=student,
        lectures=lectures, exams=exams, acc_by=acc_by,
        weak_stats=weak_stats,
        vertical_has_tagged_data=bool(mastery_stats),
        vertical_kg_chains=vertical_kg_chains,
        tag_analysis=tag_utils.latest_analysis(db, "vertical", student_id=sid, course_id=cid),
        vertical_operation=vertical_operation)


@_routes.route("/course/<oid:cid>/student/<oid:sid>/tag-analysis", methods=["POST"])
@role_required("teacher")
def student_tag_analysis(cid, sid):
    """纵向分析：把该生跨作业的错题按知识点标签聚合，找反复出错的知识点。异步执行。"""
    db = get_db()
    student = own_student(cid, sid)
    course = own_course(cid)
    mastery = tag_utils.student_mastery_stats(db, cid, sid)
    if not mastery:
        graded_count = db.execute(
            "SELECT COUNT(*) FROM questions q JOIN submissions s ON s.id=q.submission_id "
            "JOIN lectures l ON l.id=s.lecture_id WHERE s.student_id=? AND l.course_id=? "
            "AND TRIM(COALESCE(q.verdict,''))<>''", (sid, cid)).fetchone()[0]
        tag_count = db.execute(
            "SELECT COUNT(*) FROM question_tags t JOIN lectures l ON l.id=t.lecture_id "
            "WHERE l.course_id=? AND TRIM(t.tag)<>''", (cid,)).fetchone()[0]
        if not graded_count:
            message = "该生在本课程还没有可分析的逐题批改结果。"
        elif not tag_count:
            message = "本课程还没有生成知识点标签，请先完成作业标签生成。"
        else:
            message = ("已找到批改结果和课程标签，但没有标签能按题号关联到该生的批改题目；"
                       "请检查各作业标签题号与批改题号是否对应。")
        flash(message)
        return redirect(url_for("student_detail", cid=cid, sid=sid))
    weak = [row for row in mastery if row["n_wrong"] or row["n_partial"]]
    trend = tag_utils.student_trend(db, cid, sid)
    titles = [row["lecture"] for row in trend]
    lecture_range = (f"涉及作业：{'、'.join(titles)}（共 {len(titles)} 讲；各讲是独立作业样本，不表示时间或难度顺序）"
                     if titles else "暂无已批阅作业")
    kg_chains = _student_kg_longitudinal_context(db, cid, weak)
    habit_stats = tag_utils.habit_stats(db, cid, sid)
    context = {
        "lecture_count": len(trend),
        "subject_and_course": _course_label(course),
        "student_name": student["display_name"],
        "lecture_range": lecture_range,
        "module_mastery_stats": mastery,
        "kg_weakness_chains": kg_chains,
        "error_habit_stats": habit_stats,
        "trend_data": trend,
    }
    prompt = _prompt_content("tag_vertical", course["tag_vertical_prompt_id"])
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        flash(f"纵向分析未生成：{err}")
        return redirect(url_for("student_detail", cid=cid, sid=sid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_vertical")
    teacher_id = g.user["id"]
    stats_json = json.dumps({"mastery": mastery, "trend": trend, "habits": habit_stats,
                             "kg_weakness_chains": kg_chains},
                            ensure_ascii=False)

    def runner(database, operation):
        try:
            result = ai_vertical_analysis(context, api_url, api_key, model,
                                          prompt=prompt,
                                          usage_hook=operation["usage_hook"],
                                          max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            _finish_ai_operation(operation, "failed", str(e))
            log.exception("纵向知识点分析异常 course=%s student=%s", cid, sid)
            return
        error = "" if result else "AI 未返回可用的分析结果，请稍后重试"
        if not result:
            _finish_ai_operation(operation, "failed", error)
            return
        md = tag_utils.render_vertical_md(result, context)
        # Keep one current report per student/course. The previous report stays
        # visible while this task runs and is replaced only after success.
        database.execute("DELETE FROM tag_analyses WHERE kind='vertical' AND course_id=? "
                         "AND student_id=?", (cid, sid))
        database.execute("INSERT INTO tag_analyses(teacher_id,course_id,lecture_id,student_id,"
                         "kind,content_md,stats_json) VALUES(?,?,0,?,'vertical',?,?)",
                         (teacher_id, cid, sid, md, stats_json))
        database.commit()
        _finish_ai_operation(operation, "success")
        log.info("纵向知识点分析完成 course=%s student=%s", cid, sid)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "tag_vertical", model=model, runner=runner,
        course_id=cid, resource_key=f"student:{sid}",
        dedup_key=f"tag_vertical|{cid}|{sid}")
    if queue_err:
        flash(queue_err)
    else:
        flash("纵向知识点分析已加入后台队列，可离开当前页面。")
    return redirect(url_for("student_detail", cid=cid, sid=sid))


# ---------- 老师：考试（只录分数，不做 AI 批阅） ----------
def own_exam(eid):
    exam = get_db().execute("SELECT * FROM exams WHERE id=?", (eid,)).fetchone()
    if not exam:
        abort(404)
    own_course(exam["course_id"])
    return exam


@_routes.route("/course/<oid:cid>/exam/create", methods=["POST"])
@role_required("teacher")
def exam_create(cid):
    own_course(cid)
    title = request.form.get("title", "").strip()
    if title:
        try:
            full_score = float(request.form.get("full_score") or 100)
        except ValueError:
            full_score = 100.0
        db = get_db()
        db.execute("INSERT INTO exams(course_id,title,description,exam_date,full_score) "
                   "VALUES(?,?,?,?,?)",
                   (cid, title, request.form.get("description", "").strip(),
                    request.form.get("exam_date", ""), full_score))
        db.commit()
    return redirect(url_for("course_detail", cid=cid))


# =============================================================================
# 考试独立链路：上传试卷/答案 + OCR scope 识别（与作业完全独立）
# =============================================================================

@_routes.route("/exam/<int:eid>/upload", methods=["POST"])
@role_required("teacher")
def exam_upload(eid):
    """上传试卷/答案 PDF，后台触发 scope OCR。

    mode 由 form['mode'] 决定：
        'combined' 一体上传：exam_pdf = form['combined_pdf']；answer_pdf 为空
        'split'    分开上传：exam_pdf = form['exam_pdf']；answer_pdf = form['answer_pdf']（可选）
    """
    db = get_db()
    exam = own_exam(eid)
    mode = request.form.get("mode", "split")

    try:
        if mode not in {"split", "combined", "auto_answer"}:
            raise ValueError("请选择分开上传 / 一体上传 / 单试卷 AI 生成答案")

        # 同一考试的识别/配图未完成时，不先覆盖附件再被队列拒绝。
        if db.execute("SELECT 1 FROM ai_operations WHERE operation_type IN ('exam_scope','exam_analysis') "
                      "AND status IN ('queued','running') AND (exam_id=? OR resource_key=?) LIMIT 1",
                      (eid, f"exam:{eid}")).fetchone():
            raise ValueError("题目识别或自动配图仍在后台处理，请等待完成后再重新上传")
        api_url, api_key, model, config_error = _ai_endpoint(g.user["id"])
        if config_error:
            raise ValueError("未配置 AI API Key，请先在 AI 设置中保存完整连接" if
                             config_error == "尚未配置 AI 接口" else config_error)

        if mode == "auto_answer":
            exam_file = request.files.get("exam_pdf")
            answer_file = None  # 不传答案，AI 自动生成
        elif mode == "combined":
            exam_file = request.files.get("combined_pdf")
            answer_file = None
        else:
            exam_file = request.files.get("exam_pdf")
            answer_file = request.files.get("answer_pdf") if mode == "split" else None

        workspace = bool(db.execute(
            "SELECT workspace_owner_id FROM courses WHERE id=?",
            (exam["course_id"],)).fetchone()["workspace_owner_id"] or 0)
        exam_name = exam["exam_pdf"] or ""
        answer_name = (exam["answer_pdf"] or "") if mode == "split" else ""
        course_id = exam["course_id"]
        rel_dir = f"course_{course_id}/exams/exam_{eid}"
        abs_dir = os.path.join(_upload_dir(), *rel_dir.split("/"))
        os.makedirs(abs_dir, exist_ok=True)

        existing_docx = f"{rel_dir}/exam.docx" if os.path.isfile(os.path.join(abs_dir, "exam.docx")) else ""
        exam_filename = _validate_upload(exam_file, allow_docx=workspace) \
            if exam_file and exam_file.filename else ""
        if not exam_filename and not exam_name and not existing_docx:
            label = "一体 PDF" if mode == "combined" else "试卷 PDF"
            raise ValueError(f"请先选择{label}或 DOCX")
        answer_filename = _validate_upload(answer_file, allow_docx=workspace) \
            if answer_file and answer_file.filename else ""

        # 两份文件都校验通过后再落盘，避免答案校验失败留下无关联的试卷。
        # 考试独立存储路径：course_X/exams/exam_Y/
        exam_docx_rel = answer_docx_rel = ""
        if exam_filename:
            if exam_filename.lower().endswith(".docx"):
                exam_file.save(os.path.join(abs_dir, "exam.docx"))
                exam_docx_rel = f"{rel_dir}/exam.docx"
                exam_name = ""
            else:
                exam_file.save(os.path.join(abs_dir, exam_filename))
                exam_name = f"{rel_dir}/{exam_filename}"
                # 从 DOCX 切换到 PDF 时清掉旧答案 DOCX，避免被判定为混合格式。
                stale_answer = os.path.join(abs_dir, "answer.docx")
                if workspace and os.path.isfile(stale_answer):
                    os.remove(stale_answer)
        elif existing_docx and not exam_name:
            exam_docx_rel = existing_docx
        if answer_filename:
            if answer_filename.lower().endswith(".docx"):
                answer_file.save(os.path.join(abs_dir, "answer.docx"))
                answer_docx_rel = f"{rel_dir}/answer.docx"
                answer_name = ""
            else:
                answer_file.save(os.path.join(abs_dir, answer_filename))
                answer_name = f"{rel_dir}/{answer_filename}"
        elif mode == "split" and os.path.isfile(os.path.join(abs_dir, "answer.docx")):
            answer_docx_rel = f"{rel_dir}/answer.docx"
            answer_name = ""
        if workspace and (exam_docx_rel or answer_docx_rel):
            if not exam_docx_rel:
                raise ValueError("DOCX 与 PDF 不能混合使用，请统一上传 DOCX 试卷")
            if answer_docx_rel and answer_name:
                raise ValueError("答案与试卷请统一使用 DOCX")
            exam_name, answer_name = "", ""

        db.execute(
            "UPDATE exams SET exam_pdf=?, answer_pdf=?, "
            "scope_candidates='', scope_selected='', "
            "parse_status='queued', parse_error='' WHERE id=?",
            (exam_name or "", answer_name or "", eid))
        db.commit()

        docx_mode = bool(exam_docx_rel)
        # 后台触发 scope 生成（通过任务队列）
        def runner(database, operation):
            if docx_mode:
                _exam_docx_scope_runner(database, operation, eid, mode, exam_docx_rel,
                                        answer_docx_rel, ai_endpoint=(api_url, api_key, model))
            else:
                _exam_scope_runner(database, operation, eid, mode, exam_name or "", answer_name or "",
                                   ai_endpoint=(api_url, api_key, model))

        operation, queue_err = _ai_task_queue.submit(
            g.user["id"], "exam_scope", model=model,
            runner=runner, course_id=exam["course_id"],
            resource_key=f"exam:{eid}",
            dedup_key=f"exam_scope|{eid}")

        if queue_err:
            flash(queue_err)
        else:
            from utilities.exam_eta import stage_plan
            if docx_mode:
                initial_metadata = json.dumps({"exam_id": eid, "model": model,
                                               "pipeline_version": "exam_docx_v1",
                                               "source": "docx"}, ensure_ascii=False)
            else:
                initial_metadata = json.dumps({"exam_id": eid, "model": model,
                                               "pipeline_version": "exam_images_v1",
                                               "eta_stages": stage_plan(1, int(bool(answer_name)), mode)},
                                              ensure_ascii=False)
            db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
            # Do not overwrite stage metadata if the worker has already started.
            db.execute("UPDATE ai_operations SET metadata_json=? WHERE id=? AND status='queued' "
                       "AND COALESCE(metadata_json,'')=''", (initial_metadata, operation["id"]))
            db.commit()
            flash("文件已上传，题目识别已加入后台队列。")
    except (ValueError, OSError) as e:
        flash(f"上传失败：{e}")
    return redirect(url_for("exam_detail", eid=eid))


def _exam_source_current(database, operation, eid, exam_name, answer_name):
    row = database.execute("SELECT exam_pdf,answer_pdf FROM exams WHERE id=?", (eid,)).fetchone()
    latest = database.execute("SELECT id FROM ai_operations WHERE (exam_id=? OR resource_key=?) "
                              "AND operation_type IN ('exam_scope','exam_analysis') "
                              "AND status NOT IN ('interrupted','failed') ORDER BY id DESC LIMIT 1",
                              (eid, f"exam:{eid}")).fetchone()
    return bool(row and (row["exam_pdf"] or "") == exam_name and (row["answer_pdf"] or "") == answer_name
                and (latest is None or latest["id"] == operation["id"]))


def _aggregate_question_ai_marks(nodes):
    """把子问的 AI 标记汇总到母题，并返回整份试卷的标记并集。"""
    if not isinstance(nodes, list):
        return []
    collected = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        subs = node.get("subquestions") or []
        if subs:
            child = _aggregate_question_ai_marks(subs)
            merged = ai_marks.union(node.get("ai_marks"), child)
            if merged:
                node["ai_marks"] = merged
            collected.extend(merged)
        else:
            collected.extend(ai_marks.normalize(node.get("ai_marks")))
    return ai_marks.union(collected)


def _tag_scope_items(questions, model):
    """解构后给每个批改项打上所用模型的 AI 标记。"""
    mark = ai_marks.make_mark(model=model, source="generate")
    if not mark:
        return
    for node in questions or []:
        if not isinstance(node, dict):
            continue
        subs = node.get("subquestions") or []
        if subs:
            _tag_scope_items(subs, model)
        else:
            node["ai_marks"] = ai_marks.union(node.get("ai_marks"), [mark])


def _append_exam_ai_notice(database, eid, api_url, model):
    """解构成功后幂等追加 AI 生成声明，不覆盖教师手写简介。"""
    model = str(model or "").strip()
    if not model:
        return
    row = database.execute("SELECT description FROM exams WHERE id=?", (eid,)).fetchone()
    if not row:
        return
    desc = (row["description"] or "").strip()
    if "请谨慎对待" in desc:
        return
    vendor = "第三方云服务商"
    try:
        entry = model_entry_for_url(api_url)
        if entry and entry.get("name"):
            vendor = entry["name"]
    except Exception:
        pass
    notice = f"本试卷由{vendor}的{model}生成，可能存在识别或推理错误，请谨慎对待。"
    new_desc = f"{desc}\n\n{notice}" if desc else notice
    database.execute("UPDATE exams SET description=? WHERE id=?", (new_desc, eid))
    database.commit()


def _exam_update_scope(database, operation, eid, exam_name, answer_name, updater, selected=None):
    """Optimistic image/answer merge: retry a fresh read, never overwrite teacher edits."""
    for _ in range(3):
        if not _exam_source_current(database, operation, eid, exam_name, answer_name):
            return False, None, None
        row = database.execute("SELECT scope_candidates,ai_marks FROM exams WHERE id=?", (eid,)).fetchone()
        before = row["scope_candidates"] or ""
        try:
            current = json.loads(before or "[]")
        except (TypeError, ValueError):
            return False, None, None
        if not isinstance(current, list):
            return False, None, None
        updated, info = updater(current)
        aggregated = _aggregate_question_ai_marks(updated)
        marks_json = row["ai_marks"] or "[]"
        if aggregated:
            marks_json = ai_marks.dump(ai_marks.union(marks_json, aggregated))
        cursor = database.execute(
            "UPDATE exams SET scope_candidates=?,scope_selected=COALESCE(?,scope_selected),ai_marks=? "
            "WHERE id=? AND COALESCE(scope_candidates,'')=? AND COALESCE(exam_pdf,'')=? "
            "AND COALESCE(answer_pdf,'')=?",
            (json.dumps(updated, ensure_ascii=False), json.dumps(selected) if selected is not None else None,
             marks_json, eid, before, exam_name, answer_name))
        database.commit()
        if cursor.rowcount:
            return True, updated, info
    return False, None, None


def _exam_analyze_ready(database, operation, eid, exam_name, answer_name, endpoint, subject="", tracker=None,
                        force_keys=(), max_parallel=4, auto_answer=False):
    """批量分析题目：同一母题下的小题一次 API 调用，独立题目单独调用。
    auto_answer=True 时表示没有教师标准答案，AI 独立生成完整答案。
    """
    from utilities import exam_analysis as analysis
    from utilities.exam_images import question_index

    api_url, api_key, model = endpoint
    summary = {"done": 0, "needs_review": 0, "failed": 0, "stale": 0, "waiting": 0, "attempted": 0}
    visited = set()
    tracked = tracker and any(stage["key"] == "analysis" for stage in tracker.stages)
    if tracked:
        tracker.start("analysis")
    
    # 按母题分组
    def group_by_parent(ready_items):
        groups = {}  # parent_key -> {"parent": parent, "children": [(key, question, signature), ...]}
        for item in ready_items:
            key, question, parent, signature = item
            if parent:
                parent_key = str(parent.get("key") or parent.get("no") or "")
            else:
                parent_key = key  # 独立题目作为自己的组
            if parent_key not in groups:
                groups[parent_key] = {"parent": parent, "children": []}
            groups[parent_key]["children"].append((key, question, signature))
        return groups
    
    def process_group(parent_key, group_data):
        """处理一个题目组（批量或单独）"""
        parent = group_data["parent"]
        children = group_data["children"]
        use_auto_answer = group_data.get("auto", auto_answer)
        results = []
        
        # 如果只有一个题目（独立题目或只有一个小题），使用单题分析
        if len(children) == 1 and not parent:
            key, question, signature = children[0]
            reference = json.loads(json.dumps(question))
            if tracked:
                tracker.progress(f"正在分析题目 {question.get('no', key)}...")
            try:
                result, error = analysis.analyze_question(key, question, None, api_url, api_key, model,
                                                         _upload_dir(), subject=subject,
                                                         usage_hook=operation.get("usage_hook"),
                                                         auto_answer=use_auto_answer)
            except Exception:
                log.exception("考试题目分析异常 exam=%s key=%s", eid, key)
                result, error = None, "题目分析异常"
            error = str(error or "").replace(api_key, "[REDACTED]") if api_key else str(error or "")
            results.append((key, signature, result, error, reference))
            if tracked:
                tracker.progress(f"题目 {question.get('no', key)}：{'已生成' if result else '失败'}")
            return results
        
        # 多个小题：使用批量分析
        if tracked:
            child_nos = [q.get('no', k) for k, q, _ in children]
            tracker.progress(f"正在批量分析母题 {parent_key} 的 {len(children)} 个小题：{', '.join(str(n) for n in child_nos)}...")
        
        try:
            batch_results = analysis.analyze_question_batch(
                parent, [(k, q) for k, q, _ in children],
                api_url, api_key, model, _upload_dir(),
                subject=subject, usage_hook=operation.get("usage_hook"),
                auto_answer=use_auto_answer
            )
        except Exception:
            log.exception("考试批量分析异常 exam=%s parent=%s", eid, parent_key)
            batch_results = {k: (None, "批量分析异常") for k, _, _ in children}
        
        # 转换结果格式
        done_count, fail_count = 0, 0
        for key, question, signature in children:
            reference = json.loads(json.dumps(question))
            result, error = batch_results.get(key, (None, "未返回结果"))
            error = str(error or "").replace(api_key, "[REDACTED]") if api_key else str(error or "")
            results.append((key, signature, result, error, reference))
            if result:
                done_count += 1
            else:
                fail_count += 1
        
        if tracked:
            tracker.progress(f"母题 {parent_key} 批量分析完成：{done_count} 个成功，{fail_count} 个失败")
        
        return results
    
    while True:
        if not _exam_source_current(database, operation, eid, exam_name, answer_name):
            return None
        row = database.execute("SELECT scope_candidates FROM exams WHERE id=?", (eid,)).fetchone()
        questions = json.loads(row["scope_candidates"] or "[]")
        
        ready, waiting = analysis.pending_questions(questions, _upload_dir(), force_keys,
                                                    auto_answer=auto_answer)
        summary["waiting"] = len(waiting)
        
        log.info("考试分析检查 exam=%s ready=%d waiting=%d", eid, len(ready), len(waiting))
        
        # Filter out already visited items
        unvisited = [item for item in ready if (item[0], item[3]) not in visited]
        
        if not unvisited:
            # 同步 waiting 题目的 analysis_status，让前端显示补齐状态
            if waiting:
                def mark_waiting(current, waiting_dict=waiting):
                    def _walk(items):
                        for item in items:
                            if item.get("subquestions"):
                                _walk(item["subquestions"])
                                continue
                            k = str(item.get("key") or item.get("no") or "")
                            if k in waiting_dict:
                                old_reason = item.get("analysis_reason") or ""
                                new_reason = waiting_dict[k]
                                if item.get("analysis_status") != "waiting" or old_reason != new_reason:
                                    item["analysis_status"] = "waiting"
                                    item["analysis_reason"] = new_reason
                        return items
                    return _walk(current), "waiting"

                _exam_update_scope(database, operation, eid, exam_name, answer_name, mark_waiting)
            break
        
        # 按母题分组并处理，每组处理完立即写入数据库
        groups = group_by_parent(unvisited)
        log.info("开始处理 %d 个题目组（%d 个小题），%d 并发", len(groups), len(unvisited), max_parallel)
        
        # 把所有要并发执行的任务展开成扁平列表
        tasks = []
        for parent_key, group_data in groups.items():
            subgroups = [group_data]
            if auto_answer:
                has_answer, lacks_answer = [], []
                for child in group_data["children"]:
                    (has_answer if str(child[1].get("answer") or "").strip() else lacks_answer).append(child)
                subgroups = []
                if has_answer:
                    subgroups.append({**group_data, "children": has_answer, "auto": False})
                if lacks_answer:
                    subgroups.append({**group_data, "children": lacks_answer, "auto": True})
            for subgroup in subgroups:
                tasks.append((parent_key, subgroup))
        
        # ThreadPoolExecutor 并发跑 API 调用（写回 DB 在主线程）
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            future_map = {pool.submit(process_group, pk, sg): (pk, sg) for pk, sg in tasks}
            for future in as_completed(future_map):
                parent_key, subgroup = future_map[future]
                try:
                    group_results = future.result()
                except Exception:
                    log.exception("process_group 异常 parent=%s", parent_key)
                    group_results = []
                
                # 主线程写回 DB（安全）
                for key, signature, result, error, reference in group_results:
                    visited.add((key, signature))
                    summary["attempted"] += 1
                    
                    def merge_analysis(current, k=key, r=reference, s=signature, res=result, err=error):
                        status = analysis.apply_analysis(current, k, r, s, res, err, _upload_dir())
                        if status in ("done", "needs_review"):
                            mark = ai_marks.make_mark(model=model, source="generate")
                            if mark:
                                target = question_index(current).get(k)
                                if target:
                                    node = target[0]
                                    node["ai_marks"] = ai_marks.union(node.get("ai_marks"), [mark])
                        return current, status
                    
                    saved, _, status = _exam_update_scope(database, operation, eid, exam_name, answer_name, merge_analysis)
                    if not saved:
                        return None
                    summary[status] += 1
                    if tracked:
                        q_no = key.split(".")[-1] if "." in key else key
                        labels = {"done": "已生成难度、步骤、知识点和核心方法论", "needs_review": "生成建议待人工复核",
                                  "failed": "分析失败，原资料保留", "stale": "资料已修改，未写回旧结果"}
                        tracker.progress(f"题目 {q_no}：{labels[status]}")
    
    if tracked:
        tracker.finish("analysis", "done" if summary["attempted"] else "skipped", record=bool(summary["attempted"]))
        tracker.progress(f"题目分析：完成 {summary['done']} 题，待复核 {summary['needs_review']} 题，"
                         f"待补齐条件 {summary['waiting']} 题，失败 {summary['failed']} 题")
    # --- 同步 tag 到专用表 ---
    if summary["attempted"]:
        try:
            from utilities import tags as _tags
            row = database.execute("SELECT scope_candidates FROM exams WHERE id=?", (eid,)).fetchone()
            if row and row["scope_candidates"]:
                scope = json.loads(row["scope_candidates"])
                _tags.sync_scope_candidates(database, scope_candidates=scope,
                                            exam_id=eid, source_label="ai")
        except Exception:
            log.exception("同步 exam=%s 的 tags 到 question_tags/tag_cooccurrence 失败", eid)
    return summary


def _row_value(row, key, default=""):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _exam_subject(exam):
    """解析考试学科，用于选择 AI 提示词；工作台草稿直接使用课程 subject。"""
    from utilities.prompts_subjects import supported_subjects

    subjects = supported_subjects()
    raw = str(_row_value(exam, "subject") or "").strip()
    if raw in subjects:
        return raw
    name = str(_row_value(exam, "course_name") or "")
    for subject in subjects:
        if subject in name:
            return subject
    return raw or "物理"


def _queue_exam_analysis(eid, force_keys=(), auto_answer=False):
    """Queue only ready inputs; the OCR pipeline itself handles edits made while busy."""
    from utilities.exam_analysis import pending_questions
    db = get_db()
    exam = db.execute("SELECT e.*,c.name AS course_name,c.subject AS subject FROM exams e "
                      "JOIN courses c ON c.id=e.course_id WHERE e.id=?", (eid,)).fetchone()
    if not exam:
        return {"queued": False, "error": "考试不存在"}
    if db.execute("SELECT 1 FROM ai_operations WHERE operation_type IN ('exam_scope','exam_analysis') "
                  "AND status IN ('queued','running') AND (exam_id=? OR resource_key=?) LIMIT 1",
                  (eid, f"exam:{eid}")).fetchone():
        return {"queued": False, "reason": "后台识别或分析正在进行，将在该任务中检查完整条件"}
    candidates = json.loads(exam["scope_candidates"] or "[]")
    ready, waiting = pending_questions(candidates, _upload_dir(), force_keys,
                                       auto_answer=auto_answer)
    if not ready:
        return {"queued": False, "reason": next(iter(waiting.values()), "当前资料已分析，无需重复调用")}
    api_url, api_key, model, error = _ai_endpoint(g.user["id"])
    if error:
        return {"queued": False, "error": error}
    exam_name, answer_name = exam["exam_pdf"] or "", exam["answer_pdf"] or ""
    subject = _exam_subject(exam)
    def runner(database, operation):
        from utilities.exam_eta import ExamStageTracker, STAGES
        database.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
        database.commit()
        if not _exam_source_current(database, operation, eid, exam_name, answer_name):
            _finish_ai_operation(operation, "failed", "考试资料已更新，未执行旧分析")
            return
        database.execute("UPDATE exams SET parse_status='running' WHERE id=?", (eid,))
        database.commit()
        stages = [{"key": "analysis", "label": STAGES["analysis"][0], "history_type": STAGES["analysis"][1],
                   "pages": len(ready), "status": "pending"}]
        tracker = ExamStageTracker(operation, stages, subject, model, _log_ai_progress, _record_eta_history)
        summary = _exam_analyze_ready(database, operation, eid, exam_name, answer_name,
                                      (api_url, api_key, model), subject, tracker, force_keys,
                                      max_parallel=cfg.get("EXAM_ANALYSIS_PARALLEL", 4),
                                      auto_answer=auto_answer)
        if summary is None:
            _finish_ai_operation(operation, "failed", "资料已更新，未写回旧分析")
            return
        database.execute("UPDATE exams SET parse_status='done',parse_error='' WHERE id=?", (eid,))
        database.commit()
        _finish_ai_operation(operation, "failed" if summary["failed"] and not summary["done"] else "success",
                             result=summary)
    operation, error = _ai_task_queue.submit(g.user["id"], "exam_analysis", model=model, runner=runner,
                                            course_id=exam["course_id"], resource_key=f"exam:{eid}",
                                            dedup_key=f"exam_analysis|{eid}")
    if error:
        return {"queued": False, "error": error}
    db = get_db()  # Synchronous test runners may have closed their own DB connection.
    db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
    db.execute("UPDATE exams SET parse_status='queued' WHERE id=? AND EXISTS "
               "(SELECT 1 FROM ai_operations WHERE id=? AND status='queued')", (eid, operation["id"]))
    db.commit()
    return {"queued": True, "operation_id": operation["id"]}


def _exam_scope_runner(database, operation, eid, mode, exam_pdf_name, answer_pdf_name, ai_endpoint=None):
    """OCR first, then non-blocking stem/answer figure enrichment with stage ETA."""
    import time as _time
    from utilities.exam_parse import exam_scope_parse, exam_answer_extract
    from utilities.exam_images import (apply_image_matches, context_signature,
                                       locate_question_images, question_index)
    from utilities.exam_eta import ExamStageTracker, stage_plan
    from utilities.pdfgrade import pdf_page_count

    started = _time.time()
    exam = database.execute("SELECT e.*,c.name AS course_name,c.subject AS subject FROM exams e "
                            "JOIN courses c ON c.id=e.course_id WHERE e.id=?", (eid,)).fetchone()
    if not exam:
        _finish_ai_operation(operation, "failed", "考试不存在")
        return
    database.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
    database.commit()
    if not _exam_source_current(database, operation, eid, exam_pdf_name, answer_pdf_name):
        _finish_ai_operation(operation, "failed", "试卷已更新，旧任务不再写回")
        return
    if ai_endpoint is None:  # Compatibility for direct service callers.
        key = database.execute("SELECT base_url,api_key,model FROM ai_api_keys WHERE is_active=1 LIMIT 1").fetchone()
        ai_endpoint = tuple(key) if key else ("", "", "")
    api_url, api_key, model = ai_endpoint
    if not api_key:
        database.execute("UPDATE exams SET parse_status='failed',parse_error='未配置 AI API Key' WHERE id=?", (eid,))
        database.commit()
        _finish_ai_operation(operation, "failed", "未配置 AI API Key")
        return
    subject = _exam_subject(exam)
    exam_path = os.path.join(_upload_dir(), exam_pdf_name)
    answer_path = os.path.join(_upload_dir(), answer_pdf_name) if answer_pdf_name else ""
    # auto_answer 模式：只传了试卷 PDF，没有标准答案，跳过从 PDF 提取答案（会在后面直接 AI 生成）
    answer_source = "" if mode == "auto_answer" else (answer_path if mode == "split" else exam_path)
    exam_pages = pdf_page_count(exam_path)
    answer_pages = pdf_page_count(answer_path) if answer_path else 0
    stages = stage_plan(exam_pages, answer_pages, mode)
    tracker = ExamStageTracker(operation, stages, subject, model, _log_ai_progress, _record_eta_history)
    _log_ai_progress(operation, f"开始处理考试「{exam['title']}」", {
        "exam_id": eid, "subject": subject, "model": model, "mode": mode,
        "pdf_pages": exam_pages + answer_pages, "eta_stages": stages,
        "pipeline_version": "exam_images_v1", "image_threshold": cfg.get("EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE")})
    database.execute("UPDATE exams SET parse_status='running',parse_error='' WHERE id=?", (eid,))
    database.commit()
    usage_hook = operation.get("usage_hook")

    tracker.start("scope")
    tracker.progress("正在识别题目结构（题干、小问层级）...")
    questions, error = exam_scope_parse(exam_path, api_url, api_key, model, answer_pdf=answer_path or None,
                                        mode=mode, usage_hook=usage_hook)
    tracker.finish("scope", "failed" if error else "done")
    if error:
        if _exam_source_current(database, operation, eid, exam_pdf_name, answer_pdf_name):
            database.execute("UPDATE exams SET parse_status='failed',parse_error=? WHERE id=?", (error[:500], eid))
            database.commit()
        _finish_ai_operation(operation, "failed", error[:200])
        return
    all_keys = [item["key"] for item in _scope_items(questions)]
    _tag_scope_items(questions, model)
    saved, questions, _ = _exam_update_scope(database, operation, eid, exam_pdf_name, answer_pdf_name,
                                            lambda current: (questions, None), selected=all_keys)
    if not saved:
        _finish_ai_operation(operation, "failed", "题目或试卷已更新，旧任务不再写回")
        return
    _append_exam_ai_notice(database, eid, api_url, model)
    tracker.progress(f"✓ 识别到 {len(questions)} 道大题、{len(all_keys)} 个批改项；文字已可查看，继续并行提取答案与配图")

    # 保存 source_no_map（小分表题号 → scope key 映射），用于后续小分表导入
    try:
        from utilities.exam_parse import build_source_no_map
        _sn_map = build_source_no_map(questions)
        database.execute("UPDATE exams SET source_no_map=? WHERE id=?",
                         (json.dumps(_sn_map, ensure_ascii=False), eid))
        database.commit()
    except Exception:
        pass  # 非关键路径，失败不影响主流程

    # scope 完成后，answers / stem_images / answer_images 三者互不依赖，并行执行
    # --------------------------------------------------------------------------
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # 捕获具体的 app 对象，避免工作线程里 current_app 不可用
    _flask_app = current_app._get_current_object()

    parallel_tasks = []  # [(name, stage_key, callable), ...]
    if answer_source:
        reference = json.loads(json.dumps(questions))

        def _run_answers():
            """提取标准答案文字 —— 只返回结果，不写 db。"""
            with _flask_app.app_context():
                try:
                    ans, err = exam_answer_extract(answer_source, reference, api_url, api_key, model,
                                                   usage_hook=usage_hook)
                    return ("answers", ans, err)
                except Exception as exc:
                    log.exception("考试标准答案提取异常 exam=%s", eid)
                    return ("answers", None, f"标准答案提取异常：{type(exc).__name__}")
        parallel_tasks.append(_run_answers)

    if exam_path:
        def _run_stem_images():
            with _flask_app.app_context():
                try:
                    ref = json.loads(json.dumps(questions))
                    result, err = locate_question_images(exam_path, ref, api_url, api_key, model,
                                                         side="stem", mode=mode, usage_hook=usage_hook)
                    return ("stem_images", result, err)
                except Exception as exc:
                    log.exception("考试试卷配图异常 exam=%s", eid)
                    return ("stem_images", None, f"配图处理异常：{type(exc).__name__}")
        parallel_tasks.append(_run_stem_images)

    if answer_source and answer_source != exam_path:
        def _run_answer_images():
            with _flask_app.app_context():
                try:
                    ref = json.loads(json.dumps(questions))
                    result, err = locate_question_images(answer_source, ref, api_url, api_key, model,
                                                         side="answer", mode=mode, usage_hook=usage_hook)
                    return ("answer_images", result, err)
                except Exception as exc:
                    log.exception("考试答案配图异常 exam=%s", eid)
                    return ("answer_images", None, f"配图处理异常：{type(exc).__name__}")
        parallel_tasks.append(_run_answer_images)

    # 并行执行所有可并行的任务
    tracker.progress(f"🚀 并行启动 {len(parallel_tasks)} 个处理任务："
                     f"{'、'.join([t.__name__.replace('_run_', '') for t in parallel_tasks])}")
    parallel_results = {}
    with ThreadPoolExecutor(max_workers=min(3, len(parallel_tasks) or 1)) as pool:
        futures = {pool.submit(fn): fn.__name__.replace("_run_", "") for fn in parallel_tasks}
        for future in as_completed(futures):
            name = futures[future]
            tracker.progress(f"⏳ {name} 完成，等待其余并行任务...")
            try:
                parallel_results[name] = future.result()
            except Exception as exc:
                parallel_results[name] = (name, None, str(exc))

    # 主线程按顺序更新 tracker + 写 db（SQLite 串行写 + tracker 线程安全）
    # ---- answers ----
    if "answers" in parallel_results:
        _name, answers, answer_error = parallel_results["answers"]
        tracker.start("answers")
        if answers:
            tracker.progress(f"✓ 标准答案提取完成，合并到 scope...")
            def merge_answers(current):
                ref = json.loads(json.dumps(questions))
                before, latest = question_index(ref), question_index(current)
                for key, values in answers.items():
                    if key not in before or key not in latest:
                        continue
                    old, old_parent = before[key]
                    item, parent = latest[key]
                    if context_signature(old, old_parent, "stem") != context_signature(item, parent, "stem"):
                        continue
                    if item.get("answer") != old.get("answer"):
                        continue
                    for field, value in values.items():
                        if item.get(field) == old.get(field):
                            item[field] = value
                return current, None
            saved, questions, _ = _exam_update_scope(database, operation, eid, exam_pdf_name, answer_pdf_name, merge_answers)
            if not saved:
                _finish_ai_operation(operation, "failed", "题目或试卷已更新，旧任务不再写回")
                return
            tracker.progress(f"✓ 已提取 {len(answers)} 道题的标准答案文字，保留教师修改")
            tracker.finish("answers")
        else:
            tracker.progress(f"⚠ 标准答案提取失败：{(answer_error or '未知错误')[:120]}")
            tracker.finish("answers", "failed", record=False)

    # ---- stem_images ----
    image_summary = {}
    for side, result_key, source, label in [
        ("stem", "stem_images", exam_path, "试卷"),
        ("answer", "answer_images", answer_source, "答案"),
    ]:
        if result_key not in parallel_results:
            continue
        _name, result, image_error = parallel_results[result_key]
        stage_key = side + "_images"
        tracker.start(stage_key)
        if image_error or not result:
            image_summary[side] = {"error": str(image_error or "配图没有返回结果")[:300]}
            tracker.progress(f"⚠ {label}自动配图未完成：{image_summary[side]['error']}")
            tracker.finish(stage_key, "failed", record=False)
            continue
        ref = json.loads(json.dumps(questions))
        def make_merge(s, r, src):
            def merge_images(current):
                messages = []
                checked = dict(r)
                if not r["candidate_count"] and not r["native_image_count"] and not r["warnings"]:
                    checked["not_needed_keys"] = [
                        key for key, (item, _) in question_index(ref).items()
                        if not item.get("needs_image" if s == "stem" else "answer_needs_image")
                        and (s == "stem" or not item.get("subquestions"))]
                summary = apply_image_matches(current, ref, checked, src, _upload_dir(),
                                              f"course_{exam['course_id']}/exams/exam_{eid}/generated",
                                              progress_hook=lambda msg, det=None: messages.append(msg))
                summary.update(ignored_formula_count=r["ignored_formula_count"],
                               rejected_count=r["rejected_count"], warnings=r["warnings"])
                return current, (summary, messages)
            return merge_images
        saved, questions, applied = _exam_update_scope(
            database, operation, eid, exam_pdf_name, answer_pdf_name,
            make_merge(side, result, source))
        if not saved:
            _finish_ai_operation(operation, "failed", "题目或试卷已更新，旧配图不再写回")
            return
        summary, messages = applied
        image_summary[side] = summary
        for message in messages:
            tracker.progress(message)
        for warning in result["warnings"]:
            tracker.progress("⚠ " + warning)
        tracker.progress(f"✓ {label}附图：自动附加 {summary['attached']} 处，"
                         f"待人工确认 {summary['pending']} 处，保留手动 {summary['manual_preserved']} 处")
        tracker.finish(stage_key, record=bool(result.get("request_count")))
        _log_ai_progress(operation, f"{label}配图阶段已保存", {"image_summary": image_summary})

    analysis_summary = _exam_analyze_ready(database, operation, eid, exam_pdf_name, answer_pdf_name,
                                          (api_url, api_key, model), subject, tracker,
                                          max_parallel=cfg.get("EXAM_ANALYSIS_PARALLEL", 4),
                                          auto_answer=(mode == "auto_answer"))
    if analysis_summary is None or not _exam_source_current(database, operation, eid, exam_pdf_name, answer_pdf_name):
        _finish_ai_operation(operation, "failed", "试卷已更新，旧任务不再写回")
        return
    database.execute("UPDATE exams SET parse_status='done',parse_error='' WHERE id=?", (eid,))
    database.commit()
    duration = _time.time() - started
    _record_eta_history("exam_scope_images_v1", subject, model, exam_pages + answer_pages, len(all_keys), duration)
    _log_ai_progress(operation, f"✓ 处理完成：{len(all_keys)} 个批改项；自动配图可手动替换或重新截图",
                     {"image_summary": image_summary})
    _finish_ai_operation(operation, "success", result={"questions_count": len(all_keys), "images": image_summary,
                                                       "analysis": analysis_summary})
    log.info("考试识别与配图完成 exam=%s items=%s duration=%.1fs", eid, len(all_keys), duration)


def _exam_docx_scope_runner(database, operation, eid, mode, exam_docx_name, answer_docx_name, ai_endpoint=None):
    """DOCX 工作台链路：纯文字识别题目 → 提取答案 → AI 补全剩余部分与标签。"""
    import time as _time
    from utilities.exam_parse import (exam_scope_parse_text, exam_answer_extract_text,
                                      build_source_no_map)
    from utilities.exam_eta import ExamStageTracker, STAGES

    started = _time.time()
    exam = database.execute("SELECT e.*,c.name AS course_name,c.subject AS subject FROM exams e "
                            "JOIN courses c ON c.id=e.course_id WHERE e.id=?", (eid,)).fetchone()
    if not exam:
        _finish_ai_operation(operation, "failed", "考试不存在")
        return
    database.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
    database.commit()
    if not _exam_source_current(database, operation, eid, "", ""):
        _finish_ai_operation(operation, "failed", "试卷已更新，旧任务不再写回")
        return
    if ai_endpoint is None:
        key = database.execute("SELECT base_url,api_key,model FROM ai_api_keys WHERE is_active=1 LIMIT 1").fetchone()
        ai_endpoint = tuple(key) if key else ("", "", "")
    api_url, api_key, model = ai_endpoint
    if not api_key:
        database.execute("UPDATE exams SET parse_status='failed',parse_error='未配置 AI API Key' WHERE id=?", (eid,))
        database.commit()
        _finish_ai_operation(operation, "failed", "未配置 AI API Key")
        return
    subject = _exam_subject(exam)
    exam_path = os.path.join(_upload_dir(), exam_docx_name)
    answer_path = os.path.join(_upload_dir(), answer_docx_name) if answer_docx_name else ""
    if not os.path.isfile(exam_path):
        database.execute("UPDATE exams SET parse_status='failed',parse_error='试卷 DOCX 文件不存在' WHERE id=?", (eid,))
        database.commit()
        _finish_ai_operation(operation, "failed", "试卷 DOCX 文件不存在")
        return

    answer_source = ""
    if mode == "combined":
        answer_source = "exam"
    elif mode == "split" and answer_path and os.path.isfile(answer_path):
        answer_source = "answer"

    stages = [{"key": "scope", "label": STAGES["scope"][0], "history_type": STAGES["scope"][1],
               "pages": 1, "status": "pending"}]
    if answer_source:
        stages.append({"key": "answers", "label": STAGES["answers"][0],
                       "history_type": STAGES["answers"][1], "pages": 1, "status": "pending"})
    stages.append({"key": "analysis", "label": STAGES["analysis"][0],
                   "history_type": STAGES["analysis"][1], "pages": 1, "status": "pending"})
    tracker = ExamStageTracker(operation, stages, subject, model, _log_ai_progress, _record_eta_history)
    _log_ai_progress(operation, f"开始处理考试包「{exam['title']}」", {
        "exam_id": eid, "subject": subject, "model": model, "mode": mode,
        "source": "docx", "pipeline_version": "exam_docx_v1"})
    database.execute("UPDATE exams SET parse_status='running',parse_error='' WHERE id=?", (eid,))
    database.commit()
    usage_hook = operation.get("usage_hook")

    tracker.start("scope")
    tracker.progress("正在读取 DOCX 文字并识别题目结构...")
    try:
        exam_text = "\n\n".join(text for _no, text in kg_text.extract_pages(exam_path) if text.strip())
    except Exception as exc:
        log.exception("DOCX 文字提取异常 exam=%s", eid)
        database.execute("UPDATE exams SET parse_status='failed',parse_error=? WHERE id=?",
                         (f"DOCX 文字提取失败：{type(exc).__name__}", eid))
        database.commit()
        tracker.finish("scope", "failed", record=False)
        _finish_ai_operation(operation, "failed", "DOCX 文字提取失败")
        return

    questions, error = exam_scope_parse_text(exam_text, api_url, api_key, model, mode=mode,
                                             usage_hook=usage_hook)
    tracker.finish("scope", "failed" if error else "done")
    if error:
        if _exam_source_current(database, operation, eid, "", ""):
            database.execute("UPDATE exams SET parse_status='failed',parse_error=? WHERE id=?", (error[:500], eid))
            database.commit()
        _finish_ai_operation(operation, "failed", error[:200])
        return

    all_keys = [item["key"] for item in _scope_items(questions)]
    _tag_scope_items(questions, model)
    saved, questions, _ = _exam_update_scope(database, operation, eid, "", "",
                                             lambda current: (questions, None), selected=all_keys)
    if not saved:
        _finish_ai_operation(operation, "failed", "题目或试卷已更新，旧任务不再写回")
        return
    _append_exam_ai_notice(database, eid, api_url, model)
    tracker.progress(f"✓ 识别到 {len(questions)} 道大题、{len(all_keys)} 个批改项")
    try:
        _sn_map = build_source_no_map(questions)
        database.execute("UPDATE exams SET source_no_map=? WHERE id=?",
                         (json.dumps(_sn_map, ensure_ascii=False), eid))
        database.commit()
    except Exception:
        pass

    answer_text = ""
    if answer_source == "exam":
        answer_text = exam_text
    elif answer_source == "answer":
        try:
            answer_text = "\n\n".join(text for _no, text in kg_text.extract_pages(answer_path)
                                      if text.strip())
        except Exception as exc:
            log.exception("答案 DOCX 文字提取异常 exam=%s", eid)
            answer_text = ""

    answers = None
    if answer_text:
        tracker.start("answers")
        tracker.progress("正在从答案文字中提取标准答案...")
        answers, answer_error = exam_answer_extract_text(answer_text, json.loads(json.dumps(questions)),
                                                         api_url, api_key, model, usage_hook=usage_hook)
        if answers:
            ref = json.loads(json.dumps(questions))

            def merge_answers(current):
                from utilities.exam_images import question_index, context_signature
                before, latest = question_index(ref), question_index(current)
                for key, values in answers.items():
                    if key not in before or key not in latest:
                        continue
                    old, old_parent = before[key]
                    item, parent = latest[key]
                    if context_signature(old, old_parent, "stem") != context_signature(item, parent, "stem"):
                        continue
                    if item.get("answer") != old.get("answer"):
                        continue
                    for field, value in values.items():
                        if item.get(field) == old.get(field):
                            item[field] = value
                return current, None

            saved, questions, _ = _exam_update_scope(database, operation, eid, "", "", merge_answers)
            if not saved:
                _finish_ai_operation(operation, "failed", "题目或试卷已更新，旧任务不再写回")
                return
            tracker.progress(f"✓ 已合并 {len(answers)} 道题的参考答案")
            tracker.finish("answers")
        else:
            tracker.progress(f"⚠ 答案提取未完成：{(answer_error or '未知错误')[:120]}；将改由 AI 生成")
            tracker.finish("answers", "failed", record=False)

    analysis_summary = _exam_analyze_ready(
        database, operation, eid, "", "", (api_url, api_key, model), subject, tracker,
        max_parallel=cfg.get("EXAM_ANALYSIS_PARALLEL", 4), auto_answer=True)
    if analysis_summary is None or not _exam_source_current(database, operation, eid, "", ""):
        _finish_ai_operation(operation, "failed", "试卷已更新，旧任务不再写回")
        return
    database.execute("UPDATE exams SET parse_status='done',parse_error='' WHERE id=?", (eid,))
    database.commit()
    duration = _time.time() - started
    _record_eta_history("exam_scope_docx_v1", subject, model, 1, len(all_keys), duration)
    _finish_ai_operation(operation, "success", result={"questions_count": len(all_keys),
                                                       "analysis": analysis_summary})
    log.info("考试包 DOCX 处理完成 exam=%s items=%s duration=%.1fs", eid, len(all_keys), duration)


@_routes.route("/exam/<int:eid>/scope/status")
@role_required("teacher")
def exam_scope_status(eid):
    """考试 scope OCR 状态查询（前端轮询），包含进度日志和 ETA。"""
    db = get_db()
    exam = own_exam(eid)
    import json
    try:
        candidates = json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    if not isinstance(candidates, list):
        candidates = []
    
    # 获取关联的 AI 操作（最新的 exam_scope 操作）
    op = db.execute("""
        SELECT id, status, started_at, progress_log, metadata_json 
        FROM ai_operations 
        WHERE exam_id=? AND operation_type IN ('exam_scope','exam_analysis','paper_generate')
        ORDER BY id DESC LIMIT 1
    """, (eid,)).fetchone()
    
    progress_log = ""
    eta_seconds = None
    eta_confidence = None
    eta_overdue = False
    current_stage = ""
    elapsed_seconds = 0
    metadata = {}
    
    if op:
        progress_log = op["progress_log"] or ""
        
        # 计算已用时间
        if op["started_at"]:
            try:
                from utilities.time_utils import BEIJING_TZ
                from datetime import datetime
                started = datetime.fromisoformat(op["started_at"].replace(" ", "T"))
                if started.tzinfo is None:
                    started = started.replace(tzinfo=BEIJING_TZ)
                elapsed_seconds = (datetime.now(BEIJING_TZ) - started).total_seconds()
            except (ValueError, TypeError):
                pass
        
        # 获取 ETA 预估
        if op["status"] in ("queued", "running"):
            try:
                metadata = json.loads(op["metadata_json"] or "{}")
            except (TypeError, ValueError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            subject = metadata.get("subject", "")
            model = metadata.get("model", "")
            pdf_pages = metadata.get("pdf_pages", 0)
            
            if metadata.get("eta_stages"):
                from utilities.exam_eta import remaining_eta
                estimate = remaining_eta(metadata["eta_stages"], _estimate_eta, subject, model)
                eta_seconds = estimate["eta_seconds"]
                eta_confidence = estimate["eta_confidence"]
                eta_overdue = estimate["eta_overdue"]
                current_stage = estimate["current_stage"]
            elif metadata:
                eta, confidence = _estimate_eta("exam_scope", subject, model, pdf_pages)
                if eta:
                    eta_seconds = max(0, eta - elapsed_seconds)
                    eta_confidence = confidence
    
    return jsonify({
        "parse_status": exam["parse_status"] or "",
        "parse_error": exam["parse_error"] or "",
        "questions_count": len(candidates),
        "exam_pdf": bool(exam["exam_pdf"]),
        "answer_pdf": bool(exam["answer_pdf"]),
        "progress_log": progress_log,
        "elapsed_seconds": round(elapsed_seconds),
        "eta_seconds": eta_seconds,
        "eta_confidence": eta_confidence,
        "eta_overdue": eta_overdue,
        "current_stage": current_stage,
        "image_stats": _exam_image_counts(candidates),
        "image_updates": _exam_image_updates(candidates),
        "analysis_updates": _exam_analysis_updates(candidates),
    })


def _exam_analysis_updates(candidates):
    from utilities.exam_analysis import ANALYSIS_FIELDS, needs_review, confidence, threshold
    from utilities.exam_images import question_index
    limit = threshold()
    result = []
    for key, (item, parent) in question_index(candidates).items():
        if item.get("subquestions"):
            continue
        review_needed, review_reasons = needs_review(item, parent)
        # 计算信心值摘要
        stem_conf = confidence(item.get("stem_confidence")) or 0
        answer_conf = confidence(item.get("answer_confidence")) or 0
        result.append({
            "key": key,
            **{field: item.get(field) for field in ANALYSIS_FIELDS},
            "status": item.get("analysis_status", "waiting"),
            "reason": item.get("analysis_reason", ""),
            "confidence": item.get("analysis_confidence"),
            "confirmed": bool(item.get("confirmed")),
            "suggestion": item.get("analysis_suggestion"),
            "needs_review": review_needed,
            "review_reasons": review_reasons,
            "stem_confidence": stem_conf,
            "answer_confidence": answer_conf,
            "low_confidence": stem_conf < limit or answer_conf < limit,
        })
    return result


def _exam_image_counts(candidates):
    from utilities.exam_images import image_paths, question_index
    counts = {"automatic": 0, "manual": 0, "pending": 0}
    for question, _ in question_index(candidates).values():
        for field in ("stem_image", "answer_image"):
            if image_paths(question, field):
                counts["automatic" if question.get(field + "_source") == "auto" else "manual"] += 1
            meta = question.get(field + "_meta") or {}
            if isinstance(meta, dict) and meta.get("status") in ("low_confidence", "uncertain", "save_failed"):
                counts["pending"] += 1
    return counts


def _exam_image_updates(candidates):
    from utilities.exam_images import image_paths, question_index
    updates = []
    for key, (question, _) in question_index(candidates).items():
        for field in ("stem_image", "answer_image"):
            paths = image_paths(question, field)
            meta = question.get(field + "_meta") or {}
            meta = meta if isinstance(meta, dict) else {}
            if not paths and meta.get("status") not in ("low_confidence", "uncertain", "save_failed"):
                continue
            updates.append({"key": key, "field": field, "urls": [url_for("uploaded_file", filename=p) for p in paths],
                            "source": question.get(field + "_source") or "manual",
                            "confidence": meta.get("confidence"), "status": meta.get("status"), "page": meta.get("page")})
    return updates


@_routes.route("/exam/<int:eid>")
@role_required("teacher")
def exam_detail(eid):
    db = get_db()
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    rows = db.execute("""
        SELECT u.id, u.username, u.display_name, u.student_no,
           s.score, s.comment, COALESCE(s.status,'pending') AS score_status,
           s.answer_sheet, s.grading_report, s.grading_status,
           s.per_question_scores
        FROM enrollments e
        JOIN users u ON u.id=e.student_id
        LEFT JOIN exam_scores s ON s.exam_id=? AND s.student_id=u.id
        WHERE e.course_id=? AND u.active=1 ORDER BY u.display_name""", (eid, exam["course_id"])).fetchall()

    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    try:
        selected_keys = _json.loads(exam["scope_selected"] or "[]")
    except (TypeError, ValueError):
        selected_keys = []
    # 母题与小问的 AI 校验标记；旧数据未回填时按空列表展示。
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate["ai_marks"] = ai_marks.normalize(candidate.get("ai_marks"))
            for part in candidate.get("subquestions") or []:
                if isinstance(part, dict):
                    part["ai_marks"] = ai_marks.normalize(part.get("ai_marks"))
    scope_items = _scope_items(candidates, selected_keys) if candidates else []
    parse_operation = db.execute("SELECT progress_log,metadata_json,status FROM ai_operations "
                                  "WHERE exam_id=? AND operation_type IN ('exam_scope','exam_analysis','paper_generate') ORDER BY id DESC LIMIT 1",
                                 (eid,)).fetchone()

    workspace = exam_workspace.is_workspace_course(course)
    rel_dir = f"course_{exam['course_id']}/exams/exam_{eid}"
    has_docx = os.path.isfile(os.path.join(_upload_dir(), *rel_dir.split("/"), "exam.docx"))
    has_answer_docx = os.path.isfile(os.path.join(_upload_dir(), *rel_dir.split("/"), "answer.docx"))
    normal_courses, bank_subjects, bank_exam_types = [], [], []
    if workspace:
        normal_courses = db.execute(
            "SELECT id,name FROM courses WHERE COALESCE(workspace_owner_id,0)=0 ORDER BY name").fetchall()
        from utilities import system_bank
        bank_subjects, bank_exam_types = system_bank.SUBJECTS, system_bank.EXAM_TYPES

    # 班级逐题分析矩阵（学生 × 题目 × 得分/对错 + 每题班统计）
    matrix_input = []
    for r in rows:
        pqs_raw = r["per_question_scores"]
        try:
            pqs = _json.loads(pqs_raw) if pqs_raw else {}
        except (TypeError, ValueError):
            pqs = {}
        matrix_input.append({
            "student_id": r["id"],
            "display_name": r["display_name"],
            "student_no": r["student_no"] or "",
            "score": r["score"],
            "status": r["score_status"],
            "per_question_scores": pqs,
        })
    from utilities.exam_wrong import build_exam_score_matrix
    score_matrix = build_exam_score_matrix(exam, matrix_input, candidates)

    return render_template("exam.html", exam=exam, course=course, rows=rows,
                           candidates=candidates, scope_items=scope_items, parse_operation=parse_operation,
                           image_stats=_exam_image_counts(candidates),
                           image_threshold=cfg.get("EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE"),
                           exam_marks=ai_marks.normalize(exam["ai_marks"]),
                           ai_vendors=ai_marks.AI_VENDORS,
                           workspace=workspace, workspace_subject=course["subject"],
                           has_docx=has_docx, has_answer_docx=has_answer_docx,
                           normal_courses=normal_courses, bank_subjects=bank_subjects,
                           bank_exam_types=bank_exam_types, score_matrix=score_matrix)


def _class_report_payload(eid):
    """汇总一次考试的班级评价报告数据（纯统计，不调 AI）。

    输入数据全部来自系统已落库的原始记录：
      - exams.scope_candidates（每题 tags / method_tags / full_score / analysis.difficulty）
      - exam_scores.per_question_scores（每位学生每道题的得分）
      - enrollments（选课 / 缺考名单）
    """
    db = get_db()
    exam = dict(own_exam(eid))
    course = dict(own_course(exam["course_id"]))
    rows = db.execute("""
        SELECT u.id, u.username, u.display_name, u.student_no,
           s.score, s.comment, COALESCE(s.status,'pending') AS score_status,
           s.per_question_scores
        FROM enrollments e
        JOIN users u ON u.id=e.student_id
        LEFT JOIN exam_scores s ON s.exam_id=? AND s.student_id=u.id
        WHERE e.course_id=? AND u.active=1 ORDER BY u.display_name""", (eid, exam["course_id"])).fetchall()
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    matrix_input = []
    for r in rows:
        try:
            pqs = _json.loads(r["per_question_scores"]) if r["per_question_scores"] else {}
        except (TypeError, ValueError):
            pqs = {}
        matrix_input.append({
            "student_id": r["id"],
            "display_name": r["display_name"],
            "student_no": r["student_no"] or "",
            "score": r["score"],
            "status": r["score_status"],
            "per_question_scores": pqs,
        })
    from utilities.exam_wrong import build_exam_score_matrix
    from utilities.exam_report import build_report, render_report_markdown
    score_matrix = build_exam_score_matrix(exam, matrix_input, candidates)
    exam_with_subject = {**exam, "subject": course.get("subject") or exam.get("subject", "")}
    report = build_report(exam_with_subject, candidates, score_matrix,
                          exam_full_score=float(exam.get("full_score") or 100))
    markdown = render_report_markdown(report)
    # 用系统的 render_markdown 过一遍——LaTeX $...$ / $$...$$ 会被保护/渲染，
    # 未装 latex2mathml 时回退为原始 $...$ 文本交给前端 KaTeX。
    from utilities.report import render_markdown as _render_md
    markdown_html = _render_md(markdown, server_mathml=False)
    return {"exam": exam, "course": course, "report": report,
            "markdown": markdown, "markdown_html": markdown_html}


@_routes.route("/exam/<int:eid>/report", methods=["GET"])
@role_required("teacher")
def exam_class_report(eid):
    """返回班级评价报告 JSON：{ report, markdown, markdown_html, ok }。"""
    payload = _class_report_payload(eid)
    return jsonify({"ok": True, **payload})


@_routes.route("/exam/<int:eid>/report/view", methods=["GET"])
@role_required("teacher")
def exam_class_report_view(eid):
    """班级评价报告独立页面（新标签页打开，便于阅读、打印和导出 PDF）。"""
    payload = _class_report_payload(eid)
    return render_template("exam_report_page.html",
                           exam=payload["exam"], course=payload["course"],
                           report=payload["report"],
                           markdown_html=payload["markdown_html"])


@_routes.route("/exam/<int:eid>/ai-marks", methods=["POST"])
@role_required("teacher")
def exam_ai_marks(eid):
    """整卷手动附加/移除 AI 校验标记。"""
    db = get_db()
    exam = own_exam(eid)
    current = ai_marks.normalize(exam["ai_marks"])
    if request.form.get("action") == "remove":
        marks, removed = ai_marks.remove(current, request.form.get("vendor", ""),
                                         request.form.get("model", ""))
        message = "已移除该 AI 校验标记" if removed else "该标记已不存在"
    else:
        vendor, model = ai_marks.split_selection(request.form.get("mark", ""))
        if not ai_marks.is_catalog_model(vendor, model):
            flash("请从下拉菜单选择受支持的 AI 厂商与模型")
            return redirect(url_for("exam_detail", eid=eid))
        marks, changed = ai_marks.add(current, vendor=vendor, model=model,
                                      source="manual", by=g.user["username"])
        message = "已添加 AI 校验标记" if changed else "该模型已标记过这份试卷"
    db.execute("UPDATE exams SET ai_marks=? WHERE id=?", (ai_marks.dump(marks), eid))
    db.commit()
    flash(message)
    return redirect(url_for("exam_detail", eid=eid))


# ---------------------------------------------------------------------------
# 考试小分表导入（上传 → 预览 → commit）
# ---------------------------------------------------------------------------

@_routes.route("/exam/<int:eid>/scorecard/upload", methods=["POST"])
@role_required("teacher")
def exam_scorecard_upload(eid):
    """上传小分表文件，解析后返回预览（不写库）。"""
    db = get_db()
    exam = dict(own_exam(eid))

    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "未选择文件"})

    filename, _ = _safe_upload_name(file.filename)
    allowed_excel = (".xlsx", ".xls", ".csv")
    allowed_image = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
    is_image = filename.lower().endswith(allowed_image)
    if not filename.lower().endswith(allowed_excel) and not is_image:
        return jsonify({"ok": False, "error": f"仅支持 Excel/CSV ({allowed_excel}) 或图片 ({allowed_image})"})

    # 保存到上传目录（临时）
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)
    if size > cfg.get("MAX_UPLOAD_MB") * 1024 * 1024:
        return jsonify({"ok": False, "error": "小分表文件超过上传上限"}), 400
    safe_name = f"scorecard_{eid}_{secrets.token_hex(8)}_{filename}"
    save_path = os.path.join(_upload_dir(), safe_name)
    file.save(save_path)

    # 解析
    try:
        from utilities.exam_import import (parse_scorecard, match_or_create_students,
                                            parse_scorecard_image, check_structure_match,
                                            scope_question_options, normalize_source_no_map)

        if is_image:
            from PIL import Image
            with Image.open(save_path) as image:
                image.verify()
            api_url, api_key, model, err = _ai_endpoint(g.user["id"])
            if err:
                os.remove(save_path)
                return jsonify({"ok": False, "error": f"VLM 未配置：{err}"})
            parsed = parse_scorecard_image(save_path, api_url=api_url, api_key=api_key, model=model)
        else:
            parsed = parse_scorecard(save_path)
        if not parsed.rows:
            os.remove(save_path)
            return jsonify({"ok": False, "error": "; ".join(parsed.notes) or "小分表没有有效成绩行"}), 400

        # 学生匹配预览（commit=False）
        match_result = match_or_create_students(db, exam["course_id"], parsed.rows, commit=False)

        # 读取 source_no_map 和 scope_candidates
        sn_map = normalize_source_no_map(exam.get("source_no_map"))
        try:
            candidates = json.loads(exam.get("scope_candidates") or "[]")
        except (TypeError, ValueError):
            candidates = []

        # 结构一致性检查
        struct_match = check_structure_match(sn_map, parsed.question_columns, candidates)

        # scope 题目下拉（给手动 mapping 用）
        scope_opts = scope_question_options(candidates)

        return jsonify({
            "ok": True,
            "filename": safe_name,
            "notes": parsed.notes,
            "question_columns": [{"col": c, "num": n} for c, n in parsed.question_columns],
            "rows": [
                {
                    "name": r.student_name,
                    "student_no": r.student_no,
                    "total_score": r.total_score,
                    "is_absent": r.is_absent,
                    "per_question": r.per_question,
                }
                for r in parsed.rows
            ],
            "match": match_result,
            "source_no_map": sn_map,
            "structure": {
                "status": struct_match.status,
                "coverage": struct_match.coverage,
                "total_scope_questions": struct_match.total_scope_questions,
                "total_scorecard_cols": struct_match.total_scorecard_cols,
                "matched": struct_match.matched,
                "missing_in_scorecard": struct_match.missing_in_scorecard,
                "extra_in_scorecard": struct_match.extra_in_scorecard,
                "manual_mapping_available": struct_match.manual_mapping_available,
            },
            "scope_options": scope_opts,
            "exam": {
                "id": exam["id"],
                "title": exam["title"],
                "course_id": exam["course_id"],
                "full_score": exam.get("full_score") or 100,
            },
        })
    except Exception as exc:
        log.exception("小分表解析失败")
        if os.path.exists(save_path):
            os.remove(save_path)
        return jsonify({"ok": False, "error": f"解析失败：{exc}"}), 400


@_routes.route("/exam/<int:eid>/scorecard/commit", methods=["POST"])
@role_required("teacher")
def exam_scorecard_commit(eid):
    """确认导入：写 exam_scores + 入班 + 生成错题本。

    前端 POST JSON:
      {
        "filename": "scorecard_xxx.xlsx",
        "rows": [{name, student_no, total_score, is_absent, per_question}],
        "match_items": [{row_index, status, user_id, new_user_id?, created_username?}]
      }
    """
    db = get_db()
    exam = dict(own_exam(eid))
    course = dict(own_course(exam["course_id"]))
    payload = request.get_json(silent=True)
    from utilities.exam_import import (ScorecardError, prepare_import_rows, match_or_create_students,
                                       normalize_source_no_map, question_number, scope_question_options,
                                       build_source_no_map_from_scope)
    from utilities.exam_wrong import generate_wrong_points_from_scorecard, emit_scorecard_wrong_question_cards
    savepoint_active = False
    try:
        score_rows, original_indices, choices = prepare_import_rows(payload)
        candidates = _json_or_none(exam["scope_candidates"]) or []
        if not isinstance(candidates, list):
            raise ScorecardError("考试题目结构无效")
        sn_map = normalize_source_no_map(exam.get("source_no_map"))
        # 关键兜底：若 exam.source_no_map 缺失（解构时没有持久化题号映射），
        # 按 scope_candidates 的自然顺序生成一个连续的 1..N 映射。
        if not sn_map and candidates:
            sn_map = build_source_no_map_from_scope(candidates)
        overrides = payload.get("question_mapping_overrides", {})
        if not isinstance(overrides, dict):
            raise ScorecardError("题号映射必须是对象")
        valid_keys = {item["key"] for item in scope_question_options(candidates)}
        for raw_number, scope_key in overrides.items():
            number = question_number(raw_number)
            if number is None or not isinstance(scope_key, str) or (scope_key and scope_key not in valid_keys):
                raise ScorecardError("题号映射不属于当前考试题目")
            if not scope_key:
                sn_map.pop(number, None)
            else:
                sn_map[number] = {**sn_map.get(number, {}), "key": scope_key}
        filename = payload.get("filename", "")
        if not isinstance(filename, str) or (filename and (not filename.startswith(f"scorecard_{eid}_") or
                os.path.basename(filename) != filename or "\\" in filename)):
            raise ScorecardError("小分表来源文件无效")
        db.execute("SAVEPOINT scorecard_import")
        savepoint_active = True
        match_result = match_or_create_students(db, exam["course_id"], score_rows,
                                               commit=True, student_choices=choices)
        wrong_points_summary = []
        wrong_cards_summary = []
        created_accounts = []
        subject = course.get("subject") or ""
        for index, (row, item) in enumerate(zip(score_rows, match_result["items"])):
            user_id = item["user_id"]
            status = "absent" if row.is_absent else "recorded"
            score = format(row.total_score, ".15g") if row.total_score is not None else ""
            comment = ("小分表导入（缺考）" if row.is_absent else
                       f"小分表导入: 总分 {score}" if score else "小分表导入")
            db.execute(
                "INSERT INTO exam_scores(exam_id,student_id,score,comment,status,per_question_scores,scorecard_file) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(exam_id,student_id) DO UPDATE SET "
                "score=excluded.score,comment=excluded.comment,status=excluded.status, "
                "per_question_scores=excluded.per_question_scores,scorecard_file=excluded.scorecard_file, "
                "updated_at=CURRENT_TIMESTAMP",
                (eid, user_id, score, comment, status,
                 json.dumps({"total": row.total_score, "per": row.per_question}, ensure_ascii=False), filename))
            # 1) 老路径：写 exam_tag_results + student_weak_points（标签薄弱点）
            wp = generate_wrong_points_from_scorecard(
                db, eid, exam["course_id"], user_id, row.per_question,
                sn_map, candidates, exam_full_score=exam.get("full_score") or 100,
                subject=subject)
            if wp["wrong"] + wp["partial"]:
                wrong_points_summary.append({"student_id": user_id, "wrong": wp["wrong"],
                                             "partial": wp["partial"], "tags": sorted(set(wp["tags_written"]))})
            # 2) 新路径：写 student_manual_wrong_questions 错题卡，让学生在统一错题本看到
            cards = emit_scorecard_wrong_question_cards(
                db, eid, exam["course_id"], user_id, row.per_question,
                sn_map, candidates, subject=subject,
                exam_title=exam.get("title") or "",
                exam_full_score=exam.get("full_score") or 100)
            if cards["written"]:
                wrong_cards_summary.append({"student_id": user_id, "cards_written": cards["written"],
                                            "dismissed": cards["dismissed"]})
            if item["status"] == "new_created":
                created_accounts.append({"row_index": original_indices[index], "name": item["name"],
                                         "username": item["created_username"],
                                         "temporary_password": item["created_temp_password"]})
        db.commit()
        savepoint_active = False
    except Exception as exc:
        if savepoint_active and db.in_transaction:
            db.execute("ROLLBACK TO SAVEPOINT scorecard_import")
            db.execute("RELEASE SAVEPOINT scorecard_import")
        if isinstance(exc, (ScorecardError, ValueError)):
            return jsonify({"ok": False, "error": str(exc)}), 400
        log.exception("小分表导入失败，写入已回滚")
        return jsonify({"ok": False, "error": "导入失败，未保存本次学生或成绩，请重试"}), 500

    return jsonify({
        "ok": True,
        "written": len(score_rows),
        "summary": match_result["summary"],
        "wrong_points": len(wrong_points_summary),
        "wrong_cards": sum(d["cards_written"] for d in wrong_cards_summary),
        "details": wrong_points_summary[:50],  # 最多 50 条，避免返回太大
        "cards_details": wrong_cards_summary[:50],
        "created_accounts": created_accounts,
    })


@_routes.route("/exam/<int:eid>/scorecard/check", methods=["GET"])
@role_required("teacher")
def exam_scorecard_check(eid):
    """获取当前考试已有的 exam_scores 摘要（用于前端展示哪些学生已有成绩）。"""
    db = get_db()
    exam = own_exam(eid)

    rows = db.execute("""
        SELECT es.student_id, es.score, es.status, es.per_question_scores,
               u.display_name, u.student_no
        FROM exam_scores es JOIN users u ON es.student_id = u.id
        WHERE es.exam_id = ?
        ORDER BY u.display_name
    """, (eid,)).fetchall()

    return jsonify({
        "ok": True,
        "count": len(rows),
        "rows": [
            {
                "student_id": r["student_id"],
                "name": r["display_name"],
                "student_no": r["student_no"],
                "score": r["score"],
                "status": r["status"],
                "per_question_scores": _json_or_none(r["per_question_scores"]) or {},
            }
            for r in rows
        ],
    })



@_routes.route("/exam/<int:eid>/scores", methods=["POST"])
@role_required("teacher")
def exam_scores_save(eid):
    db = get_db()
    exam = own_exam(eid)
    roster_ids = {str(row[0]) for row in db.execute(
        "SELECT u.id FROM enrollments e JOIN users u ON u.id=e.student_id "
        "WHERE e.course_id=? AND u.role='student' AND u.active=1",
        (exam["course_id"],)).fetchall()}
    for key in request.form:
        if not key.startswith("score_"):
            continue
        sid = key[len("score_"):]
        if sid not in roster_ids:
            continue
        score = request.form.get(key, "").strip()
        comment = request.form.get(f"comment_{sid}", "").strip()
        requested = request.form.get(f"status_{sid}", "")
        if requested not in {"pending", "absent", "recorded"}:
            # 兼容旧页面/客户端：有分数或评语视为即时录入；空值仍是待录入。
            requested = "recorded" if score or comment else "pending"
        elif requested == "pending" and (score or comment):
            # 输入内容本身意味着已录入，避免因漏改状态而把成绩误存为待处理。
            requested = "recorded"
        if requested == "recorded" and not score and not comment:
            requested = "pending"
        if requested == "pending":
            from utilities.exam_wrong import clear_exam_results
            clear_exam_results(db, eid, int(sid))
            db.execute("DELETE FROM exam_scores WHERE exam_id=? AND student_id=?", (eid, sid))
            continue
        if requested == "absent":
            # 缺考不是零分；不保留之前的分数，以免切回已录入时旧成绩意外重现。
            score = ""
            from utilities.exam_wrong import clear_exam_results
            clear_exam_results(db, eid, int(sid))
            db.execute("UPDATE exam_scores SET per_question_scores='' WHERE exam_id=? AND student_id=?", (eid, sid))
        db.execute(
            "INSERT INTO exam_scores(exam_id,student_id,score,comment,status,updated_at) "
            "VALUES(?,?,?,?,?,CURRENT_TIMESTAMP) "
            "ON CONFLICT(exam_id,student_id) DO UPDATE SET score=excluded.score, "
            "comment=excluded.comment,status=excluded.status,updated_at=CURRENT_TIMESTAMP",
            (eid, sid, score, comment, requested))
    db.commit()
    flash("考试状态已保存；已录入成绩/评语立即对对应学生可见，缺考不会按零分计入。")
    return redirect(url_for("exam_detail", eid=eid))


@_routes.route("/exam/<int:eid>/student/<int:student_id>/upload-answer", methods=["POST"])
@role_required("teacher")
def exam_upload_student_answer(eid, student_id):
    """上传学生答卷/答题卡。"""
    db = get_db()
    exam = own_exam(eid)
    
    # 验证学生是否在课程中
    enrolled = db.execute(
        "SELECT 1 FROM enrollments e JOIN users u ON u.id=e.student_id "
        "WHERE e.course_id=? AND e.student_id=? AND u.active=1 AND u.role='student'",
        (exam["course_id"], student_id)
    ).fetchone()
    if not enrolled:
        return jsonify({"error": "学生不在该课程中"}), 404
    prior = db.execute("SELECT grading_status FROM exam_scores WHERE exam_id=? AND student_id=?",
                       (eid, student_id)).fetchone()
    if prior and prior["grading_status"] in ("queued", "running"):
        return jsonify({"error": "批改任务尚未结束，请等待完成后更换答卷"}), 400
    
    file = request.files.get("answer_sheet")
    if not file or not file.filename:
        return jsonify({"error": "请选择文件"}), 400
    
    # 验证文件类型
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in (".pdf", ".png", ".jpg", ".jpeg"):
        return jsonify({"error": "只支持 PDF 或图片格式"}), 400
    
    # 保存文件
    import uuid
    filename = f"answer_{eid}_{student_id}_{uuid.uuid4().hex[:8]}{ext}"
    filepath = os.path.join(_upload_dir(), filename)
    file.save(filepath)
    
    # 更新数据库
    db.execute(
        "INSERT INTO exam_scores(exam_id,student_id,answer_sheet,updated_at) "
        "VALUES(?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(exam_id,student_id) DO UPDATE SET answer_sheet=excluded.answer_sheet,updated_at=CURRENT_TIMESTAMP",
        (eid, student_id, filename)
    )
    db.commit()
    
    return jsonify({"ok": True, "filename": filename})


@_routes.route("/exam/<int:eid>/student/<int:student_id>/grade", methods=["POST"])
@role_required("teacher")
def exam_grade_student(eid, student_id):
    """启动 AI 批改学生答卷（后台异步任务）。"""
    import json as _json
    db = get_db()
    exam = own_exam(eid)
    
    # 获取学生信息和答卷
    row = db.execute(
        "SELECT u.id, u.display_name, s.answer_sheet, s.grading_status "
        "FROM enrollments e "
        "JOIN users u ON u.id=e.student_id "
        "LEFT JOIN exam_scores s ON s.exam_id=? AND s.student_id=u.id "
        "WHERE e.course_id=? AND e.student_id=? AND u.active=1 AND u.role='student'",
        (eid, exam["course_id"], student_id)
    ).fetchone()
    
    if not row:
        return jsonify({"error": "学生不在该课程中"}), 404
    
    if not row["answer_sheet"]:
        return jsonify({"error": "请先上传学生答卷"}), 400
    
    answer_sheet_path = os.path.join(_upload_dir(), row["answer_sheet"])
    if not os.path.exists(answer_sheet_path):
        return jsonify({"error": "答卷文件不存在，请重新上传"}), 400
    
    # 检查是否已经在批改中
    if row["grading_status"] in ("queued", "running"):
        return jsonify({"error": "批改任务正在进行中"}), 400
    
    # 获取题目结构
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "考试题目未解析"}), 400
    
    if not candidates:
        return jsonify({"error": "考试题目为空，请先上传试卷"}), 400
    
    # 获取 AI API 配置
    api_url, api_key, model, error = _ai_endpoint(g.user["id"])
    if error:
        return jsonify({"error": error}), 400
    
    student_name = row["display_name"]
    previous_status = row["grading_status"] or ""
    # 先预留状态，再启动线程；不同教师也不能同时为同一学生重复入队。
    reserved = db.execute(
        "UPDATE exam_scores SET grading_status='queued' WHERE exam_id=? AND student_id=? "
        "AND COALESCE(grading_status,'') NOT IN ('queued','running')",
        (eid, student_id)).rowcount
    if not reserved:
        return jsonify({"error": "批改任务正在进行中"}), 400
    db.commit()
    
    def runner(database, operation):
        """后台执行批改任务。"""
        from utilities import exam_grading
        try:
            if not database.execute(
                    "SELECT 1 FROM exam_scores s JOIN exams e ON e.id=s.exam_id "
                    "JOIN enrollments en ON en.course_id=e.course_id AND en.student_id=s.student_id "
                    "JOIN users u ON u.id=s.student_id AND u.active=1 AND u.role='student' "
                    "WHERE s.exam_id=? AND s.student_id=? AND s.answer_sheet=?",
                    (eid, student_id, row["answer_sheet"])).fetchone():
                raise ValueError("学生记录、选课或答卷已变化，任务取消")
            database.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
            database.execute("UPDATE exam_scores SET grading_status='running' WHERE exam_id=? AND student_id=?",
                             (eid, student_id))
            database.commit()
            _log_ai_progress(operation, f"开始批改学生「{student_name}」的答卷", {
                "exam_id": eid, "student_id": student_id, "model": model})
            current = database.execute("SELECT * FROM exams WHERE id=?", (eid,)).fetchone()
            if not current:
                raise ValueError("考试已删除，任务取消")
            current_candidates = json.loads(current["scope_candidates"] or "[]")
            report, grading_error = exam_grading.run_grading_pipeline(
                dict(current), {"id": student_id, "display_name": student_name}, current_candidates,
                answer_sheet_path, api_url, api_key, model, usage_hook=operation.get("usage_hook"))
            if grading_error or not isinstance(report, dict):
                raise ValueError(grading_error or "批改报告格式无效")
            from utilities.exam_import import score_value
            score_total = score_value(report.get("total_score"))
            score_max = score_value(report.get("total_max"))
            if score_total is None or score_max is None or score_max <= 0 or score_total > score_max:
                raise ValueError("批改总分或满分无效，原有成绩未覆盖")
            report["created_at"] = now_beijing().isoformat()
            # 新 AI 成绩不能继续沿用旧小分表的逐题统计。
            from utilities.exam_wrong import clear_exam_results
            clear_exam_results(database, eid, student_id)
            changed = database.execute(
                "UPDATE exam_scores SET grading_report=?,grading_status='done',score=?,status='recorded', "
                "per_question_scores='',scorecard_file='',updated_at=CURRENT_TIMESTAMP "
                "WHERE exam_id=? AND student_id=? AND answer_sheet=?",
                (json.dumps(report, ensure_ascii=False), format(score_total, ".15g"),
                 eid, student_id, row["answer_sheet"])).rowcount
            if not changed:
                raise ValueError("答卷记录已变化，旧任务结果未保存")
            # _finish_ai_operation 使用同一连接提交业务结果与成功状态。
            _finish_ai_operation(operation, "success", result={
                "total_score": report.get("total_score"), "total_max": report.get("total_max")})
        except Exception as exc:
            database.rollback()
            database.execute(
                "UPDATE exam_scores SET grading_status='failed' WHERE exam_id=? AND student_id=?",
                (eid, student_id))
            _finish_ai_operation(operation, "failed", str(exc))
    
    # 提交后台任务
    try:
        operation, queue_err = _ai_task_queue.submit(
            g.user["id"], "exam_grading", model=model, runner=runner,
            course_id=exam["course_id"], resource_key=f"exam_grading:{eid}:{student_id}",
            dedup_key=f"exam_grading|{eid}|{student_id}")
    except Exception:
        log.exception("考试答卷任务入队异常")
        operation, queue_err = None, "加入后台队列失败，请重试"
    
    if queue_err or not operation:
        db.execute("UPDATE exam_scores SET grading_status=? WHERE exam_id=? AND student_id=? AND grading_status='queued'",
                   (previous_status, eid, student_id))
        db.commit()
        return jsonify({"error": queue_err or "加入后台队列失败"}), 500
    
    # 只关联操作，不再写 queued，避免覆盖已完成/失败的 worker。
    db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
    db.commit()
    
    return jsonify({
        "queued": True,
        "operation_id": operation["id"],
        "message": "批改任务已加入队列"
    })
    
@_routes.route("/exam/<int:eid>/student/<int:student_id>/grading-report")
@role_required("teacher")
def exam_grading_report(eid, student_id):
    """查看学生批改报告。"""
    import json as _json
    db = get_db()
    exam = own_exam(eid)
    course = db.execute("SELECT * FROM courses WHERE id=?", (exam["course_id"],)).fetchone()
    
    # 获取批改报告
    row = db.execute(
        "SELECT u.id, u.display_name, u.student_no, s.grading_report, s.score, s.answer_sheet "
        "FROM enrollments e "
        "JOIN users u ON u.id=e.student_id "
        "LEFT JOIN exam_scores s ON s.exam_id=? AND s.student_id=u.id "
        "WHERE e.course_id=? AND e.student_id=? AND u.active=1 AND u.role='student'",
        (eid, exam["course_id"], student_id)
    ).fetchone()
    
    if not row:
        flash("学生不在该课程中")
        return redirect(url_for("exam_detail", eid=eid))
    
    if not row["grading_report"]:
        flash("该学生还没有批改报告")
        return redirect(url_for("exam_detail", eid=eid))
    
    try:
        report = _json.loads(row["grading_report"])
    except (TypeError, ValueError):
        flash("批改报告数据异常")
        return redirect(url_for("exam_detail", eid=eid))
    
    return render_template("exam_grading_report.html",
                           exam=exam, course=course, student=row, report=report)


@_routes.route("/exam/<int:eid>/scope/edit", methods=["POST"])
@role_required("teacher")
def exam_scope_edit(eid):
    """AJAX 编辑题目字段（题干、答案、方法、难度、确认状态、标签等）。"""
    import json as _json
    db = get_db()
    exam = own_exam(eid)

    data = request.get_json(silent=True) or {}
    question_key = str(data.get("question_key") or "").strip()
    field = data.get("field")
    value = data.get("value")

    # 支持的可编辑字段（文本、数值、数组）
    editable_fields = ("stem", "hint", "answer", "solution", "method", "difficulty", "difficulty_reason",
                       "tags", "method_tags", "confirmed", "inputs_confirmed")
    if not question_key or field not in editable_fields:
        return jsonify({"error": "参数错误"}), 400

    # 类型转换
    if field == "difficulty":
        value = int(value) if isinstance(value, (int, float, str)) and str(value).isdigit() else 3
        if not 1 <= value <= 5:
            return jsonify({"error": "难度应为 1–5 星"}), 400
    elif field in ("tags", "method_tags"):
        # tags 应该是数组
        if isinstance(value, str):
            value = [t.strip() for t in value.split(",") if t.strip()]
        elif not isinstance(value, list):
            value = []
        value = list(dict.fromkeys(t.strip()[:80] for t in value if isinstance(t, str) and t.strip()))[:6]
    elif field in ("confirmed", "inputs_confirmed"):
        if not isinstance(value, bool):
            return jsonify({"error": "确认字段只接受布尔值"}), 400
    else:
        value = str(value or "").strip()

    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500

    # 在 candidates 中找到对应题目并更新
    found = False
    parent_obj = None
    from utilities.exam_analysis import mark_edited

    def _apply(target):
        """对单个题目标写字段更新 + confirmed→inputs_confirmed 联动。"""
        if target.get(field) != value:
            mark_edited(target, field, value)
        target[field] = value
        if field == "confirmed" and value is True:
            target["inputs_confirmed"] = True  # 手动确认同时解锁 confidence 豁免

    for parent in candidates:
        parent_key = str(parent.get("key") or parent.get("no") or "")
        if parent_key == question_key:
            _apply(parent)
            if field == "stem":
                for part in parent.get("subquestions") or []:
                    part.update(analysis_status="waiting", analysis_reason="母题条件已修改，请重新核对")
            found = True
            parent_obj = parent
            break
        for i, part in enumerate(parent.get("subquestions") or []):
            part_key = str(part.get("key") or f"{parent_key}.{i+1}")
            if part_key == question_key:
                _apply(part)
                found = True
                parent_obj = parent
                break
        if found:
            break

    if not found:
        return jsonify({"error": "未找到题目"}), 404

    db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
               (_json.dumps(candidates, ensure_ascii=False), eid))
    # 手动编辑 tag/method_tags → 同步到 tags 主表 + question_tags + cooccurrence
    if field in ("tags", "method_tags"):
        try:
            from utilities import tags as _tags
            no = str(parent_obj.get("no") or parent_obj.get("key") or "") if parent_obj else question_key
            _tags.sync_single_question_tags(
                db, exam_id=eid,
                question_key=question_key, question_no=no,
                tags=parent_obj.get("tags") if parent_obj else None,
                method_tags=parent_obj.get("method_tags") if parent_obj else None,
                source_label="manual")
        except Exception:
            log.exception("手动编辑 tag 同步失败 exam=%s key=%s", eid, question_key)
    db.commit()
    # 触发重新分析：编辑题干/答案，或手动确认 inputs_confirmed/confirmed（让 readiness 通过）
    queued = _queue_exam_analysis(eid) if field in ("stem", "answer", "inputs_confirmed", "confirmed") else {}
    return jsonify({"ok": True, "analysis_queued": bool(queued.get("queued")), 
                    "analysis_note": queued.get("error") or queued.get("reason", "")})


@_routes.route("/exam/<int:eid>/scope/confirm", methods=["POST"])
@role_required("teacher")
def exam_scope_confirm(eid):
    """批量人工确认题目输入：跳过识别信心门槛并触发分析。"""
    import json as _json

    db = get_db()
    exam = own_exam(eid)
    data = request.get_json(silent=True) or {}
    raw_keys = data.get("question_keys")
    if not isinstance(raw_keys, list) or not raw_keys:
        single = str(data.get("question_key") or "").strip()
        raw_keys = [single] if single else []
    keys = [str(key).strip() for key in raw_keys if str(key).strip()]
    if not keys or len(keys) > 100:
        return jsonify({"error": "请选择 1～100 道题目"}), 400

    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500
    if not isinstance(candidates, list):
        return jsonify({"error": "题目数据异常"}), 500

    from utilities.exam_images import question_index

    idx = question_index(candidates)
    targets = []

    def mark_confirmed(question, key):
        """标记人工确认；母题递归到全部小问，只把叶子加入分析队列。"""
        question["confirmed"] = True
        question["inputs_confirmed"] = True
        parts = question.get("subquestions") or []
        if not parts:
            targets.append(key)
            return
        for number, part in enumerate(parts, 1):
            if isinstance(part, dict):
                mark_confirmed(part, str(part.get("key") or f"{key}.{number}"))

    for key in keys:
        pair = idx.get(key)
        if not pair:
            return jsonify({"error": f"未找到题目 {key}"}), 404
        mark_confirmed(pair[0], key)

    targets = list(dict.fromkeys(targets))
    if not targets:
        return jsonify({"error": "所选题目没有可确认的小问"}), 400

    db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
               (_json.dumps(candidates, ensure_ascii=False), eid))
    db.commit()
    queued = _queue_exam_analysis(eid, force_keys=tuple(targets))
    if not queued.get("queued"):
        return jsonify({"error": queued.get("error") or queued.get("reason")}), 409
    return jsonify({"ok": True, "analysis_queued": True})


@_routes.route("/exam/<int:eid>/scope/regenerate", methods=["POST"])
@role_required("teacher")
def exam_scope_regenerate(eid):
    """对指定题目强制触发重新分析。

    母题本身不单独分析：勾选母题时会展开为全部小问。
    小问必须满足题干+答案文字存在、confidence 有效≥阈值、配图路径安全；
    inputs_confirmed=True 可豁免 confidence 要求但不能豁免配图存在性。
    """
    import json as _json
    exam = own_exam(eid)
    from utilities.exam_images import question_index
    from utilities import exam_analysis as analysis
    data = request.get_json(silent=True) or {}
    # 优先批量 question_keys 数组，否则回退单 question_key
    question_keys_raw = data.get("question_keys")
    if question_keys_raw and isinstance(question_keys_raw, list) and len(question_keys_raw) > 0:
        force = tuple(str(k).strip() for k in question_keys_raw if str(k).strip())
    else:
        question_key = str(data.get("question_key") or "").strip()
        if not question_key:
            return jsonify({"error": "参数错误"}), 400
        force = (question_key,)
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500
    # 校验所有 key 都存在且 readiness 通过；母题容器展开为其全部小问
    idx = question_index(candidates)
    storage_dir = _upload_dir()

    def expand_question(question, key):
        parts = question.get("subquestions") or []
        if not parts:
            return [key]
        keys = []
        for number, part in enumerate(parts if isinstance(parts, list) else [], 1):
            if isinstance(part, dict):
                keys.extend(expand_question(part, str(part.get("key") or f"{key}.{number}")))
        return keys

    expanded, seen = [], set()
    for qk in force:
        pair = idx.get(qk)
        if not pair:
            return jsonify({"error": f"未找到题目 {qk}"}), 404
        question, parent = pair
        if question.get("subquestions"):
            targets = expand_question(question, qk)
        else:
            ok, reason = analysis.readiness(question, parent=parent, storage_dir=storage_dir)
            if not ok:
                return jsonify({"error": f"题目 {qk} 需补齐条件才能重新分析：{reason}"}), 400
            targets = [qk]
        for target in targets:
            if target not in seen:
                seen.add(target)
                expanded.append(target)
    if not expanded:
        return jsonify({"error": "所选母题没有可重新生成的小问"}), 400
    queued = _queue_exam_analysis(eid, force_keys=tuple(expanded))
    if not queued.get("queued"):
        return jsonify({"error": queued.get("error") or queued.get("reason")}), 409
    return jsonify({"ok": True, **queued})


@_routes.route("/exam/<int:eid>/scope/delete", methods=["POST"])
@role_required("teacher")
def exam_scope_delete(eid):
    """批量删除题目；勾选母题会连同其全部小问一起删除。"""
    import json as _json
    exam = own_exam(eid)
    data = request.get_json(silent=True) or {}
    raw_keys = data.get("question_keys")
    if not isinstance(raw_keys, list) or not raw_keys:
        return jsonify({"error": "请先勾选需要删除的题目"}), 400
    keys = {str(key).strip() for key in raw_keys if str(key).strip()}
    if not keys or len(keys) > 100:
        return jsonify({"error": "请选择 1～100 道题目"}), 400
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
        selected = _json.loads(exam["scope_selected"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500
    if not isinstance(candidates, list) or not isinstance(selected, list):
        return jsonify({"error": "题目数据异常"}), 500

    def part_key(part, parent_key, index):
        return str(part.get("key") or f"{parent_key}.{index}").strip()

    def collect_part_keys(items, prefix):
        result = set()
        for index, part in enumerate(items, 1):
            if not isinstance(part, dict):
                continue
            key = part_key(part, prefix, index)
            result.add(key)
            result.update(collect_part_keys(part.get("subquestions") or [], key))
        return result

    def remember_part_keys(items, prefix, mapping):
        for index, part in enumerate(items, 1):
            if not isinstance(part, dict):
                continue
            key = part_key(part, prefix, index)
            mapping[id(part)] = key
            remember_part_keys(part.get("subquestions") or [], key, mapping)
        return mapping

    def stabilize_part_keys(items, prefix, mapping):
        """为原本靠位置兜底的子题固定旧 key，避免删除兄弟题后 key 漂移。"""
        for index, part in enumerate(items, 1):
            if not isinstance(part, dict):
                continue
            key = str(part.get("key") or "").strip()
            if not key:
                part["key"] = mapping.get(id(part)) or part_key(part, prefix, index)
            stabilize_part_keys(part.get("subquestions") or [], str(part.get("key")), mapping)

    def prune_parts(items, prefix):
        kept = []
        for index, part in enumerate(items, 1):
            if not isinstance(part, dict):
                kept.append(part)
                continue
            key = part_key(part, prefix, index)
            if key in keys:
                removed_keys.add(key)
                removed_keys.update(collect_part_keys(part.get("subquestions") or [], key))
                continue
            part["subquestions"] = prune_parts(part.get("subquestions") or [], key)
            kept.append(part)
        return kept

    removed_keys, deleted_mothers = set(), 0
    new_candidates = []
    for parent in candidates:
        if not isinstance(parent, dict):
            continue
        parent_key = str(parent.get("key") or parent.get("no") or "").strip()
        parts = parent.get("subquestions") or []
        original_keys = remember_part_keys(parts, parent_key, {})
        if parent_key in keys:
            removed_keys.add(parent_key)
            removed_keys.update(original_keys.values())
            deleted_mothers += 1
            continue
        parent["subquestions"] = prune_parts(parts, parent_key)
        if keys.intersection(original_keys.values()):
            stabilize_part_keys(parent["subquestions"], parent_key, original_keys)
        new_candidates.append(parent)
    if not removed_keys:
        return jsonify({"error": "未找到要删除的题目"}), 404
    if not new_candidates:
        return jsonify({"error": "不能删除全部试题，请至少保留一道"}), 400

    new_selected = [key for key in selected if str(key) not in removed_keys]
    db = get_db()
    db.execute("UPDATE exams SET scope_candidates=?,scope_selected=? WHERE id=?",
               (_json.dumps(new_candidates, ensure_ascii=False),
                _json.dumps(new_selected, ensure_ascii=False), eid))
    db.commit()
    return jsonify({"ok": True, "deleted_mothers": deleted_mothers,
                    "deleted_parts": len(removed_keys) - deleted_mothers})


@_routes.route("/exam/<int:eid>/scope/delete-image", methods=["POST"])
@role_required("teacher")
def exam_scope_delete_image(eid):
    """删除题目上已附着的配图（清空 stem_images / answer_images 字段）。"""
    import json as _json
    exam = own_exam(eid)
    data = request.get_json(silent=True) or {}
    question_key = str(data.get("question_key") or "").strip()
    field = str(data.get("field") or "").strip()
    if not question_key or field not in ("stem_image", "answer_image"):
        return jsonify({"error": "参数错误"}), 400
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500
    target = None
    for parent in candidates:
        parts = parent.get("subquestions") or []
        pk = str(parent.get("key") or parent.get("no") or "")
        if pk == question_key:
            target = parent
            break
        for i, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if str(part.get("key") or f"{pk}.{i+1}") == question_key:
                target = part
                break
        if target:
            break
    if not target:
        return jsonify({"error": "未找到题目"}), 404
    # 清空图片字段：复数形式优先（列表），单数形式兜底
    target.pop(field + "s", None)
    target.pop(field, None)
    # 重置 meta 和 source
    meta_field = field + "_meta"
    target.pop(meta_field, None)
    target.pop(field + "_source", None)
    db = get_db()
    db.execute("UPDATE exams SET scope_candidates=? WHERE id=?", (_json.dumps(candidates, ensure_ascii=False), eid))
    db.commit()
    return jsonify({"ok": True})


@_routes.route("/exam/<int:eid>/scope/upload-image", methods=["POST"])
@role_required("teacher")
def exam_scope_upload_image(eid):
    """AJAX 上传题目图片（题干图或答案图）。"""
    import json as _json
    from PIL import Image

    db = get_db()
    exam = own_exam(eid)

    question_key = request.form.get("question_key", "").strip()
    field = request.form.get("field", "").strip()
    file = request.files.get("file")

    if not question_key or field not in ("stem_image", "answer_image"):
        return jsonify({"error": "参数错误"}), 400
    if not file or not file.filename:
        return jsonify({"error": "未选择文件"}), 400

    # 验证实际图片内容和大小；框选生成的 PNG 与普通上传走同一条保存链路。
    image_formats = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".gif": "GIF", ".webp": "WEBP"}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in image_formats:
        return jsonify({"error": "不支持的图片格式，请上传 PNG / JPG / GIF / WebP"}), 400
    try:
        file.stream.seek(0, os.SEEK_END)
        size = file.stream.tell()
        file.stream.seek(0)
        if size > cfg.get("MAX_UPLOAD_MB") * 1024 * 1024:
            return jsonify({"error": f"单个文件不能超过 {cfg.get('MAX_UPLOAD_MB')}MB"}), 400
        with Image.open(file.stream) as image:
            if image.format != image_formats[ext]:
                return jsonify({"error": "文件内容与扩展名不符，请重新导出后再上传"}), 400
            image.verify()
        file.stream.seek(0)
    except (ValueError, OSError, Image.DecompressionBombError):
        return jsonify({"error": "图片无法读取，请重新导出后再上传"}), 400

    # 更新 scope_candidates
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return jsonify({"error": "题目数据异常"}), 500
    if not isinstance(candidates, list) or any(not isinstance(q, dict) for q in candidates):
        return jsonify({"error": "题目数据异常"}), 500

    target = None
    for parent in candidates:
        parts = parent.get("subquestions") or []
        if not isinstance(parts, list):
            return jsonify({"error": "题目数据异常"}), 500
        parent_key = str(parent.get("key") or parent.get("no") or "")
        if parent_key == question_key:
            target = parent
            break
        for i, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            part_key = str(part.get("key") or f"{parent_key}.{i+1}")
            if part_key == question_key:
                target = part
                break
        if target is not None:
            break

    if target is None:
        return jsonify({"error": "未找到题目"}), 404

    # 题目存在后才落盘；不将 question_key 拼入路径，兼容非数字题号且防止路径穿越。
    filename = f"course_{exam['course_id']}/exams/exam_{eid}/{field}_{secrets.token_hex(8)}{ext}"
    filepath = os.path.join(_upload_dir(), filename)
    try:
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        file.save(filepath)
    except OSError:
        log.exception("考试题目图片保存失败 exam=%s field=%s", eid, field)
        return jsonify({"error": "图片保存失败，请检查磁盘空间或稍后重试"}), 500
    target[field] = filename
    from utilities.exam_analysis import mark_edited
    mark_edited(target, field)
    if field == "stem_image":
        for part in target.get("subquestions") or []:
            part.update(confirmed=False, inputs_confirmed=False, analysis_status="waiting",
                        analysis_reason="母题附图已修改，请重新核对")
    # Legacy/manual pictures have no auto metadata. When replacing an automatic
    # picture, clear its whole multi-page set and stale model-confidence badge.
    if target.get(field + "_source") == "auto" or field + "s" in target or field + "_meta" in target:
        target.pop(field + "s", None)
        target[field + "_source"] = "manual"
        target[field + "_meta"] = {"status": "manual"}
    db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
               (_json.dumps(candidates, ensure_ascii=False), eid))
    db.commit()
    return jsonify({"ok": True, "filename": filename, "url": url_for("uploaded_file", filename=filename),
                    "analysis_queued": False, "analysis_note": "附图已保存，请核对文字与图片后确认题目，条件齐全会自动分析"})


# -------------------- 考试数据包导入导出 --------------------

@_routes.route("/exam/<int:eid>/package")
@role_required("teacher")
def exam_package_page(eid):
    """导出选项与来源履历；导入记录不进入本地 AI 消耗统计。"""
    exam = own_exam(eid)
    from utilities.exam_ai_history import collect_exam_history, history_size_estimate
    try:
        history, payload_sources = collect_exam_history(exam, get_db(), g.user["id"])
    except (ValueError, OSError) as exc:
        flash(f"无法读取 AI 履历：{exc}")
        return redirect(url_for("exam_detail", eid=eid))
    return render_template("exam_package.html", exam=exam, history=history,
                           payload_sources=payload_sources,
                           size_estimate=history_size_estimate(history, payload_sources))


@_routes.route("/exam/<int:eid>/package/export")
@role_required("teacher")
def exam_package_export(eid):
    """默认携带 AI 用量元数据；原始请求/响应需显式勾选。"""
    exam = own_exam(eid)
    
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    
    from utilities.exam_package import export_exam_package
    import tempfile
    bundle = tempfile.TemporaryFile()
    try:
        export_exam_package(
            exam, candidates, _upload_dir(), db=get_db(), teacher_id=g.user["id"],
            include_ai_payloads=request.args.get("include_ai_payloads") == "1", output=bundle)
        bundle.seek(0)
    except (ValueError, OSError) as exc:
        bundle.close()
        flash(f"导出失败：{exc}")
        return redirect(url_for("exam_package_page", eid=eid))
    except Exception:
        bundle.close()
        raise
    
    filename = f"{exam['title']}_{datetime.now().strftime('%Y%m%d')}.zip"
    response = send_file(bundle, mimetype="application/zip", as_attachment=True,
                         download_name=filename, max_age=0)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.call_on_close(bundle.close)
    return response


@_routes.route("/exam/<int:eid>/package/payload/<int:operation_index>/<int:event_index>/<kind>")
@role_required("teacher")
def exam_package_payload(eid, operation_index, event_index, kind):
    """源包原始载荷仅允许本次导入教师下载，绝不走公开附件路由。"""
    exam = own_exam(eid)
    from flask import stream_with_context
    from utilities import ai_debug
    from utilities.exam_ai_history import load_imported_history
    import gzip
    try:
        history = load_imported_history(exam)
        imported = history.get("_import", {})
        if kind not in ("request", "response") or imported.get("teacher_id") != g.user["id"]:
            abort(404)
        descriptor = history["operations"][operation_index]["events"][event_index]["files"][kind]
        path = ai_debug.resolve_exam_payload(imported.get("namespace"), descriptor.get("stored_path"))
    except (IndexError, KeyError, TypeError, ValueError, OSError):
        abort(404)

    def chunks():
        with gzip.open(path, "rb") as source:
            while chunk := source.read(64 * 1024):
                yield chunk

    extension = ".json" if path.endswith(".json.gz") else ".bin"
    filename = f"exam_{eid}_event_{operation_index}_{event_index}_{kind}{extension}"
    return Response(stream_with_context(chunks()), content_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@_routes.route("/course/<oid:cid>/exam/import", methods=["POST"])
@role_required("teacher")
def exam_package_import(cid):
    """导入考试数据包（ZIP）。"""
    own_course(cid)
    
    file = request.files.get("package")
    if not file or not file.filename:
        flash("请选择要导入的考试包")
        return redirect(url_for("course_detail", cid=cid))
    
    if not file.filename.lower().endswith('.zip'):
        flash("请上传 ZIP 格式的考试包")
        return redirect(url_for("course_detail", cid=cid))
    
    from utilities.exam_package import import_exam_package
    
    # 导入
    exam_id, error = import_exam_package(file.stream, _upload_dir(), cid, get_db(), teacher_id=g.user["id"])
    if error:
        flash(f"导入失败：{error}")
        return redirect(url_for("course_detail", cid=cid))
    
    from utilities.exam_ai_history import collect_exam_history
    imported_exam = get_db().execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    history, _ = collect_exam_history(imported_exam, teacher_id=g.user["id"])
    q_count = len(json.loads(imported_exam["scope_candidates"] or "[]"))
    count = history["summary"]["request_count"]
    flash(f"已导入考试「{imported_exam['title']}」，包含 {q_count} 道题目；"
          f"保留 {count} 次 AI 请求履历，不计入本地新消耗。详见「资料包 / AI 履历」。")
    return redirect(url_for("exam_detail", eid=exam_id))


@_routes.route("/exam/<int:eid>/export")
@role_required("teacher")
def exam_export_page(eid):
    """导出设置页面。"""
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    db = get_db()
    
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    try:
        selected_keys = _json.loads(exam["scope_selected"] or "[]")
    except (TypeError, ValueError):
        selected_keys = []
    scope_items = _scope_items(candidates, selected_keys) if candidates else []
    
    # 检查试卷完整性（基于全部 candidates）
    from utilities.exam_export import exam_completeness, extract_parent_items
    is_complete, complete_count, total_count, missing_items = exam_completeness(candidates)
    
    # 提取母题列表供导出选择
    parent_items = extract_parent_items(candidates)
    
    # 获取已发布的版本
    publications = db.execute("""
        SELECT id, visibility, include_answers, include_solutions, content_hash, created_at
        FROM exam_publications WHERE exam_id=? AND visibility<>'self'
        ORDER BY created_at DESC LIMIT 10
    """, (eid,)).fetchall()
    
    return render_template("exam_export.html", exam=exam, course=course,
                           scope_items=scope_items, is_complete=is_complete,
                           complete_count=complete_count, total_count=total_count,
                           missing_items=missing_items[:10], publications=publications,
                           parent_items=parent_items,
                           global_teacher_access=cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True))


@_routes.route("/exam/<int:eid>/export/preview")
@role_required("teacher")
def exam_export_preview(eid):
    """预览导出的 Markdown/HTML。"""
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    
    include_answers = request.args.get("answers", "1") == "1"
    include_solutions = request.args.get("solutions", "1") == "1"
    include_scoring = request.args.get("scoring", "0") == "1"
    output_format = request.args.get("format", "html")
    
    # 处理选中的母题 key 列表
    selected_parent_keys = request.args.getlist("selected_parents")
    if selected_parent_keys:
        from utilities.exam_export import filter_candidates_by_keys
        candidates = filter_candidates_by_keys(candidates, selected_parent_keys)
    
    from utilities.exam_export import generate_exam_markdown, generate_exam_html
    subject = course["name"] if course else ""
    base_url = request.host_url.rstrip("/")
    exam_dict = dict(exam)  # 转换为 dict 以支持 .get() 方法
    
    if output_format == "md":
        content = generate_exam_markdown(exam_dict, candidates, subject=subject, base_url=base_url,
                                          include_answers=include_answers,
                                          include_solutions=include_solutions,
                                          include_scoring=include_scoring)
        return Response(content, mimetype="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"inline; filename={exam['title']}.md"})
    else:
        content = generate_exam_html(exam_dict, candidates, subject=subject, base_url=base_url,
                                      include_answers=include_answers,
                                      include_solutions=include_solutions,
                                      include_scoring=include_scoring)
        return Response(content, mimetype="text/html; charset=utf-8")


@_routes.route("/exam/<int:eid>/export/download")
@role_required("teacher")
def exam_export_download(eid):
    """下载 Markdown 文件。"""
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    
    include_answers = request.args.get("answers", "1") == "1"
    include_solutions = request.args.get("solutions", "1") == "1"
    include_scoring = request.args.get("scoring", "0") == "1"
    
    # 处理选中的母题 key 列表
    selected_parent_keys = request.args.getlist("selected_parents")
    if selected_parent_keys:
        from utilities.exam_export import filter_candidates_by_keys
        candidates = filter_candidates_by_keys(candidates, selected_parent_keys)
    
    from utilities.exam_export import generate_exam_markdown
    subject = course["name"] if course else ""
    base_url = request.host_url.rstrip("/")
    exam_dict = dict(exam)  # 转换为 dict 以支持 .get() 方法
    
    content = generate_exam_markdown(exam_dict, candidates, subject=subject, base_url=base_url,
                                      include_answers=include_answers,
                                      include_solutions=include_solutions,
                                      include_scoring=include_scoring)
    
    filename = f"{exam['title']}_{datetime.now().strftime('%Y%m%d')}.md"
    return Response(content, mimetype="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"})


@_routes.route("/exam/<int:eid>/export/publish", methods=["POST"])
@role_required("teacher")
def exam_export_publish(eid):
    """发布试卷，保存可见性设置。"""
    exam = own_exam(eid)
    course = own_course(exam["course_id"])
    db = get_db()
    
    import json as _json
    try:
        candidates = _json.loads(exam["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    
    visibility = request.form.get("visibility", "teacher")
    if visibility not in ("students", "teacher", "admin"):
        visibility = "teacher"
    include_answers = request.form.get("answers") == "1"
    include_solutions = request.form.get("solutions") == "1"
    include_scoring = request.form.get("scoring") == "1"
    
    # 处理选中的母题 key 列表
    selected_parent_keys = request.form.getlist("selected_parents")
    if selected_parent_keys:
        from utilities.exam_export import filter_candidates_by_keys
        candidates = filter_candidates_by_keys(candidates, selected_parent_keys)
    
    from utilities.exam_export import generate_exam_markdown, generate_exam_html, save_exam_publication
    subject = course["name"] if course else ""
    base_url = request.host_url.rstrip("/")
    exam_dict = dict(exam)  # 转换为 dict 以支持 .get() 方法
    
    md_content = generate_exam_markdown(exam_dict, candidates, subject=subject, base_url=base_url,
                                         include_answers=include_answers,
                                         include_solutions=include_solutions,
                                         include_scoring=include_scoring)
    html_content = generate_exam_html(exam_dict, candidates, subject=subject, base_url=base_url,
                                       include_answers=include_answers,
                                       include_solutions=include_solutions,
                                       include_scoring=include_scoring)
    
    try:
        pub_id = save_exam_publication(db, eid, g.user["id"], md_content, html_content,
                                       visibility=visibility, include_answers=include_answers,
                                       include_solutions=include_solutions, questions=candidates)
    except ValueError as exc:
        abort(400, description="发布题目结构无效，请核对母题和小问后重试：" + str(exc))
    db.commit()
    
    visibility_labels = {'students': '本班学生', 'teacher': '仅教师',
                         'admin': '仅教师（历史标记）' if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True) else '管理员'}
    flash(f"试卷已发布，可见范围：{visibility_labels.get(visibility, visibility)}")
    return redirect(url_for("exam_export_page", eid=eid))


def _read_exam_publication(pub_id):
    """HTML/MD 共用授权：教师全局，学生只读已选课程的学生可见资料。"""
    user = g.get("user")
    if not user:
        abort(403)
    db = get_db()
    pub = db.execute("""
        SELECT p.*, e.title, e.course_id, c.name AS course_name
        FROM exam_publications p
        JOIN exams e ON e.id = p.exam_id
        JOIN courses c ON c.id = e.course_id
        WHERE p.id = ?
    """, (pub_id,)).fetchone()
    
    if not pub:
        abort(404)
    
    if user["role"] == "admin":
        return pub
    if user["role"] == "teacher":
        if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True):
            return pub
        # 保留以后关闭全局开关时的兼容模式，不改变当前教师全局策略。
        if pub["visibility"] == "admin":
            abort(403)
        own_course(pub["course_id"])
        return pub
    if user["role"] != "student" or pub["visibility"] != "students":
        abort(403)
    if not db.execute(
            "SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
            (pub["course_id"], user["id"])).fetchone():
        abort(403)
    return pub


@_routes.route("/exam/publication/<int:pub_id>")
def exam_publication_view(pub_id):
    """查看已发布的试卷。"""
    pub = _read_exam_publication(pub_id)
    return Response(pub["html_content"], mimetype="text/html; charset=utf-8")


@_routes.route("/exam/publication/<int:pub_id>/md")
def exam_publication_md(pub_id):
    """下载已发布试卷的 Markdown。"""
    pub = _read_exam_publication(pub_id)
    
    filename = f"{pub['title']}.md"
    return Response(pub["md_content"], mimetype="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"})


@_routes.route("/exam/<int:eid>/edit", methods=["POST"])
@role_required("teacher")
def exam_edit(eid):
    """编辑考试主数据：标题、日期、满分、简介。"""
    db = get_db()
    exam = own_exam(eid)
    title = request.form.get("title", "").strip()
    if not title:
        return redirect(url_for("exam_detail", eid=eid))
    try:
        full_score = float(request.form.get("full_score") or 100)
    except ValueError:
        full_score = 100.0
    db.execute(
        "UPDATE exams SET title=?, exam_date=?, full_score=?, description=? WHERE id=?",
        (title, request.form.get("exam_date", ""), full_score,
         request.form.get("description", "").strip(), eid),
    )
    db.commit()
    return redirect(url_for("exam_detail", eid=eid))


@_routes.route("/exam/<int:eid>/delete", methods=["POST"])
@role_required("teacher")
def exam_delete(eid):
    db = get_db()
    exam = own_exam(eid)
    from utilities.exam_wrong import clear_exam_results
    clear_exam_results(db, eid)
    db.execute("DELETE FROM exam_scores WHERE exam_id=?", (eid,))
    # 清理该考试包关联的后台任务，避免删除后仍残留在任务队列与历史中
    db.execute(
        "DELETE FROM ai_operations WHERE exam_id=? OR resource_key=? OR resource_key LIKE ?",
        (eid, f"exam:{eid}", f"exam_grading:{eid}:%"))
    # 清理 tag 中间表 + ref_count--（tags 主表永不物理删）
    from utilities import tags as _tags
    _tags.delete_source_tags(db, exam_id=eid)
    db.execute("DELETE FROM exams WHERE id=?", (eid,))
    db.commit()
    course = db.execute("SELECT workspace_owner_id FROM courses WHERE id=?", (exam["course_id"],)).fetchone()
    if course and int(course["workspace_owner_id"] or 0) > 0:
        return redirect(url_for("exam_workspace_page"))
    return redirect(url_for("course_detail", cid=exam["course_id"]))


# ---------- 批改：学生作业与标准答案一起交给 AI，老师逐题核对 ----------
# 队列调度（去重、线程池、定时扫描）在 grading_service.py，这里只保留批阅业务
def _save_grading_result(db, sid, gen, answer_pages=None):
    """把模型返回的逐题结果写入数据库；演示模式和后台任务共用。

    answer_pages 为发送给模型的标准答案页码列表（1 起）；为空表示整份发送。
    用于把模型返回的 answer_page（在发送页中的序号）映射回 PDF 实际页码。
    """
    db.execute("DELETE FROM student_question_reviews WHERE question_id IN "
               "(SELECT id FROM questions WHERE submission_id=?)", (sid,))
    db.execute("DELETE FROM questions WHERE submission_id=?", (sid,))
    ap_list = list(answer_pages or [])
    for i, q in enumerate(gen["questions"], 1):
        comment = (q.get("comment") or "").strip()
        sp = int(q.get("student_page") or 0)
        page_match = str(q.get("page_match") or "uncertain")
        if page_match != "confirmed":
            sp = 0
        ap_idx = int(q.get("answer_page") or 1)
        # 模型给的 answer_page 是「发送页中的序号」，映射回 PDF 实际页码
        if ap_list:
            apage = ap_list[ap_idx - 1] if 1 <= ap_idx <= len(ap_list) else 0
        else:
            apage = ap_idx if ap_idx >= 1 else 0
        db.execute(
            "INSERT INTO questions(submission_id,no,page_no,image_path,ocr_text,"
            "standard_answer,note,verdict,ai_comment,confidence,answer_page,page_match,student_box,answer_box) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, q.get("no") or str(i), sp, "",
             q.get("ocr", ""), q.get("standard_answer", ""), comment,
             q.get("verdict", ""), comment, q.get("confidence"), apage,
             page_match,
             q.get("student_box", ""), q.get("answer_box", "")))
    summary = gen.get("summary") or {}
    db.execute("UPDATE submissions SET status='待批改', report_published=0,review_skipped=0, "
               "report_md='',report_detail='',feedback='',grader='',score='',ai_summary=?, "
               "updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (json.dumps(summary, ensure_ascii=False) if summary else "", sid))
    # 真实调用 AI 批阅后自动附加模型标记；演示模式没有 model，不写入。
    model = str(gen.get("model") or "").strip()
    if model:
        row = db.execute("SELECT ai_marks FROM submissions WHERE id=?", (sid,)).fetchone()
        marks, _changed = ai_marks.add(row["ai_marks"] if row else [], model=model,
                                       source="grade")
        db.execute("UPDATE submissions SET ai_marks=? WHERE id=?",
                   (ai_marks.dump(marks), sid))
    db.commit()


def _run_grading_job(teacher_id, sid, operation):
    """后台批阅：不依赖任何浏览器请求，完成后直接把结果写入数据库。

    去重状态由 GradingQueue 在任务结束后统一清理。
    """
    with _service_app_context():
        db = None
        try:
            db = get_db()
            db.execute("UPDATE ai_operations SET status='running', started_at=? "
                       "WHERE id=? AND status='queued'",
                        (beijing_wall_now().isoformat(sep=" ", timespec="milliseconds"),
                        operation["id"]))
            db.commit()
            sub = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            if not sub:
                _finish_ai_operation(operation, "failed", "作业不存在")
                return
            hw = db.execute("SELECT * FROM lectures WHERE id=?",
                            (sub["lecture_id"],)).fetchone()
            course = db.execute("SELECT * FROM courses WHERE id=?",
                                (hw["course_id"],)).fetchone()
            if not hw["answer_pdf"]:
                _finish_ai_operation(operation, "failed", "教师版标准答案已缺失，请重新上传")
                return
            gen = run_grading(
                teacher_id, file_list(sub["file_path"]), hw["answer_pdf"],
                scope=_scope_instruction(hw, _effective_calc_tolerance(course, hw)),
                scope_items=_scope_items(
                    json.loads(hw["scope_candidates"] or "[]"),
                    json.loads(hw["scope_selected"] or "[]")),
                answer_pages=_page_list(hw["answer_pages"]),
                prompt=_prompt_content("grade", course["grade_prompt_id"]),
                usage_hook=operation["usage_hook"])
            if gen["error"]:
                _finish_ai_operation(operation, "failed", gen["error"])
                grading_log.warning("后台批阅失败 submission=%s 原因=%s", sid, gen["error"])
                return
            _save_grading_result(db, sid, gen, answer_pages=_page_list(hw["answer_pages"]))
            _finish_ai_operation(operation, "success")
            grading_log.info("后台批阅完成 submission=%s 题数=%s", sid, len(gen["questions"]))
        except Exception as e:
            grading_log.exception("后台批阅异常 submission=%s", sid)
            if db is not None:
                db.rollback()
            _finish_ai_operation(operation, "failed", str(e))


def _settings_for_service(teacher_id, key, default=""):
    """延迟解析模块全局 get_setting，测试中替换 app.get_setting 仍然生效。"""
    return get_setting(teacher_id, key, default)


def _offpeak_for_service(teacher_id):
    return _offpeak_block_if_enabled(teacher_id)


def _service_app_context():
    application = current_app._get_current_object() if has_app_context() else app
    return application.app_context()


def _instance_service(name):
    application = current_app._get_current_object() if has_app_context() else app
    return application.extensions[name]


_grading_queue = LocalProxy(lambda: _instance_service("grading_queue"))
_ai_task_queue = LocalProxy(lambda: _instance_service("ai_task_queue"))


def _configure_queues(application):
    def run_job(*args):
        with application.app_context():
            return _run_grading_job(*args)
    application.extensions["kg_state"] = {
        "build_lock": threading.Lock(), "schedule_lock": threading.Lock(), "enqueued": set()}
    application.extensions["grading_queue"] = GradingQueue(
        get_db=get_db, get_setting=_settings_for_service,
        start_operation=_start_ai_operation, finish_operation=_finish_ai_operation,
        run_job=run_job, app_context=application.app_context, offpeak_block=_offpeak_for_service)
    application.extensions["ai_task_queue"] = ai_task_queue.AiTaskQueue(
        get_db=get_db, close_db=close_db, start_operation=_start_ai_operation,
        finish_operation=_finish_ai_operation, app_context=application.app_context)


def _enqueue_grading(teacher_id, sid, course_id, lecture_id):
    """统一入队入口：手动点击和定时扫描共用，返回 (operation, 错误提示)。"""
    return _grading_queue.enqueue(teacher_id, sid, course_id, lecture_id)


def _auto_enqueue_submission(sid):
    """上传后立即尝试自动批改，返回是否已进入队列。"""
    queued, reason = _grading_queue.auto_enqueue(sid)
    if queued:
        grading_log.info("上传后自动批阅入队 submission=%s", sid)
    elif reason:
        grading_log.info("上传后未自动批阅 submission=%s：%s", sid, reason)
    return queued


def _submission_grade_active(db, sid):
    """这份作业最近的批阅任务是否仍在排队/执行中。"""
    row = latest_operation(db, sid)
    return bool(row and row["status"] in ("queued", "running"))


@_routes.route("/submission/<oid:sid>/grade", methods=["POST"])
@role_required("teacher")
def submission_grade(sid):
    """提交批阅任务：真实批阅在后台队列执行，提交后即可离开页面。"""
    db = get_db()
    sub = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    if not sub:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    course = own_course(hw["course_id"])
    back = "review" if request.form.get("back") == "review" else "lecture"

    def _back_to_page():
        if back == "review":
            return redirect(url_for("submission_review", sid=sid))
        return redirect(url_for("lecture_detail", hid=hw["id"]))

    if not hw["answer_pdf"]:
        flash("请先上传教师版标准答案 PDF，再开始批阅。")
        return _back_to_page()
    if not (hw["scope_candidates"] or "").strip() or not (hw["scope_selected"] or "").strip():
        flash("请先在「作业范围」选择教师版页码并保存，生成题目清单并勾选本讲题目，再开始批阅。")
        return _back_to_page()

    block = _offpeak_block_if_enabled(g.user["id"])
    if block:
        flash(block)
        return _back_to_page()

    if get_setting(g.user["id"], "ai_demo") == "1":
        # 演示模式是本地占位数据，不需要排队，直接生成
        try:
            gen = run_grading(g.user["id"], file_list(sub["file_path"]), hw["answer_pdf"],
                              scope=_scope_instruction(hw, _effective_calc_tolerance(course, hw)),
                              scope_items=_scope_items(
                                  json.loads(hw["scope_candidates"] or "[]"),
                                  json.loads(hw["scope_selected"] or "[]")),
                              answer_pages=_page_list(hw["answer_pages"]),
                              prompt=_prompt_content("grade", course["grade_prompt_id"]))
        except Exception as e:
            log.exception("演示批阅失败 submission=%s", sid)
            flash(str(e))
            return _back_to_page()
        _save_grading_result(db, sid, gen, answer_pages=_page_list(hw["answer_pages"]))
        flash(f"演示模式：未调用 AI，已生成 {len(gen['questions'])} 道题，请完成人工复核后手动生成报告")
        return _back_to_page()

    _, err = _enqueue_grading(g.user["id"], sid, hw["course_id"], hw["id"])
    if err:
        flash(err)
        return _back_to_page()

    grading_log.info("已加入批阅队列 submission=%s lecture=%s file=%s answer=%s pages=%s",
             sid, hw["id"], sub["file_path"], hw["answer_pdf"], hw["answer_pages"])
    flash("已加入批阅队列，可以离开本页；完成后回到作业页或核对页查看结果。")
    return _back_to_page()


@_routes.route("/lecture/<oid:hid>/grading-status")
@role_required("teacher")
def lecture_grading_status(hid):
    """作业页轮询：返回本讲每份作业最近的批阅状态。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])
    rows = db.execute(
        "SELECT o.submission_id,o.status,o.error FROM ai_operations o "
        "JOIN (SELECT submission_id,MAX(id) AS max_id FROM ai_operations "
        "WHERE operation_type='grade' GROUP BY submission_id) m ON m.max_id=o.id "
        "JOIN submissions s ON s.id=o.submission_id WHERE s.lecture_id=?", (hid,)).fetchall()
    jobs = {str(r["submission_id"]): {"status": r["status"], "error": r["error"] or ""}
            for r in rows}
    return jsonify({
        "jobs": jobs,
        "active": any(j["status"] in ("queued", "running") for j in jobs.values()),
    })


@_routes.route("/lecture/<oid:hid>/mini-graph.json")
@role_required("teacher")
def lecture_mini_graph(hid):
    """作业页迷你知识图谱：返回本讲选中题目的知识点标签对应的节点+一跳前置/相关节点。

    节点含错误率（基于本讲全班逐题判定），用于着色；超过 30 节点时 truncated=True。
    """
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    course = own_course(hw["course_id"])

    # 获取课程关联的图谱
    graph_ids = _course_graph_ids(db, course["id"])
    if not graph_ids:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": 0, "has_graph": False})

    # 获取本讲标签及其错误率统计
    tag_stats = tag_utils.lecture_stats(db, hid)
    if not tag_stats:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": 0, "has_graph": True, "no_tags": True})

    # 加载图谱节点
    ph = ",".join("?" * len(graph_ids))
    all_nodes = db.execute(
        f"SELECT id,graph_id,name,definition,category FROM kg_nodes WHERE graph_id IN ({ph})",
        graph_ids).fetchall()
    name_to_node = {n["name"]: n for n in all_nodes}
    node_by_id = {n["id"]: n for n in all_nodes}
    links = _course_tag_links(db, course["id"])

    # 匹配标签到图谱节点，记录错误率
    lecture_node_ids = set()
    error_rate_by_node = {}
    tag_name_by_node = {}
    for stat in tag_stats:
        tag = stat["tag"]
        node, _ = _resolve_tag_node(db, course["id"], all_nodes, name_to_node,
                                    tag, links, node_by_id)
        if node:
            lecture_node_ids.add(node["id"])
            total = stat["n_total"] or 1
            error_rate = (stat["n_wrong"] + stat["n_partial"] * 0.5) / total
            # 如果同一个节点对应多个标签，取最高错误率
            if node["id"] not in error_rate_by_node or error_rate > error_rate_by_node[node["id"]]:
                error_rate_by_node[node["id"]] = error_rate
                tag_name_by_node[node["id"]] = tag

    if not lecture_node_ids:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": len(tag_stats), "has_graph": True,
            "no_matching_nodes": True})

    # 获取一跳邻居：前置和相关节点
    neighbor_ids = set()
    edge_rows = []
    for gid in graph_ids:
        edges = db.execute(
            "SELECT id,src_id,dst_id,relation FROM kg_edges WHERE graph_id=?", (gid,)).fetchall()
        for edge in edges:
            src, dst = edge["src_id"], edge["dst_id"]
            if src in lecture_node_ids or dst in lecture_node_ids:
                edge_rows.append(edge)
                neighbor_ids.add(src)
                neighbor_ids.add(dst)

    # 合并本讲节点与邻居节点
    all_shown_ids = lecture_node_ids | neighbor_ids
    MAX_NODES = 30
    truncated = len(all_shown_ids) > MAX_NODES

    # 如果超出限制，优先保留本讲节点，然后按连接度选邻居
    if truncated:
        neighbor_only = neighbor_ids - lecture_node_ids
        # 计算邻居的连接度（与本讲节点的连接数）
        neighbor_degree = {nid: 0 for nid in neighbor_only}
        for edge in edge_rows:
            src, dst = edge["src_id"], edge["dst_id"]
            if src in neighbor_only and dst in lecture_node_ids:
                neighbor_degree[src] += 1
            if dst in neighbor_only and src in lecture_node_ids:
                neighbor_degree[dst] += 1
        sorted_neighbors = sorted(neighbor_only, key=lambda x: -neighbor_degree.get(x, 0))
        remaining_slots = MAX_NODES - len(lecture_node_ids)
        kept_neighbors = set(sorted_neighbors[:max(0, remaining_slots)])
        all_shown_ids = lecture_node_ids | kept_neighbors

    # 构建返回的节点列表
    result_nodes = []
    for nid in all_shown_ids:
        node = node_by_id.get(nid)
        if not node:
            continue
        is_lecture_tag = nid in lecture_node_ids
        error_rate = error_rate_by_node.get(nid)
        result_nodes.append({
            "id": nid,
            "name": node["name"],
            "category": node["category"] or "",
            "definition": node["definition"] or "",
            "error_rate": round(error_rate, 3) if error_rate is not None else None,
            "is_lecture_tag": is_lecture_tag,
            "tag_name": tag_name_by_node.get(nid, ""),
        })

    # 构建返回的边列表（只包含两端都在显示列表中的边）
    result_edges = []
    for edge in edge_rows:
        if edge["src_id"] in all_shown_ids and edge["dst_id"] in all_shown_ids:
            result_edges.append({
                "source": edge["src_id"],
                "target": edge["dst_id"],
                "relation": edge["relation"],
            })

    return jsonify(ok=True, nodes=result_nodes, edges=result_edges, stats={
        "total_nodes": len(all_shown_ids),
        "lecture_tags": len(lecture_node_ids),
        "has_graph": True,
        "truncated": truncated,
        "full_count": len(lecture_node_ids | neighbor_ids),
    })


@_routes.route("/student/lecture/<oid:hid>/mini-graph.json")
@role_required("student")
def student_lecture_mini_graph(hid):
    """学生端作业页迷你知识图谱：显示本讲知识点结构，不显示班级错误率。

    与教师版类似，但：
    - 只显示本学生自己的错误率（如果有批改结果）
    - 若无该学生的批改数据，则不显示错误率（节点为灰色）
    """
    db = get_db()
    hw = student_lecture(hid)  # 权限检查：学生必须加入该课程

    # 获取课程关联的图谱
    graph_ids = _course_graph_ids(db, hw["course_id"])
    if not graph_ids:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": 0, "has_graph": False})

    # 获取本讲标签
    tag_by_key = tag_utils.lecture_tags_by_key(db, hid)
    if not tag_by_key:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": 0, "has_graph": True, "no_tags": True})

    # 获取该学生在本讲的最新提交及其逐题判定
    latest_sub = db.execute(
        "SELECT id FROM submissions WHERE lecture_id=? AND student_id=? "
        "AND report_published=1 ORDER BY id DESC LIMIT 1",
        (hid, g.user["id"])).fetchone()

    student_verdicts = {}  # question_key -> verdict
    if latest_sub:
        questions = db.execute(
            "SELECT no, verdict FROM questions WHERE submission_id=?",
            (latest_sub["id"],)).fetchall()
        for q in questions:
            student_verdicts[str(q["no"])] = q["verdict"]

    # 计算每个标签对应的错误率（基于该学生的判定）
    tag_error_rates = {}
    for qkey, tags in tag_by_key.items():
        verdict = student_verdicts.get(qkey)
        if verdict:
            # 对=0, 半对=0.5, 错=1, 无法判定=不计入
            if verdict == "对":
                rate = 0.0
            elif verdict == "半对":
                rate = 0.5
            elif verdict == "错":
                rate = 1.0
            else:
                rate = None
            if rate is not None:
                for tag in tags:
                    # 如果同一标签对应多道题，取最大错误率
                    if tag not in tag_error_rates or (rate > tag_error_rates[tag]):
                        tag_error_rates[tag] = rate

    # 加载图谱节点
    ph = ",".join("?" * len(graph_ids))
    all_nodes = db.execute(
        f"SELECT id,graph_id,name,definition,category FROM kg_nodes WHERE graph_id IN ({ph})",
        graph_ids).fetchall()
    name_to_node = {n["name"]: n for n in all_nodes}
    node_by_id = {n["id"]: n for n in all_nodes}
    links = _course_tag_links(db, hw["course_id"])

    # 收集所有本讲标签
    all_tags = set()
    for tags in tag_by_key.values():
        all_tags.update(tags)

    # 匹配标签到图谱节点
    lecture_node_ids = set()
    error_rate_by_node = {}
    tag_name_by_node = {}
    for tag in all_tags:
        node, _ = _resolve_tag_node(db, hw["course_id"], all_nodes, name_to_node,
                                    tag, links, node_by_id)
        if node:
            lecture_node_ids.add(node["id"])
            error_rate = tag_error_rates.get(tag)
            # 只在学生有对应判定时设置错误率
            if error_rate is not None:
                if node["id"] not in error_rate_by_node or error_rate > error_rate_by_node[node["id"]]:
                    error_rate_by_node[node["id"]] = error_rate
                    tag_name_by_node[node["id"]] = tag
            elif node["id"] not in tag_name_by_node:
                tag_name_by_node[node["id"]] = tag

    if not lecture_node_ids:
        return jsonify(ok=True, nodes=[], edges=[], stats={
            "total_nodes": 0, "lecture_tags": len(all_tags), "has_graph": True,
            "no_matching_nodes": True})

    # 获取一跳邻居：前置和相关节点
    neighbor_ids = set()
    edge_rows = []
    for gid in graph_ids:
        edges = db.execute(
            "SELECT id,src_id,dst_id,relation FROM kg_edges WHERE graph_id=?", (gid,)).fetchall()
        for edge in edges:
            src, dst = edge["src_id"], edge["dst_id"]
            if src in lecture_node_ids or dst in lecture_node_ids:
                edge_rows.append(edge)
                neighbor_ids.add(src)
                neighbor_ids.add(dst)

    # 合并本讲节点与邻居节点
    all_shown_ids = lecture_node_ids | neighbor_ids
    MAX_NODES = 30
    truncated = len(all_shown_ids) > MAX_NODES

    # 如果超出限制，优先保留本讲节点，然后按连接度选邻居
    if truncated:
        neighbor_only = neighbor_ids - lecture_node_ids
        neighbor_degree = {nid: 0 for nid in neighbor_only}
        for edge in edge_rows:
            src, dst = edge["src_id"], edge["dst_id"]
            if src in neighbor_only and dst in lecture_node_ids:
                neighbor_degree[src] += 1
            if dst in neighbor_only and src in lecture_node_ids:
                neighbor_degree[dst] += 1
        sorted_neighbors = sorted(neighbor_only, key=lambda x: -neighbor_degree.get(x, 0))
        remaining_slots = MAX_NODES - len(lecture_node_ids)
        kept_neighbors = set(sorted_neighbors[:max(0, remaining_slots)])
        all_shown_ids = lecture_node_ids | kept_neighbors

    # 构建返回的节点列表
    result_nodes = []
    for nid in all_shown_ids:
        node = node_by_id.get(nid)
        if not node:
            continue
        is_lecture_tag = nid in lecture_node_ids
        error_rate = error_rate_by_node.get(nid)
        result_nodes.append({
            "id": nid,
            "name": node["name"],
            "category": node["category"] or "",
            "definition": node["definition"] or "",
            "error_rate": round(error_rate, 3) if error_rate is not None else None,
            "is_lecture_tag": is_lecture_tag,
            "tag_name": tag_name_by_node.get(nid, ""),
        })

    # 构建返回的边列表（只包含两端都在显示列表中的边）
    result_edges = []
    for edge in edge_rows:
        if edge["src_id"] in all_shown_ids and edge["dst_id"] in all_shown_ids:
            result_edges.append({
                "source": edge["src_id"],
                "target": edge["dst_id"],
                "relation": edge["relation"],
            })

    return jsonify(ok=True, nodes=result_nodes, edges=result_edges, stats={
        "total_nodes": len(all_shown_ids),
        "lecture_tags": len(lecture_node_ids),
        "has_graph": True,
        "truncated": truncated,
        "full_count": len(lecture_node_ids | neighbor_ids),
        "has_student_data": bool(student_verdicts),
    })


@_routes.route("/submission/<oid:sid>/grading-status")
@role_required("teacher")
def submission_grading_status(sid):
    """核对页轮询：返回这一份作业最近的批阅状态。"""
    db = get_db()
    sub = db.execute("SELECT lecture_id FROM submissions WHERE id=?", (sid,)).fetchone()
    if not sub:
        abort(404)
    hw = db.execute("SELECT course_id FROM lectures WHERE id=?",
                    (sub["lecture_id"],)).fetchone()
    own_course(hw["course_id"])
    row = latest_operation(db, sid)
    status = row["status"] if row else ""
    return jsonify({
        "status": status,
        "error": (row["error"] if row else "") or "",
        "active": status in ("queued", "running"),
    })


@_routes.route("/ai-operations/<int:operation_id>/status")
@role_required("teacher", "admin")
def ai_operation_status(operation_id):
    """Generic no-cache status endpoint for queued AI forms that poll in place."""
    db = get_db()
    operation = db.execute(
        "SELECT id,teacher_id,operation_type,course_id,resource_key,status,error "
        "FROM ai_operations WHERE id=?", (operation_id,)).fetchone()
    if not operation:
        abort(404)
    if operation["teacher_id"] != g.user["id"] and g.user["role"] != "admin":
        if operation["operation_type"] in ("kg_audit", "kg_category", "kg_dedup",
                                           "kg_relevance"):
            prefix = "knowledge_graph:"
            resource_key = operation["resource_key"] or ""
            if not resource_key.startswith(prefix) or not resource_key[len(prefix):].isdigit():
                abort(403)
            _kg_graph(int(resource_key[len(prefix):]))
        elif operation["course_id"]:
            own_course(operation["course_id"])
        else:
            abort(403)
    progress = None
    if operation["operation_type"] in ("kg_dedup", "kg_relevance"):
        table = ("kg_dedup_runs" if operation["operation_type"] == "kg_dedup"
                 else "kg_relevance_runs")
        run = db.execute(
            f"SELECT status,progress FROM {table} WHERE operation_id=? "
            "ORDER BY id DESC LIMIT 1", (operation["id"],)).fetchone()
        if run:
            try:
                progress = json.loads(run["progress"] or "{}")
            except (TypeError, ValueError):
                progress = {}
            if not isinstance(progress, dict):
                progress = {}
            progress["run_status"] = run["status"]
    response = jsonify(ok=True, status=operation["status"],
                       error=operation["error"] or "", progress=progress)
    response.headers["Cache-Control"] = "no-store"
    return response


@_routes.route("/ai-queue")
@_routes.route("/grading-queue")
@role_required("teacher")
def grading_queue():
    """教师导航栏的后台任务队列：返回自己名下所有排队中/进行中的 AI 任务，
    最近 60 秒内完成的任务（供前端弹出完成提示），以及最近若干条已完成任务
    （供弹窗展示历史）。"""
    db = get_db()
    rows = db.execute(
        "SELECT o.id,o.operation_type,o.status,o.started_at,o.finished_at,o.error,o.resource_key,"
        "o.course_id,COALESCE(o.lecture_id, s.lecture_id) AS lecture_id,o.submission_id,o.material_id,"
        "COALESCE(u.display_name,'未知学生') AS student_name,"
        "COALESCE(l.title,'未知作业') AS lecture_title,"
        "COALESCE(c.name,'') AS course_name,"
        "COALESCE(g.name,'') AS graph_name "
        "FROM ai_operations o "
        "LEFT JOIN submissions s ON s.id=o.submission_id "
        "LEFT JOIN users u ON u.id=s.student_id "
        "LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id, s.lecture_id) "
        "LEFT JOIN courses c ON c.id=COALESCE(o.course_id, l.course_id) "
        "LEFT JOIN kg_materials m ON m.id=o.material_id "
        "LEFT JOIN knowledge_graphs g ON g.id=m.graph_id "
        "WHERE o.teacher_id=? AND o.status IN ('queued','running') "
        "ORDER BY o.id", (g.user["id"],)).fetchall()

    jobs = [_queue_job(r) for r in rows]

    _FINISHED_SQL = (
        "SELECT o.id,o.operation_type,o.status,o.error,o.finished_at,o.course_id,o.resource_key,"
        "COALESCE(o.lecture_id, s.lecture_id) AS lecture_id,"
        "o.submission_id,o.material_id,"
        "COALESCE(u.display_name,'未知学生') AS student_name,"
        "COALESCE(l.title,'未知作业') AS lecture_title,"
        "COALESCE(c.name,'') AS course_name,"
        "COALESCE(g.name,'') AS graph_name "
        "FROM ai_operations o "
        "LEFT JOIN submissions s ON s.id=o.submission_id "
        "LEFT JOIN users u ON u.id=s.student_id "
        "LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id, s.lecture_id) "
        "LEFT JOIN courses c ON c.id=COALESCE(o.course_id, l.course_id) "
        "LEFT JOIN kg_materials m ON m.id=o.material_id "
        "LEFT JOIN knowledge_graphs g ON g.id=m.graph_id "
        "WHERE o.teacher_id=? AND o.status IN ('success','failed') "
        "AND o.finished_at IS NOT NULL ")

    # 操作时间为北京时间墙上时间；在 Python 中按配置的旧字段来源转换后再计算间隔，
    # 避免 SQLite 把无时区的北京时间误当成 UTC。
    cutoff = datetime.now(timezone.utc)
    candidates = db.execute(
        _FINISHED_SQL + "ORDER BY o.id DESC LIMIT 100", (g.user["id"],)).fetchall()
    finished = []
    for row in candidates:
        ended = _parse_display_time(row["finished_at"], "legacy")
        if ended is None:
            continue
        age = (cutoff - ended.astimezone(timezone.utc)).total_seconds()
        if 0 <= age < 60:
            finished.append(row)
            if len(finished) == 20:
                break
    finished_jobs = [_queue_job(r, finished=True) for r in finished]

    # 最近 8 条已完成任务（不限时间），用于弹窗展示历史与时间
    recent = db.execute(
        _FINISHED_SQL
        + "ORDER BY o.id DESC LIMIT 8", (g.user["id"],)).fetchall()
    recent_jobs = [_queue_job(r, finished=True) for r in recent]

    return jsonify({
        "jobs": jobs,
        "finished": finished_jobs,
        "recent": recent_jobs,
        "active": bool(jobs),
        "queued": sum(1 for j in jobs if j["status"] == "queued"),
        "running": sum(1 for j in jobs if j["status"] == "running"),
    })


@_routes.route("/ai-queue/<int:op_id>", methods=["POST"])
@role_required("teacher")
def grading_queue_delete(op_id):
    """删除/取消队列中的 AI 任务。

    - running/queued → status 改为 'canceled'（worker 看到后会跳过）
    - completed/failed/canceled → 直接从 ai_operations 表中删除
    """
    db = get_db()
    row = db.execute(
        "SELECT id,status,teacher_id,resource_key FROM ai_operations WHERE id=?", (op_id,)
    ).fetchone()
    if not row:
        return jsonify(ok=False, error="任务不存在"), 404
    if row["teacher_id"] != g.user["id"]:
        return jsonify(ok=False, error="无权操作"), 403

    current = row["status"]
    if current in ("queued", "running"):
        db.execute(
            "UPDATE ai_operations SET status='canceled', finished_at=CURRENT_TIMESTAMP,"
            " error=COALESCE(error,'') || ' | 已由教师取消' WHERE id=?", (op_id,)
        )
        from utilities.system_bank_workflow import cancel_operation
        cancel_operation(db, op_id, row["resource_key"])
        db.commit()
        return jsonify(ok=True, canceled=True)
    else:
        db.execute("DELETE FROM ai_operations WHERE id=?", (op_id,))
        db.commit()
        return jsonify(ok=True, deleted=True)


def _queue_job(r, finished=False):
    """把 ai_operations 行（含关联字段）转成队列项字典。"""
    op_type = r["operation_type"]
    label = AI_OPERATION_LABEL.get(op_type, op_type)
    title_parts = []
    # 有作业时显示作业，无作业（如考试 scope）时显示课程名
    lecture_title = r["lecture_title"] if r["lecture_title"] != "未知作业" else ""
    if lecture_title:
        title_parts.append(lecture_title)
    if r["student_name"] and op_type in ("grade", "report_generate", "report_comment"):
        title_parts.append(r["student_name"])
    if r["graph_name"]:
        title_parts.append(r["graph_name"])
    if r["course_name"] and not lecture_title:
        title_parts.append(r["course_name"])
    title = " · ".join(title_parts) or label

    url = ""
    resource = r["resource_key"] if "resource_key" in r.keys() else ""
    bank_match = re.fullmatch(r"system_bank:([0-9]+)", resource or "")
    if bank_match:
        pid = int(bank_match[1])
        paper = get_db().execute("SELECT title FROM system_bank_papers WHERE id=?", (pid,)).fetchone()
        if paper:
            title = paper["title"]
            url = url_for("system_bank_paper", pid=pid)
    if not url and r["lecture_id"]:
        url = url_for("lecture_detail", hid=r["lecture_id"])
    elif op_type == "tag_vertical" and r["course_id"]:
        url = url_for("course_detail", cid=r["course_id"])
    elif r["submission_id"] and op_type in ("report_generate", "report_comment"):
        url = url_for("submission_report", sid=r["submission_id"])
    elif r["material_id"]:
        # kg_build：跳到图谱列表，具体图谱由前端 toast 文字说明
        url = url_for("knowledge_graphs")

    item = {
        "id": r["id"],
        "type": op_type,
        "label": label,
        "status": r["status"],
        "title": title,
        "url": url,
    }
    if finished:
        item["error"] = r["error"] or ""
        item["finished_at"] = _format_display_time(
            r["finished_at"], "legacy", "%Y-%m-%d %H:%M:%S")
    return item


def _auto_grade_scan():
    """扫描并自动入队待批阅作业，返回本次新入队数量。"""
    return _grading_queue.scan()


def start_auto_grade():
    """启动自动批阅线程；多进程部署时只让抢到文件锁的进程跑。"""
    _grading_queue.start(enabled=cfg.get("AUTO_GRADE"), interval_hours=cfg.get("AUTO_GRADE_HOURS"),
                         lock_dir=cfg.get("DATA_DIR"))


def _resolve_student_page(files, global_page):
    """把学生作业的全局页序号（发给 AI 的连续编号）映射回 (文件相对路径, 文件内页码)。

    files 为 file_list(sub.file_path) 的结果；global_page 为 1 起序号。
    找不到时返回 (None, 0)。
    """
    if global_page < 1:
        return None, 0
    acc = 0
    for fp in files:
        ext = os.path.splitext(fp)[1].lower()
        if ext == ".pdf":
            full = os.path.join(_upload_dir(), fp)
            try:
                count = pdf_page_count(full)
            except Exception:
                count = 1
        else:
            count = 1
        if acc + count >= global_page:
            return fp, global_page - acc
        acc += count
    return None, 0


@_routes.route("/submission/<oid:sid>/review")
@role_required("teacher")
def submission_review(sid):
    db = get_db()
    sub = db.execute("""
        SELECT s.*, u.display_name, u.username FROM submissions s
        JOIN users u ON u.id=s.student_id WHERE s.id=?""", (sid,)).fetchone()
    if not sub:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    course = own_course(hw["course_id"])
    questions = db.execute("SELECT * FROM questions WHERE submission_id=? ORDER BY id",
                           (sid,)).fetchall()
    try:
        scope_candidates = json.loads(hw["scope_candidates"] or "[]")
        scope_selected = json.loads(hw["scope_selected"] or "[]")
    except (TypeError, ValueError):
        scope_candidates, scope_selected = [], []
    question_groups = _group_submission_questions(questions, scope_candidates, scope_selected)
    report_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE submission_id=? "
        "AND operation_type='report_generate' ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    # 为每题预生成学生答案/标准答案的图片 URL（含裁剪框），供复核页内嵌展示
    sfiles = file_list(sub["file_path"])
    answer_pdf = hw["answer_pdf"] or ""
    q_media = []
    for q in questions:
        sp_file, sp_page = _resolve_student_page(sfiles, int(q["page_no"] or 0))
        sbox = q["student_box"] or ""
        abox = q["answer_box"] or ""
        def _url(fp, page, box):
            if not fp or page < 1:
                return ""
            u = url_for("uploaded_file", filename=fp, page=page)
            if box:
                # box 已存为 JSON 字符串 "[x,y,w,h]"
                u += "&box=" + box.strip("[]").replace(" ", "")
            return u
        q_media.append({
            # 原卷页默认展示整页，而非模型可能给出的扁平裁剪框，便于人工确认题干与页码。
            "student_url": _url(sp_file, sp_page, ""),
            "student_full_url": _url(sp_file, sp_page, "") if sp_file else "",
            "student_page_no": int(q["page_no"] or 0),
            "student_pdf_page": sp_page,
            "page_match": q["page_match"] if "page_match" in q.keys() else "",
            "answer_url": _url(answer_pdf, int(q["answer_page"] or 0), ""),
            "answer_full_url": _url(answer_pdf, int(q["answer_page"] or 0), "") if answer_pdf else "",
        })
    q_media_by_id = {str(q["id"]): media for q, media in zip(questions, q_media)}
    return render_template("review.html", sub=sub, hw=hw, course=course, questions=questions,
                           question_groups=question_groups, q_media=q_media,
                           q_media_by_id=q_media_by_id,
                           tag_by_key=tag_utils.lecture_tags_by_key(db, hw["id"]),
                           grade_job=latest_operation(db, sid),
                           report_operation=report_operation,
                           ai_operations=_ai_operation_history(submission_id=sid, limit=5))


@_routes.route("/submission/<oid:sid>/review/save", methods=["POST"])
@role_required("teacher")
def submission_review_save(sid):
    """保存逐题 OCR、判定与评语；可同时完成复核并跳转生成评阅报告。"""
    db = get_db()
    sub = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    if not sub:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    own_course(hw["course_id"])
    for q in db.execute("SELECT id FROM questions WHERE submission_id=?", (sid,)).fetchall():
        qid = q["id"]
        fields = {"ocr_text": request.form.get(f"ocr_{qid}", "").strip(),
                  "standard_answer": request.form.get(f"standard_{qid}", "").strip(),
                  "note": request.form.get(f"note_{qid}", "").strip(),
                  "calc_in_range": 1 if request.form.get(f"calc_in_range_{qid}") else 0}
        # 判定可人工修正；旧页面没有该字段时保持原值不动
        if f"verdict_{qid}" in request.form:
            v = request.form.get(f"verdict_{qid}", "").strip()
            fields["verdict"] = v if v in ("", "对", "半对", "错", "无法判定") else ""
        sets = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE questions SET {sets} WHERE id=?", (*fields.values(), qid))
    # 作业只统计正确率，不再保存总分；清空历史遗留的分数串
    pending = db.execute("SELECT COUNT(*) FROM questions WHERE submission_id=? AND reviewed=0",
                         (sid,)).fetchone()[0]
    total = db.execute("SELECT COUNT(*) FROM questions WHERE submission_id=?", (sid,)).fetchone()[0]
    old_summary = _json_or_none(sub["ai_summary"]) or {}
    review_summary = _build_summary(
        [dict(row) for row in db.execute(
            "SELECT no,verdict FROM questions WHERE submission_id=? ORDER BY id", (sid,))],
        old_summary.get("weak_points") or [], old_summary.get("evaluation", ""),
        old_summary.get("errors") or [])
    job = latest_operation(db, sid)
    reviewed = bool(total) and not pending and not (job and job["status"] in ("queued", "running"))
    # 完成人工复核或提交报告生成时都只保存审核状态；对学生的公开仅由报告页的一键发布控制。
    draft = request.form.get("action") == "draft"
    reviewed = reviewed and not draft
    db.execute("UPDATE submissions SET score='', ai_summary=?, status=?,review_skipped=0, "
               "report_published=CASE WHEN ? THEN report_published ELSE 0 END,grader=?, "
               "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                 (json.dumps(review_summary, ensure_ascii=False),
                  "已批改" if reviewed else "待批改", reviewed,
                  f"{g.user['display_name']} 逐题批改", sid))
    db.commit()
    public_now = bool(db.execute(
        "SELECT report_published FROM submissions WHERE id=?", (sid,)).fetchone()[0])
    # 只按已发布的题目结果刷新薄弱点图谱；撤回/草稿也会触发一次收敛。
    try:
        if sub["report_published"] or public_now:
            current_sub = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            _update_student_weak_points(db, current_sub)
    except Exception:
        log.exception("更新学生薄弱点失败 submission=%s student=%s", sid, sub["student_id"])
    if (request.form.get("then") or "") == "report":
        if job and job["status"] in ("queued", "running"):
            flash("批阅任务尚未完成，请稍后再完成人工复核并生成报告。")
            return redirect(url_for("submission_review", sid=sid))
        pending = db.execute("SELECT COUNT(*) c FROM questions WHERE submission_id=? AND reviewed=0",
                             (sid,)).fetchone()["c"]
        if not total or pending:
            flash(f"生成批阅报告前需要人工审核每一道题，还有 {pending} 题未审核")
            return redirect(url_for("submission_review", sid=sid))
        return redirect(url_for("submission_report", sid=sid, generate=1))
    if reviewed and public_now:
        flash("批改已保存，学生可以查看")
    elif reviewed:
        flash("人工复核已完成，学生暂不可见；生成报告后可一键发布")
    else:
        flash("草稿已保存，全部题目完成人工复核后再完成复核。")
    return redirect(url_for("submission_review", sid=sid))


@_routes.route("/question/<int:qid>/reviewed", methods=["POST"])
@role_required("teacher")
def question_reviewed(qid):
    """单题的「已复核」标记，随点随存；同时保存该题的判定/OCR/标准答案/评语，
    避免老师改完判定点「已复核」却只存了审核状态、修改被丢弃。"""
    db = get_db()
    q = db.execute("""
        SELECT q.id, s.id AS submission_id,s.lecture_id FROM questions q
        JOIN submissions s ON s.id=q.submission_id WHERE q.id=?""", (qid,)).fetchone()
    if not q:
        abort(404)
    hw = db.execute("SELECT course_id FROM lectures WHERE id=?",
                    (q["lecture_id"],)).fetchone()
    own_course(hw["course_id"])
    payload = request.get_json(silent=True) or {}
    reviewed = 1 if payload.get("reviewed") else 0
    # 同时保存该题当前表单值（前端会把最新值一起带上来）
    verdict = str(payload.get("verdict", "")).strip()
    if verdict not in ("", "对", "半对", "错", "无法判定"):
        verdict = ""
    db.execute(
        "UPDATE questions SET reviewed=?, verdict=?, ocr_text=?, standard_answer=?, note=?, "
        "calc_in_range=? WHERE id=?",
        (reviewed, verdict,
         str(payload.get("ocr_text", "")).strip(),
         str(payload.get("standard_answer", "")).strip(),
         str(payload.get("note", "")).strip(),
         1 if payload.get("calc_in_range") else 0, qid))
    db.execute("UPDATE submissions SET review_skipped=0 WHERE id=?", (q["submission_id"],))
    db.commit()
    log.info("复核保存 question=%s reviewed=%s verdict=%s", qid, reviewed, verdict)
    return {"ok": True, "reviewed": reviewed, "verdict": verdict}


@_routes.route("/question/<int:qid>/note/suggest", methods=["POST"])
@role_required("teacher")
def question_note_suggest(qid):
    """按题干、学生作答、标准答案与当前判定，快速重写一条本题评语。"""
    db = get_db()
    q = db.execute("""
        SELECT q.*, s.lecture_id FROM questions q
        JOIN submissions s ON s.id=q.submission_id WHERE q.id=?""", (qid,)).fetchone()
    if not q:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (q["lecture_id"],)).fetchone()
    own_course(hw["course_id"])
    course = db.execute("SELECT * FROM courses WHERE id=?", (hw["course_id"],)).fetchone()
    teacher_id = g.user["id"]
    api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
    api_key = get_setting(teacher_id, "ai_api_key")
    model = get_setting(teacher_id, "ai_model")
    if not (api_url and api_key and model):
        return {"ok": False,
                "error": "尚未配置 AI 模型，请先在设置中填写 API 地址、密钥与模型。"}
    payload = request.get_json(silent=True) or {}
    verdict = str(payload.get("verdict", q["verdict"] or "")).strip()
    if verdict not in ("", "对", "半对", "错", "无法判定"):
        verdict = str(q["verdict"] or "")
    calc_in_range = 1 if payload.get("calc_in_range") else 0
    try:
        scope_candidates = json.loads(hw["scope_candidates"] or "[]")
        scope_selected = json.loads(hw["scope_selected"] or "[]")
    except (TypeError, ValueError):
        scope_candidates, scope_selected = [], []
    groups = _group_submission_questions([q], scope_candidates, scope_selected)
    stem = ""
    if groups:
        item = groups[0]["questions"][0]
        stem = item.get("stem") or groups[0].get("parent_stem") or ""
    note, err = ai_quick_note(
        stem,
        str(payload.get("ocr_text", q["ocr_text"] or "")).strip(),
        str(payload.get("standard_answer", q["standard_answer"] or "")).strip(),
        verdict, calc_in_range,
        str(payload.get("note", q["note"] or "")).strip(),
        api_url, api_key, model,
        tolerance_pct=_effective_calc_tolerance(course, hw))
    if not note:
        return {"ok": False, "error": err or "AI 未返回有效评语，请稍后重试。"}
    return {"ok": True, "note": note}


# ---------- 教案 ----------
@_routes.route("/course/<oid:cid>/plan/create", methods=["POST"])
@role_required("teacher")
def plan_create(cid):
    own_course(cid)
    title = request.form.get("title", "").strip()
    if title:
        db = get_db()
        db.execute("INSERT INTO lesson_plans(course_id,title) VALUES(?,?)", (cid, title))
        db.commit()
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/plan/<int:pid>/edit", methods=["GET", "POST"])
@role_required("teacher")
def plan_edit(pid):
    db = get_db()
    plan = db.execute("SELECT * FROM lesson_plans WHERE id=?", (pid,)).fetchone()
    if not plan:
        abort(404)
    own_course(plan["course_id"])
    if request.method == "POST":
        db.execute("UPDATE lesson_plans SET title=?, content=?, updated_at=CURRENT_TIMESTAMP "
                   "WHERE id=?", (request.form.get("title", plan["title"]),
                                  request.form.get("content", ""), pid))
        db.commit()
        return redirect(url_for("course_detail", cid=plan["course_id"]))
    return render_template("plan_edit.html", plan=plan)


@_routes.route("/plan/<int:pid>/delete", methods=["POST"])
@role_required("teacher")
def plan_delete(pid):
    db = get_db()
    plan = db.execute("SELECT * FROM lesson_plans WHERE id=?", (pid,)).fetchone()
    if not plan:
        abort(404)
    own_course(plan["course_id"])
    db.execute("DELETE FROM lesson_plans WHERE id=?", (pid,))
    db.commit()
    return redirect(url_for("course_detail", cid=plan["course_id"]))


# ---------- 老师：智能出题（当前仅英语） ----------
_PAPER_GENERATOR_MAX_SELECTION = 20


def _paper_generator_exams(db, teacher_id):
    """列出教师可选作参考的课程考试（非工作台草稿、英语课程、已有解析题目）。"""
    sql = ("SELECT e.id,e.title,e.exam_date,e.full_score,e.scope_candidates,"
           "c.name AS course_name FROM exams e JOIN courses c ON c.id=e.course_id "
           "WHERE COALESCE(c.workspace_owner_id,0)=0 AND c.subject='英语'")
    values = []
    if not cfg.TEMPORARY_GLOBAL_TEACHER_ACCESS:
        sql += (" AND EXISTS(SELECT 1 FROM course_teachers ct "
                "WHERE ct.course_id=c.id AND ct.teacher_id=?)")
        values.append(teacher_id)
    sql += " ORDER BY e.id DESC LIMIT 500"
    result = []
    for row in db.execute(sql, tuple(values)).fetchall():
        try:
            scope = json.loads(row["scope_candidates"] or "[]")
        except (TypeError, ValueError):
            scope = []
        if isinstance(scope, list) and scope:
            result.append(row)
    return result


def _paper_generator_selection(db, teacher_id, system_ids, exam_ids):
    """校验勾选，返回 (有效系统卷 ID, 有效考试 ID)；全是非法选择时返回空。"""
    valid_system = []
    if system_ids:
        marks = ",".join("?" for _ in system_ids)
        valid_system = [row["id"] for row in db.execute(
            "SELECT id FROM system_bank_papers WHERE subject='英语' "
            f"AND id IN ({marks})", tuple(system_ids)).fetchall()]
    valid_exams = []
    if exam_ids:
        allowed = {row["id"] for row in _paper_generator_exams(db, teacher_id)}
        valid_exams = [eid for eid in exam_ids if eid in allowed]
    return valid_system, valid_exams


@_routes.route("/paper-generator")
@role_required("teacher")
def paper_generator_page():
    from utilities.prompts_paper import GRADE_OPTIONS

    db = get_db()
    system_papers = db.execute(
        "SELECT id,title,year,exam_type,full_score FROM system_bank_papers "
        "WHERE subject='英语' ORDER BY id DESC LIMIT 500").fetchall()
    course_exams = _paper_generator_exams(db, g.user["id"])
    op = None
    op_id = request.args.get("op", type=int)
    if op_id:
        row = db.execute(
            "SELECT id,status,error,progress_log FROM ai_operations "
            "WHERE id=? AND operation_type='paper_generate' AND teacher_id=?",
            (op_id, g.user["id"])).fetchone()
        op = row
        if not op:
            op_id = None
    return render_template("paper_generator.html", system_papers=system_papers,
                           course_exams=course_exams, op=op, op_id=op_id,
                           grade_options=GRADE_OPTIONS)


@_routes.route("/paper-generator/generate", methods=["POST"])
@role_required("teacher")
def paper_generator_generate():
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from utilities.prompts_paper import GRADE_OPTIONS

    def _ids(field):
        values = []
        for raw in request.form.getlist(field):
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if value > 0 and value not in values:
                values.append(value)
        return values[:_PAPER_GENERATOR_MAX_SELECTION]

    system_ids = _ids("system_paper_ids")
    exam_ids = _ids("exam_ids")
    if not system_ids and not exam_ids:
        flash("请至少勾选一份参考试卷（系统题库或课程考试）。")
        return redirect(url_for("paper_generator_page"))

    grade = request.form.get("grade", "").strip()
    if grade not in GRADE_OPTIONS:
        grade = "九年级"
    paper_title = request.form.get("paper_title", "").strip()[:80]
    extra = request.form.get("extra", "").strip()[:2000]

    db = get_db()
    system_ids, exam_ids = _paper_generator_selection(
        db, g.user["id"], system_ids, exam_ids)
    if not system_ids and not exam_ids:
        flash("所选试卷没有可用的题目资料（需为英语且已完成解析），请重新选择。")
        return redirect(url_for("paper_generator_page"))

    api_url, api_key, model, error = _ai_endpoint(g.user["id"])
    if error:
        flash(error)
        return redirect(url_for("paper_generator_page"))
    teacher_id = g.user["id"]
    blueprint_tokens = _get_max_tokens(teacher_id, "max_tokens_paper_blueprint")
    generate_tokens = _get_max_tokens(teacher_id, "max_tokens_paper_generate")
    structure_tokens = _get_max_tokens(teacher_id, "max_tokens_paper_structure")
    title_hint = f"本次试卷名称：{paper_title}。" if paper_title else ""

    # 先在草稿箱创建工作台草稿，出题过程中老师可在工作台看到「出题中」状态。
    course = exam_workspace.ensure_course(db, teacher_id, "英语")
    draft_title = paper_title or (
        f"AI 英语试卷 · {grade} · {beijing_wall_now().strftime('%m-%d %H:%M')}")
    draft_cursor = db.execute(
        "INSERT INTO exams(course_id,title,description,exam_date,full_score,parse_status) "
        "VALUES(?,?,?,?,?,?)",
        (course["id"], draft_title[:120],
         f"英语智能出题生成 · 参考 {len(system_ids)} 份系统题库、{len(exam_ids)} 份课程考试 · 请逐题审校后使用",
         "", 0.0, "generating"))
    draft_id = draft_cursor.lastrowid
    db.commit()

    def runner(database, operation):
        def fail(message):
            database.execute(
                "UPDATE exams SET parse_status='failed', parse_error=? WHERE id=?",
                (f"出题失败：{message}"[:500], draft_id))
            database.commit()
            _finish_ai_operation(operation, "failed", f"出题失败：{message}")

        database.execute("UPDATE ai_operations SET exam_id=? WHERE id=?",
                         (draft_id, operation["id"]))
        database.commit()
        if not database.execute("SELECT id FROM exams WHERE id=?", (draft_id,)).fetchone():
            _finish_ai_operation(operation, "failed", "草稿包已删除，出题任务取消")
            return

        reference, stats = paper_generator_utils.collect_reference_material(
            database, system_paper_ids=system_ids, exam_ids=exam_ids,
            teacher_id=teacher_id)
        if not reference.strip():
            fail("没有读取到参考试卷题目，请确认所选试卷已完成解析")
            return
        _log_ai_progress(
            operation,
            f"已读取 {stats['system_papers']} 份系统题库试卷、"
            f"{stats['course_exams']} 份课程考试，共 {stats['questions']} 道参考题目")
        _log_ai_progress(operation, "阶段 1/4：学习题型结构、考查范围、词汇范围与命题风格…")
        blueprint_prompt = prompts_paper.build_blueprint_prompt(
            reference=reference, extra=f"{title_hint}{extra}", grade=grade)
        blueprint_reply, _finish, blueprint_error = llm.chat(
            api_url, api_key, model, blueprint_prompt,
            max_tokens=blueprint_tokens, usage_hook=operation["usage_hook"],
            stage="paper_generate.blueprint")
        if blueprint_error:
            fail(f"命题蓝图分析失败：{blueprint_error}")
            return
        blueprint_text = paper_generator_utils.strip_fence(blueprint_reply)
        blueprint = paper_generator_utils.extract_json(blueprint_text) or {}
        directions = paper_generator_utils.reading_directions(blueprint)
        articles = []
        if directions:
            _log_ai_progress(operation, "阶段 2/4：检索近 5 年适合中学生的英语阅读语料线索…")
            try:
                articles = article_search.search_for_directions(directions)
            except Exception as exc:  # 检索失败不能阻断出题
                log.warning("智能出题联网检索失败 operation=%s error=%s", operation["id"], exc)
            _log_ai_progress(operation, f"阅读语料线索：{len(articles)} 条"
                                        f"{'（联网检索不可用，将基于主题原创改编）' if not articles else ''}")
        else:
            _log_ai_progress(operation, "阶段 2/4：蓝图未给出阅读主题，跳过联网检索")
        _log_ai_progress(operation, "阶段 3/4：生成试卷与逐题红色批注…")
        article_hints = paper_generator_utils.format_article_hints(articles)
        sections = paper_generator_utils.plan_sections(blueprint)
        markdown = ""
        finish_reason = "stop"
        if len(sections) >= 2:
            starts = paper_generator_utils.section_start_numbers(sections)
            flask_app = current_app._get_current_object()
            reading_words = ("阅读", "完形", "首字母", "篇章", "任务型", "语篇")
            _log_ai_progress(
                operation,
                f"按蓝图拆成 {len(sections)} 个部分并发生成，"
                "单节失败最多重试 3 次、每次 token 预算翻倍…")

            def generate_one(section, start_no):
                label = " ".join([section["section"]] + section["question_types"])
                section_articles = (
                    article_hints if any(word in label for word in reading_words)
                    else "（本节不使用联网语料）")
                other_text = "\n".join(
                    f"- {other['section']}：{other['items']}题，{other['score']:g}分"
                    for other in sections if other is not section)
                tokens = paper_generator_utils.section_token_budget(
                    section["items"], generate_tokens)
                best_text, last_error, attempts = "", "", 0
                for attempt in range(1, 5):  # 首次 + 最多 3 次重试
                    attempts = attempt
                    prompt = prompts_paper.build_section_prompt(
                        blueprint=blueprint_text,
                        section=json.dumps(section, ensure_ascii=False),
                        other_sections=other_text, start_no=start_no,
                        articles=section_articles,
                        reference=paper_generator_utils.reference_slice(reference, section),
                        extra=f"{title_hint}{extra}", grade=grade)
                    with flask_app.app_context():
                        text, finish, error = llm.chat(
                            api_url, api_key, model, prompt, max_tokens=tokens,
                            usage_hook=operation["usage_hook"],
                            stage=f"paper_generate.section{section['index']}")
                    text = paper_generator_utils.strip_fence(text)
                    if text and len(text) > len(best_text):
                        best_text = text
                    if text and finish != "length" and not error:
                        return {"section": section, "text": text, "attempts": attempt,
                                "tokens": tokens, "truncated": False, "error": ""}
                    last_error = error or ("输出被截断" if finish == "length" else "模型未返回内容")
                    if error and any(code in error for code in ("400", "401", "403")):
                        break
                    if attempt < 4:
                        tokens = min(tokens * 2, 65536)
                return {"section": section, "text": best_text, "attempts": attempts,
                        "tokens": tokens, "truncated": bool(best_text),
                        "error": last_error}

            results = []
            with ThreadPoolExecutor(max_workers=min(3, len(sections))) as pool:
                futures = {
                    pool.submit(generate_one, section, start_no): section
                    for section, start_no in zip(sections, starts)
                }
                for future in as_completed(futures):
                    section = futures[future]
                    try:
                        result = future.result()
                    except Exception as exc:
                        log.exception("智能出题分节生成异常 operation=%s", operation["id"])
                        result = {"section": section, "text": "", "attempts": 0,
                                  "tokens": 0, "truncated": False, "error": str(exc)}
                    if not result["text"]:
                        fail(f"第 {section['index']} 部分「{section['section']}」"
                             f"生成失败（已重试 {result['attempts']} 次）：{result['error']}")
                        return
                    results.append(result)
                    suffix = "，输出截断已保留完整部分" if result["truncated"] else ""
                    _log_ai_progress(
                        operation,
                        f"第 {section['index']} 部分「{section['section']}」完成"
                        f"（第 {result['attempts']} 次，预算 {result['tokens']} tokens{suffix}）")
            results.sort(key=lambda item: item["section"]["index"])
            markdown = paper_generator_utils.compose_paper(
                title=paper_title or f"{grade}英语模拟试卷", grade=grade,
                blueprint=blueprint, sections=sections,
                section_texts=[item["text"] for item in results])
            if any(item["truncated"] for item in results):
                finish_reason = "length"
                _log_ai_progress(operation, "有部分内容达到重试上限仍被截断，已保留完整部分继续结构化")
            _log_ai_progress(operation, f"已拼装整卷 Markdown（{len(markdown)} 字符）")
        else:
            generation_prompt = prompts_paper.build_generation_prompt(
                blueprint=blueprint_text, articles=article_hints,
                reference=reference[:9000], extra=f"{title_hint}{extra}", grade=grade)
            markdown, finish_reason, generate_error = llm.chat(
                api_url, api_key, model, generation_prompt,
                max_tokens=generate_tokens, usage_hook=operation["usage_hook"],
                stage="paper_generate.paper")
            if generate_error:
                fail(f"试卷生成失败：{generate_error}")
                return
            markdown = paper_generator_utils.strip_fence(markdown)
            if not markdown:
                fail("模型未返回试卷内容，请稍后重试")
                return

        chunks = paper_generator_utils.structure_chunks(markdown) or [markdown]
        total_chunks = len(chunks)
        raw_questions = []
        for chunk_index, chunk in enumerate(chunks, 1):
            if total_chunks > 1:
                _log_ai_progress(operation, f"阶段 4/4：整理结构化题目（第 {chunk_index}/{total_chunks} 段）…")
            else:
                _log_ai_progress(operation, "阶段 4/4：整理结构化题目，写入草稿包…")
            structure_prompt = prompts_paper.build_structure_prompt(
                markdown=chunk, full_score=blueprint.get("total_score") or "", grade=grade)
            if total_chunks > 1:
                structure_prompt = (
                    "下面这段 Markdown 只是整份试卷的一部分，只整理本段出现的题目，"
                    "题号沿用原文，不要补造其他部分的题目，也不要为了凑满分调整分值。\n\n"
                    + structure_prompt)
            structure_reply, structure_finish, structure_error = llm.chat(
                api_url, api_key, model, structure_prompt,
                max_tokens=structure_tokens, usage_hook=operation["usage_hook"],
                stage="paper_generate.structure")
            if structure_error:
                _log_ai_progress(
                    operation,
                    f"第 {chunk_index}/{total_chunks} 段结构化失败：{structure_error}")
                continue
            items = paper_generator_utils.extract_json_list(structure_reply) or []
            if structure_finish == "length":
                _log_ai_progress(
                    operation,
                    f"第 {chunk_index}/{total_chunks} 段输出被截断，已保留其中完整题目")
            raw_questions.extend(items)
        paper_generator_utils.clear_question_keys(raw_questions)
        questions = paper_generator_utils.normalize_questions(raw_questions)
        if total_chunks > 1 or questions:
            _log_ai_progress(operation, f"已整理 {len(questions)} 道题，写入草稿包")

        score = paper_generator_utils.total_score(questions)
        if not score:
            try:
                score = float(blueprint.get("total_score") or 0)
            except (TypeError, ValueError):
                score = 0.0
        selected_keys = json.dumps([question["key"] for question in questions],
                                   ensure_ascii=False)
        database.execute(
            "UPDATE exams SET paper_markdown=?,scope_candidates=?,scope_selected=?,"
            "full_score=?,parse_status='done',parse_error='' WHERE id=?",
            (markdown, json.dumps(questions, ensure_ascii=False), selected_keys,
             score, draft_id))
        database.commit()
        _finish_ai_operation(operation, "success", result={
            "markdown": markdown,
            "truncated": finish_reason == "length",
            "grade": grade,
            "paper_title": paper_title,
            "references": stats,
            "articles": articles,
            "exam_id": draft_id,
            "questions_count": len(questions),
            "generated_at": beijing_wall_now().isoformat(sep=" ", timespec="seconds"),
        })

    operation, queue_error = _ai_task_queue.submit(
        teacher_id, "paper_generate", model=model, runner=runner,
        dedup_key=f"paper_generate|{teacher_id}")
    if queue_error:
        db.execute("DELETE FROM exams WHERE id=?", (draft_id,))
        db.commit()
        flash(queue_error)
        return redirect(url_for("paper_generator_page"))
    db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?",
               (draft_id, operation["id"]))
    db.commit()
    return redirect(url_for("exam_detail", eid=draft_id))


@_routes.route("/paper-generator/operations/<int:op_id>")
@role_required("teacher")
def paper_generator_status(op_id):
    db = get_db()
    row = db.execute(
        "SELECT id,status,error,progress_log,result_json FROM ai_operations "
        "WHERE id=? AND operation_type='paper_generate' AND teacher_id=?",
        (op_id, g.user["id"])).fetchone()
    if not row:
        abort(404)
    result = {}
    if row["result_json"]:
        try:
            result = json.loads(row["result_json"])
        except (TypeError, ValueError):
            result = {}
    markdown = result.get("markdown") or ""
    exam_id = int(result.get("exam_id") or 0)
    return jsonify({
        "id": row["id"],
        "status": row["status"],
        "error": row["error"] or "",
        "progress": row["progress_log"] or "",
        "truncated": bool(result.get("truncated")),
        "markdown": markdown,
        "html": render_markdown(markdown) if markdown else "",
        "articles": result.get("articles") or [],
        "references": result.get("references") or {},
        "generated_at": result.get("generated_at") or "",
        "exam_id": exam_id,
        "exam_url": url_for("exam_detail", eid=exam_id) if exam_id else "",
    })


@_routes.route("/exam/<int:eid>/paper-preview")
@role_required("teacher")
def exam_paper_preview(eid):
    """智能出题草稿包的整卷预览：直接渲染生成时的 Markdown 原文。"""
    exam = own_exam(eid)
    markdown = exam["paper_markdown"] or ""
    if not markdown.strip():
        abort(404)
    return render_template("exam_paper_preview.html", exam=exam,
                           paper_html=render_markdown(markdown))


# ---------- 老师：我的提示词 ----------
@_routes.route("/prompts")
@role_required("teacher")
def prompts_page():
    from utilities import prompts_catalog
    from utilities.prompts_subjects import supported_subjects, DEFAULT_SUBJECT
    
    db = get_db()
    defaults = db.execute("SELECT * FROM prompts WHERE is_default=1 ORDER BY kind").fetchall()
    mine = db.execute("SELECT * FROM prompts WHERE teacher_id=? ORDER BY kind, id DESC",
                      (g.user["id"],)).fetchall()
    
    usage = {}
    course_sql = ("SELECT c.* FROM courses c" if cfg.get(
        "TEMPORARY_GLOBAL_TEACHER_ACCESS", True) else
        "SELECT c.* FROM courses c JOIN course_teachers ct "
        "ON ct.course_id=c.id WHERE ct.teacher_id=?")
    course_params = () if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True) else (g.user["id"],)
    for course in db.execute(course_sql, course_params):
        for column in ("grade_prompt_id", "report_prompt_id", "tag_horizontal_prompt_id", "tag_vertical_prompt_id"):
            if course[column]:
                usage.setdefault(course[column], []).append({"id": course["id"], "name": course["name"]})
    
    # 从 prompts_catalog 获取所有提示词，按分类分组
    browse_groups = []
    for category in prompts_catalog.get_categories():
        items = prompts_catalog.get_prompts_by_category(category)
        if items:
            browse_groups.append({"category": category, "items": items})
    
    return render_template("prompts.html", defaults=defaults, mine=mine,
                           usage=usage,
                           kind_label=PROMPT_KIND_LABEL,
                           browse_groups=browse_groups,
                           placeholder_hints=PROMPT_PLACEHOLDER_HINTS,
                           subjects=supported_subjects(),
                           default_subject=DEFAULT_SUBJECT)


@_routes.route("/prompts/create", methods=["POST"])
@role_required("teacher")
def prompt_create():
    kind = request.form.get("kind", "")
    name = request.form.get("name", "").strip()
    content = request.form.get("content", "").strip()
    if kind not in PROMPT_KINDS:
        flash("提示词类型不合法")
    elif not name or not content:
        flash("名称和内容都不能为空")
    else:
        db = get_db()
        db.execute("INSERT INTO prompts(teacher_id,kind,name,content) VALUES(?,?,?,?)",
                   (g.user["id"], kind, name[:60], content))
        db.commit()
        log.info("新建提示词 user=%s#%s kind=%s name=%s",
                 g.user["username"], g.user["id"], kind, name)
        flash(f"已新建{PROMPT_KIND_LABEL[kind]}提示词「{name}」")
    return redirect(url_for("prompts_page"))


def _editable_prompt(pid):
    """系统内置提示词不可改；别人的提示词不可改。"""
    row = get_db().execute("SELECT * FROM prompts WHERE id=?", (pid,)).fetchone()
    if not row:
        abort(404)
    if row["is_default"]:
        flash("系统内置提示词不可修改，请先复制一份再改")
        return None
    if row["teacher_id"] != g.user["id"]:
        abort(403)
    return row


@_routes.route("/prompts/<oid:pid>/save", methods=["POST"])
@role_required("teacher")
def prompt_save(pid):
    row = _editable_prompt(pid)
    if row is None:
        return redirect(url_for("prompts_page"))
    name = request.form.get("name", "").strip()[:60] or row["name"]
    content = request.form.get("content", "").strip()
    if not content:
        flash("提示词内容不能为空")
        return redirect(url_for("prompts_page"))
    db = get_db()
    db.execute("UPDATE prompts SET name=?, content=?, updated_at=CURRENT_TIMESTAMP "
               "WHERE id=?", (name, content, pid))
    db.commit()
    flash(f"提示词「{name}」已保存")
    return redirect(url_for("prompts_page") + f"#prompt-{pid}")


@_routes.route("/prompts/<oid:pid>/copy", methods=["POST"])
@role_required("teacher")
def prompt_copy(pid):
    """复制成自己的副本，便于在副本上随意修改、测试。"""
    db = get_db()
    row = db.execute("SELECT * FROM prompts WHERE id=?", (pid,)).fetchone()
    if not row:
        abort(404)
    if not row["is_default"] and row["teacher_id"] != g.user["id"]:
        abort(403)
    if row["is_default"] and row["kind"] not in PROMPT_KINDS:
        flash("该系统提示词仅供浏览，暂不支持复制替换")
        return redirect(url_for("prompts_page"))
    name = f"{row['name']}（副本）"[:60]
    cur = db.execute("INSERT INTO prompts(teacher_id,kind,name,content) VALUES(?,?,?,?)",
                     (g.user["id"], row["kind"], name, row["content"]))
    db.commit()
    flash(f"已复制为「{name}」，可以自由修改")
    return redirect(url_for("prompts_page") + f"#prompt-{cur.lastrowid}")


@_routes.route("/prompts/<oid:pid>/delete", methods=["POST"])
@role_required("teacher")
def prompt_delete(pid):
    row = _editable_prompt(pid)
    if row is None:
        return redirect(url_for("prompts_page"))
    db = get_db()
    # 引用了这条提示词的课程回落到系统默认提示词
    for col in ("grade_prompt_id", "report_prompt_id",
                "tag_horizontal_prompt_id", "tag_vertical_prompt_id"):
        db.execute(f"UPDATE courses SET {col}=0 WHERE {col}=?", (pid,))
    db.execute("DELETE FROM prompts WHERE id=?", (pid,))
    db.commit()
    flash(f"提示词「{row['name']}」已删除")
    return redirect(url_for("prompts_page"))


@_routes.route("/prompts/catalog/<key>")
@role_required("teacher")
def prompt_catalog_content(key):
    """获取提示词目录中指定提示词的内容。"""
    from utilities import prompts_catalog
    subject = request.args.get("subject", "")
    
    item = prompts_catalog.get_prompt_by_key(key)
    if not item:
        return jsonify({"error": "提示词不存在"}), 404
    
    content = prompts_catalog.get_prompt_content(key, subject or None)
    return jsonify({
        "key": key,
        "name": item["name"],
        "description": item["description"],
        "category": item["category"],
        "has_subject_variant": item["has_subject_variant"],
        "subject": subject,
        "content": content
    })


@_routes.route("/course/<oid:cid>/prompts", methods=["POST"])
@role_required("teacher")
def course_prompts_save(cid):
    """为整门课程选定批改 / 报告 / 知识点分析提示词。"""
    course = own_course(cid)
    db = get_db()
    picked = {}
    fields = (("grade_prompt_id", "grade"), ("report_prompt_id", "report"),
              ("tag_horizontal_prompt_id", "tag_horizontal"),
              ("tag_vertical_prompt_id", "tag_vertical"))
    for field, kind in fields:
        pid = request.form.get(field, type=int) or 0
        allowed = {r["id"] for r in _prompt_options(cid, kind)}
        if pid and pid not in allowed:
            flash("所选提示词不在本课程可用范围内，已保留原设置")
            pid = course[field] or 0
        picked[field] = pid
    db.execute("UPDATE courses SET grade_prompt_id=?, report_prompt_id=?,"
               " tag_horizontal_prompt_id=?, tag_vertical_prompt_id=?, calc_tolerance=? WHERE id=?",
               (picked["grade_prompt_id"], picked["report_prompt_id"],
                picked["tag_horizontal_prompt_id"],
                picked["tag_vertical_prompt_id"],
                _parse_calc_tolerance(request.form.get("calc_tolerance"),
                                      _row_calc_tolerance(course)), cid))
    db.commit()
    flash("本课程的提示词配置已更新")
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/course/<oid:cid>/knowledge-graphs", methods=["POST"])
@role_required("teacher", "admin")
def course_knowledge_graphs_save(cid):
    """为课程关联一个或多个学科知识图谱；提交空选择即解除全部关联。"""
    own_course(cid)
    db = get_db()
    valid = _kg_accessible_ids(db, g.user)
    chosen = set()
    for raw in request.form.getlist("graph_ids"):
        try:
            gid = int(raw)
        except (TypeError, ValueError):
            continue
        if gid in valid:
            chosen.add(gid)
    db.execute("DELETE FROM course_knowledge_graphs WHERE course_id=?", (cid,))
    db.executemany("INSERT INTO course_knowledge_graphs(course_id, graph_id) VALUES(?,?)",
                   [(cid, gid) for gid in sorted(chosen)])
    db.commit()
    kg_log.info("课程绑定知识图谱 user=%s#%s course=%s graphs=%s",
                g.user["username"], g.user["id"], cid, sorted(chosen))
    flash(f"已关联 {len(chosen)} 张知识图谱" if chosen else "已解除全部知识图谱关联")
    return redirect(url_for("course_detail", cid=cid))


@_routes.route("/course/<oid:cid>/trend.json")
@role_required("teacher", "admin")
def course_trend(cid):
    """返回课程各作业的正确率趋势数据，支持班级整体和单个学生。

    查询参数:
        student_id: 可选，不传返回班级平均，传则同时返回该学生数据

    返回 JSON:
        {
          "lectures": ["第1讲", "第2讲", ...],
          "class_avg": [0.72, 0.68, ...],
          "student": [0.65, 0.70, ...] | null,
          "trend": "up" | "down" | "flat"
        }
    """
    own_course(cid)
    db = get_db()
    student_id = request.args.get("student_id", type=int)

    # 只统计已发布报告的作业（report_published=1 的提交）
    lectures = db.execute("""
        SELECT h.id, h.title FROM lectures h
        WHERE h.course_id=? AND EXISTS (
            SELECT 1 FROM submissions s
            WHERE s.lecture_id=h.id AND s.report_published=1
        )
        ORDER BY h.title COLLATE NOCASE, h.id""", (cid,)).fetchall()

    if not lectures:
        return jsonify({
            "lectures": [],
            "class_avg": [],
            "student": None,
            "trend": "flat"
        })

    lecture_ids = [lec["id"] for lec in lectures]
    lecture_titles = [lec["title"] for lec in lectures]

    # 计算每讲的班级平均正确率
    class_avg = []
    for lid in lecture_ids:
        row = db.execute("""
            SELECT
                SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,
                COUNT(*) AS n_total
            FROM questions q
            JOIN submissions s ON s.id=q.submission_id
            WHERE s.lecture_id=? AND s.report_published=1
        """, (lid,)).fetchone()
        if row and row["n_total"] and row["n_total"] > 0:
            class_avg.append(round(row["n_right"] / row["n_total"], 4))
        else:
            class_avg.append(None)

    # 过滤掉无数据的作业
    valid_indices = [i for i, v in enumerate(class_avg) if v is not None]
    if not valid_indices:
        return jsonify({
            "lectures": [],
            "class_avg": [],
            "student": None,
            "trend": "flat"
        })

    filtered_titles = [lecture_titles[i] for i in valid_indices]
    filtered_class_avg = [class_avg[i] for i in valid_indices]
    filtered_lecture_ids = [lecture_ids[i] for i in valid_indices]

    # 计算单个学生的正确率（如果指定）
    student_data = None
    if student_id:
        student_rates = []
        for lid in filtered_lecture_ids:
            row = db.execute("""
                SELECT
                    SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,
                    COUNT(*) AS n_total
                FROM questions q
                JOIN submissions s ON s.id=q.submission_id
                WHERE s.lecture_id=? AND s.student_id=? AND s.report_published=1
            """, (lid, student_id)).fetchone()
            if row and row["n_total"] and row["n_total"] > 0:
                student_rates.append(round(row["n_right"] / row["n_total"], 4))
            else:
                student_rates.append(None)
        student_data = student_rates

    # 计算趋势：比较最近 3 讲的斜率
    trend = _calculate_trend(filtered_class_avg)

    return jsonify({
        "lectures": filtered_titles,
        "class_avg": filtered_class_avg,
        "student": student_data,
        "trend": trend
    })


def _calculate_trend(values):
    """根据最近 3 个有效数据点计算趋势。

    返回: "up"（上升）、"down"（下降）或 "flat"（平稳）
    """
    # 过滤掉 None 值
    valid = [v for v in values if v is not None]
    if len(valid) < 2:
        return "flat"

    # 取最近 3 个数据点
    recent = valid[-3:] if len(valid) >= 3 else valid

    # 简单线性回归计算斜率
    n = len(recent)
    if n < 2:
        return "flat"

    x_mean = (n - 1) / 2
    y_mean = sum(recent) / n

    numerator = sum((i - x_mean) * (recent[i] - y_mean) for i in range(n))
    denominator = sum((i - x_mean) ** 2 for i in range(n))

    if denominator == 0:
        return "flat"

    slope = numerator / denominator

    # 阈值判定：斜率绝对值超过 0.03（3%）视为有变化
    if slope > 0.03:
        return "up"
    elif slope < -0.03:
        return "down"
    else:
        return "flat"


def _course_graph_ids(db, cid):
    return [r["graph_id"] for r in db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?", (cid,))]


def _course_kg_nodes(db, cid):
    """本课程关联图谱下的全部节点（含定义），用于标签绑定与匹配展示。"""
    graph_ids = _course_graph_ids(db, cid)
    if not graph_ids:
        return []
    ph = ",".join("?" * len(graph_ids))
    return db.execute(
        f"SELECT id,graph_id,name,definition FROM kg_nodes WHERE graph_id IN ({ph})"
        f" ORDER BY name", graph_ids).fetchall()


def _course_tags(db, cid):
    return db.execute(
        "SELECT qt.tag, COUNT(*) AS n_questions, COUNT(DISTINCT l.id) AS n_lectures"
        " FROM question_tags qt JOIN lectures l ON l.id=qt.lecture_id"
        " WHERE l.course_id=? GROUP BY qt.tag"
        " ORDER BY n_questions DESC, qt.tag", (cid,)).fetchall()


def _sync_tag_link_to_weak_points(db, cid, tag, node):
    """老师绑定后立即刷新已有薄弱点记录，避免历史数据等下一轮复核才生效。"""
    db.execute(
        "UPDATE student_weak_points SET graph_id=?, node_id=?, node_name=?, definition=?"
        " WHERE course_id=? AND tag=?",
        (node["graph_id"], node["id"], node["name"], node["definition"] or "", cid, tag))


@_routes.route("/course/<oid:cid>/tag-links")
@role_required("teacher", "admin")
def course_tag_links(cid):
    """教师端：把课程里出现过的知识点标签手工绑定到图谱节点。"""
    course = own_course(cid)
    db = get_db()
    graphs = db.execute(
        "SELECT id,name,subject FROM knowledge_graphs WHERE id IN"
        " (SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?)"
        " ORDER BY subject, name COLLATE NOCASE", (cid,)).fetchall()
    nodes = _course_kg_nodes(db, cid)
    name_to_node = {n["name"]: n for n in nodes}
    node_by_id = {n["id"]: n for n in nodes}
    links = _course_tag_links(db, cid)
    rows = []
    for r in _course_tags(db, cid):
        auto_node, auto_type = _kg_match_node(nodes, name_to_node, r["tag"])
        link = links.get(r["tag"])
        bound = node_by_id.get(link["node_id"]) if link else None
        rows.append({
            "tag": r["tag"],
            "n_questions": r["n_questions"],
            "n_lectures": r["n_lectures"],
            "auto_node": auto_node,
            "auto_type": auto_type,
            "bound_node_id": bound["id"] if bound else 0,
            "effective_node": bound or auto_node,
            "effective_is_manual": bool(bound),
        })
    nodes_by_graph = {}
    for n in nodes:
        nodes_by_graph.setdefault(n["graph_id"], []).append(n)
    return render_template("course_tag_links.html", course=course, graphs=graphs,
                           nodes_by_graph=nodes_by_graph, rows=rows,
                           unmatched=sum(1 for r in rows if not r["effective_node"]))


@_routes.route("/course/<oid:cid>/tag-links/save", methods=["POST"])
@role_required("teacher", "admin")
def course_tag_links_save(cid):
    own_course(cid)
    db = get_db()
    node_by_id = {n["id"]: n for n in _course_kg_nodes(db, cid)}
    valid_tags = {r["tag"] for r in _course_tags(db, cid)}
    saved = removed = skipped = 0
    for tag, raw in zip(request.form.getlist("tag"), request.form.getlist("node")):
        tag = (tag or "").strip()
        if tag not in valid_tags:
            continue
        try:
            nid = int(raw)
        except (TypeError, ValueError):
            nid = 0
        if not nid:
            removed += db.execute(
                "DELETE FROM tag_node_links WHERE course_id=? AND tag=?",
                (cid, tag)).rowcount
            continue
        node = node_by_id.get(nid)
        if not node:
            skipped += 1
            continue
        db.execute(
            "INSERT INTO tag_node_links(course_id,tag,graph_id,node_id,created_by)"
            " VALUES(?,?,?,?,?) ON CONFLICT(course_id,tag) DO UPDATE SET"
            " graph_id=excluded.graph_id, node_id=excluded.node_id,"
            " created_by=excluded.created_by",
            (cid, tag, node["graph_id"], node["id"], g.user["id"]))
        _sync_tag_link_to_weak_points(db, cid, tag, node)
        saved += 1
    db.commit()
    kg_log.info("课程标签绑定 user=%s#%s course=%s saved=%s removed=%s skipped=%s",
                g.user["username"], g.user["id"], cid, saved, removed, skipped)
    parts = []
    if saved:
        parts.append(f"已绑定 {saved} 个")
    if removed:
        parts.append(f"已解除 {removed} 个")
    flash("、".join(parts) + "知识点标签" if parts else "标签绑定未发生变化")
    return redirect(url_for("course_tag_links", cid=cid))


# ---------- 老师：学科知识图谱 ----------
KG_ROLE_LABEL = {"manage": "管理", "edit": "编辑", "use": "使用"}
KG_ROLE_RANK = {"use": 1, "edit": 2, "manage": 3}


def _kg_role(graph):
    """当前用户在该图谱上的最高协作角色；创建者与管理员始终是管理。"""
    if g.user["role"] == "admin" or graph["created_by"] == g.user["id"]:
        return "manage"
    # 检查成员表中明确授予的角色
    row = get_db().execute(
        "SELECT role FROM kg_members WHERE graph_id=? AND user_id=?",
        (graph["id"], g.user["id"])).fetchone()
    member_role = row["role"] if row else ""
    # 全局开放模式下所有教师至少有编辑权限，但成员表中的更高权限优先
    if (g.user["role"] == "teacher"
            and cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True)):
        return member_role if KG_ROLE_RANK.get(member_role, 0) >= KG_ROLE_RANK["edit"] else "edit"
    return member_role


def _kg_accessible_ids(db, user):
    """系统内所有图谱都可被教师挂载到自己有权限的课程。"""
    return {row["id"] for row in db.execute("SELECT id FROM knowledge_graphs")}


def _kg_graph(gid, edit=False, manage=False, use=False):
    """图谱按学科共享可查看；修改需要编辑权限，改名/删除需要管理权限。"""
    row = get_db().execute("SELECT * FROM knowledge_graphs WHERE id=?",
                           (gid,)).fetchone()
    if not row:
        abort(404)
    if not (edit or manage or use):
        return row
    role = _kg_role(row)
    if role == "manage":
        return row
    if manage or (edit and KG_ROLE_RANK.get(role, 0) < KG_ROLE_RANK["edit"]):
        abort(403)
    if use and KG_ROLE_RANK.get(role, 0) < KG_ROLE_RANK["use"]:
        abort(403)
    return row


def _kg_size_text(size):
    size = max(0, int(size or 0))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return "0 B"


# 图谱相关表及其行内容长度估算：表名仅用于展示，SQL 按图谱过滤
KG_DB_TABLES = (
    ("图谱记录", "knowledge_graphs",
     "SELECT 1 AS n, LENGTH(subject)+LENGTH(name)+LENGTH(description)"
     "+LENGTH(grade_level)+48 AS b FROM knowledge_graphs WHERE id=?"),
    ("语料记录", "kg_materials",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(filename)+LENGTH(stored_name)"
     "+LENGTH(mime)+LENGTH(sha256)+LENGTH(status)+LENGTH(error)"
     "+LENGTH(COALESCE(started_at,''))+LENGTH(COALESCE(finished_at,''))"
     "+LENGTH(created_at)+72),0) AS b FROM kg_materials WHERE graph_id=?"),
    ("文本块", "kg_chunks",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(content)+LENGTH(status)"
     "+LENGTH(error)+LENGTH(extraction_json)+LENGTH(COALESCE(started_at,''))"
     "+LENGTH(COALESCE(finished_at,''))+48),0) AS b"
     " FROM kg_chunks WHERE graph_id=?"),
    ("概念节点", "kg_nodes",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(name)+LENGTH(normalized)"
     "+LENGTH(category)+LENGTH(definition)+LENGTH(aliases)"
     "+LENGTH(source_materials)+LENGTH(created_at)+LENGTH(updated_at)"
     "+48),0) AS b FROM kg_nodes WHERE graph_id=?"),
    ("关系边", "kg_edges",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(relation)+LENGTH(evidence)"
     "+LENGTH(source_materials)+LENGTH(created_at)+40),0) AS b"
     " FROM kg_edges WHERE graph_id=?"),
    ("体检记录", "kg_audits",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(status)+LENGTH(model)"
     "+LENGTH(error)+LENGTH(suggestions)+LENGTH(rejected)+LENGTH(snapshot)"
     "+LENGTH(created_at)+LENGTH(COALESCE(applied_at,''))+56),0) AS b"
     " FROM kg_audits WHERE graph_id=?"),
    ("成环修复", "kg_cycle_runs",
     "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(status)+LENGTH(model)"
     "+LENGTH(error)+LENGTH(suggestions)+LENGTH(rejected)+LENGTH(snapshot)"
     "+LENGTH(created_at)+LENGTH(COALESCE(applied_at,''))+56),0) AS b"
     " FROM kg_cycle_runs WHERE graph_id=?"),
    ("协作成员", "kg_members",
     "SELECT COUNT(*) AS n, COUNT(*)*40 AS b FROM kg_members WHERE graph_id=?"),
)


def _kg_db_usage(db, graph_id):
    """按数据表估算该图谱的数据库占用；行内容之外计入约 15% 行头与索引开销。"""
    items, total = [], 0
    for label, table, sql in KG_DB_TABLES:
        row = db.execute(sql, (graph_id,)).fetchone()
        count = row["n"] or 0
        size = int(round((row["b"] or 0) * 1.15)) if count else 0
        items.append({"label": label, "table": table, "count": count,
                      "bytes": size, "text": _kg_size_text(size)})
        total += size
    return items, total


_KG_OPERATION_LABELS = {
    "kg_build": "建图",
    "kg_audit": "图谱体检",
    "kg_dedup": "智能去重",
    "kg_category": "分类重构",
    "kg_relevance": "无关性分析",
    "kg_cycle": "成环分析",
}


def _kg_running_task(db, graph_id):
    """返回该图谱正在排队或执行的 AI 任务名称；没有则返回空串。"""
    row = db.execute(
        "SELECT operation_type FROM ai_operations"
        " WHERE status IN ('queued','running') AND (resource_key=?"
        " OR material_id IN (SELECT id FROM kg_materials WHERE graph_id=?))"
        " ORDER BY id DESC LIMIT 1",
        (f"knowledge_graph:{graph_id}", graph_id)).fetchone()
    if row:
        return _KG_OPERATION_LABELS.get(row["operation_type"], "AI 任务")
    building = db.execute(
        "SELECT 1 FROM kg_materials WHERE graph_id=? AND status IN (?,?) LIMIT 1",
        (graph_id, kg_utils.STATUS_PENDING, kg_utils.STATUS_BUILDING)).fetchone()
    return "建图" if building else ""


def _kg_busy_redirect(db, graph_id):
    """有任务进行时拒绝其他治理操作；返回重定向响应或 None。"""
    busy = _kg_running_task(db, graph_id)
    if not busy:
        return None
    flash(f"该图谱正在{busy}，完成前不能执行其他治理操作。")
    return redirect(url_for("knowledge_graph_detail", gid=graph_id))


def _kg_count_text(value):
    return f"{int(value):,}" if value is not None else "0"


def _kg_api_label(url):
    """把请求 URL 归一成接口地址，例如 https://api.deepseek.com。"""
    if not url:
        return "未记录接口"
    from urllib.parse import urlsplit
    parts = urlsplit(str(url))
    if not parts.scheme or not parts.netloc:
        return str(url)
    return f"{parts.scheme}://{parts.netloc}"


def _kg_metrics(db, graph_id):
    """图谱空间占用、累计建图耗时与全部 token 用量（按接口与模型分组）。"""
    # 建图操作由 material_id 关联；治理操作统一使用 resource_key 关联。
    usage_sql = (
        "(o.resource_key=? OR o.material_id IN"
        " (SELECT id FROM kg_materials WHERE graph_id=?))")
    usage_params = (f"knowledge_graph:{graph_id}", graph_id)
    material = db.execute(
        "SELECT COALESCE(SUM(size),0) AS bytes,"
        " COALESCE(SUM(CASE WHEN started_at IS NOT NULL AND finished_at IS NOT NULL"
        " THEN MAX(0,(julianday(finished_at)-julianday(started_at))*86400)"
        " ELSE 0 END),0) AS seconds"
        " FROM kg_materials WHERE graph_id=?", (graph_id,)).fetchone()
    usage = db.execute(
        "SELECT SUM(e.prompt_tokens) AS prompt_tokens,"
        " SUM(e.completion_tokens) AS completion_tokens,"
        " SUM(e.cached_tokens) AS cached_tokens,"
        " SUM(e.total_tokens) AS total_tokens,"
        " COUNT(*) AS requests"
        " FROM ai_usage_events e JOIN ai_operations o ON o.id=e.operation_id"
        " WHERE " + usage_sql, usage_params).fetchone()
    usage_rows = []
    for row in db.execute(
            "SELECT CASE WHEN json_valid(e.debug_json)"
            " THEN json_extract(e.debug_json,'$.url') END AS api_url,"
            " COALESCE(NULLIF(e.model,''), o.model, '') AS model_name,"
            " COUNT(*) AS requests,"
            " SUM(e.prompt_tokens) AS prompt_tokens,"
            " SUM(e.completion_tokens) AS completion_tokens,"
            " SUM(e.cached_tokens) AS cached_tokens,"
            " SUM(e.total_tokens) AS total_tokens"
            " FROM ai_usage_events e JOIN ai_operations o ON o.id=e.operation_id"
            " WHERE " + usage_sql +
            " GROUP BY 1, 2 ORDER BY total_tokens DESC, requests DESC",
            usage_params).fetchall():
        usage_rows.append({
            "api": _kg_api_label(row["api_url"]),
            "model": row["model_name"] or "未记录模型",
            "requests": _kg_count_text(row["requests"]),
            "input_text": _kg_count_text(row["prompt_tokens"]),
            "output_text": _kg_count_text(row["completion_tokens"]),
            "cached_text": _kg_count_text(row["cached_tokens"]),
            "total_text": _kg_count_text(row["total_tokens"]),
        })
    db_items, db_bytes = _kg_db_usage(db, graph_id)
    file_bytes = material["bytes"] or 0
    return {
        "size_text": _kg_size_text(file_bytes + db_bytes),
        "file_text": _kg_size_text(file_bytes),
        "db_text": _kg_size_text(db_bytes),
        "db_rows": db_items,
        "duration_text": (_kg_duration_text(material["seconds"])
                          if material["seconds"] else "—"),
        "tokens_text": _kg_count_text(usage["total_tokens"]),
        "input_text": _kg_count_text(usage["prompt_tokens"]),
        "output_text": _kg_count_text(usage["completion_tokens"]),
        "cached_text": _kg_count_text(usage["cached_tokens"]),
        "requests_text": _kg_count_text(usage["requests"]),
        "usage_rows": usage_rows,
    }


# 多份资料集中上传时串行建图，避免同时打满模型限流；集合防止重复入队
_kg_build_lock = LocalProxy(lambda: _instance_service("kg_state")["build_lock"])
_kg_schedule_lock = LocalProxy(lambda: _instance_service("kg_state")["schedule_lock"])
_kg_enqueued = LocalProxy(lambda: _instance_service("kg_state")["enqueued"])


def _kg_start_build(graph_id, material_id, teacher_id):
    """后台构建图谱：请求返回后继续跑，资料状态可刷新查看。"""
    with _kg_schedule_lock:
        if material_id in _kg_enqueued:
            return False
        _kg_enqueued.add(material_id)
    try:
        threading.Thread(target=_kg_build_worker,
                         args=(graph_id, material_id, teacher_id),
                         kwargs={"application": current_app._get_current_object() if has_app_context() else app},
                         daemon=True).start()
    except Exception:
        with _kg_schedule_lock:
            _kg_enqueued.discard(material_id)
        raise
    return True


def _kg_build_worker(graph_id, material_id, teacher_id, application=None):
    application = application or (current_app._get_current_object() if has_app_context() else app)
    with application.app_context():
        return _kg_build_worker_in_context(graph_id, material_id, teacher_id)


def _kg_build_worker_in_context(graph_id, material_id, teacher_id):
    try:
        # Graph building also uses PDFium and the AI API; serialize it with
        # grading and all other queued AI operations, not just other graph builds.
        with AI_EXECUTION_LOCK:
            with _kg_build_lock:
                with _service_app_context():
                    db = get_db()
                    try:
                        material = db.execute(
                            "SELECT status FROM kg_materials WHERE id=? AND graph_id=?",
                            (material_id, graph_id)).fetchone()
                        if not material or material["status"] not in (
                                kg_utils.STATUS_PENDING, kg_utils.STATUS_BUILDING):
                            return
                        api_url, api_key, model, err = _ai_endpoint(teacher_id)
                        if err:
                            db.execute("UPDATE kg_materials SET status=?, error=?,"
                                       "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                                       (kg_utils.STATUS_FAILED, err, material_id))
                            db.commit()
                            return
                        operation = _start_ai_operation(
                            teacher_id, "kg_build", model, material_id=material_id,
                            resource_key=f"knowledge_graph:{graph_id}")
                        try:
                            result = kg_utils.build_material(
                                db, material_id, api_url, api_key, model,
                                usage_hook=operation["usage_hook"],
                                max_tokens=_get_max_tokens(teacher_id, "max_tokens_kg_build"))
                        except Exception as e:  # noqa: BLE001 后台任务失败写入资料状态
                            _finish_ai_operation(operation, "failed", str(e))
                            db.execute("UPDATE kg_materials SET status=?, error=?,"
                                       "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                                       (kg_utils.STATUS_FAILED, str(e)[:500], material_id))
                            db.commit()
                            kg_log.exception("知识图谱构建失败 material=%s", material_id)
                            return
                        if result:
                            _finish_ai_operation(operation, "success", "")
                        else:
                            row = db.execute("SELECT error FROM kg_materials WHERE id=?",
                                             (material_id,)).fetchone()
                            _finish_ai_operation(operation, "failed", row["error"] if row else "")
                    finally:
                        close_db()
    finally:
        with _kg_schedule_lock:
            _kg_enqueued.discard(material_id)


def start_kg_recovery():
    """服务启动后按上传顺序恢复中断及等待中的资料，成功块由建图逻辑直接复用。"""
    with _service_app_context():
        try:
            rows = get_db().execute(
                "SELECT id,graph_id,uploaded_by FROM kg_materials "
                "WHERE status IN (?,?) ORDER BY id",
                (kg_utils.STATUS_PENDING, kg_utils.STATUS_BUILDING)).fetchall()
        finally:
            close_db()
    for row in rows:
        _kg_start_build(row["graph_id"], row["id"], row["uploaded_by"])
    if rows:
        kg_log.info("已恢复 %s 份知识图谱资料的建图队列", len(rows))
    return len(rows)


def start_exam_recovery():
    """服务启动后自动恢复中断的考试识别和分析任务。"""
    with _service_app_context():
        try:
            db = get_db()
            # 查找所有被标记为 interrupted 的考试任务
            rows = db.execute("""
                SELECT o.id, o.operation_type, o.teacher_id, o.exam_id, o.metadata_json,
                       e.exam_pdf, e.answer_pdf, e.course_id, e.title,
                       k.base_url, k.api_key, k.model
                FROM ai_operations o
                JOIN exams e ON e.id = o.exam_id
                LEFT JOIN ai_api_keys k ON k.teacher_id = o.teacher_id AND k.is_active = 1
                WHERE o.status = 'interrupted'
                  AND o.operation_type IN ('exam_scope', 'exam_analysis')
                ORDER BY o.id
            """).fetchall()
            if not rows:
                return 0

            recovered = 0
            for row in rows:
                eid = row["exam_id"]
                exam_pdf = row["exam_pdf"] or ""
                answer_pdf = row["answer_pdf"] or ""
                api_url = row["base_url"] or ""
                api_key = row["api_key"] or ""
                model = row["model"] or ""
                teacher_id = row["teacher_id"]
                op_type = row["operation_type"]

                # 检查是否有更新的任务覆盖了这个任务
                newer = db.execute(
                    "SELECT 1 FROM ai_operations WHERE exam_id=? AND operation_type=? "
                    "AND id > ? AND status NOT IN ('interrupted','failed') LIMIT 1",
                    (eid, op_type, row["id"])).fetchone()
                if newer:
                    # 有更新的任务，标记这个为失败
                    db.execute("UPDATE ai_operations SET status='failed', "
                               "error='已被更新的任务替代' WHERE id=?", (row["id"],))
                    db.commit()
                    continue

                # 检查 AI 配置是否可用
                if not api_key:
                    db.execute("UPDATE ai_operations SET status='failed', "
                               "error='服务重启后 AI 配置不可用，请手动重试' WHERE id=?", (row["id"],))
                    db.execute("UPDATE exams SET parse_status='failed', "
                               "parse_error='服务重启后 AI 配置不可用' WHERE id=?", (eid,))
                    db.commit()
                    continue

                # 解析元数据以获取 mode
                try:
                    metadata = json.loads(row["metadata_json"] or "{}")
                except (TypeError, ValueError):
                    metadata = {}
                mode = "combined" if not answer_pdf else "split"

                if op_type == "exam_scope":
                    # 重新提交 scope 任务
                    def make_runner(e, m, ep, ap, endpoint):
                        def runner(database, operation):
                            _exam_scope_runner(database, operation, e, m, ep, ap, ai_endpoint=endpoint)
                        return runner

                    operation, queue_err = _ai_task_queue.submit(
                        teacher_id, "exam_scope", model=model,
                        runner=make_runner(eid, mode, exam_pdf, answer_pdf, (api_url, api_key, model)),
                        course_id=row["course_id"],
                        resource_key=f"exam:{eid}",
                        dedup_key=f"exam_scope|{eid}")

                    if not queue_err:
                        db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, operation["id"]))
                        db.execute("UPDATE exams SET parse_status='queued' WHERE id=?", (eid,))
                        # 标记旧任务为已恢复
                        db.execute("UPDATE ai_operations SET status='failed', "
                                   "error='服务重启，已自动重新排队' WHERE id=?", (row["id"],))
                        db.commit()
                        recovered += 1
                        log.info("已恢复考试识别任务 exam=%s title=%s", eid, row["title"])
                    else:
                        db.execute("UPDATE ai_operations SET status='failed', "
                                   "error=? WHERE id=?", (f"恢复失败：{queue_err}", row["id"]))
                        db.commit()

                elif op_type == "exam_analysis":
                    # 重新提交分析任务
                    result = _queue_exam_analysis(eid)
                    if result.get("queued"):
                        db.execute("UPDATE ai_operations SET status='failed', "
                                   "error='服务重启，已自动重新排队' WHERE id=?", (row["id"],))
                        db.commit()
                        recovered += 1
                        log.info("已恢复考试分析任务 exam=%s title=%s", eid, row["title"])
                    else:
                        db.execute("UPDATE ai_operations SET status='failed', "
                                   "error=? WHERE id=?",
                                   (f"恢复失败：{result.get('error', '未知错误')}", row["id"]))
                        db.commit()

        finally:
            close_db()

    if recovered:
        log.info("已恢复 %s 个考试任务", recovered)
    return recovered


@_routes.route("/knowledge-graphs")
@role_required("teacher", "admin")
def knowledge_graphs():
    rows = get_db().execute("""
        SELECT g.*,
          (SELECT COUNT(*) FROM kg_materials m WHERE m.graph_id=g.id) AS n_materials,
          (SELECT COUNT(*) FROM kg_nodes n WHERE n.graph_id=g.id) AS n_nodes,
          (SELECT COUNT(*) FROM kg_edges e WHERE e.graph_id=g.id) AS n_edges
        FROM knowledge_graphs g ORDER BY g.subject, g.name""").fetchall()
    return render_template("knowledge_graphs.html", graphs=rows,
                           max_import_mb=cfg.get("MAX_RESTORE_MB"))


@_routes.route("/knowledge-graphs/create", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_create():
    subject = request.form.get("subject", "").strip()[:40]
    name = request.form.get("name", "").strip()[:80]
    if not subject or not name:
        flash("学科与图谱名称都不能为空")
        return redirect(url_for("knowledge_graphs"))
    db = get_db()
    cur = db.execute(
        "INSERT INTO knowledge_graphs(subject,name,description,grade_level,created_by)"
        " VALUES(?,?,?,?,?)",
        (subject, name, request.form.get("description", "").strip()[:300],
         request.form.get("grade_level", "").strip()[:40], g.user["id"]))
    db.commit()
    kg_log.info("新建知识图谱 user=%s#%s subject=%s name=%s",
             g.user["username"], g.user["id"], subject, name)
    flash(f"已创建知识图谱「{name}」，接下来上传教材、考纲或讲义来构建它")
    return redirect(url_for("knowledge_graph_detail", gid=cur.lastrowid))


@_routes.route("/knowledge-graphs/<oid:gid>/export")
@role_required("teacher", "admin")
def knowledge_graph_export(gid):
    """导出迁移包；scope=graph 时仅导出图谱结构，不含原始资料文件。"""
    if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True):
        graph = _kg_graph(gid, edit=True)
    else:
        graph = _kg_graph(gid, manage=True)
    scope = "graph" if request.args.get("scope") == "graph" else "full"
    os.makedirs(cfg.get("EXPORT_DIR"), exist_ok=True)
    fd, path = tempfile.mkstemp(prefix=f"kg_{gid}_", suffix=".zip", dir=cfg.get("EXPORT_DIR"))
    os.close(fd)
    try:
        kg_transfer.export_graph(get_db(), gid, _upload_dir(), path, scope=scope,
                                 archive_dir=cfg.get("ARCHIVE_DIR"))
    except Exception:  # noqa: BLE001 半截导出文件不能留在服务器
        kg_log.exception("知识图谱迁移包导出失败 user=%s#%s graph=%s scope=%s",
                         g.user["username"], g.user["id"], gid, scope)
        try:
            os.remove(path)
        except OSError:
            pass
        flash("知识图谱导出失败，请查看知识图谱日志")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    kg_log.info("导出知识图谱迁移包 user=%s#%s graph=%s scope=%s package=%s",
                g.user["username"], g.user["id"], gid, scope, os.path.basename(path))
    suffix = "_知识图谱.zip" if scope == "graph" else "_完整迁移包.zip"
    download = (f"{course_export.safe_component(graph['subject'], '知识图谱')}"
                f"{suffix}")
    response = send_file(path, as_attachment=True, download_name=download)
    response.call_on_close(lambda: os.remove(path) if os.path.exists(path) else None)
    return response


@_routes.route("/knowledge-graphs/import", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_import():
    """导入完整迁移包；始终新建图谱，不覆盖同名的既有图谱。"""
    name = request.form.get("name", "").strip()[:80]
    if not name:
        flash("请为新导入的知识图谱命名")
        return redirect(url_for("knowledge_graphs"))
    package = request.files.get("package")
    if not package or not package.filename:
        flash("请选择知识图谱迁移包")
        return redirect(url_for("knowledge_graphs"))
    if not package.filename.lower().endswith(".zip"):
        flash("迁移包必须是 ZIP 文件")
        return redirect(url_for("knowledge_graphs"))
    tmp = tempfile.NamedTemporaryFile(
        prefix=".kg_import_", suffix=".zip", dir=cfg.get("DATA_DIR"), delete=False)
    package_path = tmp.name
    try:
        size = 0
        with tmp:
            while True:
                chunk = package.stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > cfg.get("MAX_RESTORE_MB") * 1024 * 1024:
                    raise ValueError(f"迁移包超过 {cfg.get('MAX_RESTORE_MB')}MB 限制")
                tmp.write(chunk)
        result = kg_transfer.import_graph(
            get_db(), package_path, _upload_dir(), g.user["id"], name=name)
    except (ValueError, zipfile.BadZipFile) as e:
        kg_log.warning("知识图谱迁移包导入被拒绝 user=%s#%s file=%s error=%s",
                       g.user["username"], g.user["id"], package.filename, e)
        flash(f"知识图谱导入失败：{e}")
        return redirect(url_for("knowledge_graphs"))
    except Exception:  # noqa: BLE001 页面不暴露内部路径，详细信息留在 KG 日志
        kg_log.exception("知识图谱迁移包导入异常 user=%s#%s file=%s",
                         g.user["username"], g.user["id"], package.filename)
        flash("知识图谱导入失败，请检查迁移包或查看知识图谱日志")
        return redirect(url_for("knowledge_graphs"))
    finally:
        try:
            os.remove(package_path)
        except OSError:
            pass
    graph = _kg_graph(result["graph_id"])
    kg_log.info("导入知识图谱迁移包 user=%s#%s new_graph=%s file=%s",
                g.user["username"], g.user["id"], graph["id"], package.filename)
    flash(f"已导入知识图谱「{graph['name']}」，未自动调用 AI")
    return redirect(url_for("knowledge_graph_detail", gid=graph["id"]))


def _kg_status_view(status):
    """资料状态的展示文案与样式，页面首屏与轮询接口共用。"""
    if status == kg_utils.STATUS_DONE:
        return {"label": "已完成", "style": "done", "icon": "✓"}
    if status == kg_utils.STATUS_BUILDING:
        return {"label": "处理中", "style": "building", "icon": ""}
    if status == kg_utils.STATUS_FAILED:
        return {"label": "处理失败", "style": "failed", "icon": "✕"}
    return {"label": "待处理", "style": "pending", "icon": "○"}


def _kg_status_counts(materials):
    counts = {"done": 0, "building": 0, "pending": 0, "failed": 0}
    for item in materials:
        counts[_kg_status_view(item["status"])["style"]] += 1
    return counts


def _kg_duration_text(seconds):
    if seconds is None:
        return ""
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs} 秒" if secs else f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"


def _kg_material_view(db, item):
    """资料状态、本地时间、chunk 进度与基于实际块耗时的剩余时间粗估。"""
    view = dict(item)
    view.update(_kg_status_view(item["status"]))
    for key in ("created_at", "started_at", "finished_at"):
        view[key + "_local"] = _localtime(item[key])
    timing = db.execute(
        "SELECT ROUND((julianday(COALESCE(finished_at,CURRENT_TIMESTAMP))-"
        "julianday(started_at))*86400,1) AS elapsed FROM kg_materials "
        "WHERE id=? AND started_at IS NOT NULL", (item["id"],)).fetchone()
    view["elapsed_s"] = timing["elapsed"] if timing else None
    view["elapsed_text"] = _kg_duration_text(view["elapsed_s"])
    chunks = {kg_utils.CHUNK_PENDING: 0, kg_utils.CHUNK_RUNNING: 0,
              kg_utils.CHUNK_SUCCESS: 0, kg_utils.CHUNK_FAILED: 0}
    for row in db.execute("SELECT status,COUNT(*) AS n FROM kg_chunks "
                          "WHERE material_id=? GROUP BY status", (item["id"],)):
        chunks[row["status"]] = row["n"]
    view["chunks"] = {"total": sum(chunks.values()), "pending": chunks["pending"],
                      "running": chunks["running"], "success": chunks["success"],
                      "failed": chunks["failed"]}
    durations = sorted(row[0] for row in db.execute(
        "SELECT (julianday(finished_at)-julianday(started_at))*86400 FROM kg_chunks "
        "WHERE material_id=? AND status='success' "
        "AND started_at IS NOT NULL AND finished_at IS NOT NULL "
        "ORDER BY finished_at DESC,id DESC LIMIT 5", (item["id"],)))
    eta = None
    if durations and item["status"] in (kg_utils.STATUS_PENDING, kg_utils.STATUS_BUILDING):
        middle = len(durations) // 2
        typical = (durations[middle] if len(durations) % 2 else
                   (durations[middle - 1] + durations[middle]) / 2)
        eta = chunks[kg_utils.CHUNK_PENDING] * typical
        running = db.execute(
            "SELECT (julianday(CURRENT_TIMESTAMP)-julianday(started_at))*86400 AS elapsed "
            "FROM kg_chunks WHERE material_id=? AND status='running' "
            "ORDER BY chunk_no LIMIT 1", (item["id"],)).fetchone()
        if running:
            eta += max(0, typical - (running["elapsed"] or 0))
    view["eta_s"] = max(0, round(eta)) if eta is not None else None
    view["eta_text"] = _kg_duration_text(view["eta_s"])
    return view


def _kg_material_requests(db, material_id):
    """展开单份资料时返回逐次请求，包含重启前的历史操作与 HTTP 重试。"""
    rows = db.execute("""
        SELECT e.id,e.operation_id,e.attempt,e.status,e.latency_ms,e.total_tokens,
          e.prompt_tokens,e.completion_tokens,e.finish_reason,e.error,e.created_at,
          c.chunk_no
        FROM ai_usage_events e
        JOIN ai_operations o ON o.id=e.operation_id
        LEFT JOIN kg_chunks c ON c.id=e.chunk_id
        WHERE o.material_id=? ORDER BY e.id""", (material_id,)).fetchall()
    result = []
    for row in rows:
        elapsed = row["latency_ms"] / 1000 if row["latency_ms"] is not None else None
        if elapsed is None and row["status"] == "running":
            elapsed = db.execute(
                "SELECT (julianday(CURRENT_TIMESTAMP)-julianday(?))*86400",
                (row["created_at"],)).fetchone()[0]
        result.append({
            "id": row["id"], "operation_id": row["operation_id"],
            "chunk_no": row["chunk_no"] + 1 if row["chunk_no"] is not None else None,
            "attempt": row["attempt"], "status": row["status"],
            "status_label": {"running": "进行中", "success": "成功"}.get(
                row["status"], "失败"),
            "started_at": _localtime(row["created_at"]),
            "elapsed_s": round(elapsed, 1) if elapsed is not None else None,
            "elapsed_text": _kg_duration_text(elapsed),
            "prompt_tokens": row["prompt_tokens"], "completion_tokens": row["completion_tokens"],
            "total_tokens": row["total_tokens"], "finish_reason": row["finish_reason"] or "",
            "error": row["error"] or "",
        })
    return result


def _kg_audit_view(row):
    """把一条体检记录转成模板可直接渲染的结构。"""
    try:
        items = json.loads(row["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    try:
        rejected = json.loads(row["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    for item in items:
        item["action_label"] = kg_utils.AUDIT_ACTION_LABEL.get(
            item.get("action"), item.get("action") or "")
    return {
        "id": row["id"], "status": row["status"],
        "model": row["model"] or "", "error": row["error"] or "",
        "created_at": _localtime(row["created_at"]),
        "applied_at": _localtime(row["applied_at"]) if row["applied_at"] else "",
        "items": items, "rejected": rejected,
        "has_snapshot": bool(row["snapshot"]),
    }


def _kg_dedup_view(row):
    """把一条智能去重记录转成模板可直接渲染的簇结构。"""
    try:
        groups = json.loads(row["groups"] or "[]")
    except (TypeError, ValueError):
        groups = []
    try:
        rejected = json.loads(row["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    try:
        progress = json.loads(row["progress"] or "{}")
    except (TypeError, ValueError):
        progress = {}
    if not isinstance(progress, dict):
        progress = {}
    for group in groups:
        group["action_label"] = kg_dedup_utils.DEDUP_ACTION_LABEL.get(
            group.get("action"), group.get("action") or "")
    # 待处理簇默认按 AI 置信度降序排列，便于优先核对把握更高的合并建议。
    groups.sort(key=lambda g: g.get("confidence") or 0, reverse=True)
    status = row["status"]
    return {
        "id": row["id"], "status": status,
        "model": row["model"] or "", "error": row["error"] or "",
        "created_at": _localtime(row["created_at"]),
        "applied_at": _localtime(row["applied_at"]) if row["applied_at"] else "",
        "groups": groups, "rejected": rejected,
        "has_snapshot": bool(row["snapshot"]),
        "operation_id": row["operation_id"] or 0,
        "progress": progress,
        "resumable": kg_dedup_utils.run_is_resumable(status, progress),
    }


def _kg_relevance_view(row):
    """把一条无关性分析记录转成模板可直接渲染的结构。"""
    try:
        items = json.loads(row["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    try:
        rejected = json.loads(row["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    try:
        progress = json.loads(row["progress"] or "{}")
    except (TypeError, ValueError):
        progress = {}
    if not isinstance(progress, dict):
        progress = {}
    if not isinstance(items, list):
        items = []
    # 待处理项默认按 AI 置信度降序排列，便于优先核对把握更高的摘除建议。
    items.sort(key=lambda it: it.get("confidence") or 0, reverse=True)
    status = row["status"]
    return {
        "id": row["id"], "status": status,
        "model": row["model"] or "", "error": row["error"] or "",
        "created_at": _localtime(row["created_at"]),
        "applied_at": _localtime(row["applied_at"]) if row["applied_at"] else "",
        "items": items, "rejected": rejected if isinstance(rejected, list) else [],
        "has_snapshot": bool(row["snapshot"]),
        "operation_id": row["operation_id"] or 0,
        "progress": progress,
        "resumable": kg_relevance_utils.run_is_resumable(status, progress),
    }


def _kg_cycle_view(row):
    """把一条成环修复记录转成模板可直接渲染的结构。"""
    try:
        items = json.loads(row["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    try:
        rejected = json.loads(row["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    if not isinstance(items, list):
        items = []
    # 待处理建议默认按 AI 置信度降序，优先核对把握更高的修复。
    items.sort(key=lambda it: it.get("confidence") or 0, reverse=True)
    return {
        "id": row["id"], "status": row["status"],
        "model": row["model"] or "", "error": row["error"] or "",
        "created_at": _localtime(row["created_at"]),
        "applied_at": _localtime(row["applied_at"]) if row["applied_at"] else "",
        "items": items, "rejected": rejected if isinstance(rejected, list) else [],
        "has_snapshot": bool(row["snapshot"]),
        "operation_id": row["operation_id"] or 0,
    }


def _kg_category_map_view(row):
    """把一条分类重构记录转成模板可直接渲染的结构。"""
    try:
        items = json.loads(row["mappings"] or "[]")
    except (TypeError, ValueError):
        items = []
    try:
        rejected = json.loads(row["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    return {
        "id": row["id"], "status": row["status"],
        "model": row["model"] or "", "error": row["error"] or "",
        "created_at": _localtime(row["created_at"]),
        "applied_at": _localtime(row["applied_at"]) if row["applied_at"] else "",
        "items": items, "rejected": rejected,
        "has_snapshot": bool(row["snapshot"]),
        "count": sum(int(item.get("count") or 0) for item in items),
    }


@_routes.route("/knowledge-graphs/<oid:gid>")
@role_required("teacher", "admin")
def knowledge_graph_detail(gid):
    graph = _kg_graph(gid)
    db = get_db()
    rows = db.execute("SELECT * FROM kg_materials WHERE graph_id=? "
                      "ORDER BY id DESC", (gid,)).fetchall()
    materials = []
    for row in rows:
        view = _kg_material_view(db, row)
        # 资料可能已归档（源文件移出 uploads）；标记文件是否仍在磁盘上，
        # 供模板对「已归档但文件未随备份恢复」做优雅降级。
        view["file_exists"] = os.path.exists(kg_archive.material_file_path(
            view, archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir()))
        materials.append(view)
    building = any(m["status"] in (kg_utils.STATUS_PENDING, kg_utils.STATUS_BUILDING)
                   for m in materials)
    audits = [_kg_audit_view(row) for row in db.execute(
        "SELECT * FROM kg_audits WHERE graph_id=? ORDER BY id DESC LIMIT 3",
        (gid,)).fetchall()]
    cat_maps = [_kg_category_map_view(row) for row in db.execute(
        "SELECT * FROM kg_category_maps WHERE graph_id=? ORDER BY id DESC LIMIT 10",
        (gid,)).fetchall()]
    graph_audit_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE operation_type='kg_audit' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (f"knowledge_graph:{gid}",)).fetchone()
    graph_category_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE operation_type='kg_category' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (f"knowledge_graph:{gid}",)).fetchone()
    dedups = [_kg_dedup_view(row) for row in db.execute(
        "SELECT * FROM kg_dedup_runs WHERE graph_id=? ORDER BY id DESC LIMIT 3",
        (gid,)).fetchall()]
    graph_dedup_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE operation_type='kg_dedup' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (f"knowledge_graph:{gid}",)).fetchone()
    relevances = [_kg_relevance_view(row) for row in db.execute(
        "SELECT * FROM kg_relevance_runs WHERE graph_id=? ORDER BY id DESC LIMIT 3",
        (gid,)).fetchall()]
    graph_relevance_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE operation_type='kg_relevance' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (f"knowledge_graph:{gid}",)).fetchone()
    cycle_runs = [_kg_cycle_view(row) for row in db.execute(
        "SELECT * FROM kg_cycle_runs WHERE graph_id=? ORDER BY id DESC LIMIT 3",
        (gid,)).fetchall()]
    graph_cycle_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE operation_type='kg_cycle' "
        "AND resource_key=? ORDER BY id DESC LIMIT 1", (f"knowledge_graph:{gid}",)).fetchone()
    role = _kg_role(graph)
    governance_busy = _kg_running_task(db, gid)
    members = db.execute(
        "SELECT m.user_id, m.role, u.username, u.display_name FROM kg_members m"
        " JOIN users u ON u.id=m.user_id WHERE m.graph_id=? ORDER BY m.role, u.display_name",
        (gid,)).fetchall()
    member_ids = {row["user_id"] for row in members}
    teacher_candidates = [row for row in db.execute(
        "SELECT id, username, display_name FROM users WHERE role='teacher'"
        " AND active=1 AND id<>? ORDER BY display_name",
        (graph["created_by"],)) if row["id"] not in member_ids]
    # 获取关联此图谱的课程列表（用于热力图筛选）
    linked_courses = db.execute(
        "SELECT c.id, c.name FROM courses c "
        "JOIN course_knowledge_graphs ckg ON ckg.course_id = c.id "
        "WHERE ckg.graph_id = ? ORDER BY c.name", (gid,)).fetchall()
    return render_template(
        "knowledge_graph.html", graph=graph, materials=materials,
        counts=kg_utils.graph_counts(db, gid),
        status_counts=_kg_status_counts(materials),
        nodes=kg_utils.list_nodes(db, gid), edges=kg_utils.list_edges(db, gid),
        building=building, relation_label=kg_utils.RELATION_LABEL,
        layered=kg_utils.layered_graph(db, gid),
        cycles=kg_utils.prerequisite_cycles(db, gid),
        audits=audits,
        cat_maps=cat_maps,
        graph_audit_operation=graph_audit_operation,
        graph_category_operation=graph_category_operation,
        dedups=dedups,
        graph_dedup_operation=graph_dedup_operation,
        dedup_batch=kg_dedup_utils.DEDUP_APPLY_BATCH,
        relevances=relevances,
        graph_relevance_operation=graph_relevance_operation,
        cycle_runs=cycle_runs,
        graph_cycle_operation=graph_cycle_operation,
        governance_busy=governance_busy,
        archived_count=sum(1 for m in materials if m.get("archived_at")),
        archived_savings=kg_archive.archive_savings(materials),
        metrics=_kg_metrics(db, gid),
        members=members, teacher_candidates=teacher_candidates,
        linked_courses=linked_courses,
        role=role, role_label=KG_ROLE_LABEL.get(role, "只读"),
        role_labels=KG_ROLE_LABEL,
        max_upload_mb=cfg.get("KG_MAX_UPLOAD_MB"),
        can_edit=role in ("manage", "edit"),
        can_manage=role == "manage",
        can_edit_graph_info=(role == "manage" or cfg.get(
            "TEMPORARY_GLOBAL_TEACHER_ACCESS", True)),
        can_export_graph=(role == "manage" or cfg.get(
            "TEMPORARY_GLOBAL_TEACHER_ACCESS", True)))


@_routes.route("/knowledge-graphs/<oid:gid>/graph.json")
@role_required("teacher", "admin")
def knowledge_graph_graph_data(gid):
    """知识星系数据：一次性下发全量节点、关系、分类与连接度。"""
    _kg_graph(gid)
    payload = kg_utils.graph_payload(get_db(), gid)
    for node in payload["nodes"]:
        node["url"] = url_for("knowledge_graph_concept", gid=gid, nid=node["id"])
    return jsonify(payload)


@_routes.route("/knowledge-graphs/<oid:gid>/heatmap.json")
@role_required("teacher", "admin")
def knowledge_graph_heatmap_data(gid):
    """热力图数据：返回每个节点在指定课程下的掌握度（错误率、答题数、涉及作业）。"""
    graph = _kg_graph(gid)
    db = get_db()
    course_id = request.args.get("course_id", type=int)

    # 获取图谱基础信息
    total_nodes = db.execute(
        "SELECT COUNT(*) FROM kg_nodes WHERE graph_id=?", (gid,)).fetchone()[0]

    if not course_id:
        return jsonify({
            "nodes": {},
            "course_name": "",
            "stats": {"covered_nodes": 0, "total_nodes": total_nodes}
        })

    # 当前全局模式允许任意教师；关闭开关后仍须独立检查课程访问权。
    own_course(course_id)
    # 验证课程与图谱关联
    linked = db.execute(
        "SELECT 1 FROM course_knowledge_graphs WHERE course_id=? AND graph_id=?",
        (course_id, gid)).fetchone()
    if not linked:
        return jsonify({
            "nodes": {},
            "course_name": "",
            "stats": {"covered_nodes": 0, "total_nodes": total_nodes},
            "error": "该课程未关联此知识图谱"
        })

    course = db.execute("SELECT name FROM courses WHERE id=?", (course_id,)).fetchone()
    course_name = course["name"] if course else ""

    # 获取所有图谱节点
    nodes = db.execute(
        "SELECT id, name, normalized FROM kg_nodes WHERE graph_id=?", (gid,)).fetchall()
    node_by_normalized = {row["normalized"]: row["id"] for row in nodes}
    node_by_name = {row["name"]: row["id"] for row in nodes}

    # 查询该课程下所有已批改的题目及其标签
    # 通过 question_tags 关联到 kg_nodes（通过标签名匹配节点名或 normalized）
    rows = db.execute("""
        SELECT qt.tag, q.verdict, l.title AS lecture_title
        FROM question_tags qt
        JOIN lectures l ON l.id = qt.lecture_id
        JOIN submissions s ON s.lecture_id = l.id
        JOIN questions q ON q.submission_id = s.id AND q.no = qt.question_no
        WHERE l.course_id = ?
          AND q.verdict IN ('对', '半对', '错')
          AND s.report_published = 1
    """, (course_id,)).fetchall()

    # 聚合每个节点的统计数据
    node_stats = {}  # node_id -> {right, partial, wrong, lectures}
    for row in rows:
        tag = (row["tag"] or "").strip()
        if not tag:
            continue

        # 尝试匹配节点：先按 normalized，再按 name
        tag_normalized = kg_text.normalize_concept(tag)
        node_id = node_by_normalized.get(tag_normalized) or node_by_name.get(tag)
        if not node_id:
            continue

        if node_id not in node_stats:
            node_stats[node_id] = {"right": 0, "partial": 0, "wrong": 0, "lectures": set()}

        verdict = row["verdict"]
        if verdict == "对":
            node_stats[node_id]["right"] += 1
        elif verdict == "半对":
            node_stats[node_id]["partial"] += 1
        elif verdict == "错":
            node_stats[node_id]["wrong"] += 1

        node_stats[node_id]["lectures"].add(row["lecture_title"])

    # 计算每个节点的错误率并格式化输出
    result_nodes = {}
    for node_id, stats in node_stats.items():
        total = stats["right"] + stats["partial"] + stats["wrong"]
        if total == 0:
            continue
        # 错误率：错 + 半对*0.5 / 总数
        error_rate = (stats["wrong"] + stats["partial"] * 0.5) / total
        result_nodes[str(node_id)] = {
            "error_rate": round(error_rate, 3),
            "total_questions": total,
            "right": stats["right"],
            "partial": stats["partial"],
            "wrong": stats["wrong"],
            "lectures": sorted(stats["lectures"])
        }

    return jsonify({
        "nodes": result_nodes,
        "course_name": course_name,
        "stats": {
            "covered_nodes": len(result_nodes),
            "total_nodes": total_nodes
        }
    })


@_routes.route("/knowledge-graphs/<oid:gid>/neighbors.json")
@role_required("teacher", "admin")
def knowledge_graph_neighbors_data(gid):
    """知识点详情：复用 concept_neighbors 并补齐可跳转链接。"""
    _kg_graph(gid)
    node_id = request.args.get("node_id", type=int)
    if not node_id:
        abort(400)
    detail = kg_utils.concept_neighbors(get_db(), gid, node_id)
    if detail is None:
        abort(404)
    node = detail["node"]

    def with_url(items):
        return [dict(item, url=url_for("knowledge_graph_concept", gid=gid,
                                       nid=item["id"])) for item in items]

    return jsonify({
        "node": {
            "id": node["id"], "name": node["name"],
            "category": node["category"] or "未分类",
            "definition": node["definition"] or "",
            "confidence": node["confidence"] or 0,
            "url": url_for("knowledge_graph_concept", gid=gid, nid=node["id"]),
        },
        "prerequisites": with_url(detail["prerequisites"]),
        "dependents": with_url(detail["dependents"]),
        "others": with_url(detail["others"]),
    })


@_routes.route("/knowledge-graphs/<oid:gid>/scope.json")
@role_required("teacher", "admin")
def knowledge_graph_scope_data(gid):
    """当前下钻层级的节点与关联边，用于让下方概念/关系表跟随星图联动。"""
    graph = _kg_graph(gid)
    db = get_db()
    ids = []
    for part in (request.args.get("ids") or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in ids:
            ids.append(int(part))
    ids = ids[:200]
    if not ids:
        return jsonify({"nodes": [], "edges": [], "can_edit": False,
                        "csrf": "", "node_total": 0, "edge_total": 0})
    marks = ",".join("?" * len(ids))
    rows = db.execute(
        f"SELECT * FROM kg_nodes WHERE graph_id=? AND id IN ({marks})",
        (gid, *ids)).fetchall()
    order = {node_id: index for index, node_id in enumerate(ids)}
    rows = sorted(rows, key=lambda row: order.get(row["id"], len(ids)))
    node_payload = []
    for row in rows:
        try:
            aliases = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            aliases = []
        node_payload.append({
            "name": row["name"],
            "url": url_for("knowledge_graph_concept", gid=gid, nid=row["id"]),
            "category": row["category"] or "",
            "definition": row["definition"] or "",
            "aliases": "、".join(str(alias) for alias in aliases),
            "confidence": round((row["confidence"] or 0) * 100),
        })
    edge_rows = db.execute(
        f"SELECT e.*, s.name AS src_name, d.name AS dst_name FROM kg_edges e"
        f" JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id"
        f" WHERE e.graph_id=? AND e.src_id IN ({marks}) AND e.dst_id IN ({marks})"
        f" ORDER BY e.confidence DESC, e.id LIMIT 400",
        (gid, *ids, *ids)).fetchall()
    edge_total = db.execute(
        f"SELECT COUNT(*) FROM kg_edges WHERE graph_id=? AND src_id IN ({marks})"
        f" AND dst_id IN ({marks})", (gid, *ids, *ids)).fetchone()[0]
    can_edit = _kg_role(graph) in ("manage", "edit")
    edge_payload = [{
        "relation": row["relation"],
        "relation_label": kg_utils.RELATION_LABEL.get(row["relation"], row["relation"]),
        "src_name": row["src_name"], "dst_name": row["dst_name"],
        "evidence": row["evidence"] or "",
        "confidence": round((row["confidence"] or 0) * 100),
        "reverse_url": url_for("knowledge_graph_edge_reverse", gid=gid,
                               eid=row["id"]) if row["relation"] == "prerequisite" else "",
        "delete_url": url_for("knowledge_graph_edge_delete", gid=gid, eid=row["id"]),
    } for row in edge_rows]
    return jsonify({
        "nodes": node_payload, "edges": edge_payload, "can_edit": can_edit,
        "csrf": csrf_token(),
        "node_total": len(node_payload), "edge_total": edge_total,
    })


@_routes.route("/knowledge-graphs/<oid:gid>/concepts/<oid:nid>")
@role_required("teacher", "admin")
def knowledge_graph_concept(gid, nid):
    """单个概念的上下游邻域，服务讲评时的根因追问。"""
    graph = _kg_graph(gid)
    db = get_db()
    detail = kg_utils.concept_neighbors(db, gid, nid)
    if not detail:
        abort(404)
    return render_template(
        "knowledge_graph_concept.html", graph=graph, detail=detail,
        relation_label=kg_utils.RELATION_LABEL)


@_routes.route("/knowledge-graphs/<oid:gid>/status.json")
@role_required("teacher", "admin")
def knowledge_graph_status(gid):
    """供页面轮询，避免建图期间整页刷新打断正在选择的新资料。"""
    _kg_graph(gid)
    db = get_db()
    rows = db.execute("SELECT * FROM kg_materials WHERE graph_id=? "
                      "ORDER BY id DESC", (gid,)).fetchall()
    materials = [_kg_material_view(db, row) for row in rows]
    payload = {
        "counts": kg_utils.graph_counts(db, gid),
        "status_counts": _kg_status_counts(materials),
        "building": any(v["style"] in ("pending", "building") for v in materials),
        "materials": [{
            "id": item["id"], "label": item["label"], "style": item["style"],
            "icon": item["icon"], "error": item["error"] or "",
            "page_count": item["page_count"] or 0, "char_count": item["char_count"] or 0,
            "created_at_local": item["created_at_local"],
            "started_at_local": item["started_at_local"],
            "finished_at_local": item["finished_at_local"],
            "elapsed_text": item["elapsed_text"], "chunks": item["chunks"],
            "eta_s": item["eta_s"], "eta_text": item["eta_text"],
        } for item in materials],
    }
    material_id = request.args.get("material_id", type=int)
    if material_id is not None:
        if not any(item["id"] == material_id for item in materials):
            abort(404)
        payload["request_material_id"] = material_id
        payload["requests"] = _kg_material_requests(db, material_id)
    return jsonify(payload)


@_routes.route("/knowledge-graphs/<oid:gid>/materials", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_upload(gid):
    _kg_graph(gid, edit=True)
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        flash("请选择要上传的资料文件")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db = get_db()
    abs_dir = os.path.join(_upload_dir(), "kg", str(gid))
    os.makedirs(abs_dir, exist_ok=True)
    queued = 0
    for item in files:
        filename = item.filename
        ext = os.path.splitext(filename)[1].lower()
        if ext not in kg_text.KG_EXTENSIONS:
            flash(f"「{filename}」格式不支持，只接受 PDF / Word / Markdown / TXT")
            continue
        stored = f"{now_beijing():%Y%m%d%H%M%S}_{secrets.token_hex(4)}{ext}"
        abs_path = os.path.join(abs_dir, stored)
        digest = hashlib.sha256()
        size = 0
        too_big = False
        with open(abs_path, "wb") as fh:
            while True:
                chunk = item.stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > cfg.get("KG_MAX_UPLOAD_MB") * 1024 * 1024:
                    too_big = True
                    break
                digest.update(chunk)
                fh.write(chunk)
        if too_big:
            os.remove(abs_path)
            flash(f"「{filename}」超过 {cfg.get('KG_MAX_UPLOAD_MB')}MB，已跳过")
            continue
        sha = digest.hexdigest()
        duplicate = db.execute(
            "SELECT id FROM kg_materials WHERE graph_id=? AND sha256=?",
            (gid, sha)).fetchone()
        if duplicate:
            os.remove(abs_path)
            flash(f"「{filename}」与已上传资料内容相同，未重复导入")
            continue
        cur = db.execute(
            "INSERT INTO kg_materials(graph_id,filename,stored_name,mime,size,sha256,"
            "status,uploaded_by) VALUES(?,?,?,?,?,?,?,?)",
            (gid, filename[:200], f"kg/{gid}/{stored}", item.mimetype or "",
             size, sha, kg_utils.STATUS_PENDING, g.user["id"]))
        db.commit()
        material = db.execute("SELECT * FROM kg_materials WHERE id=?",
                              (cur.lastrowid,)).fetchone()
        chunks, _truncated = kg_utils.extract_material(db, material, abs_path)
        if not chunks:
            failed = db.execute("SELECT error FROM kg_materials WHERE id=?",
                                (material["id"],)).fetchone()
            flash(f"「{filename}」解析失败：{failed['error'] if failed else '未知原因'}")
            continue
        _kg_start_build(gid, material["id"], g.user["id"])
        queued += 1
        kg_log.info("上传知识图谱资料 user=%s#%s graph=%s material=%s file=%s size=%s chunks=%s",
                    g.user["username"], g.user["id"], gid, material["id"], filename, size, chunks)
        flash(f"「{filename}」已解析 {chunks} 个文本块，已加入建图队列")
    if queued > 1:
        flash(f"共 {queued} 份资料已排队，将逐个建图，可在下方查看每份状态")
    if queued:
        db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (gid,))
        db.commit()
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/materials/<oid:mid>/retry", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_material_retry(mid):
    """复用成功文本块的抽取结果，只把未完成块重新加入建图队列。"""
    db = get_db()
    material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
    if not material:
        abort(404)
    _kg_graph(material["graph_id"], edit=True)
    if material["status"] != kg_utils.STATUS_FAILED:
        flash("只有处理失败的资料可以重试")
        return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))
    db.execute("UPDATE kg_materials SET status=?,error='',finished_at=NULL WHERE id=?",
               (kg_utils.STATUS_PENDING, mid))
    db.execute("UPDATE kg_chunks SET status=?,error='',started_at=NULL,finished_at=NULL "
               "WHERE material_id=? AND status IN (?,?)",
               (kg_utils.CHUNK_PENDING, mid, kg_utils.CHUNK_RUNNING, kg_utils.CHUNK_FAILED))
    db.commit()
    queued = _kg_start_build(material["graph_id"], mid, g.user["id"])
    kg_log.info("重试知识图谱资料建图 user=%s#%s graph=%s material=%s queued=%s",
                g.user["username"], g.user["id"], material["graph_id"], mid, queued)
    flash("已加入重试队列，将复用已成功的文本块" if queued else "该资料已在建图队列中")
    return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))


@_routes.route("/knowledge-graphs/materials/<oid:mid>/delete", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_material_delete(mid):
    db = get_db()
    material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
    if not material:
        abort(404)
    _kg_graph(material["graph_id"], edit=True)
    try:
        # 资料可能已归档，源文件在 archives/ 下；按当前实际路径删除，避免归档文件残留。
        os.remove(kg_archive.material_file_path(
            material, archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir()))
    except OSError:
        pass
    kg_utils.delete_material(db, material)
    kg_log.info("删除知识图谱资料 user=%s#%s graph=%s material=%s file=%s",
                g.user["username"], g.user["id"], material["graph_id"], mid,
                material["filename"])
    flash(f"已删除资料「{material['filename']}」及其独有节点")
    return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))


@_routes.route("/knowledge-graphs/materials/<oid:mid>/archive", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_material_archive(mid):
    """单条归档：把源文件移出 uploads，仅保留图谱与抽取历史。"""
    db = get_db()
    material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
    if not material:
        abort(404)
    _kg_graph(material["graph_id"], edit=True)
    ok, err = kg_archive.archive_material(
        db, material, archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir())
    if ok:
        kg_log.info("归档知识图谱资料 user=%s#%s graph=%s material=%s",
                    g.user["username"], g.user["id"], material["graph_id"], mid)
        flash(f"已归档资料「{material['filename']}」，源文件已移出备份目录，可随时还原")
    else:
        flash(err)
    return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))


@_routes.route("/knowledge-graphs/materials/<oid:mid>/restore", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_material_restore(mid):
    """单条还原：把归档文件移回 uploads。"""
    db = get_db()
    material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
    if not material:
        abort(404)
    _kg_graph(material["graph_id"], edit=True)
    ok, err = kg_archive.restore_material_archive(
        db, material, archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir())
    if ok:
        kg_log.info("还原知识图谱归档资料 user=%s#%s graph=%s material=%s",
                    g.user["username"], g.user["id"], material["graph_id"], mid)
        flash(f"已还原资料「{material['filename']}」的源文件")
    else:
        flash(err)
    return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))


def _bulk_material_ids():
    ids = request.form.getlist("material_ids")
    if not ids:
        ids = [p for p in str(request.form.get("material_ids", "")).split(",") if p.strip()]
    return ids


@_routes.route("/knowledge-graphs/<oid:gid>/materials/bulk-archive", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_materials_bulk_archive(gid):
    _kg_graph(gid, edit=True)
    success, failures = kg_archive.bulk_archive_materials(
        get_db(), gid, _bulk_material_ids(),
        archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir())
    if failures:
        flash("；".join(failures))
    if success:
        flash(f"已归档 {success} 份资料，源文件已移出备份目录，可随时还原")
    elif not failures:
        flash("未选择任何资料")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/materials/bulk-restore", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_materials_bulk_restore(gid):
    _kg_graph(gid, edit=True)
    success, failures = kg_archive.bulk_archive_materials(
        get_db(), gid, _bulk_material_ids(), restore=True,
        archive_root=cfg.get("ARCHIVE_DIR"), upload_root=_upload_dir())
    if failures:
        flash("；".join(failures))
    if success:
        flash(f"已还原 {success} 份资料的源文件")
    elif not failures:
        flash("未选择任何资料")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/edit", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_edit(gid):
    """修改图谱名称与说明；学科与资料范围保持不变。"""
    if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True):
        _kg_graph(gid, edit=True)
    else:
        _kg_graph(gid, manage=True)
    name = request.form.get("name", "").strip()[:80]
    if not name:
        flash("图谱名称不能为空")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    description = request.form.get("description", "").strip()[:300]
    db = get_db()
    db.execute("UPDATE knowledge_graphs SET name=?, description=?,"
               " updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (name, description, gid))
    db.commit()
    kg_log.info("编辑知识图谱 user=%s#%s id=%s name=%s",
             g.user["username"], g.user["id"], gid, name)
    flash("已更新图谱信息")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/edges/<oid:eid>/delete", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_edge_delete(gid, eid):
    _kg_graph(gid, edit=True)
    db = get_db()
    edge = db.execute(
        "SELECT e.*, s.name AS src_name, d.name AS dst_name FROM kg_edges e "
        "JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id "
        "WHERE e.id=? AND e.graph_id=?", (eid, gid)).fetchone()
    if not edge:
        abort(404)
    db.execute("DELETE FROM kg_edges WHERE id=?", (eid,))
    db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (gid,))
    db.commit()
    kg_log.info("删除知识图谱关系 user=%s#%s graph=%s edge=%s",
             g.user["username"], g.user["id"], gid, eid)
    flash(f"已删除关系「{edge['src_name']} → {edge['dst_name']}」")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/edges/<oid:eid>/reverse", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_edge_reverse(gid, eid):
    """反向前置关系；先排除原边判断是否会制造新环，有重复边时直接去重。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    edge = db.execute(
        "SELECT e.*, s.name AS src_name, d.name AS dst_name FROM kg_edges e "
        "JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id "
        "WHERE e.id=? AND e.graph_id=?", (eid, gid)).fetchone()
    if not edge:
        abort(404)
    if edge["relation"] != "prerequisite":
        flash("只有前置关系可以反向")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    mirror = db.execute(
        "SELECT id FROM kg_edges WHERE graph_id=? AND src_id=? AND dst_id=? "
        "AND relation='prerequisite' AND id<>?",
        (gid, edge["dst_id"], edge["src_id"], eid)).fetchone()
    if not mirror and kg_utils.prerequisite_reachable(
            db, gid, edge["src_id"], edge["dst_id"], exclude_edge_id=eid):
        flash("反向会与现有前置关系形成环，已取消")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    kg_utils.reverse_edge(db, gid, eid)
    db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (gid,))
    db.commit()
    kg_log.info("反向知识图谱关系 user=%s#%s graph=%s edge=%s mirror=%s",
             g.user["username"], g.user["id"], gid, eid, bool(mirror))
    if mirror:
        flash(f"反向边已存在，已合并去重为「{edge['dst_name']} → {edge['src_name']}」")
    else:
        flash(f"已反转为「{edge['dst_name']} → {edge['src_name']}」")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/audit", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_audit_run(gid):
    """让模型给出结构化治理建议：异步执行，结果保存在 kg_audits。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        db.execute(
            "INSERT INTO kg_audits(graph_id,status,model,error,created_by)"
            " VALUES(?,?,?,?,?)",
            (gid, kg_utils.AUDIT_FAILED, "", err, g.user["id"]))
        db.commit()
        flash(f"图谱体检未执行：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_kg_audit")
    created_by = g.user["id"]

    def runner(database, operation):
        try:
            suggestions, rejected, run_err = kg_utils.analyze_graph(
                database, gid, api_url, api_key, model,
                usage_hook=operation["usage_hook"], max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            run_err = str(e)
            kg_log.exception("知识图谱体检失败 graph=%s", gid)
            suggestions, rejected = [], []
        if run_err:
            status = kg_utils.AUDIT_FAILED
        elif suggestions:
            status = kg_utils.AUDIT_PENDING
        elif rejected:
            status = kg_utils.AUDIT_CLEAN
        else:
            status = kg_utils.AUDIT_CLEAN
        database.execute(
            "INSERT INTO kg_audits(graph_id,status,model,error,suggestions,"
            "rejected,operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
            (gid, status, model, (run_err or "")[:500],
             json.dumps(suggestions, ensure_ascii=False),
             json.dumps(rejected, ensure_ascii=False), operation["id"],
             created_by))
        database.commit()
        kg_log.info("知识图谱体检 user=#%s graph=%s status=%s 建议=%s 拦截=%s",
                    created_by, gid, status, len(suggestions), len(rejected))
        _finish_ai_operation(operation, "failed" if run_err else "success", run_err)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "kg_audit", model=model, runner=runner,
        resource_key=f"knowledge_graph:{gid}",
        dedup_key=f"kg_audit|{gid}")
    if queue_err:
        flash(queue_err)
    else:
        flash("图谱体检已加入后台队列，可离开当前页面。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _kg_audit(gid, aid):
    row = get_db().execute("SELECT * FROM kg_audits WHERE id=? AND graph_id=?",
                           (aid, gid)).fetchone()
    if not row:
        abort(404)
    return row


@_routes.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/apply", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_audit_apply(gid, aid):
    _kg_graph(gid, edit=True)
    db = get_db()
    audit = _kg_audit(gid, aid)
    if audit["status"] != kg_utils.AUDIT_PENDING:
        flash("该体检结果已处理，不能重复应用")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        items = json.loads(audit["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    if not items:
        flash("没有可应用的建议")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    snapshot = kg_utils.apply_audit(db, gid, items, commit=False)
    db.execute("UPDATE kg_audits SET status=?, snapshot=?, applied_at=CURRENT_TIMESTAMP"
               " WHERE id=?",
               (kg_utils.AUDIT_APPLIED,
                json.dumps(snapshot, ensure_ascii=False), aid))
    db.commit()
    kg_log.info("应用知识图谱体检 user=%s#%s graph=%s audit=%s 建议=%s",
             g.user["username"], g.user["id"], gid, aid, len(items))
    flash(f"已应用 {len(items)} 条体检建议；后续没有建图或编辑时可回滚。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/rollback", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_audit_rollback(gid, aid):
    _kg_graph(gid, edit=True)
    db = get_db()
    audit = _kg_audit(gid, aid)
    if audit["status"] != kg_utils.AUDIT_APPLIED or not audit["snapshot"]:
        flash("这条体检结果没有可回滚的快照")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    later = db.execute(
        "SELECT id FROM kg_audits WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (gid, aid, kg_utils.AUDIT_APPLIED)).fetchone()
    if later:
        flash("之后已有新的体检结果被应用，请先回滚最新的那条")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        snapshot = json.loads(audit["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        kg_utils.restore_snapshot(db, gid, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        flash(str(exc))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_audits SET status=? WHERE id=?",
               (kg_utils.AUDIT_ROLLED_BACK, aid))
    db.commit()
    kg_log.info("回滚知识图谱体检 user=%s#%s graph=%s audit=%s",
             g.user["username"], g.user["id"], gid, aid)
    flash("已回滚到体检应用前的图谱状态")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/discard", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_audit_discard(gid, aid):
    _kg_graph(gid, edit=True)
    db = get_db()
    audit = _kg_audit(gid, aid)
    if audit["status"] != kg_utils.AUDIT_PENDING:
        flash("该体检结果已处理")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_audits SET status=? WHERE id=?",
               (kg_utils.AUDIT_DISCARDED, aid))
    db.commit()
    kg_log.info("忽略知识图谱体检 user=%s#%s graph=%s audit=%s",
                g.user["username"], g.user["id"], gid, aid)
    flash("已忽略这次体检建议")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _submit_dedup_job(gid, run_id, api_url, api_key, model, max_tokens, created_by,
                      failure_status):
    """入队一次去重运行；入队失败时把记录标记为 failure_status 并返回错误提示。"""
    application = current_app._get_current_object()
    db = get_db()

    def runner(database, operation):
        database.execute("UPDATE kg_dedup_runs SET operation_id=? WHERE id=?",
                         (operation["id"], run_id))
        database.commit()
        _run_dedup_job(database, operation, gid, run_id, api_url, api_key, model,
                       max_tokens, created_by, application)

    operation, queue_err = _ai_task_queue.submit(
        created_by, "kg_dedup", model=model, runner=runner,
        resource_key=f"knowledge_graph:{gid}", dedup_key=f"kg_dedup|{gid}")
    if queue_err:
        db.execute("UPDATE kg_dedup_runs SET status=?,error=?,"
                   "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                   (failure_status, queue_err[:500], run_id))
        db.commit()
        return queue_err
    db.execute("UPDATE kg_dedup_runs SET operation_id=? WHERE id=?",
               (operation["id"], run_id))
    db.commit()
    return ""


def _run_dedup_job(database, operation, gid, run_id, api_url, api_key, model,
                   max_tokens, created_by, application):
    """后台执行一条去重记录：并发判定、逐组落进度、失败可断点续跑。"""
    try:
        valid, rejected, run_err, status = kg_dedup_utils.run_dedup_run(
            database, gid, run_id, api_url, api_key, model,
            usage_hook=operation["usage_hook"], max_tokens=max_tokens,
            task_context=application.app_context)
    except Exception as e:  # noqa: BLE001 后台任务失败写入记录，绝不让线程静默崩溃
        run_err = str(e)
        status = kg_dedup_utils.DEDUP_FAILED
        valid, rejected = [], []
        kg_log.exception("知识图谱去重失败 graph=%s run=%s", gid, run_id)
        try:
            database.execute(
                "UPDATE kg_dedup_runs SET status=?,error=?,finished_at=CURRENT_TIMESTAMP"
                " WHERE id=?", (status, run_err[:500], run_id))
            database.commit()
        except Exception:
            database.rollback()
    kg_log.info("知识图谱去重 user=#%s graph=%s run=%s status=%s 可应用簇=%s 拦截簇=%s",
                created_by, gid, run_id, status, len(valid), len(rejected))
    _finish_ai_operation(
        operation, "failed" if status == kg_dedup_utils.DEDUP_FAILED else "success",
        run_err)


@_routes.route("/knowledge-graphs/<oid:gid>/dedup", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_run(gid):
    """让模型找出疑似重复概念并输出合并簇：异步执行，结果保存在 kg_dedup_runs。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        db.execute(
            "INSERT INTO kg_dedup_runs(graph_id,status,model,error,created_by,finished_at)"
            " VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)",
            (gid, kg_dedup_utils.DEDUP_FAILED, "", err, g.user["id"]))
        db.commit()
        flash(f"智能去重未执行：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_kg_dedup")
    run_id = kg_dedup_utils.create_dedup_run(
        db, gid, model=model, created_by=g.user["id"])
    queue_err = _submit_dedup_job(
        gid, run_id, api_url, api_key, model, max_tokens, g.user["id"],
        kg_dedup_utils.DEDUP_FAILED)
    if queue_err:
        flash(queue_err)
    else:
        flash("智能去重已加入后台队列，可离开当前页面；进度与断点会自动保留。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/resume", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_resume(gid, did):
    """从断点继续未完成的候选组：已完成组复用结果，不重复调用模型。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    dedup = _kg_dedup(gid, did)
    try:
        progress = json.loads(dedup["progress"] or "{}")
    except (TypeError, ValueError):
        progress = {}
    if not kg_dedup_utils.run_is_resumable(dedup["status"], progress):
        flash("该去重记录当前不可继续")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        flash(f"智能去重未继续：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_kg_dedup")
    db.execute("UPDATE kg_dedup_runs SET status=?,error='',finished_at=NULL WHERE id=?",
               (kg_dedup_utils.DEDUP_RUNNING, did))
    db.commit()
    queue_err = _submit_dedup_job(
        gid, did, api_url, api_key, model, max_tokens, g.user["id"], dedup["status"])
    if queue_err:
        flash(queue_err)
    else:
        kg_log.info("续跑知识图谱去重 user=%s#%s graph=%s dedup=%s",
                    g.user["username"], g.user["id"], gid, did)
        flash("已从断点继续去重，已完成的候选组不会重复判定。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _kg_dedup(gid, did):
    row = get_db().execute("SELECT * FROM kg_dedup_runs WHERE id=? AND graph_id=?",
                           (did, gid)).fetchone()
    if not row:
        abort(404)
    return row


@_routes.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/check", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_check(gid, did):
    """对勾选的合并簇做一次快速校验，只提示结果，不修改图谱。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    dedup = _kg_dedup(gid, did)
    if dedup["status"] != kg_dedup_utils.DEDUP_PENDING:
        flash("该去重结果已处理，无法检查")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        groups = json.loads(dedup["groups"] or "[]")
    except (TypeError, ValueError):
        groups = []
    if not isinstance(groups, list):
        groups = []
    selected = set()
    for part in (request.form.get("keep_ids") or "").split(","):
        try:
            selected.add(int(part))
        except (TypeError, ValueError):
            continue
    chosen = [item for item in groups if item.get("keep_id") in selected]
    if not chosen:
        flash("请先勾选要检查的合并簇")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    batch = kg_dedup_utils.DEDUP_APPLY_BATCH
    if len(chosen) > batch:
        flash(f"单次最多检查 {batch} 簇，请分批勾选（本次选中 {len(chosen)} 簇）")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    items = kg_dedup_utils.flatten_dedup_suggestions(chosen)
    valid, rejected, _ = kg_utils.validate_audit_suggestions(db, gid, items)
    if rejected:
        reasons = "；".join(str(item.get("reason") or "") for item in rejected[:3])
        flash(f"检查完成：{len(valid)} 簇可应用，{len(rejected)} 簇未通过"
              + (f"（{reasons}）" if reasons else ""))
    else:
        flash(f"检查通过：勾选的 {len(valid)} 簇均可应用")
    kg_log.info("检查知识图谱去重 user=%s#%s graph=%s dedup=%s 通过=%s 未通过=%s",
                g.user["username"], g.user["id"], gid, did, len(valid), len(rejected))
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/apply", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_apply(gid, did):
    _kg_graph(gid, edit=True)
    db = get_db()
    dedup = _kg_dedup(gid, did)
    if dedup["status"] != kg_dedup_utils.DEDUP_PENDING:
        flash("该去重结果已处理，不能重复应用")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        groups = json.loads(dedup["groups"] or "[]")
    except (TypeError, ValueError):
        groups = []
    if not isinstance(groups, list):
        groups = []
    keep_ids_raw = (request.form.get("keep_ids") or "").strip()
    selected = None
    if keep_ids_raw:
        selected = set()
        for part in keep_ids_raw.split(","):
            try:
                selected.add(int(part))
            except (TypeError, ValueError):
                continue
    batch = kg_dedup_utils.DEDUP_APPLY_BATCH
    if selected is None:
        # 兼容不带 keep_ids 的旧调用：按单次上限取前若干簇，其余留待下次。
        chosen = groups[:batch]
    else:
        chosen = [item for item in groups if item.get("keep_id") in selected]
    if len(chosen) > batch:
        flash(f"单次最多应用 {batch} 簇，请分批提交（本次选中 {len(chosen)} 簇）")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    items = kg_dedup_utils.flatten_dedup_suggestions(chosen)
    if not items:
        flash("没有可应用的合并簇")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    # 应用前再快速校验一次：节点归属、簇间冲突与前置防环。
    valid, rejected, _ = kg_utils.validate_audit_suggestions(db, gid, items)
    if not valid:
        flash("这些合并簇未通过校验，请重新去重" + (
            f"（{rejected[0]['reason']}）" if rejected else ""))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    snapshot = kg_utils.apply_audit(db, gid, valid, commit=False)
    applied_keep_ids = {item["keep_id"] for item in valid}
    remaining = [item for item in groups
                 if item.get("keep_id") not in applied_keep_ids]
    status = (kg_dedup_utils.DEDUP_APPLIED if not remaining
              else kg_dedup_utils.DEDUP_PENDING)
    # 快照只在第一次应用时保存，多次分批应用仍能回滚到全部应用前的状态。
    saved_snapshot = dedup["snapshot"] or json.dumps(snapshot, ensure_ascii=False)
    db.execute(
        "UPDATE kg_dedup_runs SET status=?,groups=?,suggestions=?,snapshot=?,"
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, json.dumps(remaining, ensure_ascii=False),
         json.dumps(kg_dedup_utils.flatten_dedup_suggestions(remaining),
                    ensure_ascii=False),
         saved_snapshot, did))
    db.commit()
    kg_log.info("应用知识图谱去重 user=%s#%s graph=%s dedup=%s 簇=%s 剩余=%s",
                g.user["username"], g.user["id"], gid, did, len(valid), len(remaining))
    message = [f"已应用 {len(valid)} 簇合并"]
    if rejected:
        message.append(f"{len(rejected)} 簇未通过校验，已保留待确认")
    if remaining:
        message.append(f"剩余 {len(remaining)} 簇待确认，可继续分批应用")
    else:
        message.append("后续没有建图或编辑时可回滚")
    flash("；".join(message) + "。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/rollback", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_rollback(gid, did):
    _kg_graph(gid, edit=True)
    db = get_db()
    dedup = _kg_dedup(gid, did)
    if dedup["status"] != kg_dedup_utils.DEDUP_APPLIED or not dedup["snapshot"]:
        flash("这条去重结果没有可回滚的快照")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    later = db.execute(
        "SELECT id FROM kg_dedup_runs WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (gid, did, kg_dedup_utils.DEDUP_APPLIED)).fetchone()
    if later:
        flash("之后已有新的去重结果被应用，请先回滚最新的那条")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        snapshot = json.loads(dedup["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        kg_utils.restore_snapshot(db, gid, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        flash(str(exc))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_dedup_runs SET status=? WHERE id=?",
               (kg_dedup_utils.DEDUP_ROLLED_BACK, did))
    db.commit()
    kg_log.info("回滚知识图谱去重 user=%s#%s graph=%s dedup=%s",
                g.user["username"], g.user["id"], gid, did)
    flash("已回滚到去重应用前的图谱状态")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/discard", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_dedup_discard(gid, did):
    _kg_graph(gid, edit=True)
    db = get_db()
    dedup = _kg_dedup(gid, did)
    if dedup["status"] not in (kg_dedup_utils.DEDUP_PENDING,
                               kg_dedup_utils.DEDUP_FAILED,
                               kg_dedup_utils.DEDUP_INTERRUPTED):
        flash("该去重结果已处理")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_dedup_runs SET status=? WHERE id=?",
               ((kg_dedup_utils.DEDUP_APPLIED if dedup["snapshot"]
                 else kg_dedup_utils.DEDUP_DISCARDED), did))
    db.commit()
    kg_log.info("忽略知识图谱去重 user=%s#%s graph=%s dedup=%s",
                g.user["username"], g.user["id"], gid, did)
    flash("已忽略这次去重建议" if not dedup["snapshot"]
          else "已忽略剩余去重建议；此前已应用的合并仍可回滚")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _kg_relevance(gid, rid):
    row = get_db().execute(
        "SELECT * FROM kg_relevance_runs WHERE id=? AND graph_id=?",
        (rid, gid)).fetchone()
    if not row:
        abort(404)
    return row


def _submit_relevance_job(gid, run_id, api_url, api_key, model, created_by,
                          failure_status):
    """入队一次无关性分析；入队失败时把记录标记为 failure_status。"""
    application = current_app._get_current_object()
    db = get_db()

    def runner(database, operation):
        database.execute("UPDATE kg_relevance_runs SET operation_id=? WHERE id=?",
                         (operation["id"], run_id))
        database.commit()
        try:
            items, rejected, run_err, status = kg_relevance_utils.run_relevance_run(
                database, gid, run_id, api_url, api_key, model,
                usage_hook=operation["usage_hook"],
                task_context=application.app_context)
        except Exception as e:  # noqa: BLE001 后台任务失败写入记录，不静默崩溃
            run_err = str(e)
            status = kg_relevance_utils.RELEVANCE_FAILED
            items, rejected = [], []
            kg_log.exception("知识图谱无关性分析失败 graph=%s run=%s", gid, run_id)
            try:
                database.execute(
                    "UPDATE kg_relevance_runs SET status=?,error=?,"
                    "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, run_err[:500], run_id))
                database.commit()
            except Exception:
                database.rollback()
        kg_log.info("知识图谱无关性分析 user=#%s graph=%s run=%s status=%s 摘除=%s 拦截=%s",
                    created_by, gid, run_id, status, len(items), len(rejected))
        _finish_ai_operation(
            operation, "failed" if status == kg_relevance_utils.RELEVANCE_FAILED
            else "success", run_err)

    operation, queue_err = _ai_task_queue.submit(
        created_by, "kg_relevance", model=model, runner=runner,
        resource_key=f"knowledge_graph:{gid}", dedup_key=f"kg_relevance|{gid}")
    if queue_err:
        db.execute("UPDATE kg_relevance_runs SET status=?,error=?,"
                   "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                   (failure_status, queue_err[:500], run_id))
        db.commit()
        return queue_err
    db.execute("UPDATE kg_relevance_runs SET operation_id=? WHERE id=?",
               (operation["id"], run_id))
    db.commit()
    return ""


@_routes.route("/knowledge-graphs/<oid:gid>/relevance", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_relevance_run(gid):
    """让模型分批排查与学科无关的概念：异步执行，结果保存在 kg_relevance_runs。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        db.execute(
            "INSERT INTO kg_relevance_runs(graph_id,status,model,error,created_by,"
            "finished_at) VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)",
            (gid, kg_relevance_utils.RELEVANCE_FAILED, "", err, g.user["id"]))
        db.commit()
        flash(f"无关性分析未执行：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    run_id = kg_relevance_utils.create_relevance_run(
        db, gid, model=model, created_by=g.user["id"])
    queue_err = _submit_relevance_job(
        gid, run_id, api_url, api_key, model, g.user["id"],
        kg_relevance_utils.RELEVANCE_FAILED)
    if queue_err:
        flash(queue_err)
    else:
        flash("无关性分析已加入后台队列，可离开当前页面；进度与断点会自动保留。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/resume", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_relevance_resume(gid, rid):
    """从断点继续未完成的批次：已完成批次复用结果，不重复调用模型。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_relevance(gid, rid)
    try:
        progress = json.loads(run["progress"] or "{}")
    except (TypeError, ValueError):
        progress = {}
    if not kg_relevance_utils.run_is_resumable(run["status"], progress):
        flash("该分析记录当前不可继续")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        flash(f"无关性分析未继续：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_relevance_runs SET status=?,error='',finished_at=NULL WHERE id=?",
               (kg_relevance_utils.RELEVANCE_RUNNING, rid))
    db.commit()
    queue_err = _submit_relevance_job(
        gid, rid, api_url, api_key, model, g.user["id"], run["status"])
    if queue_err:
        flash(queue_err)
    else:
        flash("已从断点继续分析，已完成的批次不会重复判定。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/apply", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_relevance_apply(gid, rid):
    """应用选中的摘除建议：删除概念及其关系，剩余建议保留待确认。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_relevance(gid, rid)
    if run["status"] != kg_relevance_utils.RELEVANCE_PENDING:
        flash("该分析结果已处理，不能重复应用")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        items = json.loads(run["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    if not isinstance(items, list):
        items = []
    selected = set()
    for part in (request.form.get("node_ids") or "").split(","):
        try:
            selected.add(int(part))
        except (TypeError, ValueError):
            continue
    chosen = [item for item in items
              if not selected or item.get("node_id") in selected]
    suggestions = [{"action": "prune_node", "node_id": item["node_id"],
                    "reason": item.get("reason") or ""} for item in chosen]
    if not suggestions:
        flash("没有可应用的摘除建议")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    valid, rejected, _ = kg_utils.validate_audit_suggestions(
        db, gid, suggestions, max_items=len(suggestions))
    if not valid:
        flash("这些摘除建议未通过校验，请重新分析" + (
            f"（{rejected[0]['reason']}）" if rejected else ""))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    snapshot = kg_utils.apply_audit(db, gid, valid, commit=False)
    applied_ids = {item["node_id"] for item in valid}
    remaining = [item for item in items if item.get("node_id") not in applied_ids]
    status = (kg_relevance_utils.RELEVANCE_APPLIED if not remaining
              else kg_relevance_utils.RELEVANCE_PENDING)
    saved_snapshot = run["snapshot"] or json.dumps(snapshot, ensure_ascii=False)
    db.execute(
        "UPDATE kg_relevance_runs SET status=?,suggestions=?,snapshot=?,"
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, json.dumps(remaining, ensure_ascii=False), saved_snapshot, rid))
    db.commit()
    kg_log.info("应用知识图谱无关性分析 user=%s#%s graph=%s run=%s 摘除=%s 剩余=%s",
                g.user["username"], g.user["id"], gid, rid, len(valid), len(remaining))
    message = [f"已摘除 {len(valid)} 个无关概念及其关系"]
    if rejected:
        message.append(f"{len(rejected)} 条未通过校验，已保留")
    message.append(f"剩余 {len(remaining)} 条待确认" if remaining
                   else "后续没有建图或编辑时可回滚")
    flash("；".join(message) + "。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/discard", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_relevance_discard(gid, rid):
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_relevance(gid, rid)
    if run["status"] not in (kg_relevance_utils.RELEVANCE_PENDING,
                             kg_relevance_utils.RELEVANCE_FAILED,
                             kg_relevance_utils.RELEVANCE_INTERRUPTED):
        flash("该分析结果已处理")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_relevance_runs SET status=? WHERE id=?",
               ((kg_relevance_utils.RELEVANCE_APPLIED if run["snapshot"]
                 else kg_relevance_utils.RELEVANCE_DISCARDED), rid))
    db.commit()
    flash("已忽略这次分析建议" if not run["snapshot"]
          else "已忽略剩余分析建议；此前已应用的摘除仍可回滚")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/rollback", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_relevance_rollback(gid, rid):
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_relevance(gid, rid)
    if run["status"] != kg_relevance_utils.RELEVANCE_APPLIED or not run["snapshot"]:
        flash("这条分析结果没有可回滚的快照")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    later = db.execute(
        "SELECT id FROM kg_relevance_runs WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (gid, rid, kg_relevance_utils.RELEVANCE_APPLIED)).fetchone()
    if later:
        flash("之后已有新的分析结果被应用，请先回滚最新的那条")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        snapshot = json.loads(run["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        kg_utils.restore_snapshot(db, gid, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        flash(str(exc))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_relevance_runs SET status=? WHERE id=?",
               (kg_relevance_utils.RELEVANCE_ROLLED_BACK, rid))
    db.commit()
    flash("已回滚到无关性分析应用前的图谱状态")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _kg_cycle_run(gid, rid):
    row = get_db().execute(
        "SELECT * FROM kg_cycle_runs WHERE id=? AND graph_id=?",
        (rid, gid)).fetchone()
    if not row:
        abort(404)
    return row


@_routes.route("/knowledge-graphs/<oid:gid>/cycles/analyze", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_cycle_run(gid):
    """针对前置关系成环，让模型逐环给出反向/删除建议：异步执行，结果存 kg_cycle_runs。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    if not kg_utils.prerequisite_cycles(db, gid):
        flash("当前没有前置关系成环，无需分析")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        db.execute(
            "INSERT INTO kg_cycle_runs(graph_id,status,model,error,created_by)"
            " VALUES(?,?,?,?,?)",
            (gid, kg_utils.AUDIT_FAILED, "", err, g.user["id"]))
        db.commit()
        flash(f"成环分析未执行：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_kg_audit")
    created_by = g.user["id"]

    def runner(database, operation):
        try:
            suggestions, rejected, run_err = kg_utils.analyze_cycles(
                database, gid, api_url, api_key, model,
                usage_hook=operation["usage_hook"], max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            run_err = str(e)
            kg_log.exception("知识图谱成环分析失败 graph=%s", gid)
            suggestions, rejected = [], []
        status = (kg_utils.AUDIT_FAILED if run_err
                  else (kg_utils.AUDIT_PENDING if suggestions else kg_utils.AUDIT_CLEAN))
        database.execute(
            "INSERT INTO kg_cycle_runs(graph_id,status,model,error,suggestions,"
            "rejected,operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
            (gid, status, model, (run_err or "")[:500],
             json.dumps(suggestions, ensure_ascii=False),
             json.dumps(rejected, ensure_ascii=False), operation["id"],
             created_by))
        database.commit()
        kg_log.info("知识图谱成环分析 user=#%s graph=%s status=%s 建议=%s 拦截=%s",
                    created_by, gid, status, len(suggestions), len(rejected))
        _finish_ai_operation(operation, "failed" if run_err else "success", run_err)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "kg_cycle", model=model, runner=runner,
        resource_key=f"knowledge_graph:{gid}", dedup_key=f"kg_cycle|{gid}")
    if queue_err:
        flash(queue_err)
    else:
        flash("成环分析已加入后台队列，可离开当前页面。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/apply", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_cycle_apply(gid, rid):
    """应用选中的成环修复建议：反向或删除关系，剩余建议保留待确认。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_cycle_run(gid, rid)
    if run["status"] != kg_utils.AUDIT_PENDING:
        flash("该成环分析结果已处理，不能重复应用")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        items = json.loads(run["suggestions"] or "[]")
    except (TypeError, ValueError):
        items = []
    if not isinstance(items, list):
        items = []
    selected = set()
    for part in (request.form.get("edge_ids") or "").split(","):
        try:
            selected.add(int(part))
        except (TypeError, ValueError):
            continue
    chosen = [item for item in items
              if not selected or item.get("edge_id") in selected]
    suggestions = [{"action": item["action"], "edge_id": item["edge_id"],
                    "reason": item.get("reason") or ""} for item in chosen]
    if not suggestions:
        flash("没有可应用的成环修复建议")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    valid, rejected, _ = kg_utils.validate_audit_suggestions(
        db, gid, suggestions, max_items=len(suggestions))
    if not valid:
        flash("这些修复建议未通过校验，请重新分析" + (
            f"（{rejected[0]['reason']}）" if rejected else ""))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    snapshot = kg_utils.apply_audit(db, gid, valid, commit=False)
    applied_ids = {item["edge_id"] for item in valid}
    remaining = [item for item in items if item.get("edge_id") not in applied_ids]
    status = kg_utils.AUDIT_APPLIED if not remaining else kg_utils.AUDIT_PENDING
    saved_snapshot = run["snapshot"] or json.dumps(snapshot, ensure_ascii=False)
    db.execute(
        "UPDATE kg_cycle_runs SET status=?,suggestions=?,snapshot=?,"
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, json.dumps(remaining, ensure_ascii=False), saved_snapshot, rid))
    db.commit()
    kg_log.info("应用知识图谱成环修复 user=%s#%s graph=%s run=%s 修复=%s 剩余=%s",
                g.user["username"], g.user["id"], gid, rid, len(valid), len(remaining))
    message = [f"已修复 {len(valid)} 处成环"]
    if rejected:
        message.append(f"{len(rejected)} 条未通过校验，已保留")
    message.append(f"剩余 {len(remaining)} 条待确认" if remaining
                   else "后续没有建图或编辑时可回滚")
    flash("；".join(message) + "。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/discard", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_cycle_discard(gid, rid):
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_cycle_run(gid, rid)
    if run["status"] not in (kg_utils.AUDIT_PENDING, kg_utils.AUDIT_FAILED,
                             kg_utils.AUDIT_CLEAN):
        flash("该成环分析结果已处理")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_cycle_runs SET status=? WHERE id=?",
               ((kg_utils.AUDIT_APPLIED if run["snapshot"]
                 else kg_utils.AUDIT_DISCARDED), rid))
    db.commit()
    flash("已忽略这次成环建议" if not run["snapshot"]
          else "已忽略剩余成环建议；此前已应用的修复仍可回滚")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/rollback", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_cycle_rollback(gid, rid):
    _kg_graph(gid, edit=True)
    db = get_db()
    run = _kg_cycle_run(gid, rid)
    if run["status"] != kg_utils.AUDIT_APPLIED or not run["snapshot"]:
        flash("这条成环分析结果没有可回滚的快照")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    later = db.execute(
        "SELECT id FROM kg_cycle_runs WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (gid, rid, kg_utils.AUDIT_APPLIED)).fetchone()
    if later:
        flash("之后已有新的成环修复被应用，请先回滚最新的那条")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        snapshot = json.loads(run["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        kg_utils.restore_snapshot(db, gid, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        flash(str(exc))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_cycle_runs SET status=? WHERE id=?",
               (kg_utils.AUDIT_ROLLED_BACK, rid))
    db.commit()
    flash("已回滚到成环修复应用前的图谱状态")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/categories/analyze", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_category_run(gid):
    """让模型把自由分类重映射为分层学科树：异步执行，先预览后应用。"""
    _kg_graph(gid, edit=True)
    db = get_db()
    api_url, api_key, model, err = _ai_endpoint(g.user["id"])
    if err:
        db.execute(
            "INSERT INTO kg_category_maps(graph_id,status,model,error,created_by)"
            " VALUES(?,?,?,?,?)",
            (gid, kg_utils.CATEGORY_FAILED, "", err, g.user["id"]))
        db.commit()
        flash(f"分类重构未执行：{err}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    max_tokens = _get_max_tokens(g.user["id"], "max_tokens_kg_category")
    created_by = g.user["id"]

    def runner(database, operation):
        try:
            mappings, rejected, run_err = kg_utils.analyze_categories(
                database, gid, api_url, api_key, model,
                usage_hook=operation["usage_hook"], max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            run_err = str(e)
            kg_log.exception("知识图谱分类重构失败 graph=%s", gid)
            mappings, rejected = [], []
        if run_err:
            status = kg_utils.CATEGORY_FAILED
        elif mappings:
            status = kg_utils.CATEGORY_PENDING
        else:
            status = kg_utils.AUDIT_CLEAN
        database.execute(
            "INSERT INTO kg_category_maps(graph_id,status,model,error,mappings,"
            "rejected,operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
            (gid, status, model, (run_err or "")[:500],
             json.dumps(mappings, ensure_ascii=False),
             json.dumps(rejected, ensure_ascii=False), operation["id"],
             created_by))
        database.commit()
        kg_log.info("知识图谱分类重构 user=#%s graph=%s status=%s 映射=%s 拦截=%s",
                    created_by, gid, status, len(mappings), len(rejected))
        _finish_ai_operation(operation, "failed" if run_err else "success", run_err)

    operation, queue_err = _ai_task_queue.submit(
        g.user["id"], "kg_category", model=model, runner=runner,
        resource_key=f"knowledge_graph:{gid}",
        dedup_key=f"kg_category|{gid}")
    if queue_err:
        flash(queue_err)
    else:
        flash("分类重构已加入后台队列，可离开当前页面。")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


def _kg_category_map(gid, mid):
    row = get_db().execute(
        "SELECT * FROM kg_category_maps WHERE id=? AND graph_id=?", (mid, gid)).fetchone()
    if not row:
        abort(404)
    return row


@_routes.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/apply", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_category_apply(gid, mid):
    _kg_graph(gid, edit=True)
    db = get_db()
    record = _kg_category_map(gid, mid)
    if record["status"] != kg_utils.CATEGORY_PENDING:
        flash("该分类重构结果已处理，不能重复应用")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        items = json.loads(record["mappings"] or "[]")
    except (TypeError, ValueError):
        items = []
    if not items:
        flash("没有可应用的分类映射")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    picked = []
    for raw in request.form.getlist("selected"):
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(items) and index not in picked:
            picked.append(index)
    if not picked:
        flash("请先勾选要应用的映射")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    chosen = [items[index] for index in picked]
    skipped = [{"text": items[index].get("label") or items[index].get("from") or "",
                "reason": "本次未勾选，未应用"}
               for index in range(len(items)) if index not in picked]
    try:
        rejected = json.loads(record["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    snapshot = kg_utils.apply_category_map(db, gid, chosen, commit=False)
    db.execute(
        "UPDATE kg_category_maps SET status=?, snapshot=?, mappings=?, rejected=?, "
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (kg_utils.CATEGORY_APPLIED, json.dumps(snapshot, ensure_ascii=False),
         json.dumps(chosen, ensure_ascii=False),
         json.dumps(rejected + skipped, ensure_ascii=False), mid))
    db.commit()
    kg_log.info("应用知识图谱分类重构 user=%s#%s graph=%s map=%s 选中=%s 跳过=%s",
                g.user["username"], g.user["id"], gid, mid, len(chosen), len(skipped))
    flash(f"已应用选中的 {len(chosen)} 条分类映射"
          + (f"，{len(skipped)} 条未勾选保留原分类" if skipped else "")
          + "，可随时回滚")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/rollback",
               methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_category_rollback(gid, mid):
    _kg_graph(gid, edit=True)
    db = get_db()
    record = _kg_category_map(gid, mid)
    if record["status"] != kg_utils.CATEGORY_APPLIED or not record["snapshot"]:
        flash("这条分类重构没有可回滚的快照")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    later = db.execute(
        "SELECT id FROM kg_category_maps WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (gid, mid, kg_utils.CATEGORY_APPLIED)).fetchone()
    if later:
        flash("之后已有新的分类重构被应用，请先回滚最新的那条")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    try:
        snapshot = json.loads(record["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        kg_utils.restore_snapshot(db, gid, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        flash(str(exc))
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_category_maps SET status=? WHERE id=?",
               (kg_utils.CATEGORY_ROLLED_BACK, mid))
    db.commit()
    kg_log.info("回滚知识图谱分类重构 user=%s#%s graph=%s map=%s",
                g.user["username"], g.user["id"], gid, mid)
    flash("已回滚到分类重构前的图谱状态")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/discard",
               methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_category_discard(gid, mid):
    _kg_graph(gid, edit=True)
    db = get_db()
    record = _kg_category_map(gid, mid)
    if record["status"] != kg_utils.CATEGORY_PENDING:
        flash("该分类重构结果已处理")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
    db.execute("UPDATE kg_category_maps SET status=? WHERE id=?",
               (kg_utils.CATEGORY_DISCARDED, mid))
    db.commit()
    kg_log.info("忽略知识图谱分类重构 user=%s#%s graph=%s map=%s",
                g.user["username"], g.user["id"], gid, mid)
    flash("已忽略这次分类重构建议")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/delete", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_delete(gid):
    graph = _kg_graph(gid, manage=True)
    db = get_db()
    db.execute("DELETE FROM kg_audits WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_category_maps WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_relevance_runs WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_cycle_runs WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_members WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_chunks WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_edges WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM student_manual_question_nodes WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM student_weak_points WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_nodes WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM kg_materials WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM course_knowledge_graphs WHERE graph_id=?", (gid,))
    db.execute("DELETE FROM knowledge_graphs WHERE id=?", (gid,))
    db.commit()
    shutil.rmtree(os.path.join(_upload_dir(), "kg", str(gid)), ignore_errors=True)
    kg_log.info("删除知识图谱 user=%s#%s id=%s name=%s",
             g.user["username"], g.user["id"], gid, graph["name"])
    flash(f"已删除知识图谱「{graph['name']}」")
    return redirect(url_for("knowledge_graphs"))


# ──────────────────────────────────────────────────────────────────────────
# Debug DB 查询工具（仅开发期/排障用，需显式开启 + admin 登录）
# ──────────────────────────────────────────────────────────────────────────

def _debug_db_enabled() -> bool:
    settings = current_app.config.get("GRADELOGY_SETTINGS", {}) if has_app_context() else {}
    if "DEBUG_DB_API" in settings:
        return bool(settings["DEBUG_DB_API"])
    return bool(cfg.DEBUG_DB_API)


# 只读白名单：禁止写操作和危险语句（explain/pragma 放行便于排查）
_DEBUG_DB_ALLOWED_PREFIXES = (
    "SELECT", "PRAGMA", "EXPLAIN", "WITH",   # 只读查询 / 诊断
)
_DEBUG_DB_DENY_PATTERNS = (
    r"\b(DROP|ALTER|CREATE|INSERT|UPDATE|DELETE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX)\b",
    r";.*;",                  # 禁止多语句
    r"[./].*;",               # 禁止命令执行
)


@_routes.route("/debug/db/query", methods=["POST"])
@role_required("admin")
def debug_db_query():
    """执行只读 SQL 查询，返回 JSON 结果。

    用法（curl / requests）：
        POST /debug/db/query
        body: {"sql": "SELECT ...", "limit": 1000}

    安全限制：
    - 必须在 GRADELOGY_SETTINGS.DEBUG_DB_API=true 时启用
    - 仅允许 SELECT / PRAGMA / EXPLAIN / WITH 开头
    - 禁止多语句 / 写操作 / schema 变更
    - 默认最多返回 2000 行，可通过 limit 参数调小
    """
    if not _debug_db_enabled():
        return jsonify(error="DEBUG_DB_API 未启用（需 GRADELOGY_SETTINGS.DEBUG_DB_API=true）"), 403

    payload = request.get_json(silent=True) or {}
    sql = (payload.get("sql") or "").strip()
    limit = int(payload.get("limit") or 2000)
    if not sql:
        return jsonify(error="sql 不能为空"), 400
    if limit <= 0 or limit > 100000:
        limit = 2000

    upper = sql.upper().lstrip()
    if not upper.startswith(_DEBUG_DB_ALLOWED_PREFIXES):
        return jsonify(error=f"仅允许 {_DEBUG_DB_ALLOWED_PREFIXES} 开头的语句"), 400
    for pat in _DEBUG_DB_DENY_PATTERNS:
        import re as _re
        if _re.search(pat, upper):
            return jsonify(error=f"禁止的 SQL 模式: {pat}"), 400

    try:
        db = get_db()
        cur = db.execute(sql)
        cols = [d[0] for d in cur.description]
        all_rows = cur.fetchmany(limit)
        data = [dict(zip(cols, row)) for row in all_rows]

        # JSON 序列化安全：datetime / bytes
        def _safe(v):
            if isinstance(v, bytes):
                try: return v.decode("utf-8", errors="replace")
                except: return v.hex()
            import datetime as _dt
            if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
                return v.isoformat()
            return v

        safe_data = [{k: _safe(v) for k, v in r.items()} for r in data]
        return jsonify(columns=cols, rows=safe_data, count=len(safe_data),
                       truncated=(len(safe_data) >= limit))
    except Exception as e:
        return jsonify(error=str(e)), 400


@_routes.route("/debug/db/tables", methods=["GET"])
@role_required("admin")
def debug_db_tables():
    """快速查看有哪些表 + 每张表行数。"""
    if not _debug_db_enabled():
        return jsonify(error="DEBUG_DB_API 未启用"), 403
    db = get_db()
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    result = []
    for (name,) in tables:
        try:
            c = db.execute(f"SELECT COUNT(*) FROM [{name}]").fetchone()[0]
            result.append({"table": name, "rows": c})
        except Exception as e:
            result.append({"table": name, "rows": f"err: {e}"})
    return jsonify(result)


@_routes.route("/debug/db/schema/<table>", methods=["GET"])
@role_required("admin")
def debug_db_schema(table):
    """看一张表的 schema。"""
    if not _debug_db_enabled():
        return jsonify(error="DEBUG_DB_API 未启用"), 403
    db = get_db()
    cols = db.execute(f"PRAGMA table_info([{table}])").fetchall()
    return jsonify([dict(c) for c in cols])


@_routes.route("/debug/db/status", methods=["GET"])
@role_required("admin")
def debug_db_status():
    """检查 debug API 是否开启。"""
    return jsonify(enabled=_debug_db_enabled(),
                   note="在 GRADELOGY_SETTINGS 里设 DEBUG_DB_API=True 即可启用")


@_routes.route("/knowledge-graphs/<oid:gid>/members", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_member_save(gid):
    """新增或调整协作老师；同一老师在同一图谱只保留一条角色记录。"""
    graph = _kg_graph(gid, manage=True)
    db = get_db()
    try:
        user_id = int(request.form.get("user_id") or 0)
    except (TypeError, ValueError):
        user_id = 0
    role = request.form.get("role") or "use"
    if role not in KG_ROLE_LABEL:
        role = "use"
    user = db.execute(
        "SELECT * FROM users WHERE id=? AND role='teacher' AND active=1",
        (user_id,)).fetchone()
    if not user:
        flash("请选择启用状态的老师账号")
    elif user_id == graph["created_by"]:
        flash("创建者已拥有管理权限")
    else:
        db.execute(
            "INSERT INTO kg_members(graph_id,user_id,role) VALUES(?,?,?)"
            " ON CONFLICT(graph_id,user_id) DO UPDATE SET role=excluded.role",
            (gid, user_id, role))
        db.commit()
        kg_log.info("设置知识图谱协作 user=%s#%s graph=%s member=%s role=%s",
                 g.user["username"], g.user["id"], gid, user_id, role)
        flash(f"已把「{user['display_name']}」设为{KG_ROLE_LABEL[role]}")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/knowledge-graphs/<oid:gid>/members/<oid:uid>/remove", methods=["POST"])
@role_required("teacher", "admin")
def knowledge_graph_member_remove(gid, uid):
    _kg_graph(gid, manage=True)
    db = get_db()
    db.execute("DELETE FROM kg_members WHERE graph_id=? AND user_id=?",
               (gid, uid))
    db.commit()
    kg_log.info("移除知识图谱协作 user=%s#%s graph=%s member=%s",
             g.user["username"], g.user["id"], gid, uid)
    flash("已移除该老师的协作权限")
    return redirect(url_for("knowledge_graph_detail", gid=gid))


@_routes.route("/assistant/config")
@role_required("admin", "teacher", "student")
def assistant_config():
    """仅公开助手的模型标识，不返回接口地址、密钥或老师身份。"""
    cfg = llm.resolve_config(g.user["id"] if g.user["role"] == "teacher" else None)
    cfg = cfg or {}
    return jsonify(model=(cfg or {}).get("model") or "未配置",
                   configured=bool(cfg.get("model") and cfg.get("api_url") and cfg.get("api_key"))), {"Cache-Control": "private, no-store"}


@_routes.route("/assistant/chat", methods=["POST"])
@role_required("admin", "teacher", "student")
def assistant_chat():
    """右下角数字助手：只读查询；真实调用写入学生操作日志，便于改进 MCP 工具。"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return jsonify({"error": "只接受文字叙述；请描述库内题目特征或你的解题思路。"}), 400
    if any(data.get(key) for key in ("images", "attachments", "files")):
        return jsonify({"error": "暂不接受图片或附件讨论，请通过叙述定位库内题目。"}), 400
    msgs = []
    for m in (data.get("messages") or [])[-12:]:
        if not isinstance(m, dict):
            continue
        if not isinstance(m.get("content"), str):
            return jsonify({"error": "只接受文字叙述，不接受图片或粘贴的多模态试题。"}), 400
        role, content = m.get("role"), m["content"].strip()
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content[:4000]})
    if not msgs or msgs[-1]["role"] != "user":
        return jsonify({"error": "请先输入问题"}), 400
    role = g.user["role"]
    extra = {}
    if role == "student" and data.get("question_url"):
        if not isinstance(data["question_url"], str):
            return jsonify({"error": "库内题目路径无效。"}), 400
        reference = assistant.my_library_question(g.user["id"], data["question_url"])
        if reference.get("error"):
            return jsonify({"error": reference["error"]}), 400
        extra["question_url"] = data["question_url"]
    if not assistant.is_in_scope(msgs, has_library_context=bool(extra)):
        return jsonify({"error": assistant.ASSISTANT_SCOPE_MESSAGE}), 400
    # 学生与管理员没有自己的 AI 配置，统一用平台已配置的接口（取第一个可用的老师配置或环境变量）
    role = g.user["role"]
    cfg = llm.resolve_config(g.user["id"] if role == "teacher" else None)
    # 助手是交互式的，单次请求很小，不受「仅闲时批阅」限制
    usage_events = []
    started = time.perf_counter()
    reply, trace, err = assistant.reply(msgs, cfg, g.user["id"], role=role,
                                        usage_hook=usage_events.append, **extra)
    duration_ms = (time.perf_counter() - started) * 1000
    model = (cfg or {}).get("model") or ""
    activity_log.record_assistant_call(
        g.user["id"], role=role, question=msgs[-1]["content"], reply=reply,
        trace=trace, usage_events=usage_events, duration_ms=duration_ms,
        model=model, error=err or "", status_code=502 if err else 200)
    user_log.info("数字助手调用 user=%s#%s role=%s model=%s %s latency_ms=%.0f error=%s",
                  g.user["username"], g.user["id"], role, model or "-",
                  activity_log.assistant_summary(trace, usage_events),
                  duration_ms, err or "-")
    if err:
        return jsonify({"error": err, "trace": trace}), 502
    answer_model = next((event.get("model") for event in reversed(usage_events)
                         if event.get("status") == "success" and event.get("model")), model)
    reference = None
    for step in trace:
        if step.get("tool") == "my_library_question":
            result = json.loads(step.get("result") or "{}")
            if isinstance(result, dict) and not result.get("error"):
                reference = {key: result.get(key) for key in ("material", "no", "part_no", "url")}
    return jsonify({"reply": reply, "trace": trace, "configured_model": model,
                    "answer_model": answer_model, "reference": reference,
                    "generated_by": "system" if any(step.get("clarification") for step in trace) else "ai",
                    "model_note": "接口返回的模型标识；接口未提供时使用本次配置标识，不保证第三方网关内部路由。"})


def _probe_ai_config(api_url, api_key, model):
    """用一个最小请求验证某套配置，返回可直接 flash 的结果文本。"""
    api_url = (api_url or "").rstrip("/")
    if not api_url or not api_key or not model:
        return "请先填写接口地址、API Key 和模型"
    operation = None
    if (has_request_context() and g.get("user") and
            g.user["role"] == "teacher"):
        operation = _start_ai_operation(g.user["id"], "connection_test", model)
    try:
        msg, finish, err = llm.chat_completion(
            api_url, api_key,
            {"model": model, "max_tokens": 128,
             "messages": [{"role": "user", "content": "只回复两个字：正常"}]},
            timeout=40, retries=1,
            usage_hook=operation["usage_hook"] if operation else None,
            stage="connection_test")
    except Exception as exc:
        if operation:
            _finish_ai_operation(operation, "failed", str(exc))
        return f"连接失败：{exc}"
    if err:
        if operation:
            _finish_ai_operation(operation, "failed", err)
        hint = "（免费模型有并发/频率限制，等几秒再试）" if err.startswith("HTTP 429 ") else ""
        return f"连接失败：{err}{hint}"
    reply = (msg.get("content") or "").strip()
    if operation:
        _finish_ai_operation(operation, "success",
                             result={"reply": reply, "finish_reason": finish})
    if reply:
        return f"连接成功，模型 {model} 回复：{reply[:40]}"
    return f"连接成功，模型 {model} 已响应（该模型为思考模型，本次未输出正文，属正常现象）"


# ---------- 学生端 ----------
def student_lecture(hid):
    db = get_db()
    hw = db.execute("""
        SELECT h.*, c.name AS course_name, c.teacher_id AS teacher_id FROM lectures h
        JOIN courses c ON c.id=h.course_id WHERE h.id=?""", (hid,)).fetchone()
    if not hw:
        abort(404)
    ok = db.execute("SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
                    (hw["course_id"], g.user["id"])).fetchone()
    if not ok:
        abort(403)
    return hw


def _student_overview_stats(db, student_id, lectures):
    """计算学生首页学习概览的四个统计数据。"""
    now = datetime.now(timezone.utc)
    # 1. 待交作业数：未提交且未过截止时间的作业
    pending_count = 0
    for lecture in lectures:
        if lecture["my_subs"]:
            continue
        raw_deadline = lecture["deadline"]
        parsed = _parse_display_time(raw_deadline, "legacy")
        if parsed is None:
            # 无截止时间的未提交作业也计入待交
            pending_count += 1
        elif parsed.astimezone(timezone.utc) >= now:
            pending_count += 1

    # 2. 累计薄弱点数：status='weak' 的记录
    weak_count = db.execute(
        "SELECT COUNT(*) FROM student_weak_points "
        "WHERE student_id=? AND status='weak'",
        (student_id,)).fetchone()[0]

    # 3. 待复习题目数：合并已发布作业错题与学生主动收录的题目
    #    (a) 作业批阅：questions 里 verdict in ('错','半对') 且已公布批改、未标记 reviewed
    #    (b) 系统题库自选：student_bank_question_reviews.status NOT IN ('reviewed','mastered')
    #    (c) 校内真题自选：student_exam_question_reviews.status NOT IN ('reviewed')
    homework_unreview = db.execute("""
        SELECT COUNT(*)
        FROM questions q
        JOIN submissions s ON s.id=q.submission_id
        WHERE s.student_id=? AND q.verdict IN ('错','半对')
        AND s.report_published=1
        AND s.id=(SELECT MAX(s2.id) FROM submissions s2
            WHERE s2.lecture_id=s.lecture_id AND s2.student_id=s.student_id)
        AND NOT EXISTS (
            SELECT 1 FROM student_question_reviews r
            WHERE r.question_id=q.id AND r.student_id=s.student_id
            AND r.status='reviewed'
        )""", (student_id,)).fetchone()[0]

    bank_unreview = db.execute("""
        SELECT COUNT(*) FROM student_bank_question_reviews r
        WHERE r.student_id=? AND r.status NOT IN ('reviewed','mastered')""",
        (student_id,)).fetchone()[0]

    exam_unreview = db.execute("""
        SELECT COUNT(*) FROM student_exam_question_reviews r
        WHERE r.student_id=? AND r.status != 'reviewed'""",
        (student_id,)).fetchone()[0]

    unreview_count = homework_unreview + bank_unreview + exam_unreview

    # 4. 近 7 日新增错题数：三类来源各自的 created_at 在最近 7 天
    week_ago = (now - timedelta(days=7)).isoformat()
    homework_new = db.execute("""
        SELECT COUNT(*)
        FROM questions q
        JOIN submissions s ON s.id=q.submission_id
        WHERE s.student_id=? AND q.verdict IN ('错','半对')
        AND s.report_published=1
        AND s.id=(SELECT MAX(s2.id) FROM submissions s2
            WHERE s2.lecture_id=s.lecture_id AND s2.student_id=s.student_id)
        AND s.created_at >= ?""", (student_id, week_ago)).fetchone()[0]

    bank_new = db.execute("""
        SELECT COUNT(*) FROM student_bank_question_reviews r
        WHERE r.student_id=? AND r.created_at >= ?""",
        (student_id, week_ago)).fetchone()[0]

    exam_new = db.execute("""
        SELECT COUNT(*) FROM student_exam_question_reviews r
        WHERE r.student_id=? AND r.created_at >= ?""",
        (student_id, week_ago)).fetchone()[0]

    new_wrong_count = homework_new + bank_new + exam_new

    return {
        "pending": pending_count,
        "weak": weak_count,
        "unreview": unreview_count,
        "new_wrong": new_wrong_count,
    }


STUDENT_DEADLINE_WINDOW_DAYS = 7


def _student_deadline_tasks(lectures, now=None):
    """Build a cross-course due list using real instants and the user's display timezone."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    horizon = now + timedelta(days=STUDENT_DEADLINE_WINDOW_DAYS)
    upcoming, overdue = [], []
    for lecture in lectures:
        raw_deadline = lecture["deadline"]
        parsed = _parse_display_time(raw_deadline, "legacy")
        if parsed is None:
            continue
        due = parsed.astimezone(timezone.utc)
        submitted = bool(lecture["my_subs"])
        if due < now:
            # 已经提交的迟交作业仍按最新提交状态展示在课程表中，不列作待交逾期任务。
            if submitted:
                continue
            group = overdue
            state = "overdue"
        elif due <= horizon:
            group = upcoming
            state = "upcoming"
        else:
            continue

        row = dict(lecture)
        row["deadline_display"] = _format_display_time(raw_deadline, "legacy")
        row["deadline_iso"] = due.isoformat()
        row["deadline_state"] = state
        row["task_status"] = (lecture["my_status"] or "已提交") if submitted else "未提交"
        row["task_action"] = ("去提交" if not submitted else
                              "查看批改" if lecture["my_status"] == "已批改" else "查看进度")
        row["_deadline_sort"] = due.timestamp()
        group.append(row)

    # 逾期区先显示最近到期的未交任务；近期区按下一截止时间升序。
    overdue.sort(key=lambda item: item["_deadline_sort"], reverse=True)
    upcoming.sort(key=lambda item: item["_deadline_sort"])
    for item in upcoming + overdue:
        item.pop("_deadline_sort", None)
    return upcoming, overdue


def _student_home_priority_action(overdue_tasks, due_soon_tasks, overview):
    """Choose one explainable student action without inferring unread or mastery state."""
    if overdue_tasks:
        return {"kind": "overdue", "task": overdue_tasks[0]}
    upcoming_unsubmitted = next(
        (task for task in due_soon_tasks if not task.get("my_subs")), None)
    if upcoming_unsubmitted:
        return {"kind": "upcoming", "task": upcoming_unsubmitted}
    if overview.get("unreview", 0):
        return {"kind": "review", "count": overview["unreview"]}
    if overview.get("weak", 0):
        return {"kind": "weak", "count": overview["weak"]}
    return {"kind": "none"}


def _flashcard_arg(name, limit=40):
    return (request.args.get(name) or "").strip()[:limit]


def _flashcard_form(name, limit=40):
    return (request.form.get(name) or "").strip()[:limit]


def _flashcard_int_arg(name):
    raw = (request.args.get(name) or "").strip()
    return int(raw) if raw.isdigit() else None


def _sync_course_deck_subscriptions(db, student_id):
    """课程系统卡组随选课自动加入；学科通用卡组由学生手动加入。"""
    db.execute(
        "INSERT OR IGNORE INTO student_deck_subscriptions(student_id,deck_id) "
        "SELECT ?, d.id FROM flashcard_decks d "
        "JOIN enrollments e ON e.course_id=d.course_id AND e.student_id=? "
        "WHERE d.scope='system' AND d.status='published'",
        (student_id, student_id))
    db.commit()


def _discover_decks(db, student_id):
    """学生可发现的卡组：自己的个人卡组 + 已发布的系统卡组。"""
    return db.execute(
        "SELECT d.*, u.display_name AS owner_name, co.name AS course_name, "
        " (SELECT COUNT(*) FROM flashcards c WHERE c.deck_id=d.id) AS card_count, "
        " (SELECT COUNT(*) FROM student_flashcard_states s "
        "   JOIN flashcards c2 ON c2.id=s.card_id "
        "   WHERE c2.deck_id=d.id AND s.student_id=? AND s.state<>'new') AS progress_count, "
        " EXISTS(SELECT 1 FROM student_deck_subscriptions sub "
        "   WHERE sub.deck_id=d.id AND sub.student_id=?) AS joined "
        "FROM flashcard_decks d "
        "LEFT JOIN users u ON u.id=d.owner_id "
        "LEFT JOIN courses co ON co.id=d.course_id "
        "WHERE (d.scope='personal' AND d.owner_id=?) "
        "   OR (d.scope='system' AND d.status='published' AND ("
        "        d.course_id IS NULL OR EXISTS("
        "          SELECT 1 FROM enrollments e "
        "          WHERE e.course_id=d.course_id AND e.student_id=?))) "
        "ORDER BY CASE d.scope WHEN 'system' THEN 0 ELSE 1 END, d.subject, d.name",
        (student_id, student_id, student_id, student_id)).fetchall()


def _filter_decks(decks, source, stage, subject, course_id, deck_id):
    result = []
    for deck in decks:
        if source and deck["scope"] != source:
            continue
        if stage and deck["stage"] != stage:
            continue
        if subject and deck["subject"] != subject:
            continue
        if course_id and deck["course_id"] != course_id:
            continue
        if deck_id and deck["id"] != deck_id:
            continue
        result.append(deck)
    return result


def _load_student_cards(db, student_id, deck_ids):
    """读取筛选后卡组内的卡片，并把个人调度状态合并为一张卡。"""
    if not deck_ids:
        return []
    marks = ",".join("?" * len(deck_ids))
    rows = db.execute(
        "SELECT c.id, c.front_html, c.back_html, c.template, "
        " d.id AS deck_id, d.name AS deck_name, d.scope AS deck_scope, "
        " d.subject, d.stage, n.tags, "
        " COALESCE(s.state,'new') AS state, COALESCE(s.step,0) AS step, "
        " COALESCE(s.interval_days,0) AS interval_days, COALESCE(s.ease,2.5) AS ease, "
        " s.due_at, COALESCE(s.reps,0) AS reps, COALESCE(s.lapses,0) AS lapses, "
        " COALESCE(s.suspended,0) AS suspended, s.last_reviewed_at "
        "FROM flashcards c "
        "JOIN flashcard_decks d ON d.id=c.deck_id "
        "JOIN flashcard_notes n ON n.id=c.note_id "
        "LEFT JOIN student_flashcard_states s ON s.card_id=c.id AND s.student_id=? "
        f"WHERE c.deck_id IN ({marks}) "
        "ORDER BY d.name, c.position, c.id",
        (student_id, *deck_ids)).fetchall()
    return [dict(row) for row in rows]


def _card_view(item, now):
    item["tag_list"] = item["tags"].split() if item["tags"] else []
    item["state_label"] = flashcard_utils.state_label(item)
    item["state_class"] = flashcard_utils.state_class(item)
    item["due_text"] = flashcard_utils.due_text(item["due_at"], now)
    item["editable"] = item["deck_scope"] == "personal"
    item["source_label"] = "系统" if item["deck_scope"] == "system" else "自导入"
    return item


def _student_can_access_card(db, student_id, card_id):
    row = db.execute(
        "SELECT c.id, d.id AS deck_id, d.scope, d.owner_id, d.status, d.course_id "
        "FROM flashcards c JOIN flashcard_decks d ON d.id=c.deck_id "
        "WHERE c.id=?", (card_id,)).fetchone()
    if not row:
        return None
    if row["scope"] == "personal":
        return row if row["owner_id"] == student_id else None
    if row["status"] != "published":
        return None
    if row["course_id"]:
        # 课程卡组只对已选该课程的学生开放，订阅不能绕过选课。
        enrolled = db.execute(
            "SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
            (row["course_id"], student_id)).fetchone()
        return row if enrolled else None
    joined = db.execute(
        "SELECT 1 FROM student_deck_subscriptions WHERE deck_id=? AND student_id=?",
        (row["deck_id"], student_id)).fetchone()
    return row if joined else None


def _ensure_personal_deck(db, student_id, name, subject="", stage=""):
    name = (name or "").strip()[:flashcard_utils.MAX_DECK_NAME_CHARS] or "我的导入"
    deck = db.execute(
        "SELECT * FROM flashcard_decks WHERE scope='personal' AND owner_id=? AND name=?",
        (student_id, name)).fetchone()
    if deck:
        return dict(deck)
    cur = db.execute(
        "INSERT INTO flashcard_decks(scope,owner_id,name,description,subject,stage,status) "
        "VALUES('personal',?,?,'',?,?,'published')",
        (student_id, name, (subject or "").strip()[:flashcard_utils.MAX_SUBJECT_CHARS],
         (stage or "").strip()[:20]))
    db.commit()
    return dict(db.execute("SELECT * FROM flashcard_decks WHERE id=?",
                           (cur.lastrowid,)).fetchone())


def _store_import_cards(db, deck_id, cards, source="import"):
    """批量写入卡组：同一卡组内按内容哈希去重，返回 (新增, 跳过)。"""
    existing = {row["content_hash"] for row in db.execute(
        "SELECT content_hash FROM flashcards WHERE deck_id=? AND content_hash<>''",
        (deck_id,))}
    position = db.execute(
        "SELECT COALESCE(MAX(position),0) FROM flashcards WHERE deck_id=?",
        (deck_id,)).fetchone()[0]
    added = skipped = 0
    for card in cards:
        front = flashcard_utils.sanitize_html(card["front"])
        back = flashcard_utils.sanitize_html(card["back"])
        digest = flashcard_utils.content_hash(front, back)
        if digest in existing:
            skipped += 1
            continue
        note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
            "VALUES(?,?,?,?,?)",
            (deck_id, front, back, card.get("tags", ""), source))
        position += 1
        db.execute(
            "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
            "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
            (note.lastrowid, deck_id, front, back, digest,
             secrets.token_hex(12), position))
        existing.add(digest)
        added += 1
    return added, skipped


def _personal_decks(db, student_id):
    return db.execute(
        "SELECT d.*, (SELECT COUNT(*) FROM flashcards c WHERE c.deck_id=d.id) AS card_count "
        "FROM flashcard_decks d WHERE d.scope='personal' AND d.owner_id=? "
        "ORDER BY d.subject, d.name", (student_id,)).fetchall()


def _course_options(db):
    return db.execute("SELECT id, name, subject FROM courses ORDER BY name").fetchall()


def _flashcard_lint_messages(cards):
    messages = []
    for card in cards:
        for warning in flashcard_utils.lint_card(card["front"], card["back"]):
            message = f"《{flashcard_utils.plain_text(card['front'], 24)}》：{warning}"
            if message not in messages:
                messages.append(message)
    return messages[:3]


@_routes.route("/student/cards")
@role_required("student")
def student_cards():
    """我的卡片：系统卡组 + 自导入卡组，扁平卡组加学段/学科/课程筛选。"""
    db = get_db()
    sid = g.user["id"]
    _sync_course_deck_subscriptions(db, sid)
    source = _flashcard_arg("source", 12)
    if source not in ("system", "personal"):
        source = ""
    stage = _flashcard_arg("stage", 20)
    subject = _flashcard_arg("subject", flashcard_utils.MAX_SUBJECT_CHARS)
    course_id = _flashcard_int_arg("course")
    deck_id = _flashcard_int_arg("deck")
    mode = _flashcard_arg("mode", 12)
    if mode != "mixed":
        mode = ""

    all_decks = _discover_decks(db, sid)
    decks = _filter_decks(all_decks, source, stage, subject, course_id, deck_id)
    # 未加入的系统卡组只展示卡组本身，不把卡片放进复习队列与全部卡片表。
    active_ids = [d["id"] for d in decks if d["scope"] == "personal" or d["joined"]]
    now = int(time.time())
    cards = [_card_view(item, now)
             for item in _load_student_cards(db, sid, active_ids)]

    # 聚焦卡组：显式 deck 优先；混合模式不聚焦；否则按到期、新卡、卡片总量推荐。
    def _focus_rank(deck):
        scoped = [c for c in cards if c["deck_id"] == deck["id"]]
        due = sum(1 for c in scoped
                  if c["state"] in ("learning", "relearning", "review")
                  and not c["suspended"] and flashcard_utils.is_due(c, now))
        new = sum(1 for c in scoped if c["state"] == "new" and not c["suspended"])
        return (-due, -new, -len(scoped), deck["name"])

    if deck_id:
        focus_deck = next((d for d in decks if d["id"] == deck_id), None)
    elif mode == "mixed":
        focus_deck = None
    else:
        candidates = [d for d in decks if d["id"] in active_ids]
        focus_deck = min(candidates, key=_focus_rank) if candidates else None

    if mode == "mixed":
        scope_cards = cards
        scope_deck_id = None
    elif focus_deck:
        scope_cards = [c for c in cards if c["deck_id"] == focus_deck["id"]]
        scope_deck_id = focus_deck["id"]
    elif deck_id:
        # 指定了不存在或未加入的卡组：保持空队列，不回退成全部卡组。
        scope_cards = []
        scope_deck_id = deck_id
    else:
        scope_cards = cards
        scope_deck_id = None

    # 今日队列：到期学习卡 → 到期复习卡 → 新卡（按当前范围计算每日上限）
    learning_due = [c for c in scope_cards
                    if c["state"] in ("learning", "relearning") and flashcard_utils.is_due(c, now)]
    review_due = [c for c in scope_cards
                  if c["state"] == "review" and flashcard_utils.is_due(c, now)]
    day_start = int(datetime.now().replace(hour=0, minute=0, second=0,
                                           microsecond=0).timestamp())
    if scope_deck_id:
        new_studied = db.execute(
            "SELECT COUNT(*) FROM student_flashcard_reviews r "
            "JOIN flashcards c ON c.id=r.card_id "
            "WHERE r.student_id=? AND r.prev_state='new' AND r.reviewed_at>=? "
            "AND c.deck_id=?",
            (sid, day_start, scope_deck_id)).fetchone()[0]
    else:
        new_studied = db.execute(
            "SELECT COUNT(*) FROM student_flashcard_reviews "
            "WHERE student_id=? AND prev_state='new' AND reviewed_at>=?",
            (sid, day_start)).fetchone()[0]
    new_limit = max(0, flashcard_utils.DAILY_NEW_LIMIT - new_studied)
    new_cards = [c for c in scope_cards
                 if c["state"] == "new" and not c["suspended"]][:new_limit]
    queue = learning_due + review_due + new_cards
    for item in queue:
        item["previews"] = flashcard_utils.preview_labels(item, now)

    if scope_deck_id:
        activity = db.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN r.rating='again' THEN 1 ELSE 0 END) AS again "
            "FROM student_flashcard_reviews r "
            "JOIN flashcards c ON c.id=r.card_id "
            "WHERE r.student_id=? AND r.reviewed_at>=? AND c.deck_id=?",
            (sid, day_start, scope_deck_id)).fetchone()
    else:
        activity = db.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN rating='again' THEN 1 ELSE 0 END) AS again "
            "FROM student_flashcard_reviews WHERE student_id=? AND reviewed_at>=?",
            (sid, day_start)).fetchone()
    reviewed_today = int(activity["total"] or 0)
    accuracy = (round((reviewed_today - int(activity["again"] or 0)) * 100 / reviewed_today)
                if reviewed_today else None)
    mastered = sum(1 for c in scope_cards
                   if c["state"] == "review" and not c["suspended"]
                   and c["interval_days"] >= flashcard_utils.MATURE_INTERVAL_DAYS)
    stats = {"total": len(scope_cards), "due": len(learning_due) + len(review_due),
             "reviewed_today": reviewed_today, "accuracy": accuracy,
             "new": len(new_cards), "new_limit": new_limit,
             "mastered": mastered,
             "suspended": sum(1 for c in scope_cards if c["suspended"]),
             "decks": len(decks), "joined": sum(1 for d in all_decks if d["joined"])}

    subjects = sorted({d["subject"] for d in all_decks if d["subject"]})
    stages = sorted({d["stage"] for d in all_decks if d["stage"]})
    courses = {}
    for deck in all_decks:
        if deck["course_id"] and deck["course_name"]:
            courses[deck["course_id"]] = deck["course_name"]
    return render_template(
        "student_cards.html", cards=scope_cards, queue=queue, decks=decks, all_decks=all_decks,
        subjects=subjects, stages=stages, courses=sorted(courses.items(), key=lambda kv: kv[1]),
        source=source, stage=stage, subject=subject, course_id=course_id, deck_id=deck_id,
        focus_deck=dict(focus_deck) if focus_deck else None,
        focus_deck_id=focus_deck["id"] if focus_deck else deck_id,
        mode=mode, total_cards=len(cards),
        stats=stats, sample_card=_sample_card(), sample_tsv=flashcard_utils.SAMPLE_TSV)


def _sample_card():
    """示例卡片（不入库）：与真实卡片同样消毒，保证页面渲染效果一致。"""
    return {
        "front_html": flashcard_utils.sanitize_html(flashcard_utils.SAMPLE_CARD["front"]),
        "back_html": flashcard_utils.sanitize_html(flashcard_utils.SAMPLE_CARD["back"]),
        "tags": flashcard_utils.SAMPLE_CARD["tags"],
    }


@_routes.route("/student/cards/import", methods=["GET", "POST"])
@role_required("student")
def student_cards_import():
    """批量导入 TSV 到个人卡组：同一卡组内按内容哈希去重。"""
    db = get_db()
    sid = g.user["id"]
    decks = _personal_decks(db, sid)
    if request.method == "GET":
        deck_id = _flashcard_int_arg("deck")
        return render_template("student_cards_import.html", decks=decks,
                               selected_deck_id=deck_id,
                               template_text=flashcard_utils.DEFAULT_TSV_TEMPLATE,
                               sample_tsv=flashcard_utils.SAMPLE_TSV)
    deck_id = request.form.get("deck_id", "").strip()
    new_deck_name = _flashcard_form("new_deck_name", flashcard_utils.MAX_DECK_NAME_CHARS)
    subject = _flashcard_form("subject", flashcard_utils.MAX_SUBJECT_CHARS)
    stage = _flashcard_form("stage", 20)
    if new_deck_name or not deck_id:
        deck = _ensure_personal_deck(db, sid, new_deck_name or subject or "我的导入",
                                     subject=subject, stage=stage)
        deck_id = deck["id"]
    else:
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
            (deck_id, sid)).fetchone()
        if not deck:
            flash("目标卡组不存在或不属于你。")
            return redirect(url_for("student_cards_import"))
    upload = request.files.get("file")
    if upload and upload.filename:
        try:
            text = upload.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("文件不是 UTF-8 编码，请另存为 UTF-8 后再导入。")
            return redirect(url_for("student_cards_import", deck=deck_id))
    else:
        text = request.form.get("content") or ""
    cards, errors = flashcard_utils.parse_tsv(text)
    if not cards:
        for message in errors[:5] or ["没有可导入的卡片。"]:
            flash(message)
        return redirect(url_for("student_cards_import", deck=deck_id))
    added, skipped = _store_import_cards(db, deck_id, cards)
    db.commit()
    message = f"已导入 {added} 张卡片到「{deck['name']}」"
    if skipped:
        message += f"，跳过 {skipped} 张重复卡片"
    if errors:
        message += f"，跳过 {len(errors)} 处格式问题：" + "；".join(errors[:3])
    flash(message)
    quality = _flashcard_lint_messages(cards)
    if quality:
        flash("质量提示：" + "；".join(quality))
    return redirect(url_for("student_cards", deck=deck_id, source="personal"))


@_routes.route("/student/cards/sample.tsv")
@role_required("student")
def student_cards_sample():
    """下载单张示例卡片（TSV），可修改后手动导入。"""
    return Response(
        flashcard_utils.SAMPLE_TSV,
        mimetype="text/tab-separated-values; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=flashcard-sample.tsv"})


@_routes.route("/student/cards/template.tsv")
@role_required("student")
def student_cards_template():
    """下载默认 TSV 模板（表头 + 知识点考查式示例）。"""
    return Response(
        flashcard_utils.DEFAULT_TSV_TEMPLATE,
        mimetype="text/tab-separated-values; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=flashcards-template.tsv"})


def _flashcard_redirect(**extra):
    args = {}
    for key in ("source", "stage", "subject", "course", "deck", "mode"):
        value = request.form.get(key)
        if value:
            args[key] = value
    args.update(extra)
    return redirect(url_for("student_cards", **args))


@_routes.route("/student/cards/<int:card_id>/review", methods=["POST"])
@role_required("student")
def student_cards_review(card_id):
    """按四档评分（again/hard/good/easy）推进调度并写入复习日志。"""
    rating = request.form.get("rating") or request.form.get("action") or ""
    if rating == "mastered":  # 兼容旧前端
        rating = "good"
    if rating not in flashcard_utils.RATINGS:
        flash("未知的复习操作。")
        return _flashcard_redirect()
    db = get_db()
    sid = g.user["id"]
    if not _student_can_access_card(db, sid, card_id):
        flash("卡片不存在、已下架或尚未加入该卡组。")
        return _flashcard_redirect()
    state = db.execute(
        "SELECT * FROM student_flashcard_states WHERE student_id=? AND card_id=?",
        (sid, card_id)).fetchone()
    card = dict(state) if state else {
        "state": "new", "step": 0, "interval_days": 0, "ease": flashcard_utils.INITIAL_EASE,
        "due_at": None, "reps": 0, "lapses": 0, "suspended": 0}
    if card.get("suspended"):
        flash("该卡片已暂停，恢复后才能复习。")
        return _flashcard_redirect()
    now = int(time.time())
    result = flashcard_utils.schedule(card, rating, now)
    lapses = int(card["lapses"] or 0)
    if rating == "again" and card["state"] == "review":
        lapses += 1
    reps = int(card["reps"] or 0) + 1
    db.execute(
        "INSERT INTO student_flashcard_states(student_id,card_id,state,step,interval_days,"
        "ease,due_at,reps,lapses,suspended,last_reviewed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,0,CURRENT_TIMESTAMP) "
        "ON CONFLICT(student_id,card_id) DO UPDATE SET "
        "state=excluded.state, step=excluded.step, interval_days=excluded.interval_days, "
        "ease=excluded.ease, due_at=excluded.due_at, reps=excluded.reps, "
        "lapses=excluded.lapses, last_reviewed_at=CURRENT_TIMESTAMP, "
        "updated_at=CURRENT_TIMESTAMP",
        (sid, card_id, result["state"], result["step"], result["interval_days"],
         result["ease"], result["due_at"], reps, lapses))
    db.execute(
        "INSERT INTO student_flashcard_reviews(card_id,student_id,rating,prev_state,next_state,"
        "prev_interval_days,next_interval_days,ease_before,ease_after,reviewed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (card_id, sid, rating, card["state"], result["state"],
         card["interval_days"], result["interval_days"], card["ease"], result["ease"], now))
    db.commit()
    return _flashcard_redirect()


@_routes.route("/student/cards/<int:card_id>/suspend", methods=["POST"])
@role_required("student")
def student_cards_suspend(card_id):
    """暂停/恢复卡片：暂停后不进入今日队列，保留全部复习记录。"""
    action = request.form.get("action") or "suspend"
    if action not in ("suspend", "resume"):
        flash("未知的暂停操作。")
        return _flashcard_redirect()
    db = get_db()
    sid = g.user["id"]
    if not _student_can_access_card(db, sid, card_id):
        flash("卡片不存在或无权操作。")
        return _flashcard_redirect()
    db.execute(
        "INSERT INTO student_flashcard_states(student_id,card_id,suspended) VALUES(?,?,?) "
        "ON CONFLICT(student_id,card_id) DO UPDATE SET suspended=excluded.suspended, "
        "updated_at=CURRENT_TIMESTAMP",
        (sid, card_id, 1 if action == "suspend" else 0))
    db.commit()
    flash("已暂停该卡片。" if action == "suspend" else "已恢复该卡片。")
    return _flashcard_redirect()


@_routes.route("/student/cards/<int:card_id>/delete", methods=["POST"])
@role_required("student")
def student_cards_delete(card_id):
    """只允许删除自己个人卡组里的卡片；系统卡组请用暂停或复制。"""
    db = get_db()
    sid = g.user["id"]
    row = db.execute(
        "SELECT c.note_id, d.scope, d.owner_id FROM flashcards c "
        "JOIN flashcard_decks d ON d.id=c.deck_id WHERE c.id=?", (card_id,)).fetchone()
    if not row or row["scope"] != "personal" or row["owner_id"] != sid:
        flash("系统卡片不能删除；可暂停，或复制到我的卡组后修改。")
        return _flashcard_redirect()
    db.execute("DELETE FROM student_flashcard_reviews WHERE card_id=?", (card_id,))
    db.execute("DELETE FROM student_flashcard_states WHERE card_id=?", (card_id,))
    db.execute("DELETE FROM flashcards WHERE id=?", (card_id,))
    remaining = db.execute("SELECT COUNT(*) FROM flashcards WHERE note_id=?",
                           (row["note_id"],)).fetchone()[0]
    if not remaining:
        db.execute("DELETE FROM flashcard_notes WHERE id=?", (row["note_id"],))
    db.commit()
    flash("卡片已删除。")
    return _flashcard_redirect()


@_routes.route("/student/cards/decks", methods=["POST"])
@role_required("student")
def student_cards_deck_create():
    """新建个人卡组；名称在同一学生的个人卡组内唯一。"""
    name = _flashcard_form("name", flashcard_utils.MAX_DECK_NAME_CHARS)
    if not name:
        flash("卡组名称不能为空。")
        return _flashcard_redirect()
    db = get_db()
    _ensure_personal_deck(db, g.user["id"], name,
                          subject=_flashcard_form("subject", flashcard_utils.MAX_SUBJECT_CHARS),
                          stage=_flashcard_form("stage", 20))
    flash(f"已创建卡组「{name}」。")
    return _flashcard_redirect(source="personal")


@_routes.route("/student/cards/decks/<int:deck_id>/delete", methods=["POST"])
@role_required("student")
def student_cards_deck_delete(deck_id):
    """删除自己的个人卡组及其中的卡片；系统卡组只能暂停或退出。"""
    db = get_db()
    sid = g.user["id"]
    deck = db.execute(
        "SELECT d.id, d.name, "
        "(SELECT COUNT(*) FROM flashcards c WHERE c.deck_id=d.id) AS card_count "
        "FROM flashcard_decks d WHERE d.id=? AND d.scope='personal' AND d.owner_id=?",
        (deck_id, sid)).fetchone()
    if not deck:
        flash("卡组不存在或不属于你。")
        return _flashcard_redirect(source="personal")
    card_ids = [row["id"] for row in db.execute(
        "SELECT id FROM flashcards WHERE deck_id=?", (deck_id,))]
    if card_ids:
        marks = ",".join("?" * len(card_ids))
        db.execute(f"DELETE FROM student_flashcard_reviews WHERE card_id IN ({marks})", card_ids)
        db.execute(f"DELETE FROM student_flashcard_states WHERE card_id IN ({marks})", card_ids)
        db.execute(f"DELETE FROM flashcards WHERE id IN ({marks})", card_ids)
    db.execute("DELETE FROM flashcard_notes WHERE deck_id=?", (deck_id,))
    db.execute("DELETE FROM flashcard_decks WHERE id=?", (deck_id,))
    db.commit()
    suffix = f"及其中的 {deck['card_count']} 张卡片" if deck["card_count"] else ""
    flash(f"已删除卡组「{deck['name']}」{suffix}。")
    return _flashcard_redirect(source="personal")


@_routes.route("/student/cards/decks/<int:deck_id>/join", methods=["POST"])
@role_required("student")
def student_cards_deck_join(deck_id):
    """加入/退出系统卡组；课程卡组已由选课自动加入。"""
    action = request.form.get("action") or "join"
    db = get_db()
    deck = db.execute(
        "SELECT * FROM flashcard_decks WHERE id=? AND scope='system' AND status='published'",
        (deck_id,)).fetchone()
    if not deck:
        flash("卡组不存在或未发布。")
        return _flashcard_redirect()
    if deck["course_id"]:
        enrolled = db.execute(
            "SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
            (deck["course_id"], g.user["id"])).fetchone()
        if not enrolled:
            flash("该卡组属于你未选的课程，不能加入。")
            return _flashcard_redirect()
        if action == "leave":
            flash("课程卡组随选课自动加入，不能手动退出。")
            return _flashcard_redirect()
    if action == "leave":
        db.execute("DELETE FROM student_deck_subscriptions WHERE student_id=? AND deck_id=?",
                   (g.user["id"], deck_id))
        flash("已退出该卡组，学习进度会保留。")
    else:
        db.execute("INSERT OR IGNORE INTO student_deck_subscriptions(student_id,deck_id) "
                   "VALUES(?,?)", (g.user["id"], deck_id))
        flash("已加入该卡组。")
    db.commit()
    return _flashcard_redirect()


@_routes.route("/student/cards/new", methods=["GET", "POST"])
@role_required("student")
def student_cards_new():
    """手动创建一张个人卡片。"""
    db = get_db()
    sid = g.user["id"]
    decks = _personal_decks(db, sid)
    if request.method == "GET":
        return render_template("student_cards_form.html", card=None, decks=decks,
                               stage_choices=flashcard_utils.STAGES,
                               selected_deck_id=_flashcard_int_arg("deck"))
    front = request.form.get("front") or ""
    back = request.form.get("back") or ""
    tags = _flashcard_form("tags", flashcard_utils.MAX_TAGS_CHARS)
    deck_id = request.form.get("deck_id", "").strip()
    new_deck_name = _flashcard_form("new_deck_name", flashcard_utils.MAX_DECK_NAME_CHARS)
    if new_deck_name or not deck_id:
        deck = _ensure_personal_deck(
            db, sid, new_deck_name or "我的导入",
            subject=_flashcard_form("subject", flashcard_utils.MAX_SUBJECT_CHARS),
            stage=_flashcard_form("stage", 20))
        deck_id = deck["id"]
    else:
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
            (deck_id, sid)).fetchone()
        if not deck:
            flash("目标卡组不存在或不属于你。")
            return redirect(url_for("student_cards_new"))
    front_html = flashcard_utils.sanitize_html(front)
    back_html = flashcard_utils.sanitize_html(back)
    if not flashcard_utils.plain_text(front_html, 0) or not flashcard_utils.plain_text(back_html, 0):
        flash("正面和背面都不能为空。")
        return render_template("student_cards_form.html", card=None, decks=decks,
                               stage_choices=flashcard_utils.STAGES,
                               selected_deck_id=int(deck_id), form=request.form)
    digest = flashcard_utils.content_hash(front_html, back_html)
    duplicated = db.execute(
        "SELECT 1 FROM flashcards WHERE deck_id=? AND content_hash=?",
        (deck_id, digest)).fetchone()
    if duplicated:
        flash("这个卡组里已经有相同的卡片了。")
        return redirect(url_for("student_cards", deck=deck_id, source="personal"))
    note = db.execute(
        "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
        "VALUES(?,?,?,?,'manual')", (deck_id, front_html, back_html, tags))
    position = db.execute(
        "SELECT COALESCE(MAX(position),0)+1 FROM flashcards WHERE deck_id=?",
        (deck_id,)).fetchone()[0]
    db.execute(
        "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
        "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
        (note.lastrowid, deck_id, front_html, back_html, digest,
         secrets.token_hex(12), position))
    db.commit()
    quality = flashcard_utils.lint_card(front_html, back_html)
    if quality:
        flash("质量提示：" + "；".join(quality))
    flash(f"已创建卡片到「{deck['name']}」。")
    return redirect(url_for("student_cards", deck=deck_id, source="personal"))


@_routes.route("/student/cards/<int:card_id>/edit", methods=["GET", "POST"])
@role_required("student")
def student_cards_edit(card_id):
    """编辑个人卡片内容；调度状态按 card_id 保留。"""
    db = get_db()
    sid = g.user["id"]
    row = db.execute(
        "SELECT c.*, d.name AS deck_name, d.scope, d.owner_id AS deck_owner "
        "FROM flashcards c JOIN flashcard_decks d ON d.id=c.deck_id WHERE c.id=?",
        (card_id,)).fetchone()
    if not row or row["scope"] != "personal" or row["deck_owner"] != sid:
        flash("只能编辑自己卡组里的卡片。")
        return _flashcard_redirect()
    decks = _personal_decks(db, sid)
    if request.method == "GET":
        card = dict(row)
        card["tags"] = db.execute("SELECT tags FROM flashcard_notes WHERE id=?",
                                  (row["note_id"],)).fetchone()["tags"]
        return render_template("student_cards_form.html", card=card, decks=decks,
                               stage_choices=flashcard_utils.STAGES,
                               selected_deck_id=row["deck_id"])
    front_html = flashcard_utils.sanitize_html(request.form.get("front") or "")
    back_html = flashcard_utils.sanitize_html(request.form.get("back") or "")
    tags = _flashcard_form("tags", flashcard_utils.MAX_TAGS_CHARS)
    if not flashcard_utils.plain_text(front_html, 0) or not flashcard_utils.plain_text(back_html, 0):
        flash("正面和背面都不能为空。")
        return redirect(url_for("student_cards_edit", card_id=card_id))
    digest = flashcard_utils.content_hash(front_html, back_html)
    duplicated = db.execute(
        "SELECT 1 FROM flashcards WHERE deck_id=? AND content_hash=? AND id<>?",
        (row["deck_id"], digest, card_id)).fetchone()
    if duplicated:
        flash("这个卡组里已经有相同的卡片了。")
        return redirect(url_for("student_cards_edit", card_id=card_id))
    db.execute("UPDATE flashcard_notes SET front_html=?, back_html=?, tags=?, "
               "updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (front_html, back_html, tags, row["note_id"]))
    db.execute("UPDATE flashcards SET front_html=?, back_html=?, content_hash=? WHERE id=?",
               (front_html, back_html, digest, card_id))
    db.commit()
    flash("卡片已更新，学习进度保留。")
    return redirect(url_for("student_cards", deck=row["deck_id"], source="personal"))


@_routes.route("/student/cards/<int:card_id>/copy", methods=["POST"])
@role_required("student")
def student_cards_copy(card_id):
    """把系统卡片复制到个人卡组，便于按自己的理解改写。"""
    db = get_db()
    sid = g.user["id"]
    if not _student_can_access_card(db, sid, card_id):
        flash("卡片不存在或无权复制。")
        return _flashcard_redirect()
    row = db.execute(
        "SELECT c.*, n.tags, d.subject FROM flashcards c "
        "JOIN flashcard_notes n ON n.id=c.note_id "
        "JOIN flashcard_decks d ON d.id=c.deck_id WHERE c.id=?", (card_id,)).fetchone()
    deck_id = request.form.get("deck_id", "").strip()
    if deck_id:
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
            (deck_id, sid)).fetchone()
    else:
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE scope='personal' AND owner_id=? "
            "AND subject=? ORDER BY id LIMIT 1", (sid, row["subject"])).fetchone()
        if not deck:
            deck = _ensure_personal_deck(db, sid, "我的导入", subject=row["subject"])
    if not deck:
        flash("目标卡组不存在。")
        return _flashcard_redirect()
    digest = flashcard_utils.content_hash(row["front_html"], row["back_html"])
    exists = db.execute("SELECT 1 FROM flashcards WHERE deck_id=? AND content_hash=?",
                        (deck["id"], digest)).fetchone()
    if exists:
        flash("该卡组里已有相同卡片。")
        return _flashcard_redirect()
    note = db.execute(
        "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
        "VALUES(?,?,?,?,'manual')",
        (deck["id"], row["front_html"], row["back_html"], row["tags"]))
    position = db.execute(
        "SELECT COALESCE(MAX(position),0)+1 FROM flashcards WHERE deck_id=?",
        (deck["id"],)).fetchone()[0]
    db.execute(
        "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
        "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
        (note.lastrowid, deck["id"], row["front_html"], row["back_html"], digest,
         secrets.token_hex(12), position))
    db.commit()
    flash(f"已复制到「{deck['name']}」，可自由编辑。")
    return _flashcard_redirect(source="personal")


def _admin_flashcard_redirect(deck_id=None):
    args = {"deck": deck_id} if deck_id else {}
    return redirect(url_for("admin_flashcards", **args))


@_routes.route("/admin/flashcards")
@role_required("admin", "teacher")
def admin_flashcards():
    """系统卡片：教师/管理员编辑主数据，管理员导入、发布与下架。"""
    db = get_db()
    decks = db.execute(
        "SELECT d.*, co.name AS course_name, "
        " (SELECT COUNT(*) FROM flashcards c WHERE c.deck_id=d.id) AS card_count "
        "FROM flashcard_decks d LEFT JOIN courses co ON co.id=d.course_id "
        "WHERE d.scope='system' ORDER BY d.status, d.subject, d.name").fetchall()
    deck_id = _flashcard_int_arg("deck")
    selected_deck = next((dict(d) for d in decks if d["id"] == deck_id), None)
    if deck_id and not selected_deck:
        abort(404)
    cards = []
    deck_summary = None
    if deck_id:
        now = int(time.time())
        card_rows = db.execute(
            "SELECT c.id, c.deck_id, c.front_html, c.back_html, c.content_hash, c.uid, "
            "c.source_anki_card_id, c.card_type, c.chapter_path, c.keywords_json, "
            "c.easy_mistake_tip, c.ai_provider, c.ai_model, c.kg_node_id, "
            "c.position AS sort_order, n.tags, n.updated_at AS updated_at, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id) AS learner_count, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id AND s.state='new') AS new_count, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id AND s.state IN ('learning','relearning')) AS learning_count, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id AND s.state='review') AS review_count, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id AND s.suspended=1) AS suspended_count, "
            " (SELECT COUNT(*) FROM student_flashcard_states s WHERE s.card_id=c.id AND s.state<>'new' "
            "   AND s.suspended=0 AND (s.due_at IS NULL OR s.due_at<=?)) AS due_count, "
            " (SELECT COALESCE(SUM(s.lapses),0) FROM student_flashcard_states s WHERE s.card_id=c.id) AS lapse_total, "
            " (SELECT COUNT(*) FROM student_flashcard_reviews r WHERE r.card_id=c.id) AS review_total, "
            " (SELECT COUNT(*) FROM student_flashcard_reviews r WHERE r.card_id=c.id AND r.rating='again') AS again_total "
            "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
            "WHERE c.deck_id=? ORDER BY c.position, c.id", (now, deck_id)).fetchall()
        for row in card_rows:
            card = dict(row)
            card["version"] = anki_dedup.card_version(card)
            card["type_label"] = anki_utils.CARD_TYPES.get(card["card_type"], card["card_type"])
            try:
                card["keywords"] = anki_utils.keywords_list(card.get("keywords_json") or "[]")
            except anki_utils.AnkiError:
                card["keywords"] = []
            card["tag_list"] = (card.get("tags") or "").split()
            card["is_anki_source"] = bool(card["source_anki_card_id"])
            card["edit_url"] = url_for("admin_flashcards_card_edit", card_id=card["id"])
            card["anki_url"] = (
                url_for("anki.detail", deck_id=selected_deck["source_anki_deck_id"])
                + f"#card-{card['source_anki_card_id']}"
                if card["is_anki_source"] and selected_deck["source_anki_deck_id"] else "")
            cards.append(card)
        state = db.execute(
            "SELECT COUNT(DISTINCT s.student_id) AS learners, COUNT(s.card_id) AS state_rows, "
            " COALESCE(SUM(s.reps),0) AS reps, COALESCE(SUM(s.lapses),0) AS lapses "
            "FROM student_flashcard_states s JOIN flashcards c ON c.id=s.card_id "
            "WHERE c.deck_id=?", (deck_id,)).fetchone()
        reviews = db.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN r.rating='again' THEN 1 ELSE 0 END),0) AS again "
            "FROM student_flashcard_reviews r JOIN flashcards c ON c.id=r.card_id "
            "WHERE c.deck_id=?", (deck_id,)).fetchone()
        deck_summary = {
            "learners": state["learners"], "state_rows": state["state_rows"],
            "reps": state["reps"], "lapses": state["lapses"],
            "reviews": reviews["total"], "again": reviews["again"],
            "again_rate": (round(reviews["again"] * 100.0 / reviews["total"], 1)
                           if reviews["total"] else None),
        }
    return render_template("admin_flashcards.html", decks=decks, courses=_course_options(db),
                           stage_choices=flashcard_utils.STAGES, selected_deck_id=deck_id,
                           selected_deck=selected_deck, vendors=ai_marks.AI_VENDORS,
                           cards=cards, card_types=anki_utils.CARD_TYPES, deck_summary=deck_summary,
                           sample_tsv=flashcard_utils.SAMPLE_TSV)


def _system_flashcard_edit_row(db, card_id):
    row = db.execute(
        "SELECT c.*,n.tags AS tags,n.updated_at AS updated_at,c.position AS sort_order,"
        "d.subject,d.grade_term,d.kg_graph_id,d.name AS deck_name,d.source_anki_deck_id "
        "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
        "JOIN flashcard_decks d ON d.id=c.deck_id "
        "WHERE c.id=? AND d.scope='system'", (card_id,)).fetchone()
    return dict(row) if row else None


def _system_card_duplicate_snapshot(matches, card):
    payload = {
        "card": {key: card.get(key) for key in (
            "card_type", "chapter_path", "front_html", "back_html", "keywords_json",
            "easy_mistake_tip", "ai_provider", "ai_model", "tags")},
        "matches": [{key: match.get(key) for key in (
            "target_ref", "version", "duplicate_status", "similarity")}
            for match in matches],
    }
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


@_routes.route("/admin/flashcards/cards/<int:card_id>/edit", methods=["GET", "POST"])
@role_required("admin", "teacher")
def admin_flashcards_card_edit(card_id):
    """Edit native canonical system cards; Anki-linked cards use their source editor."""
    db = get_db()
    original = _system_flashcard_edit_row(db, card_id)
    if not original:
        abort(404)
    if original["source_anki_card_id"]:
        source = db.execute(
            "SELECT deck_id FROM anki_cards WHERE id=?", (original["source_anki_card_id"],)
        ).fetchone()
        if not source:
            abort(409, description="Anki 来源卡片不存在，请先核对来源映射")
        return redirect(url_for("anki.detail", deck_id=source["deck_id"]) +
                        f"#card-{original['source_anki_card_id']}")

    def render(card, error="", status=200, duplicates=None, duplicate_snapshot=""):
        card = dict(card)
        card["keywords_text"] = card.get("keywords_text") or "，".join(
            anki_utils.keywords_list(card.get("keywords_json", [])))
        return render_template(
            "admin_flashcard_card_edit.html", card=card, error=error,
            duplicates=duplicates or [], duplicate_snapshot=duplicate_snapshot,
            card_types=anki_utils.CARD_TYPES, vendors=ai_marks.AI_VENDORS,
        ), status

    original_version = anki_utils.card_version(original)
    original["version"] = original_version
    if request.method == "GET":
        return render(original, duplicate_snapshot="")
    if request.mimetype not in ("application/x-www-form-urlencoded", "multipart/form-data"):
        abort(415, description="卡片编辑仅接受 Web 表单")
    if request.form.get("version") != original_version:
        abort(409, description="卡片已被修改，请刷新后重新编辑")
    raw = {
        "card_type": request.form.get("card_type"),
        "chapter_path": request.form.get("chapter_path", ""),
        "front_html": request.form.get("front_html", ""),
        "back_html": request.form.get("back_html", ""),
        "keywords": request.form.get("keywords", ""),
        "easy_mistake_tip": request.form.get("easy_mistake_tip", ""),
        "ai_provider": request.form.get("ai_provider", ""),
        "ai_model": request.form.get("ai_model", ""),
        "tags": request.form.get("tags", ""),
    }
    requested_card_type = raw["card_type"]
    keep_basic_type = requested_card_type == "basic"
    if keep_basic_type:
        raw["card_type"] = "concept_location"
    try:
        card = anki_utils.normalize_card(raw)
    except anki_utils.AnkiError as exc:
        raw["card_type"] = requested_card_type
        return render({**original, **raw, "keywords_text": raw["keywords"]}, str(exc), 400)
    if keep_basic_type:
        card["card_type"] = "basic"

    db.commit()
    db.execute("BEGIN IMMEDIATE")
    current = _system_flashcard_edit_row(db, card_id)
    if not current or current["source_anki_card_id"] or anki_utils.card_version(current) != original_version:
        db.rollback()
        abort(409, description="卡片或来源状态已变化，请刷新后重试")
    checked = anki_dedup.check_cards_duplicates(
        current["subject"], current["grade_term"], [card], current["deck_id"], db=db,
        target_deck_kind="flashcard", allow_flashcard_overwrite=True)[0]
    duplicates = [match for match in checked["matches"]
                  if match.get("target_ref") != f"flashcard:{card_id}"]
    duplicate_snapshot = _system_card_duplicate_snapshot(duplicates, card)
    if duplicates and (request.form.get("confirm_duplicates") != "1"
                       or request.form.get("duplicate_snapshot") != duplicate_snapshot):
        db.rollback()
        edited = {**original, **card, "keywords_text": "，".join(
            anki_utils.keywords_list(card["keywords_json"]))}
        return render(edited, "编辑后与其他系统卡存在相似项；请核对并勾选确认后再保存。",
                      409, duplicates, duplicate_snapshot)

    now = beijing_wall_now().isoformat(sep=" ", timespec="seconds")
    content_hash = flashcard_utils.content_hash(card["front_html"], card["back_html"])
    kg_node_id = anki_utils.link_node(db, current["kg_graph_id"], card)
    db.execute(
        "UPDATE flashcard_notes SET front_html=?,back_html=?,tags=?,updated_at=? WHERE id=?",
        (card["front_html"], card["back_html"], card["tags"], now, current["note_id"]))
    db.execute(
        "UPDATE flashcards SET front_html=?,back_html=?,content_hash=?,card_type=?,chapter_path=?,"
        "keywords_json=?,easy_mistake_tip=?,kg_node_id=?,ai_provider=?,ai_model=?,"
        "normalized_front_hash=?,normalized_front_text=? WHERE id=?",
        (card["front_html"], card["back_html"], content_hash, card["card_type"],
         card["chapter_path"], card["keywords_json"], card["easy_mistake_tip"], kg_node_id,
         card["ai_provider"], card["ai_model"], card["normalized_front_hash"],
         card["normalized_front_text"], card_id))
    db.execute("UPDATE flashcard_decks SET version=version+1,updated_at=? WHERE id=?",
               (now, current["deck_id"]))
    db.commit()
    flash("系统卡片已更新，UID 与学生复习进度保留。")
    return _admin_flashcard_redirect(current["deck_id"])


@_routes.route("/admin/flashcards/decks/<int:deck_id>/export/<format>")
@role_required("admin", "teacher")
def admin_flashcards_deck_export(deck_id, format):
    """Export a native canonical system deck using the public Anki formats."""
    if format not in ("tsv", "apkg"):
        abort(404)
    db = get_db()
    row = db.execute(
        "SELECT * FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)
    ).fetchone()
    if not row:
        abort(404)
    deck = dict(row, title=row["name"])
    cards = [dict(card) for card in db.execute(
        "SELECT c.*,n.tags FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
        "WHERE c.deck_id=? ORDER BY c.position,c.id", (deck_id,))]
    content = (anki_utils.export_tsv(deck, cards) if format == "tsv"
               else anki_utils.export_apkg(deck, cards))
    return send_file(
        io.BytesIO(content), as_attachment=True,
        download_name=f"system-cards-{deck_id}.{format}",
        mimetype=("text/tab-separated-values; charset=utf-8" if format == "tsv"
                  else "application/octet-stream"), max_age=0)


@_routes.route("/admin/flashcards/decks/<int:deck_id>/update", methods=["POST"])
@role_required("admin", "teacher")
def admin_flashcards_deck_update(deck_id):
    """编辑系统卡组主数据；不重建卡片或重置学生进度。"""
    if request.mimetype not in ("application/x-www-form-urlencoded", "multipart/form-data"):
        abort(415, description="卡组编辑仅接受 Web 界面表单")
    db = get_db()
    if not db.execute("SELECT 1 FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)).fetchone():
        abort(404)
    version = request.form.get("version", type=int)
    if version is None:
        abort(400, description="请从编辑表单提交卡组版本")
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        card_decks.update_system_deck_metadata(db, deck_id, request.form, version)
        db.commit()
    except card_decks.DeckMetadataConflict as exc:
        db.rollback()
        abort(409, description=str(exc))
    except card_decks.DeckMetadataError as exc:
        db.rollback()
        abort(400, description=str(exc))
    except BaseException:
        db.rollback()
        raise
    flash("卡组主数据已保存，卡片与学生复习进度保留。")
    return _admin_flashcard_redirect(deck_id)


@_routes.route("/admin/flashcards/decks", methods=["POST"])
@role_required("admin", "teacher")
def admin_flashcards_deck_create():
    """创建系统卡组，初始为草稿，导入内容后手动发布。"""
    name = _flashcard_form("name", flashcard_utils.MAX_DECK_NAME_CHARS)
    if not name:
        flash("卡组名称不能为空。")
        return _admin_flashcard_redirect()
    stage = _flashcard_form("stage", 20)
    subject = _flashcard_form("subject", flashcard_utils.MAX_SUBJECT_CHARS)
    course_raw = request.form.get("course_id", "").strip()
    course_id = int(course_raw) if course_raw.isdigit() else None
    if course_id and not get_db().execute("SELECT 1 FROM courses WHERE id=?",
                                          (course_id,)).fetchone():
        course_id = None
    db = get_db()
    existing = db.execute(
        "SELECT 1 FROM flashcard_decks WHERE scope='system' AND name=?", (name,)).fetchone()
    if existing:
        flash("已有同名系统卡组。")
        return _admin_flashcard_redirect()
    cur = db.execute(
        "INSERT INTO flashcard_decks(scope,owner_id,name,description,subject,stage,course_id,status) "
        "VALUES('system',NULL,?,?,?,?,?,'draft')",
        (name, _flashcard_form("description", 200), subject, stage, course_id))
    db.commit()
    flash(f"已创建系统卡组「{name}」，导入卡片后发布。")
    return _admin_flashcard_redirect(cur.lastrowid)


@_routes.route("/admin/flashcards/decks/<int:deck_id>/import", methods=["POST"])
@role_required("admin", "teacher")
def admin_flashcards_deck_import(deck_id):
    """向系统卡组导入 TSV；同卡组内按内容哈希去重。"""
    db = get_db()
    deck = db.execute(
        "SELECT * FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)).fetchone()
    if not deck:
        flash("系统卡组不存在。")
        return _admin_flashcard_redirect()
    upload = request.files.get("file")
    if upload and upload.filename:
        try:
            text = upload.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("文件不是 UTF-8 编码，请另存为 UTF-8 后再导入。")
            return _admin_flashcard_redirect(deck_id)
    else:
        text = request.form.get("content") or ""
    cards, errors = flashcard_utils.parse_tsv(text)
    if not cards:
        for message in errors[:5] or ["没有可导入的卡片。"]:
            flash(message)
        return _admin_flashcard_redirect(deck_id)
    added, skipped = _store_import_cards(db, deck_id, cards, source="system")
    db.execute("UPDATE flashcard_decks SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (deck_id,))
    db.commit()
    message = f"已向「{deck['name']}」导入 {added} 张卡片"
    if skipped:
        message += f"，跳过 {skipped} 张重复卡片"
    if errors:
        message += f"，跳过 {len(errors)} 处格式问题"
    flash(message)
    quality = _flashcard_lint_messages(cards)
    if quality:
        flash("质量提示：" + "；".join(quality))
    return _admin_flashcard_redirect(deck_id)


@_routes.route("/admin/flashcards/decks/<int:deck_id>/publish", methods=["POST"])
@role_required("admin", "teacher")
def admin_flashcards_deck_publish(deck_id):
    """发布系统卡组：至少一张卡，版本号 +1，已订阅学生的进度不受影响。"""
    db = get_db()
    count = db.execute("SELECT COUNT(*) FROM flashcards WHERE deck_id=?",
                       (deck_id,)).fetchone()[0]
    if not count:
        flash("空卡组不能发布，请先导入卡片。")
        return _admin_flashcard_redirect(deck_id)
    db.execute("UPDATE flashcard_decks SET status='published', version=version+1, "
               "updated_at=CURRENT_TIMESTAMP WHERE id=? AND scope='system'", (deck_id,))
    db.commit()
    flash("系统卡组已发布，所有学生可见。")
    return _admin_flashcard_redirect(deck_id)


@_routes.route("/admin/flashcards/decks/<int:deck_id>/archive", methods=["POST"])
@role_required("admin", "teacher")
def admin_flashcards_deck_archive(deck_id):
    """下架系统卡组：保留内容与学生进度，只是不再出现在学生端。"""
    db = get_db()
    db.execute("UPDATE flashcard_decks SET status='archived', updated_at=CURRENT_TIMESTAMP "
               "WHERE id=? AND scope='system'", (deck_id,))
    db.commit()
    flash("系统卡组已下架。")
    return _admin_flashcard_redirect(deck_id)


@_routes.route("/student")
@role_required("student")
def student_home():
    db = get_db()
    courses = db.execute("""
        SELECT c.id, c.name, c.created_at
        FROM courses c
        JOIN enrollments e ON e.course_id=c.id AND e.student_id=?
        ORDER BY c.id DESC""", (g.user["id"],)).fetchall()
    lectures = db.execute("""
        SELECT h.*, c.name AS course_name,
          (SELECT COUNT(*) FROM submissions s
            WHERE s.lecture_id=h.id AND s.student_id=?) AS my_subs,
          (SELECT s.id FROM submissions s
            WHERE s.lecture_id=h.id AND s.student_id=?
            ORDER BY s.id DESC LIMIT 1) AS last_sub_id,
          (SELECT s.status FROM submissions s
             WHERE s.lecture_id=h.id AND s.student_id=?
             ORDER BY s.id DESC LIMIT 1) AS raw_my_status,
          (SELECT s.report_published FROM submissions s
             WHERE s.lecture_id=h.id AND s.student_id=?
             ORDER BY s.id DESC LIMIT 1) AS my_report_published
        FROM lectures h
        JOIN courses c ON c.id=h.course_id
        JOIN enrollments e ON e.course_id=c.id AND e.student_id=?
        ORDER BY h.title COLLATE NOCASE, h.id""",
        (g.user["id"],) * 5).fetchall()
    lectures = [dict(row) for row in lectures]
    for lecture in lectures:
        lecture["my_status"] = (
            "待公布" if lecture["raw_my_status"] == "已批改" and not lecture["my_report_published"]
            else lecture["raw_my_status"])
    acc_by = _accuracy_by_submission(db, [h["last_sub_id"] for h in lectures])
    grading_active_ids = {
        r["submission_id"] for r in db.execute(
            "SELECT o.submission_id FROM ai_operations o "
            "JOIN submissions s ON s.id=o.submission_id "
            "WHERE s.student_id=? AND o.operation_type='grade' "
            "AND o.status IN ('queued','running') "
            "AND o.id=(SELECT MAX(x.id) FROM ai_operations x "
            " WHERE x.submission_id=o.submission_id AND x.operation_type='grade')",
            (g.user["id"],))
    }
    by_course = {}
    for h in lectures:
        by_course.setdefault(h["course_id"], []).append(h)
    # 每个课程一个折叠块：作业未提交数 = 还没有任何一次提交的作业数
    course_groups = [{
        "course": c,
        "lectures": by_course.get(c["id"], []),
        "pending": sum(1 for h in by_course.get(c["id"], []) if not h["my_subs"]),
    } for c in courses]
    due_soon_tasks, overdue_tasks = _student_deadline_tasks(lectures)
    exams = db.execute("""
        SELECT x.*, c.name AS course_name, s.score, s.comment,
               COALESCE(s.status,'pending') AS score_status
        FROM exams x
        JOIN courses c ON c.id=x.course_id
        JOIN enrollments e ON e.course_id=c.id AND e.student_id=?
        LEFT JOIN exam_scores s ON s.exam_id=x.id AND s.student_id=?
        ORDER BY x.id DESC""", (g.user["id"], g.user["id"])).fetchall()
    # 学习概览统计
    overview = _student_overview_stats(db, g.user["id"], lectures)
    next_action = _student_home_priority_action(overdue_tasks, due_soon_tasks, overview)
    return render_template("student_home.html", course_groups=course_groups,
                           exams=exams, acc_by=acc_by,
                           grading_active_ids=grading_active_ids,
                           due_soon_tasks=due_soon_tasks, overdue_tasks=overdue_tasks,
                           next_action=next_action,
                           deadline_window_days=STUDENT_DEADLINE_WINDOW_DAYS,
                           overview=overview,
                           bank_counts=student_bank_service.notebook_counts(db, g.user["id"]))


@_routes.route("/student/lecture/<oid:hid>", methods=["GET", "POST"])
@role_required("student")
def student_lecture_page(hid):
    hw = student_lecture(hid)
    db = get_db()
    if request.method == "POST":
        files = [f for f in (request.files.getlist("files") or request.files.getlist("file"))
                 if f and f.filename]
        existing_ids = [row[0] for row in db.execute(
            "SELECT id FROM submissions WHERE lecture_id=? AND student_id=? ORDER BY id",
            (hid, g.user["id"]))]
        attempt_offset = (_submission_attempt_offset(db, hid, g.user["id"])
                          if existing_ids else 0)
        if not files:
            flash("请选择要提交的作业图片或 PDF")
        elif any(_submission_grade_active(db, sid) for sid in existing_ids):
            flash("这份作业正在批改中，已暂时锁定；请稍后回来再提交新的版本。")
        elif len(files) > 20:
            flash("一次最多提交 20 个文件，请合并或分次提交")
        elif existing_ids and request.form.get("confirm_replace") != "1":
            flash(f"本讲已有 {len(existing_ids)} 份历史提交；请确认覆盖全部历史版本后重新提交。")
        else:
            # 先统一校验，避免部分文件已落盘后才发现格式不对
            try:
                prepared = [(f, _validate_upload(f)) for f in files]
            except ValueError as e:
                flash(str(e))
                return redirect(url_for("student_lecture_page", hid=hid))
            names = [save_upload(f, hw["course_id"], hid, g.user["id"], filename=fname)
                     for f, fname in prepared]
            stored = names[0] if len(names) == 1 else json.dumps(names, ensure_ascii=False)
            if existing_ids:
                deletion.delete_submissions(
                    db, "lecture_id=? AND student_id=?", (hid, g.user["id"]))
            cur = db.execute("INSERT INTO submissions(lecture_id,student_id,file_path,prior_attempts) "
                             "VALUES(?,?,?,?)",
                             (hid, g.user["id"], stored, attempt_offset))
            db.commit()
            sid = cur.lastrowid
            replaced = f"已覆盖本讲 {len(existing_ids)} 份历史提交；" if existing_ids else ""
            if _auto_enqueue_submission(sid):
                flash(f"{replaced}提交成功（{len(names)} 个文件），已自动进入批改队列；"
                      "批改期间作业暂时锁定，完成后可回来修改提交。")
            else:
                flash(f"{replaced}提交成功（{len(names)} 个文件），等待老师批改")
        return redirect(url_for("student_lecture_page", hid=hid))
    subs = [dict(row) for row in db.execute(
        "SELECT * FROM submissions WHERE lecture_id=? AND student_id=? "
        "ORDER BY id DESC", (hid, g.user["id"])).fetchall()]
    for submission in subs:
        verdicts = db.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN verdict='对' THEN 1 ELSE 0 END) AS n_right, "
            "SUM(CASE WHEN verdict='半对' THEN 1 ELSE 0 END) AS n_partial, "
            "SUM(CASE WHEN verdict='错' THEN 1 ELSE 0 END) AS n_wrong, "
            "SUM(CASE WHEN verdict='无法判定' THEN 1 ELSE 0 END) AS n_unknown "
            "FROM questions WHERE submission_id=?", (submission["id"],)).fetchone()
        submission.update(dict(verdicts))
        submission["accuracy_text"] = accuracy_text(
            verdicts["n_right"], verdicts["n_partial"], verdicts["n_wrong"], verdicts["total"])
    # 只有一键发布后的最新提交才向学生公开逐题明细；不依赖 score（默认定性批改时 score 为空）。
    latest = subs[0] if subs else None
    # 人工复核完成只标记教师端状态；学生侧报告与逐题内容统一由 report_published 控制。
    revealed = bool(latest) and bool(latest["report_published"])
    items = []
    if revealed:
        items = [dict(row) for row in db.execute(
            "SELECT * FROM questions WHERE submission_id=? ORDER BY id",
            (latest["id"],)).fetchall()]
        try:
            candidates = json.loads(hw["scope_candidates"] or "[]")
            selected = set(json.loads(hw["scope_selected"] or "[]"))
        except (TypeError, ValueError):
            candidates, selected = [], set()
        stems_by_no = {str(item["no"]): str(item.get("combined_stem") or item.get("stem") or "")
                       for item in _scope_items(candidates, selected)}
        for item in items:
            item["stem"] = stems_by_no.get(str(item.get("no") or ""), "")
        question_groups = _group_submission_questions(items, candidates, selected)
    else:
        question_groups = []
    locked = bool(latest) and _submission_grade_active(db, latest["id"])
    for submission in subs:
        submission["student_status"] = (
            "待公布" if submission["status"] == "已批改" and not submission["report_published"]
            else submission["status"])
    # 判断课程是否关联知识图谱，且本讲有标签
    has_kg = bool(_course_graph_ids(db, hw["course_id"])) and bool(
        tag_utils.lecture_tags_by_key(db, hid))
    return render_template("student_lecture.html", hw=hw, subs=subs, items=items,
                           question_groups=question_groups,
                           revealed=revealed, locked=locked,
                           has_kg=has_kg,
                           auto_grade_limit=_grading_queue.attempt_limit(hw["teacher_id"]))


def _latest_submission_id(db, lecture_id, student_id):
    row = db.execute("SELECT id FROM submissions WHERE lecture_id=? AND student_id=? "
                     "ORDER BY id DESC LIMIT 1", (lecture_id, student_id)).fetchone()
    return row["id"] if row else None


def _submission_attempt_offset(db, lecture_id, student_id):
    """覆盖历史记录时保留该学生已消耗的自动批阅次数，避免借覆盖重置额度。"""
    row = db.execute(
        "SELECT COUNT(*) AS n,COALESCE(MAX(prior_attempts),0) AS prior "
        "FROM submissions WHERE lecture_id=? AND student_id=?",
        (lecture_id, student_id)).fetchone()
    return int(row["n"] or 0) + int(row["prior"] or 0)


# ---------- 工具 ----------

def demo_questions(count=6, scope_items=None):
    """演示模式：生成占位批阅结果，用于没有 AI 接口时体验流程。"""
    items = scope_items or [{"no": str(i)} for i in range(1, count + 1)]
    return [{"no": str(item.get("no") or i),
             "ocr": f"（演示模式）第 {item.get('no') or i} 项 OCR 占位文本，请手动修改成学生实际作答。",
             "standard_answer": f"（演示模式）请在此填写第 {item.get('no') or i} 项的标准答案。",
             "verdict": "半对", "comment": "（演示模式）请手动核对并修改。"}
            for i, item in enumerate(items, 1)]


def _build_summary(questions, weak_points, evaluation, errors):
    """判定分布与正确率一律由后端按题汇总，不依赖模型跨批统计。"""
    right = [q["no"] for q in questions if q.get("verdict") == "对"]
    partial = [q["no"] for q in questions if q.get("verdict") == "半对"]
    wrong = [q["no"] for q in questions if q.get("verdict") == "错"]
    unknown = [q["no"] for q in questions if q.get("verdict") == "无法判定"]
    return {
        "accuracy": accuracy_text(len(right), len(partial), len(wrong), len(questions)),
        "total": len(questions),
        "right": right,
        "partial": partial,
        "wrong": wrong,
        "unknown": unknown,
        "weak_points": weak_points,
        "evaluation": evaluation,
        "errors": errors,
    }


def run_grading(teacher_id, file_name, answer_pdf="", scope="", answer_pages=None,
                prompt="", usage_hook=None, scope_items=None):
    """批阅入口：学生作业与标准答案整份交给支持 PDF 的模型，一次返回逐题结果。

    prompt 为本课程选定的批阅提示词正文；为空时用系统内置默认提示词。
    """
    if get_setting(teacher_id, "ai_demo") == "1":
        questions = demo_questions(scope_items=scope_items)
        return {"questions": questions,
                "summary": _build_summary(questions, [], "演示模式：未调用 AI。", []),
                "errors": [], "error": "", "demo": True}

    api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
    api_key = get_setting(teacher_id, "ai_api_key")
    model = get_setting(teacher_id, "ai_model")
    if not api_url or not api_key or not model:
        return {"questions": [], "summary": {}, "errors": [],
                "error": "尚未配置 AI 接口。可以先勾选「演示模式」体验完整流程，或到「AI 设置」填写接口地址、密钥与模型。"}

    extra = scope or ""
    student_paths = [os.path.join(_upload_dir(), p) for p in
                     (file_name if isinstance(file_name, (list, tuple)) else [file_name])]
    gen = grade_pdf_submission(
        student_paths,
        os.path.join(_upload_dir(), answer_pdf) if answer_pdf else "",
        api_url, api_key, model,
        extra=extra, answer_pages=answer_pages, prompt=prompt, usage_hook=usage_hook,
        max_tokens=_get_max_tokens(teacher_id, "max_tokens_grading"))
    gen["summary"] = _build_summary(gen["questions"], gen.get("weak_points") or [],
                                    gen.get("evaluation", ""), gen.get("errors") or [])
    if not gen.get("error"):
        # 真实调用了模型，记录本次批阅所用模型，供页面展示与后续筛选。
        gen["model"] = model
    return gen


DEFAULT_CALC_TOLERANCE = 2.0


def _row_calc_tolerance(row):
    """从课程/作业行中读取合理误差百分比；缺失或非法时返回 0。"""
    if row is None:
        return 0.0
    try:
        value = float(row["calc_tolerance"] or 0)
    except (KeyError, IndexError, TypeError, ValueError):
        return 0.0
    return value if value > 0 else 0.0


def _effective_calc_tolerance(course=None, lecture=None):
    """生效的化学计算合理误差：作业优先，其次课程，最后系统默认 2%。"""
    return (_row_calc_tolerance(lecture) or _row_calc_tolerance(course)
            or DEFAULT_CALC_TOLERANCE)


def _parse_calc_tolerance(raw, fallback=0.0):
    """解析表单提交的合理误差百分比；留空表示沿用上层默认（存 0）。"""
    text = (raw or "").strip()
    if not text:
        return 0.0
    try:
        value = float(text)
    except (TypeError, ValueError):
        return fallback
    return value if 0 < value <= 100 else fallback


def _scope_instruction(hw, tolerance_pct=None):
    """传入独立批改项编号及母题/小问题干，供模型核对学生答案页。"""
    try:
        keys = json.loads(hw["scope_selected"] or "[]")
        cands = json.loads(hw["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        return ""
    picked = _scope_items(cands, keys)
    if not picked:
        return ""
    counts = {}
    for c in picked:
        counts[c.get("no")] = counts.get(c.get("no"), 0) + 1
    labels = []
    for c in picked:
        no = str(c.get("no", "")).strip()
        label = f"{no}（{c.get('hint')}）" if counts[no] > 1 and c.get("hint") else no
        stem = str(c.get("combined_stem") or c.get("stem") or "").strip()
        source_numbers = [str(value).strip() for value in
                          (c.get("parent_source_no"), c.get("source_no"))
                          if str(value or "").strip()]
        source_numbers = list(dict.fromkeys(source_numbers))
        source_note = f"（原卷题号/小问：{' / '.join(source_numbers)}）" if source_numbers else ""
        if stem:
            text = f"{label}{source_note}：参考母题及本批改项题干「{stem[:3000]}"
            text += ("…" if len(stem) > 3000 else "") + "」"
        else:
            text = f"{label}{source_note}：参考题干缺失"
        if c.get("parent_no"):
            text += f"（归属母题 {c['parent_no']}）"
        labels.append(text)
    text = ("本作业作业范围中的独立批改项及题干如下：\n- " + "\n- ".join(labels) + "\n"
            "请每个编号分别输出一条批改结果，只批阅清单中的编号，范围之外不得输出；"
            "同一母题的多个小问必须逐问独立判断，不要合并，也不要为母题另输出一条结果。"
            "题干匹配时结合母题公共条件和小问题干与学生作答一起核对。"
            "对每个批改项必须先将学生 PDF 页上的原卷题号、小问题号及题干/关键条件"
            "与参考题干比对；"
            "只有题干可确认对应时才填写学生页码。参考题干缺失或匹配不确定时 student_page=0，"
            "page_match 填 uncertain 或 not_found，并判为无法判定，提示人工核对原卷。"
            "不得仅按题号、答案结果或相邻题推断页面。范围内确实没有作答时，仍按未作答处理。")
    if tolerance_pct:
        text += (f"\n化学计算题合理误差：本讲统一把最终数值相对误差 ≤{tolerance_pct:g}% 视为「在合理范围内」。"
                 "学生结果与该范围一致时判「对」，评语写作“误差在合理范围内（约 x%）”，"
                 "不得写成“与标准答案一致”；超出该范围时判「错」或「半对」，"
                 "并尽量回溯学生手写计算过程，指出从哪一步开始出现数值偏差"
                 "（如某一步的物质的量、浓度或质量计算），把偏差位置写入本题评语。")
    return text


# ---------- 批改报告（Markdown） ----------

def generate_report(db, sub_id, teacher_id, reuse=False, operation=None):
    """按当前逐题结果生成/刷新一份 Markdown 批改报告，返回报告文本。

    reuse=True 时沿用上次由 AI 生成的评价段落，只重算表格与统计（保存批改时不额外调模型）。
    operation 由调用方的任务队列传入时，复用其 usage_hook 且不再自行创建 ai_operation。
    """
    sub = db.execute("""
        SELECT s.*, u.display_name, l.title AS lecture_title, l.course_id
        FROM submissions s JOIN users u ON u.id=s.student_id
        JOIN lectures l ON l.id=s.lecture_id WHERE s.id=?""", (sub_id,)).fetchone()
    if not sub:
        return ""
    questions = db.execute("SELECT * FROM questions WHERE submission_id=? ORDER BY id",
                           (sub_id,)).fetchall()
    candidate_row = db.execute("SELECT scope_candidates FROM lectures WHERE id=?",
                               (sub["lecture_id"],)).fetchone()
    try:
        report_scope_items = _scope_items(json.loads(candidate_row["scope_candidates"] or "[]"))
    except (TypeError, ValueError):
        report_scope_items = []
    report_scope_by_no = {str(item["no"]): item for item in report_scope_items}
    difficulty_by_no = tag_utils.question_difficulty_map(
        db, sub["lecture_id"])["by_no"]
    report_questions = []
    for question in questions:
        item = report_scope_by_no.get(str(question["no"] or ""), {})
        report_question = dict(question)
        report_question["parent_no"] = item.get("parent_no", "")
        report_question["parent_stem"] = item.get("parent_stem", "")
        report_question["stem"] = item.get("stem", "")
        assessment = difficulty_by_no.get(str(question["no"] or ""))
        report_question["difficulty"] = assessment["rating"] if assessment else None
        report_questions.append(report_question)
    kg_diag = _kg_diagnosis(db, sub) if questions else None
    kg_context = _kg_diagnosis_text(kg_diag) if kg_diag else ""
    kg_question_context = _kg_question_diagnosis_text(kg_diag)
    completion_error = None
    summary = _json_or_none(sub["ai_summary"]) or {}
    detail = _json_or_none(sub["report_detail"]) or {} if reuse else {}
    if not detail and questions and get_setting(teacher_id, "ai_demo") != "1":
        # 自动生成报告评语也遵守闲时设置（手动点击"生成新的总评"也会经过这里）
        block = _offpeak_block_if_enabled(teacher_id)
        if not block:
            api_url = get_setting(teacher_id, "ai_api_url").rstrip("/")
            api_key = get_setting(teacher_id, "ai_api_key")
            model = get_setting(teacher_id, "ai_model")
            course = db.execute("SELECT c.report_prompt_id FROM courses c "
                                "JOIN lectures l ON l.course_id=c.id WHERE l.id=?",
                                (sub["lecture_id"],)).fetchone()
            if api_url and api_key and model:
                if operation is None:
                    operation = _start_ai_operation(
                        teacher_id, "report_generate", model, course_id=sub["course_id"],
                        lecture_id=sub["lecture_id"], submission_id=sub_id)
                try:
                    detail = ai_report_comment(
                        report_questions,
                        active_weak_points(summary.get("weak_points") or [], report_questions),
                        summary.get("evaluation", ""), api_url, api_key, model,
                        prompt=_prompt_content("report", course["report_prompt_id"] if course else 0),
                        usage_hook=operation["usage_hook"],
                        max_tokens=_get_max_tokens(teacher_id, "max_tokens_report"),
                        kg_context=kg_context,
                        kg_question_context=kg_question_context)
                except Exception as e:
                    completion_error = str(e)
                    log.exception("生成报告评语异常 submission=%s by=%s", sub_id, teacher_id)
                    # 不中断报告生成：AI 评语失败时，报告仍包含表格与统计
                    detail = {}
                completion_error = completion_error or ("" if detail else "AI 未返回可用的报告评价")
    try:
        created = _parse_display_time(sub["created_at"], "UTC")
        stamp = created.astimezone(BEIJING_TZ) if created else None
        if stamp is None:
            raise ValueError("invalid submission timestamp")
        date_label = f"{stamp.month}月{stamp.day}日"
    except (TypeError, ValueError):
        date_label = ""
    md = build_report_md(sub["display_name"], sub["lecture_title"], date_label,
                         report_questions, summary, detail,
                         kg_diagnosis=kg_diag)
    if sub["review_skipped"]:
        lines = md.splitlines()
        notice = "> ⚠️ 本报告由 AI 自动批阅生成，人工复核已跳过；发布前请在此页检查报告内容。"
        md = "\n".join([lines[0], "", notice, *lines[1:]]) if lines else notice + "\n"
    if completion_error:
        # AI 评价请求失败时保留旧报告；没有旧报告时保持空值，供界面显示“生成”。
        _finish_ai_operation(operation, "failed", completion_error)
    else:
        was_published = bool(sub["report_published"])
        db.execute("UPDATE submissions SET report_md=?, report_detail=?, report_published=0 WHERE id=?",
                   (md, json.dumps(detail, ensure_ascii=False) if detail else "", sub_id))
        db.commit()
        if was_published:
            # A newly generated report is a draft, and its old public weak-point
            # contribution must disappear until a teacher explicitly republishes.
            current_sub = db.execute("SELECT * FROM submissions WHERE id=?", (sub_id,)).fetchone()
            try:
                _update_student_weak_points(db, current_sub)
            except Exception:
                log.exception("撤回旧报告发布后的薄弱点同步失败 submission=%s", sub_id)
        if operation:
            _finish_ai_operation(operation, "success")
    return md


_TAG_NOISE_RE = re.compile(r"[\s\u3000（）()【】\[\]{}·、,，.。:：;；\"'“”‘’\-—_/]+")


def _tag_key(text):
    """标签/节点名归一化：忽略空白、括号、常见标点与全半角差异。"""
    return _TAG_NOISE_RE.sub("", str(text or "")).lower()


def _kg_match_node(nodes, name_to_node, tag):
    """知识点标签 -> 图谱节点。

    顺序：原名精确 -> 归一化精确 -> 包含关系（取覆盖最长且明显更优的候选）
    -> 字符相似度兜底。名称来自不同 AI 流程，常出现空格、括号、俗称差异。
    返回 (node, match_type)；match_type 用于日志与教师端排查。
    """
    node = name_to_node.get(tag)
    if node:
        return node, "exact"
    key = _tag_key(tag)
    if not key or len(key) < 2:
        return None, "no_match"
    candidates = []
    for n in nodes:
        nkey = _tag_key(n["name"])
        if not nkey or len(nkey) < 2:
            continue
        if nkey == key:
            return n, "normalized"
        if nkey in key:
            candidates.append((n, "tag_contains_node", len(nkey) / len(key)))
        elif key in nkey:
            candidates.append((n, "node_contains_tag", len(key) / len(nkey)))
    if candidates:
        candidates.sort(key=lambda c: c[2], reverse=True)
        best, kind, score = candidates[0]
        # 多个候选接近时宁可不匹配，也不要把学生挂到错误的节点上
        if len(candidates) == 1 or score - candidates[1][2] >= 0.12:
            return best, kind
    best_node, best_ratio = None, 0.0
    for n in nodes:
        nkey = _tag_key(n["name"])
        if not nkey:
            continue
        ratio = difflib.SequenceMatcher(None, key, nkey).ratio()
        if ratio > best_ratio:
            best_node, best_ratio = n, ratio
    if best_node is not None and best_ratio >= 0.86:
        return best_node, "similar"
    return None, "no_match"


def _course_tag_links(db, course_id):
    """老师手动绑定的 标签 -> 节点，优先于自动匹配。"""
    return {r["tag"]: {"graph_id": r["graph_id"], "node_id": r["node_id"]}
            for r in db.execute(
                "SELECT graph_id,node_id,tag FROM tag_node_links WHERE course_id=?",
                (course_id,))}


def _resolve_tag_node(db, course_id, nodes, name_to_node, tag, links=None,
                      node_by_id=None):
    """优先使用老师绑定，其次自动匹配；返回 (node, match_type)。"""
    if links is None:
        links = _course_tag_links(db, course_id)
    link = links.get(tag)
    if link:
        node = (node_by_id or {}).get(link["node_id"])
        if node is not None:
            return node, "manual"
    return _kg_match_node(nodes, name_to_node, tag)


WEAK_AUTO_REVIEW_STREAK = 2


def _weak_latest_attempts(db, student_id, course_id=None):
    """每个 (作业, 题号) 取学生最近一次提交的判定，并带上该讲该题的全部标签。

    同一题重复提交只算一次，避免重批把累计计数放大。
    """
    return tag_utils.latest_published_attempts(db, student_id, course_id)


def _weak_tag_totals(attempts):
    """按标签累计最近判定，返回 {tag: [对, 半对, 错, 总数]}。"""
    return tag_utils.verdict_tag_totals(attempts)


def _update_student_weak_points(db, submission):
    """公开结果变更后，基于已发布提交的逐题判定与标签更新学生薄弱点记录。

    - 只有真正出现错/半对的知识点才新建记录；全对不产生薄弱点
    - 计数写入与展示同一口径：跨作业累计、每题最近一次判定
    - 本次全对时累计 right_streak；连续 WEAK_AUTO_REVIEW_STREAK 讲全对
      自动从 weak 收敛为 reviewed（mastered 仍需学生自己确认）
    - 同一讲重复发布保留学生设定的状态；后续作业再错才回退为 weak
    """
    if not submission:
        return
    student_id = submission["student_id"]
    lecture_id = submission["lecture_id"]
    sub_id = submission["id"]
    hw = db.execute("SELECT course_id FROM lectures WHERE id=?", (lecture_id,)).fetchone()
    if not hw:
        return
    course_id = hw["course_id"]

    questions = db.execute(
        "SELECT no, verdict FROM questions WHERE submission_id=? ORDER BY id",
        (sub_id,)).fetchall()
    if not questions:
        return

    tags_rows = db.execute(
        "SELECT question_no, tag FROM question_tags WHERE lecture_id=? ORDER BY id",
        (lecture_id,)).fetchall()
    if not tags_rows:
        return
    tag_to_qnos = {}
    for r in tags_rows:
        tag_to_qnos.setdefault(r["tag"], []).append(r["question_no"])

    gids = [r["graph_id"] for r in db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?",
        (course_id,))]
    nodes = []
    name_to_node = {}
    if gids:
        ph = ",".join("?" * len(gids))
        nodes = db.execute(
            f"SELECT * FROM kg_nodes WHERE graph_id IN ({ph})", gids).fetchall()
        name_to_node = {n["name"]: n for n in nodes}
    node_by_id = {n["id"]: n for n in nodes}
    links = _course_tag_links(db, course_id)

    now = db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    attempts = _weak_latest_attempts(db, student_id, course_id)
    totals = _weak_tag_totals(attempts + tag_utils.exam_tag_attempts(db, student_id, course_id))
    lecture_totals, latest_source = {}, {}
    for attempt in attempts:
        for tag in attempt["tags"]:
            perf = lecture_totals.setdefault(
                (attempt["lecture_id"], tag), [0, 0, 0, 0])
            perf[3] += 1
            if attempt["verdict"] == "对":
                perf[0] += 1
            elif attempt["verdict"] == "半对":
                perf[1] += 1
            elif attempt["verdict"] == "错":
                perf[2] += 1
            latest_source[tag] = max(latest_source.get(tag, 0), attempt["submission_id"])

    for tag, qnos in tag_to_qnos.items():
        right, partial, wrong, total = lecture_totals.get(
            (lecture_id, tag), [0, 0, 0, 0])
        # 计数字段与展示口径一致：跨讲累计、每题最近一次判定
        right_c, partial_c, wrong_c, total_c = totals.get(tag, [0, 0, 0, 0])
        source_submission_id = latest_source.get(tag, 0)
        node = None
        if nodes:
            node, _ = _resolve_tag_node(db, course_id, nodes, name_to_node, tag,
                                        links, node_by_id)
        node_name = node["name"] if node else ""
        definition = (node["definition"] or "") if node else ""
        graph_id = node["graph_id"] if node else 0
        node_id = node["id"] if node else 0

        existing = db.execute(
            "SELECT * FROM student_weak_points WHERE student_id=? AND course_id=? AND tag=?",
            (student_id, course_id, tag)).fetchone()
        if not total_c and not existing:
            continue
        if existing:
            new_status = existing["status"]
            streak = existing["right_streak"] or 0
            if not total_c:
                # 撤回了该学生最后一个已发布的相关提交，图谱中不再显示此点。
                new_status = "removed"
                streak = 0
            elif total == 0:
                # 本讲当前没有公开记录，但其他已公开作业仍贡献累计数据。
                pass
            elif wrong or partial:
                # 同一讲反复重批保留学生设定的状态；后续作业再次做错则回退为薄弱
                if new_status in ("reviewed", "mastered", "removed") \
                        and ((existing["status_lecture_id"] or 0) != lecture_id
                             or (new_status == "removed"
                                 and not existing["source_submission_id"])):
                    new_status = "weak"
                streak = 0
            else:
                streak += 1
                if new_status == "weak" and streak >= WEAK_AUTO_REVIEW_STREAK:
                    new_status = "reviewed"
            anchor = existing["status_lecture_id"] or 0
            if new_status == "weak" or new_status != existing["status"]:
                anchor = lecture_id
            db.execute(
                "UPDATE student_weak_points SET graph_id=?, node_id=?, node_name=?, "
                "definition=?, source_submission_id=?, status=?, wrong_count=?, "
                "partial_count=?, right_count=?, total_count=?, right_streak=?, "
                "last_seen_at=?, status_lecture_id=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=?",
                (graph_id, node_id, node_name, definition, source_submission_id, new_status,
                 wrong_c, partial_c, right_c, total_c, streak, now, anchor,
                 existing["id"]))
        else:
            # 全对不产生薄弱点：只有真实出现过错/半对才建档
            if not (wrong_c or partial_c):
                continue
            db.execute(
                "INSERT INTO student_weak_points(student_id,course_id,graph_id,node_id,"
                "tag,node_name,definition,source_submission_id,status,wrong_count,"
                "partial_count,right_count,total_count,right_streak,last_seen_at,"
                "status_lecture_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (student_id, course_id, graph_id, node_id, tag, node_name, definition,
                 source_submission_id, "weak", wrong_c, partial_c, right_c, total_c,
                 0, now, lecture_id))
    db.commit()


def _kg_weakness_chains(db, course_id, weak_tag_names):
    """基于课程挂载的 KG，为一组薄弱知识点标签生成「前置 -> 薄弱」知识链文本。

    供横向/纵向知识点分析的 prompt 注入，让 AI 能引用真实的图谱依赖关系做归因。
    返回多行文本；无 KG、无匹配或无前置关系时返回空字符串。
    """
    if not weak_tag_names:
        return ""
    graph_rows = db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?",
        (course_id,)).fetchall()
    if not graph_rows:
        return ""
    graph_ids = [g["graph_id"] for g in graph_rows]
    ph = ",".join("?" * len(graph_ids))
    nodes = db.execute(
        f"SELECT id,graph_id,name,definition FROM kg_nodes WHERE graph_id IN ({ph})",
        graph_ids).fetchall()
    if not nodes:
        return ""
    name_to_node = {n["name"]: n for n in nodes}
    node_by_id = {n["id"]: n for n in nodes}
    links = _course_tag_links(db, course_id)
    lines = []
    for tag in sorted(set(weak_tag_names)):
        node, _ = _resolve_tag_node(db, course_id, nodes, name_to_node, tag,
                                    links, node_by_id)
        if not node:
            continue
        neighbors = kg_utils.concept_neighbors(db, node["graph_id"], node["id"])
        prereqs = (neighbors or {}).get("prerequisites", [])
        if prereqs:
            pre_names = "、".join(p["name"] for p in prereqs[:5])
            lines.append(f"- {tag}（图谱节点：{node['name']}）：前置依赖 {pre_names}")
        else:
            lines.append(f"- {tag}（图谱节点：{node['name']}）：图谱中无前置依赖，属基础概念")
    return "\n".join(lines)


def _student_kg_longitudinal_context(db, course_id, weak_stats):
    """Align one student's repeated weak topics and lecture evidence to real KG edges."""
    weak_stats = [row for row in (weak_stats or [])
                  if row.get("n_wrong") or row.get("n_partial")]
    if not weak_stats:
        return "没有跨作业重复错/半对知识点可供图谱关联。"
    graph_rows = db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?",
        (course_id,)).fetchall()
    if not graph_rows:
        return "本课程未挂载知识图谱；以下重复失分只依据作业数据，不推断知识依赖。"
    graph_ids = [row["graph_id"] for row in graph_rows]
    marks = ",".join("?" * len(graph_ids))
    nodes = db.execute(
        f"SELECT id,graph_id,name,definition FROM kg_nodes WHERE graph_id IN ({marks})",
        graph_ids).fetchall()
    if not nodes:
        return "课程已挂载图谱，但图谱没有可匹配节点；仅依据作业数据分析重复失分。"
    name_to_node = {row["name"]: row for row in nodes}
    node_by_id = {row["id"]: row for row in nodes}
    links = _course_tag_links(db, course_id)
    mapped = []
    for row in weak_stats:
        node, match_type = _resolve_tag_node(
            db, course_id, nodes, name_to_node, row.get("tag", ""),
            links=links, node_by_id=node_by_id)
        if node:
            mapped.append((row, node, match_type))
    if not mapped:
        return "课程图谱中没有可匹配的重复薄弱点；不对标签与图谱关系作推断。"

    weak_nodes = {(node["graph_id"], node["id"]): row for row, node, _ in mapped}
    lines = ["以下仅列真实匹配到的图谱节点和直接前置/后续关系；图谱依赖不等同于已证实的学生因果。"]
    for row, node, match_type in mapped[:20]:
        evidence = [item for item in row.get("lecture_results", [])
                    if item.get("wrong") or item.get("partial")]
        episodes = "; ".join(
            f"{item.get('lecture') or '作业'}（错{item.get('wrong', 0)}、半对{item.get('partial', 0)}"
            f"/{item.get('total', 0)}，错/半对比例{item.get('error_rate', 0)}%）"
            for item in evidence)
        lines.append(
            f"- 重复薄弱点「{row.get('tag')}」→ 图谱节点「{node['name']}」（匹配:{match_type}）；"
            f"作业证据：{episodes or '见累计统计'}；累计错{row.get('n_wrong', 0)}、"
            f"半对{row.get('n_partial', 0)}、涉及{row.get('n_lectures', 0)}讲。")
        neighbors = kg_utils.concept_neighbors(db, node["graph_id"], node["id"]) or {}
        prereqs = neighbors.get("prerequisites", [])
        dependents = neighbors.get("dependents", [])
        relations = []
        for direction, related_nodes in (("前置", prereqs), ("后续", dependents)):
            for related in related_nodes[:8]:
                related_row = weak_nodes.get((node["graph_id"], related.get("id")))
                if related_row:
                    related_evidence = "; ".join(
                        f"{item.get('lecture')}（错{item.get('wrong', 0)}/半对{item.get('partial', 0)}）"
                        for item in related_row.get("lecture_results", [])
                        if item.get("wrong") or item.get("partial"))
                    if direction == "前置":
                        relations.append(
                            f"「{related.get('name')}」→「{node['name']}」"
                            f"（该前置点也在{related_evidence or '其他作业'}反复失分）")
                    else:
                        relations.append(
                            f"「{node['name']}」→「{related.get('name')}」"
                            f"（该后续薄弱点在{related_evidence or '其他作业'}反复失分）")
        if relations:
            lines.append("  图谱关联的其他重复薄弱点：" + "；".join(relations) + "。")
        elif prereqs:
            lines.append("  图谱前置节点：" + "、".join(
                item.get("name", "") for item in prereqs[:5]) + "；未发现其他已观测到的重复薄弱节点直接相连。")
        else:
            lines.append("  图谱中无直接前置关系，不能据此推断更深层原因。")
    return "\n".join(lines)


def _kg_diagnosis(db, sub):
    """按题目 × 图谱知识点生成报告矩阵，并保留薄弱前置知识诊断。"""
    lecture = db.execute("SELECT course_id FROM lectures WHERE id=?",
                         (sub["lecture_id"],)).fetchone()
    if not lecture:
        return None
    graph_rows = db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?",
        (lecture["course_id"],)).fetchall()
    if not graph_rows:
        return None
    graph_ids = [g["graph_id"] for g in graph_rows]

    questions = db.execute(
        "SELECT id,no,verdict,note,ai_comment,ocr_text,standard_answer "
        "FROM questions WHERE submission_id=? ORDER BY id",
        (sub["id"],)).fetchall()
    if not questions:
        return None

    # 本作业的知识标签，按题号关联学生逐题结果。
    tag_rows = db.execute(
        "SELECT question_key,question_no AS qkey,tag FROM question_tags WHERE lecture_id=?",
        (sub["lecture_id"],)).fetchall()
    if not tag_rows:
        return None
    qkey_to_tags = {}
    for t in tag_rows:
        if t["tag"] not in qkey_to_tags.setdefault(t["qkey"], []):
            qkey_to_tags[t["qkey"]].append(t["tag"])

    # 学生在每个知识点上的判定分布
    tag_perf = {}
    for q in questions:
        for tag in qkey_to_tags.get(q["no"], []):
            p = tag_perf.setdefault(tag, {"right": 0, "partial": 0, "wrong": 0, "total": 0})
            p["total"] += 1
            if q["verdict"] == "对":
                p["right"] += 1
            elif q["verdict"] == "半对":
                p["partial"] += 1
            elif q["verdict"] == "错":
                p["wrong"] += 1

    # 按名称匹配 KG 节点
    ph = ",".join("?" * len(graph_ids))
    nodes = db.execute(
        f"SELECT id,graph_id,name,definition FROM kg_nodes WHERE graph_id IN ({ph})",
        graph_ids).fetchall()
    name_to_node = {n["name"]: n for n in nodes}
    node_by_id = {n["id"]: n for n in nodes}
    links = _course_tag_links(db, lecture["course_id"])

    matched_tags, unmatched_tags, tag_nodes = [], [], {}
    all_tags = {tag for question in questions
                for tag in qkey_to_tags.get(question["no"], [])}
    for tag in sorted(all_tags):
        node, match_type = _resolve_tag_node(
            db, lecture["course_id"], nodes, name_to_node, tag, links, node_by_id)
        if not node:
            unmatched_tags.append(tag)
            continue
        tag_nodes[tag] = node
        matched_tags.append(f"{tag}→{node['name']}({match_type})")

    diagnoses = []
    weak_tags = {tag for tag, perf in tag_perf.items()
                 if perf["wrong"] + perf["partial"] > 0 and tag in tag_nodes}
    weak_prereqs_by_tag = {}
    for tag in sorted(weak_tags):
        node = tag_nodes[tag]
        neighbors = kg_utils.concept_neighbors(db, node["graph_id"], node["id"])
        prereqs = (neighbors or {}).get("prerequisites", [])
        weak_pre, untested_pre = [], []
        for p in prereqs:
            # 前置知识名称是 KG 节点名，tag_perf 的 key 是知识点标签，需模糊匹配
            p_perf = tag_perf.get(p["name"])
            if not p_perf:
                for tag_name, perf in tag_perf.items():
                    if p["name"] in tag_name or tag_name in p["name"]:
                        p_perf = perf
                        break
            item = {"name": p["name"], "evidence": p.get("evidence", "")}
            if p_perf and (p_perf["wrong"] + p_perf["partial"]) > 0:
                item["perf"] = p_perf
                weak_pre.append(item)
            elif not p_perf:
                untested_pre.append(item)
        diagnoses.append({
            "tag": tag,
            "definition": node["definition"] or "",
            "perf": tag_perf[tag],
            "weak_prereqs": weak_pre,
            "untested_prereqs": untested_pre,
        })
        weak_prereqs_by_tag[tag] = weak_pre

    # 题干简述优先取本讲范围提取的标准题干/提示，缺失时回退到本题评语。
    scope_candidates = db.execute(
        "SELECT scope_candidates FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    try:
        candidates = json.loads(scope_candidates["scope_candidates"] or "[]") if scope_candidates else []
    except (TypeError, ValueError):
        candidates = []
    scope_items = _scope_items(candidates)
    candidate_by_key = {str(c.get("key")): c for c in scope_items}
    candidates_by_no = {str(c.get("no") or ""): c for c in scope_items}

    def brief_for(question):
        candidate = candidate_by_key.get(str(question["no"])) or \
            candidates_by_no.get(str(question["no"]))
        if candidate:
            brief = str(candidate.get("combined_stem") or candidate.get("stem") or
                        candidate.get("hint") or "").strip()
            if brief:
                return brief[:48] + ("…" if len(brief) > 48 else "")
        brief = str(question["note"] or question["ai_comment"] or
                    question["standard_answer"] or question["ocr_text"] or "").strip()
        return brief[:48] + ("…" if len(brief) > 48 else "")

    columns = [{"tag": tag, "name": tag_nodes[tag]["name"]} for tag in sorted(tag_nodes)]
    matrix_rows = []
    for question in questions:
        question_tags = qkey_to_tags.get(question["no"], [])
        related = [tag for tag in question_tags if tag in tag_nodes]
        verdict = question["verdict"] or ""
        if verdict == "对":
            icon, label = "✅", "掌握良好"
        elif verdict == "半对":
            icon, label = "⚠️", "掌握不完整"
        elif verdict == "错":
            icon, label = "🔴", "可能存在问题"
        else:
            icon, label = "⚠️", "待人工确认"
        analysis = []
        cells = {}
        for tag in related:
            cells[tag] = icon
            text = f"{tag}{label}"
            prereqs = weak_prereqs_by_tag.get(tag) or []
            if prereqs:
                text += "；前置薄弱：" + "、".join(x["name"] for x in prereqs[:3])
            analysis.append(text)
        if not related:
            analysis_text = "本题未匹配到课程图谱知识点。"
        else:
            analysis_text = "；".join(analysis)
        matrix_rows.append({"no": question["no"], "brief": brief_for(question),
                            "tags": question_tags, "cells": cells,
                            "analysis": analysis_text,
                            "review_comment": str(question["note"] or
                                                  question["ai_comment"] or "").strip()})

    kg_log.info("KG 诊断匹配结果 submission=%s: 薄弱知识点=%d, 匹配成功=%d [%s], 未匹配=%d [%s]",
             sub["id"], len(weak_tags), len(matched_tags), "; ".join(matched_tags),
             len(unmatched_tags), ", ".join(unmatched_tags))
    if not columns:
        return None
    return {"diagnoses": diagnoses,
            "matrix": {"columns": columns, "rows": matrix_rows}}


def _kg_question_diagnosis_text(kg_diagnosis):
    """给报告 AI 的逐题图谱上下文，作为生成「单题评语」的补充依据。"""
    if not isinstance(kg_diagnosis, dict):
        return ""
    matrix = kg_diagnosis.get("matrix") or {}
    rows = matrix.get("rows") or []
    if not rows:
        return ""
    payload = [{"no": row.get("no", ""), "tags": row.get("tags") or [],
                "graph_diagnosis": row.get("analysis") or ""}
               for row in rows]
    return json.dumps(payload, ensure_ascii=False)


def _kg_diagnosis_text(diagnoses):
    """把薄弱知识点与前置关系转成文本，注入评阅报告 prompt。"""
    if not diagnoses:
        return ""
    if isinstance(diagnoses, dict):
        diagnoses = diagnoses.get("diagnoses") or []
    lines = []
    for d in diagnoses:
        p = d["perf"]
        line = f"- {d['tag']}（对{p['right']}/半对{p['partial']}/错{p['wrong']}）"
        if d["definition"]:
            line += f"：{d['definition']}"
        if d["weak_prereqs"]:
            pre_names = "、".join(
                f"{x['name']}（对{x['perf']['right']}/半对{x['perf']['partial']}/错{x['perf']['wrong']}）"
                for x in d["weak_prereqs"])
            line += f"\n  前置知识断层：{pre_names}"
        if d["untested_prereqs"]:
            line += f"\n  本次未考的前置知识：{'、'.join(x['name'] for x in d['untested_prereqs'])}"
        lines.append(line)
    return "\n".join(lines)


def own_submission(sid):
    """取一份提交并校验归属，返回 (sub, lecture, course)。"""
    db = get_db()
    sub = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    if not sub:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    return sub, hw, own_course(hw["course_id"])


@_routes.route("/submission/<oid:sid>/report")
@role_required("teacher")
def submission_report(sid):
    sub, hw, course = own_submission(sid)
    db = get_db()
    md = sub["report_md"]
    report_operation = db.execute(
        "SELECT id,status,error FROM ai_operations WHERE submission_id=? "
        "AND operation_type='report_generate' ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    stu = db.execute("SELECT display_name FROM users WHERE id=?", (sub["student_id"],)).fetchone()
    kg_diag = _kg_diagnosis(db, sub)
    return render_template("report.html", sub=sub, hw=hw, course=course, md=md,
                           body=render_markdown(md, server_mathml=False), student_name=stu["display_name"],
                           is_teacher=True, kg_diagnosis=kg_diag,
                           report_operation=report_operation,
                           ai_operations=_ai_operation_history(submission_id=sid, limit=5))


@_routes.route("/submission/<oid:sid>/report/build", methods=["POST"])
@role_required("teacher")
def submission_report_build(sid):
    sub, hw, course = own_submission(sid)
    teacher_id = g.user["id"]
    db = get_db()
    rows = db.execute(
        "SELECT COUNT(*) AS total, SUM(reviewed=0) AS pending "
        "FROM questions WHERE submission_id=?", (sid,)).fetchone()
    active = latest_operation(db, sid)
    if not rows["total"] or (rows["pending"] and not sub["review_skipped"]):
        flash("请先完成人工复核，再生成或重新生成报告。")
        return redirect(url_for("submission_review", sid=sid))
    if active and active["status"] in ("queued", "running"):
        flash("批阅任务尚未完成，请稍后再复核并生成报告。")
        return redirect(url_for("submission_review", sid=sid))
    queue_err = _queue_submission_report(sid, hw, course, teacher_id)
    if queue_err:
        flash(queue_err)
    else:
        flash("批改报告生成已加入后台队列，可离开当前页面。")
    return redirect(url_for("submission_report", sid=sid))


def _queue_submission_report(sid, hw, course, teacher_id):
    """将逐题结果组装为报告并排队；调用方已完成复核/跳过门槛检查。"""
    model = get_setting(teacher_id, "ai_model") or "report"

    def runner(database, operation):
        try:
            generate_report(database, sid, teacher_id, operation=operation)
        except Exception as e:  # noqa: BLE001
            log.exception("生成批改报告失败 submission=%s", sid)
            try:
                _finish_ai_operation(operation, "failed", str(e))
            except Exception:
                pass
            return
        # generate_report 通常自行结束操作；若被闲时/演示拦截，
        # 队列已把状态置为 running，这里兜底标记 success。
        cur = database.execute(
            "SELECT status FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()
        if cur and cur["status"] in ("queued", "running"):
            _finish_ai_operation(operation, "success")

    operation, queue_err = _ai_task_queue.submit(
        teacher_id, "report_generate", model=model, runner=runner,
        course_id=course["id"], lecture_id=hw["id"], submission_id=sid,
        dedup_key=f"report_generate|{sid}")
    return queue_err


@_routes.route("/submission/<oid:sid>/review/skip-and-report", methods=["POST"])
@role_required("teacher")
def submission_review_skip_and_report(sid):
    """明确跳过逐题人工复核，直接用现有 AI 批阅结果生成未发布报告。"""
    sub, hw, course = own_submission(sid)
    db = get_db()
    if sub["report_md"]:
        flash("这份作业已有评阅报告，请打开报告检查或重新生成。")
        return redirect(url_for("submission_report", sid=sid))
    total = db.execute(
        "SELECT COUNT(*) FROM questions WHERE submission_id=?", (sid,)).fetchone()[0]
    if not total:
        flash("尚无 AI 批阅结果；请先完成 AI 批阅，再使用跳过人工复核生成报告。")
        return redirect(url_for("lecture_detail", hid=hw["id"]))
    active = latest_operation(db, sid)
    if active and active["status"] in ("queued", "running"):
        flash("这份作业仍有 AI 任务运行中，请完成后再生成报告。")
        return redirect(url_for("lecture_detail", hid=hw["id"]))
    db.execute(
        "UPDATE submissions SET status='已批改',review_skipped=1,report_published=0,"
        "grader='AI 自动批阅（人工复核已跳过）',updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (sid,))
    db.commit()
    queue_err = _queue_submission_report(sid, hw, course, g.user["id"])
    if queue_err:
        flash("已标记跳过人工复核，但报告未能加入队列：" + queue_err)
    else:
        flash("已跳过人工复核，AI 批改报告正在生成。报告不会自动发布，请在报告页检查后手动发布。")
    return redirect(url_for("submission_report", sid=sid))


@_routes.route("/submission/<oid:sid>/report/build/status")
@role_required("teacher")
def submission_report_build_status(sid):
    """查询报告生成任务状态及结果是否已写入，供报告页完成后自动刷新。"""
    own_submission(sid)
    operation_id = request.args.get("operation_id", type=int)
    if not operation_id:
        return {"ok": False, "error": "缺少 operation_id"}, 400
    db = get_db()
    operation = db.execute(
        "SELECT status,error FROM ai_operations WHERE id=? AND submission_id=? "
        "AND teacher_id=? AND operation_type='report_generate'",
        (operation_id, sid, g.user["id"])).fetchone()
    if not operation:
        abort(404)
    has_report = bool(db.execute(
        "SELECT 1 FROM submissions WHERE id=? AND report_md<>''", (sid,)).fetchone())
    return {"ok": True, "status": operation["status"],
            "error": operation["error"] or "", "has_report": has_report}


@_routes.route("/submission/<oid:sid>/report/publish", methods=["POST"])
@role_required("teacher")
def submission_report_publish(sid):
    sub, hw, _ = own_submission(sid)
    db = get_db()
    if not sub["report_published"]:
        rows = db.execute("SELECT COUNT(*),SUM(reviewed=0) FROM questions WHERE submission_id=?",
                          (sid,)).fetchone()
        if not rows[0] or (rows[1] and not sub["review_skipped"]):
            flash("全部题目完成人工复核后才能发布报告。")
            return redirect(url_for("submission_review", sid=sid))
        if latest_operation(db, sid) and latest_operation(db, sid)["status"] in ("queued", "running"):
            flash("批阅任务尚未完成，请稍后再人工复核新结果。")
            return redirect(url_for("submission_review", sid=sid))
    if not sub["report_md"]:
        flash("请先生成批改报告，再发布给学生。")
        return redirect(url_for("submission_report", sid=sid))
    publish = 0 if sub["report_published"] else 1
    db.execute("UPDATE submissions SET report_published=?,"
               "status=CASE WHEN ? THEN '已批改' ELSE status END WHERE id=?",
               (publish, publish, sid))
    db.commit()
    refreshed = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    try:
        _update_student_weak_points(db, refreshed)
    except Exception:
        log.exception("更新学生薄弱点失败 submission=%s", sid)
    flash("评阅报告和逐题批改已一并发布，学生可在「我的学习」里查看。"
          if publish else "报告和逐题批改已撤回，学生不再可见。")
    return redirect(url_for("submission_report", sid=sid))


@_routes.route("/lecture/<oid:hid>/reports/publish", methods=["POST"])
@role_required("teacher")
def lecture_reports_publish(hid):
    """作业页勾选多份草稿报告后，一次性发布给对应学生。"""
    db = get_db()
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
    if not hw:
        abort(404)
    own_course(hw["course_id"])

    ids = []
    for raw in request.form.getlist("submission_id"):
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            continue
        if sid > 0 and sid not in ids:
            ids.append(sid)
    if not ids:
        flash("请先勾选要发布的学生报告。")
        return redirect(url_for("lecture_detail", hid=hid))

    published, skipped = [], []
    for sid in ids:
        sub = db.execute(
            "SELECT s.*,u.display_name FROM submissions s JOIN users u ON u.id=s.student_id "
            "WHERE s.id=? AND s.lecture_id=?", (sid, hid)).fetchone()
        if not sub:
            continue
        name = sub["display_name"]
        if sub["report_published"]:
            skipped.append(f"{name}（已发布）")
            continue
        report_job = db.execute(
            "SELECT status FROM ai_operations WHERE submission_id=? "
            "AND operation_type='report_generate' ORDER BY id DESC LIMIT 1",
            (sid,)).fetchone()
        if report_job and report_job["status"] in ("queued", "running"):
            skipped.append(f"{name}（评阅报告正在生成）")
            continue
        if not sub["report_md"]:
            skipped.append(f"{name}（还没有评阅报告）")
            continue
        rows = db.execute("SELECT COUNT(*),SUM(reviewed=0) FROM questions WHERE submission_id=?",
                          (sid,)).fetchone()
        if not rows[0] or (rows[1] and not sub["review_skipped"]):
            skipped.append(f"{name}（人工复核未完成）")
            continue
        operation = latest_operation(db, sid)
        if operation and operation["status"] in ("queued", "running"):
            skipped.append(f"{name}（批阅任务未完成）")
            continue
        db.execute("UPDATE submissions SET report_published=1,status='已批改' WHERE id=?",
                   (sid,))
        published.append(sub)

    db.commit()
    for sub in published:
        refreshed = db.execute("SELECT * FROM submissions WHERE id=?", (sub["id"],)).fetchone()
        try:
            _update_student_weak_points(db, refreshed)
        except Exception:
            log.exception("更新学生薄弱点失败 submission=%s", sub["id"])

    if published:
        names = "、".join(sub["display_name"] for sub in published)
        flash(f"已向 {len(published)} 位学生发布评阅报告和逐题批改：{names}。")
    if skipped:
        flash("以下报告未发布：" + "；".join(skipped) + "。")
    if not published and not skipped:
        flash("没有找到可发布的报告，请刷新页面后重试。")
    return redirect(url_for("lecture_detail", hid=hid))


@_routes.route("/submission/<oid:sid>/report/save", methods=["POST"])
@role_required("teacher")
def submission_report_save(sid):
    """保存老师在报告页对 Markdown 的手工修改。"""
    sub, hw, _ = own_submission(sid)
    md = (request.form.get("report_md") or "").strip()
    db = get_db()
    db.execute("UPDATE submissions SET report_md=? WHERE id=?", (md, sid))
    db.commit()
    flash("报告修改已保存" + ("，学生端同步可见。" if sub["report_published"] else "。"))
    return redirect(url_for("submission_report", sid=sid))


@_routes.route("/submission/<oid:sid>/report/download")
@role_required("teacher")
def submission_report_download(sid):
    sub, hw, _ = own_submission(sid)
    if not sub["report_md"]:
        abort(404)
    student = get_db().execute("SELECT display_name FROM users WHERE id=?",
                               (sub["student_id"],)).fetchone()
    student_name = student["display_name"] if student else "学生"
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_",
                  f"{student_name}_{hw['title']}_批阅报告").strip(" ._")
    name = f"{stem or '批阅报告'}.md"
    import io as _io
    return send_file(_io.BytesIO(sub["report_md"].encode("utf-8")),
                     mimetype="text/markdown", as_attachment=True, download_name=name)


@_routes.route("/student/submission/<oid:sid>/report")
@role_required("student")
def student_report(sid):
    db = get_db()
    sub = db.execute("SELECT s.* FROM submissions s JOIN lectures l ON l.id=s.lecture_id "
                     "JOIN enrollments e ON e.course_id=l.course_id AND e.student_id=s.student_id "
                     "WHERE s.id=? AND s.student_id=?",
                     (sid, g.user["id"])).fetchone()
    if not sub or not sub["report_published"] or not sub["report_md"]:
        abort(404)
    hw = db.execute("SELECT * FROM lectures WHERE id=?", (sub["lecture_id"],)).fetchone()
    course = db.execute("SELECT * FROM courses WHERE id=?", (hw["course_id"],)).fetchone()
    kg_diag = _kg_diagnosis(db, sub)
    review_questions = [dict(row) for row in db.execute(
        "SELECT id,no,verdict FROM questions WHERE submission_id=? AND verdict IN ('错','半对') "
        "ORDER BY id", (sid,))]
    return render_template("report.html", sub=sub, hw=hw, course=course, md=sub["report_md"],
                            # 学生端统一交给 KaTeX 渲染，避免部分浏览器不支持服务端 MathML。
                            body=render_markdown(sub["report_md"], server_mathml=False),
                            student_name=g.user["display_name"], is_teacher=False,
                            kg_diagnosis=kg_diag, review_questions=review_questions)


WEAK_STATUS_RANK = {"weak": 0, "reviewed": 1, "mastered": 2}
# 星图只保留每个薄弱点的有限邻居，并优先展示前置关系
MAX_CONTEXT_PER_WEAK = 6
_KG_RELATION_ORDER = {"prerequisite": 0, "contains": 1, "related": 2}


def _compute_review_order(weak_points, graph_nodes, graph_edges, limit=5):
    """基于知识图谱前置关系计算建议复习顺序。

    算法：
    1. 构建前置关系的邻接表（prerequisite: A -> B 表示学 B 需要先学 A）
    2. 对薄弱点节点做拓扑排序（前置在前）
    3. 按 (前置深度升序, 错误率降序) 排序
    4. 返回前 limit 个推荐节点

    Args:
        weak_points: 薄弱点列表，每项包含 node_id, graph_id, title, wrong_count 等
        graph_nodes: {node_id: node_row} 图谱节点字典
        graph_edges: 边列表，包含 src_id, dst_id, relation
        limit: 返回推荐数量上限

    Returns:
        推荐列表，每项包含 key, title, error_rate, depth, reason
    """
    if not weak_points:
        return []

    # 筛选出 status='weak' 且有 node_id 的薄弱点
    weak_nodes = [w for w in weak_points if w.get("status") == "weak" and w.get("node_id")]
    if not weak_nodes:
        return []

    weak_node_ids = {w["node_id"] for w in weak_nodes}

    # 构建前置关系邻接表：prereq_of[B] = [A1, A2, ...] 表示学 B 需要先学 A1, A2
    prereq_of = {}
    for edge in graph_edges:
        if edge["relation"] != "prerequisite":
            continue
        src_id, dst_id = edge["src_id"], edge["dst_id"]
        # prerequisite: src -> dst 表示 src 是 dst 的前置
        prereq_of.setdefault(dst_id, []).append(src_id)

    # 计算每个薄弱点的前置深度（BFS 反向遍历）
    def compute_depth(node_id):
        """计算节点的前置链深度（该节点依赖多少层前置知识）。"""
        visited = set()
        depth = 0
        current_level = [node_id]
        while current_level:
            next_level = []
            for nid in current_level:
                for prereq_id in prereq_of.get(nid, []):
                    if prereq_id not in visited:
                        visited.add(prereq_id)
                        next_level.append(prereq_id)
            if next_level:
                depth += 1
            current_level = next_level
        return depth

    # 对每个薄弱点计算深度和错误率
    scored = []
    for w in weak_nodes:
        node_id = w["node_id"]
        total = w.get("total_count", 0) or 1
        error_rate = round((w.get("wrong_count", 0) + w.get("partial_count", 0) * 0.5) / total * 100)
        depth = compute_depth(node_id)

        # 检查是否有未掌握的前置知识也是薄弱点
        prereq_ids = prereq_of.get(node_id, [])
        weak_prereqs = [pid for pid in prereq_ids if pid in weak_node_ids]

        # 生成推荐理由
        if weak_prereqs:
            reason = "先补前置基础"
        elif depth == 0:
            reason = "基础概念，优先掌握"
        elif error_rate >= 70:
            reason = "错误率高，需重点复习"
        else:
            reason = "按知识顺序推荐"

        scored.append({
            "key": w["key"],
            "title": w.get("title", ""),
            "node_id": node_id,
            "graph_id": w.get("graph_id"),
            "error_rate": error_rate,
            "depth": depth,
            "has_weak_prereqs": len(weak_prereqs) > 0,
            "reason": reason,
            "course_id": w.get("course_id"),
        })

    # 排序策略：
    # 1. 没有薄弱前置的优先（可以直接学）
    # 2. 前置深度浅的优先（更基础）
    # 3. 错误率高的优先（更需要复习）
    scored.sort(key=lambda x: (x["has_weak_prereqs"], x["depth"], -x["error_rate"]))

    return scored[:limit]


def _weak_group_key(row):
    """同一 KG 节点合并展示；没匹配到节点的按标签单独成组。"""
    if row["node_id"]:
        return f"n:{row['graph_id']}:{row['node_id']}"
    return f"t:{row['tag']}"


def _weak_point_groups(db, student_id):
    """按 KG 节点聚合薄弱点：多个标签命中同一节点只算一组，累计统计各讲最近一次判定。"""
    rows = db.execute(
        "SELECT w.*, c.name AS course_name FROM student_weak_points w "
        "JOIN courses c ON c.id=w.course_id "
        "JOIN enrollments e ON e.course_id=w.course_id AND e.student_id=w.student_id "
        "WHERE w.student_id=? AND w.status<>'removed' "
        "AND (w.source_submission_id=0 OR EXISTS(SELECT 1 FROM submissions s "
        "  WHERE s.id=w.source_submission_id AND s.report_published=1)) "
        "ORDER BY c.name, w.tag",
        (student_id,)).fetchall()
    groups = {}
    tag_meta = {}
    for r in rows:
        key = _weak_group_key(r)
        item = groups.get(key)
        if item is None:
            item = groups[key] = {
                "key": key, "course_id": r["course_id"],
                "course_name": r["course_name"],
                "title": r["node_name"] or r["tag"],
                "definition": r["definition"] or "",
                "status": r["status"], "graph_id": r["graph_id"],
                "node_id": r["node_id"], "tags": [], "note": "", "note_at": "",
                "last_seen_at": r["last_seen_at"] or "",
                "right_count": 0, "partial_count": 0, "wrong_count": 0,
                "total_count": 0, "stored": (0, 0, 0, 0), "prerequisites": [],
                "verdicts": [], "lectures": {},
            }
        item["tags"].append(r["tag"])
        if (r["last_seen_at"] or "") > item["last_seen_at"]:
            item["last_seen_at"] = r["last_seen_at"]
        if WEAK_STATUS_RANK.get(r["status"], 0) < WEAK_STATUS_RANK.get(item["status"], 0):
            item["status"] = r["status"]
        if r["student_note"] and (r["updated_at"] or "") >= item["note_at"]:
            item["note"] = r["student_note"]
            item["note_at"] = r["updated_at"] or ""
        stored = (r["right_count"], r["partial_count"],
                  r["wrong_count"], r["total_count"])
        if stored[3] > item["stored"][3]:
            item["stored"] = stored
        tag_meta[(r["course_id"], r["tag"])] = key

    # 累计判定：同一讲同一题只取最近一次提交，避免重复提交放大计数
    attempts = _weak_latest_attempts(db, student_id)
    attempts.sort(key=lambda a: (a["course_id"], a["lecture_id"]))
    attempts += tag_utils.exam_tag_attempts(db, student_id)
    for attempt in attempts:
        keys = {tag_meta.get((attempt["course_id"], tag))
                for tag in attempt["tags"]}
        for key in keys:
            item = groups.get(key) if key else None
            if item is None:
                continue
            item["total_count"] += 1
            if attempt["verdict"] == "对":
                item["right_count"] += 1
            elif attempt["verdict"] == "半对":
                item["partial_count"] += 1
            elif attempt["verdict"] == "错":
                item["wrong_count"] += 1
            if attempt["verdict"] in ("对", "半对", "错"):
                item["verdicts"].append(attempt["verdict"])
            # 按作业折叠展示：只记录真正出现错/半对的作业
            if attempt.get("lecture_id") and attempt["verdict"] in ("错", "半对"):
                lecture = item["lectures"].setdefault(attempt["lecture_id"], {
                    "id": attempt["lecture_id"],
                    "title": attempt["lecture_title"],
                    "wrong": 0, "partial": 0, "total": 0,
                })
                lecture["total"] += 1
                if attempt["verdict"] == "错":
                    lecture["wrong"] += 1
                else:
                    lecture["partial"] += 1

    for item in groups.values():
        if not item["total_count"]:
            (item["right_count"], item["partial_count"],
             item["wrong_count"], item["total_count"]) = item["stored"]

    # 学生自主上传题也点亮本人所选课程的关联知识节点；掌握状态由 upload 状态同步。
    manual_rows = db.execute(
        "SELECT q.id,q.course_id,q.status,q.created_at,c.name AS course_name,"
        "n.graph_id,n.node_id,k.name AS node_name,k.definition "
        "FROM student_manual_wrong_questions q JOIN courses c ON c.id=q.course_id "
        "JOIN enrollments e ON e.course_id=q.course_id AND e.student_id=q.student_id "
        "JOIN student_manual_question_nodes n ON n.question_id=q.id "
        "JOIN kg_nodes k ON k.id=n.node_id AND k.graph_id=n.graph_id "
        "WHERE q.student_id=? AND q.dismissed=0 ORDER BY q.created_at,q.id",
        (student_id,)).fetchall()
    for row in manual_rows:
        key = f"n:{row['graph_id']}:{row['node_id']}"
        item = groups.get(key)
        if item is None:
            item = groups[key] = {
                "key": key, "course_id": row["course_id"],
                "course_name": row["course_name"], "title": row["node_name"],
                "definition": row["definition"] or "", "status": row["status"],
                "graph_id": row["graph_id"], "node_id": row["node_id"],
                "tags": [], "note": "", "note_at": "", "last_seen_at": row["created_at"] or "",
                "right_count": 0, "partial_count": 0, "wrong_count": 0,
                "total_count": 0, "stored": (0, 0, 0, 0), "prerequisites": [],
                "verdicts": [], "lectures": {},
            }
        tag_meta.setdefault((row["course_id"], row["node_name"]), key)
        item["wrong_count"] += 1
        item["total_count"] += 1
        item["verdicts"].append("错")
        if (row["created_at"] or "") > (item["last_seen_at"] or ""):
            item["last_seen_at"] = row["created_at"]
        if WEAK_STATUS_RANK.get(row["status"], 0) < WEAK_STATUS_RANK.get(item["status"], 0):
            item["status"] = row["status"]
        lecture = item["lectures"].setdefault(0, {
            "id": 0, "title": "自主录题", "wrong": 0, "partial": 0, "total": 0})
        lecture["wrong"] += 1
        lecture["total"] += 1
    for item in groups.values():
        item["verdicts"] = item["verdicts"][-5:]
        item["lectures"] = sorted(item["lectures"].values(),
                                  key=lambda lecture: (lecture["id"] != 0, lecture["id"]))
    return groups


@_routes.route("/student/weak-points")
@role_required("student")
def student_weak_points():
    """学生查看薄弱点：按 KG 节点聚合去重，统计各讲最近一次判定。"""
    db = get_db()
    groups = _weak_point_groups(db, g.user["id"])

    # 为每个 group 附加练习统计
    try:
        from utilities import practice_service as _ps
        for item in groups.values():
            item["practice_stats"] = _ps.weak_point_practice_stats(
                db, g.user["id"], item["course_id"], item["key"])
        practice_history = _ps.recent_practice_history(db, g.user["id"], limit=10)
    except Exception:
        practice_history = []

    by_course = {}
    counts = {"all": 0, "weak": 0, "reviewed": 0, "mastered": 0}
    for item in groups.values():
        if item["node_id"]:
            nb = kg_utils.concept_neighbors(db, item["graph_id"], item["node_id"])
            if nb:
                item["prerequisites"] = nb.get("prerequisites", [])
        course = by_course.setdefault(item["course_id"], {
            "name": item["course_name"], "weak_total": 0, "lectures": {}})
        course["weak_total"] += 1
        counts["all"] += 1
        counts[item["status"]] = counts.get(item["status"], 0) + 1
        # 同一知识点在多个作业都错过时，每个相关作业下都展示一张卡片
        lectures = item["lectures"] or [{
            "id": 0, "title": "历史记录", "wrong": 0, "partial": 0, "total": 0}]
        for lecture in lectures:
            bucket = course["lectures"].setdefault(lecture["id"], {
                "id": lecture["id"], "title": lecture["title"],
                "wrong": lecture["wrong"], "partial": lecture["partial"],
                "weak_points": []})
            bucket["weak_points"].append(item)
    sort_key = lambda w: (
        WEAK_STATUS_RANK.get(w["status"], 0), -w["wrong_count"],
        -w["partial_count"], -w["total_count"], w["title"])
    for group in by_course.values():
        group["lectures"] = sorted(
            group["lectures"].values(),
            key=lambda lecture: (lecture["id"] == 0, lecture["id"]))
        for lecture in group["lectures"]:
            lecture["weak_points"].sort(key=sort_key)

    # 计算推荐复习顺序
    review_order = []
    has_graph = False
    if groups:
        # 收集所有薄弱点关联的图谱节点和边
        graph_ids = {item["graph_id"] for item in groups.values() if item.get("graph_id")}
        if graph_ids:
            has_graph = True
            graph_nodes = {}
            graph_edges = []
            for gid in graph_ids:
                for node in db.execute(
                        "SELECT * FROM kg_nodes WHERE graph_id=?", (gid,)):
                    graph_nodes[node["id"]] = node
                for edge in db.execute(
                        "SELECT * FROM kg_edges WHERE graph_id=?", (gid,)):
                    graph_edges.append(edge)
            review_order = _compute_review_order(
                list(groups.values()), graph_nodes, graph_edges, limit=5)

    return render_template("student_weak_points.html", by_course=by_course,
                           counts=counts, review_order=review_order,
                           has_graph=has_graph,
                           practice_history=practice_history)


@_routes.route("/student/weak-points/galaxy.json")
@role_required("student")
def student_weak_points_galaxy():
    """薄弱点星图：下发薄弱知识点及其有限的一跳邻居，前端据此点亮。

    每个薄弱点最多保留 MAX_CONTEXT_PER_WEAK 条关系边（按前置/包含/相关排
    序），并补全可见背景知识之间的边，避免散成孤点；节点与边均批量查询。
    """
    db = get_db()
    groups = _weak_point_groups(db, g.user["id"])
    courses = {}
    for item in groups.values():
        course = courses.setdefault(item["course_id"], {
            "id": item["course_id"], "name": item["course_name"],
            "weak_total": 0, "unmatched": 0, "context_total": 0,
            "nodes": [], "edges": [],
        })
        course["weak_total"] += 1
        if not item["node_id"]:
            course["unmatched"] += 1
    for course_id, course in courses.items():
        weak_items = [it for it in groups.values()
                      if it["course_id"] == course_id and it["node_id"]]
        by_graph = {}
        for item in weak_items:
            by_graph.setdefault(item["graph_id"], []).append(item)
        node_cache, weak_map, edges = {}, {}, {}
        for graph_id, items in by_graph.items():
            ids = sorted({it["node_id"] for it in items})
            ph = ",".join("?" * len(ids))
            found = {n["id"]: n for n in db.execute(
                f"SELECT * FROM kg_nodes WHERE graph_id=? AND id IN ({ph})",
                (graph_id, *ids))}
            for item in items:
                node = found.get(item["node_id"])
                if node is None:
                    course["unmatched"] += 1
                    continue
                node_cache[node["id"]] = node
                weak_map[node["id"]] = item
            if not found:
                continue
            per_node = {}
            for edge in db.execute(
                    f"SELECT * FROM kg_edges WHERE graph_id=? AND"
                    f" (src_id IN ({ph}) OR dst_id IN ({ph}))",
                    (graph_id, *ids, *ids)):
                if edge["src_id"] in found:
                    per_node.setdefault(edge["src_id"], []).append(edge)
                if edge["dst_id"] in found:
                    per_node.setdefault(edge["dst_id"], []).append(edge)
            context_ids = set()
            for nid, node_edges in per_node.items():
                node_edges.sort(key=lambda e: (
                    _KG_RELATION_ORDER.get(e["relation"], 9), e["id"]))
                for edge in node_edges[:MAX_CONTEXT_PER_WEAK]:
                    edges[edge["id"]] = edge
                    other_id = (edge["dst_id"] if edge["src_id"] == nid
                                else edge["src_id"])
                    if other_id not in found:
                        context_ids.add(other_id)
            if context_ids:
                cph = ",".join("?" * len(context_ids))
                for node in db.execute(
                        f"SELECT * FROM kg_nodes WHERE graph_id=? AND id IN ({cph})",
                        (graph_id, *sorted(context_ids))):
                    node_cache.setdefault(node["id"], node)
            # 背景知识之间也可能有前置/相关关系，补全可见节点内部的边
            visible = set(found) | context_ids
            vph = ",".join("?" * len(visible))
            for edge in db.execute(
                    f"SELECT * FROM kg_edges WHERE graph_id=? AND"
                    f" src_id IN ({vph}) AND dst_id IN ({vph})",
                    (graph_id, *visible, *visible)):
                edges[edge["id"]] = edge
        # 图谱数据不完整时可能引用不存在的节点，直接丢弃这类边
        edges = {eid: e for eid, e in edges.items()
                 if e["src_id"] in node_cache and e["dst_id"] in node_cache}
        degree = {}
        for edge in edges.values():
            degree[edge["src_id"]] = degree.get(edge["src_id"], 0) + 1
            degree[edge["dst_id"]] = degree.get(edge["dst_id"], 0) + 1
        course["context_total"] = len(node_cache) - len(weak_map)
        course["nodes"] = []
        for node in node_cache.values():
            entry = {
                "id": node["id"], "name": node["name"],
                "category": node["category"] or "",
                "definition": node["definition"] or "",
                "degree": degree.get(node["id"], 0),
                "weak": (node["id"] in weak_map and weak_map[node["id"]]["status"] != "mastered"),
            }
            item = weak_map.get(node["id"])
            if item is not None:
                total = item["total_count"]
                entry.update({
                    "key": item["key"],
                    "status": item["status"],
                    "right_count": item["right_count"],
                    "partial_count": item["partial_count"],
                    "wrong_count": item["wrong_count"],
                    "total_count": total,
                    "error_rate": (round((item["wrong_count"]
                                          + item["partial_count"] * 0.5)
                                         / total * 100) if total else 0),
                    "trend": item["verdicts"],
                    "tags": item["tags"],
                })
            course["nodes"].append(entry)
        course["edges"] = [{
            "src": edge["src_id"], "dst": edge["dst_id"],
            "relation": edge["relation"],
        } for edge in edges.values()]
    # 整门课都没匹配到图谱时也下发，前端需要提示「未关联图谱」而不是整门课消失
    payload = list(courses.values())
    payload.sort(key=lambda course: (-course["weak_total"], course["name"]))
    return jsonify({"courses": payload})


def _weak_group_filter(group):
    """解析页面传来的组标识（节点组 n:图id:节点id / 标签组 t:标签）。"""
    if group.startswith("n:") and group.count(":") == 2:
        _, graph_id, node_id = group.split(":")
        try:
            return "graph_id=? AND node_id=?", (int(graph_id), int(node_id))
        except ValueError:
            abort(404)
    if group.startswith("t:") and len(group) > 2:
        return "tag=?", (group[2:],)
    abort(404)


def _weak_group_ids(db, student_id, course_id, group):
    """取一组未移除的薄弱点记录 id；组不存在或已全部移除时 404。"""
    condition, params = _weak_group_filter(group)
    ids = [r["id"] for r in db.execute(
        f"SELECT id FROM student_weak_points WHERE student_id=? AND course_id=?"
        f" AND status<>'removed' AND {condition}",
        (student_id, course_id, *params))]
    if not ids:
        abort(404)
    return ids


@_routes.route("/student/weak-points/status", methods=["POST"])
@role_required("student")
def student_weak_point_status():
    """学生标记一组薄弱点（同一 KG 节点）的状态与备注。"""
    status = (request.form.get("status") or "").strip()
    if status not in WEAK_STATUS_RANK:
        flash("状态不合法")
        return redirect(url_for("student_weak_points"))
    note = (request.form.get("note") or "").strip()
    course_id = request.form.get("course_id", type=int) or 0
    group = (request.form.get("group") or "").strip()
    db = get_db()
    ids = _weak_group_ids(db, g.user["id"], course_id, group)
    db.execute(
        "UPDATE student_weak_points SET status=?, student_note=?, "
        "status_lecture_id=COALESCE((SELECT lecture_id FROM submissions "
        "WHERE id=student_weak_points.source_submission_id), 0), "
        f"updated_at=CURRENT_TIMESTAMP WHERE id IN ({','.join('?' * len(ids))})",
        (status, note, *ids))
    db.commit()
    flash("薄弱点状态已更新")
    return redirect(url_for("student_weak_points"))


@_routes.route("/student/weak-points/remove", methods=["POST"])
@role_required("student")
def student_weak_point_remove():
    """学生移除一组薄弱点；同一讲重批不会恢复，后续作业再次做错会自动回到薄弱。"""
    course_id = request.form.get("course_id", type=int) or 0
    group = (request.form.get("group") or "").strip()
    db = get_db()
    ids = _weak_group_ids(db, g.user["id"], course_id, group)
    db.execute(
        f"UPDATE student_weak_points SET status='removed', "
        "status_lecture_id=COALESCE((SELECT lecture_id FROM submissions "
        "WHERE id=student_weak_points.source_submission_id), 0), "
        f"updated_at=CURRENT_TIMESTAMP WHERE id IN ({','.join('?' * len(ids))})",
        (*ids,))
    db.commit()
    flash("已移除该薄弱点")
    return redirect(url_for("student_weak_points"))


def _tags_for_question(tag_map, no):
    """按题号取标签：兼容「3.」「第3题」「3(1)」等写法。"""
    key = str(no or "").strip()
    tags = tag_map.get(key)
    if tags:
        return tags
    m = re.match(r"\s*(?:第\s*)?(\d+)", key)
    if not m:
        return []
    for tag_no, values in tag_map.items():
        other = re.match(r"\s*(?:第\s*)?(\d+)", str(tag_no or ""))
        if other and other.group(1) == m.group(1):
            return values
    return []


def _get_wrong_questions_data(student_id, course_filter=0, tag_filter=None,
                              verdict_filter="", review_filter="",
                              include_source=True):
    """获取学生错题本数据，供页面展示和打印导出共用。

    返回 (by_course, courses, counts, filters, course_name) 元组。
    """
    db = get_db()
    tag_filter = tag_filter or []
    rows = db.execute(
        "SELECT q.*, s.created_at AS submitted_at, s.lecture_id, s.file_path, "
        "l.title AS lecture_title, l.course_id, c.name AS course_name, "
        "l.scope_candidates, l.scope_selected, c.subject AS course_subject, "
        "COALESCE(r.status,'open') AS student_status, "
        "CASE WHEN r.status IN ('reviewed','mastered') THEN 1 ELSE 0 END AS student_reviewed "
        "FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "JOIN courses c ON c.id=l.course_id "
        "JOIN enrollments en ON en.course_id=l.course_id AND en.student_id=s.student_id "
        "LEFT JOIN student_question_reviews r "
        "  ON r.question_id=q.id AND r.student_id=s.student_id "
        "WHERE s.student_id=? AND q.verdict IN ('错','半对') "
        "AND COALESCE(r.dismissed,0)=0 "
        "AND s.id=(SELECT MAX(s2.id) FROM submissions s2 "
        "  WHERE s2.lecture_id=s.lecture_id AND s2.student_id=s.student_id) "
        "AND s.report_published=1 "
        "ORDER BY c.name, l.id DESC, q.id",
        (student_id,)).fetchall()
    tag_maps = {}
    tagged = []
    for row in rows:
        tag_map = tag_maps.get(row["lecture_id"])
        if tag_map is None:
            tag_map = tag_utils.lecture_tags_by_key(db, row["lecture_id"])
            tag_maps[row["lecture_id"]] = tag_map
        tags = _tags_for_question(tag_map, row["no"])
        if tag_filter and not set(tags) & set(tag_filter):
            continue
        tagged.append((row, tags))
    courses = {}
    for row, _ in tagged:
        course = courses.setdefault(row["course_id"], {
            "id": row["course_id"], "name": row["course_name"], "count": 0})
        course["count"] += 1
    counts = {"all": 0, "wrong": 0, "partial": 0, "open": 0, "reviewed": 0, "mastered": 0}
    by_course = {}
    stems_cache = {}
    files_cache = {}
    page_cache = {}
    course_name = ""

    def _stem_for(row):
        if row["lecture_id"] not in stems_cache:
            try:
                candidates = json.loads(row["scope_candidates"] or "[]")
                selected = json.loads(row["scope_selected"] or "[]")
            except (TypeError, ValueError):
                candidates, selected = [], []
            stems_cache[row["lecture_id"]] = {
                str(item["no"]): str(item.get("combined_stem") or item.get("stem") or "")
                for item in _scope_items(candidates, selected)}
        return stems_cache[row["lecture_id"]].get(str(row["no"]), "")

    def _source_for(row):
        key = (row["file_path"], int(row["page_no"] or 0))
        if key not in page_cache:
            files = files_cache.get(row["file_path"])
            if files is None:
                files = file_list(row["file_path"])
                files_cache[row["file_path"]] = files
            file_name, page_no = _resolve_student_page(files, key[1])
            if not file_name and files:
                file_name = files[0]
            page_cache[key] = (file_name, page_no)
        return page_cache[key]

    for row, tags in tagged:
        if course_filter and row["course_id"] != course_filter:
            continue
        counts["all"] += 1
        counts["wrong" if row["verdict"] == "错" else "partial"] += 1
        counts[row["student_status"] if row["student_status"] in ("open", "reviewed", "mastered") else "open"] += 1
        if verdict_filter and row["verdict"] != verdict_filter:
            continue
        if review_filter == "open" and row["student_status"] != "open":
            continue
        if review_filter == "reviewed" and row["student_status"] != "reviewed":
            continue
        if review_filter == "mastered" and row["student_status"] != "mastered":
            continue
        course = by_course.setdefault(row["course_id"], {
            "id": row["course_id"], "name": row["course_name"],
            "lectures": {}, "count": 0})
        if course_filter and row["course_id"] == course_filter:
            course_name = row["course_name"]
        lecture = course["lectures"].setdefault(row["lecture_id"], {
            "id": row["lecture_id"], "title": row["lecture_title"],
            "submitted_at": row["submitted_at"], "questions": []})
        item = {key: row[key] for key in row.keys()}
        item["tags"] = tags
        item["reviewed"] = bool(row["student_reviewed"])
        item["subject"] = row["course_subject"]
        stem = _stem_for(row)
        if stem:
            item["stem"] = stem
        if include_source:
            source_file, source_page = _source_for(row)
            if source_file:
                item["source_pdf_url"] = url_for("uploaded_file", filename=source_file)
                item["source_is_pdf"] = str(source_file).lower().endswith(".pdf")
                if source_page:
                    item["source_page_no"] = source_page
                    item["source_page_url"] = url_for(
                        "uploaded_file", filename=source_file, page=source_page)
        lecture["questions"].append(item)
        course["count"] += 1
    for course in by_course.values():
        course["lectures"] = list(course["lectures"].values())
    filters = {key: value for key, value in (
        ("course", course_filter or ""), ("tags", ",".join(tag_filter)),
        ("verdict", verdict_filter), ("review", review_filter)) if value}
    return list(by_course.values()), list(courses.values()), counts, filters, course_name


def _notebook_structured_content(data, review, bank_service):
    """将母题/选中小问压成安全展示卡片内容。"""
    parts = list(bank_service.walk_parts(data))
    selected = set((review or {}).get("keys") or [])
    root_key = data.get("key")
    if not selected or root_key in selected:
        visible = parts
    else:
        visible = [part for part in parts if part is data or part.get("key") in selected]
    tags, stems, answers, solutions, images = [], [], [], [], []
    for part in visible:
        if part.get("stem") and (part is data or part.get("key") in selected or root_key in selected):
            stems.append(str(part["stem"]))
        if part.get("answer") and (part is data or part.get("key") in selected or root_key in selected):
            answers.append(str(part["answer"]))
        if part.get("solution") and (part is data or part.get("key") in selected or root_key in selected):
            solutions.append(str(part["solution"]))
        for tag in bank_service.tag_names(part.get("tags")):
            if tag not in tags:
                tags.append(tag)
        images.extend(part.get("stem_images") or [])
    return {"stem": "\n".join(stems), "answer": "\n".join(answers),
            "solution": "\n".join(solutions), "tags": tags, "image_name": next(iter(images), "")}


def _student_wrong_question_cards(student_id, by_course, *, source_filter="all", review_filter="",
                                  tag_filter=None, verdict_filter="", course_filter=0,
                                  subject_filter="", search=""):
    """汇总本人作业、题库与校内真题错题卡；各来源仍保留原有只读授权边界。"""
    from utilities import student_school_exams as school_service
    from utilities import system_bank as bank_service

    tag_filter = set(tag_filter or [])
    cards = []
    for group in by_course:
        for lecture in group["lectures"]:
            for question in lecture["questions"]:
                text = " ".join(str(question.get(key) or "") for key in ("stem", "ocr_text", "ai_comment"))
                if search and any(word.lower() not in text.lower() for word in search.split()):
                    continue
                cards.append({
                    "record_id": question["id"], "qid": question["id"], "source_type": "homework",
                    "source_label": "作业错题", "subject": question.get("subject") or "作业",
                    "context": f"{group['name']} · {lecture['title']}", "no": question["no"],
                    "verdict": question["verdict"], "status": question.get("student_status", "open"),
                    "date": question.get("submitted_at") or "", "stem": question.get("stem") or question.get("ocr_text") or "",
                    "tags": question.get("tags") or [], "image_url": question.get("source_page_url", ""),
                    "image_title": f"第 {question['no']} 题原始试卷页",
                    "detail_url": url_for("student_lecture_page", hid=lecture["id"]) + f"#question-{question['id']}",
                    "source_url": question.get("source_pdf_url", ""), "source_page_no": question.get("source_page_no"),
                    "source_is_pdf": question.get("source_is_pdf", False), "ocr_text": question.get("ocr_text", ""),
                    "ai_comment": question.get("ai_comment") or question.get("note", ""),
                    "answer": question.get("standard_answer", ""), "correction_id": question["id"],
                    "solution": question.get("ai_comment") or question.get("note", ""),
                    "course_id": group["id"],
                })

    student_id = int(student_id)
    bank_result = student_bank_service.notebook(
        get_db(), student_id, subject=subject_filter, q=search, page=1, per_page=30)
    for question in bank_result["rows"]:
        review = question.get("review") or {}
        content = _notebook_structured_content(question["data"], review, bank_service)
        image_url = url_for("student_bank_file", pid=question["paper_id"], filename=content["image_name"]) if content["image_name"] else ""
        cards.append({
            "record_id": review.get("id"), "qid": question["id"], "source_type": "bank",
            "source_label": "题库收录", "subject": question.get("subject") or "",
            "context": " · ".join(filter(None, [question.get("paper_title"), str(question.get("year") or "")])),
            "no": question.get("question_no") or question.get("source_key"), "verdict": "自主收录",
            "status": review.get("status", "open"), "date": review.get("created_at") or "",
            "stem": content["stem"], "tags": content["tags"], "image_url": image_url,
            "image_title": "题库试题图片", "detail_url": url_for("student_bank_question", qid=question["id"]),
            "source_url": "", "answer": content["answer"], "solution": content["solution"],
        })

    school_result = school_service.notebook(
        get_db(), student_id, subject=subject_filter, q=search, page=1, per_page=30)
    for question in school_result["rows"]:
        review, publication = question.get("review") or {}, question["publication"]
        content = _notebook_structured_content(question["data"], review, bank_service)
        image_url = url_for("student_school_file", pid=publication["id"], filename=content["image_name"]) if content["image_name"] else ""
        cards.append({
            "record_id": review.get("id"), "qid": question["id"], "source_type": "school",
            "source_label": "校内真题", "subject": publication.get("subject", ""),
            "context": publication.get("title", "校内考试"), "no": question.get("question_no") or question.get("ordinal"),
            "verdict": "自主收录", "status": review.get("status", "open"),
            "date": review.get("created_at") or "", "stem": content["stem"],
            "tags": content["tags"], "image_url": image_url, "image_title": "校内真题图片",
            "detail_url": url_for("student_school_question", pid=publication["id"], key=question["source_key"]),
            "source_url": "", "answer": content["answer"], "solution": content["solution"],
            "paper_title": publication.get("title", ""), "course_id": publication.get("course_id"),
        })

    manual_sql = ("SELECT q.*,c.name AS course_name FROM student_manual_wrong_questions q "
                  "JOIN courses c ON c.id=q.course_id JOIN enrollments e ON e.course_id=q.course_id "
                  "AND e.student_id=q.student_id WHERE q.student_id=? AND q.dismissed=0")
    manual_params = [student_id]
    if subject_filter:
        manual_sql += " AND q.subject=?"
        manual_params.append(subject_filter)
    for word in search.split():
        manual_sql += " AND instr(lower(q.stem || char(10) || q.answer || char(10) || q.solution),lower(?))>0"
        manual_params.append(word)
    manual_total = get_db().execute(f"SELECT COUNT(*) FROM ({manual_sql})", manual_params).fetchone()[0]
    manual_rows = get_db().execute(manual_sql + " ORDER BY q.created_at DESC,q.id DESC LIMIT 30",
                                   manual_params).fetchall()
    for question in manual_rows:
        manual_is_pdf = str(question["image_path"]).lower().endswith(".pdf")
        manual_image_url = url_for("uploaded_file", filename=question["image_path"], page=1) if manual_is_pdf else (
            url_for("uploaded_file", filename=question["image_path"]) if question["image_path"] else "")
        tags = [row[0] for row in get_db().execute(
            "SELECT n.name FROM student_manual_question_nodes qn JOIN kg_nodes n "
            "ON n.id=qn.node_id AND n.graph_id=qn.graph_id WHERE qn.question_id=? "
            "ORDER BY qn.relevance DESC,n.name", (question["id"],))]
        cards.append({
            "record_id": question["id"], "qid": question["id"], "source_type": "manual",
            "source_label": "自主录题", "subject": question["subject"],
            "context": question["course_name"], "no": question["source_no"] or question["id"], "verdict": "自主录入",
            "status": question["status"], "date": question["created_at"],
            "stem": question["stem"], "tags": tags,
            "image_url": manual_image_url,
            "image_title": "自主上传题图", "detail_url": url_for("student_wrong_questions", source="manual") + f"#manual-{question['id']}",
            "source_url": url_for("uploaded_file", filename=question["image_path"]) if manual_is_pdf else "",
            "source_is_pdf": manual_is_pdf,
            "answer": question["answer"], "solution": question["solution"],
            "answer_unverified": True,
            "course_id": question["course_id"],
        })

    # Query-level visibility filtering precedes these UI filters; never infer source permission in the template.
    if subject_filter:
        cards = [card for card in cards if card["subject"] == subject_filter]
    if tag_filter:
        cards = [card for card in cards if tag_filter.intersection(card["tags"])]
    if verdict_filter:
        cards = [card for card in cards if card["source_type"] == "homework" and card["verdict"] == verdict_filter]
    if course_filter:
        cards = [card for card in cards if card.get("course_id") == course_filter]
    source_counts = {source: sum(card["source_type"] == source for card in cards)
                     for source in ("homework", "bank", "school", "manual")}
    if not tag_filter and not verdict_filter and not course_filter:
        source_counts["bank"] = bank_result["total"]
        source_counts["school"] = school_result["total"]
        source_counts["manual"] = manual_total
    if source_filter != "all":
        cards = [card for card in cards if card["source_type"] == source_filter]
    counts = {"all": len(cards), "wrong": sum(card["verdict"] == "错" for card in cards),
              "partial": sum(card["verdict"] == "半对" for card in cards),
              "open": sum(card["status"] == "open" for card in cards),
              "reviewed": sum(card["status"] == "reviewed" for card in cards),
              "mastered": sum(card["status"] == "mastered" for card in cards)}
    if review_filter:
        cards = [card for card in cards if card["status"] == review_filter]
    cards.sort(key=lambda card: str(card.get("date") or ""), reverse=True)
    note_db = get_db()
    for card in cards:
        card["detail_page_url"] = url_for(
            "student_wrong_question_detail", source_type=card["source_type"],
            record_id=card["record_id"])
        qid = card.get("qid") or card["record_id"]
        note = _get_wrong_question_note(note_db, student_id, card["source_type"], qid)
        note_data = _wrong_question_note_payload(note)
        card["has_answer_note"] = bool(note_data)
        card["answer_note"] = note_data
        card["figure_complexity"] = (
            (note_data or {}).get("figure_complexity")
            or _infer_figure_complexity(card.get("subject"), card.get("tags"), card.get("stem")))
    return cards, counts, source_counts


@_routes.route("/student/wrong-questions")
@role_required("student")
def student_wrong_questions():
    """学生统一错题卡片流：聚合已发布作业、主动收录题库与校内真题。"""
    course_filter = request.args.get("course", type=int) or 0
    tag_filter = [t.strip() for t in (request.args.get("tags") or "").split(",")
                  if t.strip()]
    verdict_filter = (request.args.get("verdict") or "").strip()
    review_filter = (request.args.get("review") or "").strip()
    source_filter = (request.args.get("source") or "all").strip()
    subject_filter = (request.args.get("subject") or "").strip()
    search = (request.args.get("q") or "").strip()
    if source_filter not in ("all", "homework", "bank", "school", "manual"):
        abort(400)
    if len(subject_filter) > 40 or len(search) > 200 or "\x00" in subject_filter + search:
        abort(400)
    by_course, courses, counts, filters, _ = _get_wrong_questions_data(
        g.user["id"], course_filter, tag_filter, verdict_filter, "")
    notebook_cards, counts, source_counts = _student_wrong_question_cards(
        g.user["id"], by_course, source_filter=source_filter, review_filter=review_filter,
        tag_filter=tag_filter, verdict_filter=verdict_filter, course_filter=course_filter,
        subject_filter=subject_filter, search=search)
    db = get_db()
    manual_courses = [dict(row) for row in db.execute(
        "SELECT DISTINCT c.id,c.name,c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
        "WHERE e.student_id=? ORDER BY c.name", (g.user["id"],))]
    subjects = {row[0] for row in db.execute(
        "SELECT DISTINCT c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
        "WHERE e.student_id=?", (g.user["id"],)) if row[0]}
    subjects.update(row[0] for row in db.execute(
        "SELECT DISTINCT p.subject FROM student_bank_question_reviews r "
        "JOIN system_bank_questions q ON q.id=r.question_id "
        "JOIN system_bank_papers p ON p.id=q.paper_id WHERE r.student_id=?", (g.user["id"],)) if row[0])
    return render_template(
        "student_wrong_questions.html", by_course=by_course, notebook_cards=notebook_cards,
        courses=courses, counts=counts, filters=filters,
        tag_filter=tag_filter, verdict_filter=verdict_filter,
        review_filter=review_filter, source_filter=source_filter,
        source_counts=source_counts, subject_filter=subject_filter, search=search,
        subjects=sorted(subjects), manual_courses=manual_courses)


def _student_manual_ai_teacher(db, student_id, course_id):
    """选取该学生课程的教师 AI 配置，不借用无关课程的 Key。"""
    rows = db.execute(
        "SELECT u.id FROM courses c JOIN enrollments e ON e.course_id=c.id "
        "JOIN users u ON u.id=c.teacher_id WHERE e.student_id=? AND c.id=? "
        "AND u.active=1 AND u.role='teacher' UNION "
        "SELECT u.id FROM course_teachers ct JOIN enrollments e ON e.course_id=ct.course_id "
        "JOIN users u ON u.id=ct.teacher_id WHERE e.student_id=? AND ct.course_id=? "
        "AND u.active=1 AND u.role='teacher'",
        (student_id, course_id, student_id, course_id)).fetchall()
    errors = []
    for row in rows:
        api_url, api_key, model, error = _ai_endpoint(row["id"])
        if not error:
            return row["id"], (api_url, api_key, model), ""
        errors.append(error)
    return 0, ("", "", ""), errors[0] if errors else "请先加入一门已配置 AI 服务的课程"


@_routes.route("/student/manual-wrong-question/upload", methods=["POST"])
@role_required("student")
def student_manual_wrong_question_upload():
    """上传单题图片/PDF，OCR 后匹配本人课程图谱并保存学生自建错题。"""
    db = get_db()
    student_id = g.user["id"]
    course_id = request.form.get("course_id", type=int) or 0
    course = db.execute(
        "SELECT c.id,c.name,c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
        "WHERE c.id=? AND e.student_id=?", (course_id, student_id)).fetchone()
    if not course:
        return jsonify(ok=False, error="请选择本人已加入的有效课程"), 403
    upload = request.files.get("file") or request.files.get("image")
    if not upload or not upload.filename:
        return jsonify(ok=False, error="请选择题目图片或 PDF 文件"), 400
    try:
        _validate_upload(upload)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    teacher_id, endpoint, config_error = _student_manual_ai_teacher(db, student_id, course_id)
    if config_error:
        return jsonify(ok=False, error=config_error), 503
    attempts = db.execute(
        "SELECT COUNT(*) FROM student_manual_question_attempts WHERE student_id=? "
        "AND created_at>=datetime('now','-1 minute')", (student_id,)).fetchone()[0]
    if attempts >= 3:
        return jsonify(ok=False, error="识别次数较频繁，请稍等一分钟后重试"), 429
    db.execute("DELETE FROM student_manual_question_attempts WHERE created_at<datetime('now','-1 day')")
    db.execute("INSERT INTO student_manual_question_attempts(student_id) VALUES(?)", (student_id,))
    db.commit()

    image_path = ""
    operation = None
    question_saved = False
    try:
        image_path = save_student_manual_upload(upload, student_id)
        api_url, api_key, model = endpoint
        operation = _start_ai_operation(teacher_id, "student_manual_question", model,
                                       course_id=course_id, resource_key=f"student:{student_id}")
        from utilities import student_manual_questions as manual_service
        absolute_path = os.path.join(_upload_dir(), *image_path.split("/"))
        parsed, ocr_error = manual_service.extract_single_question(
            absolute_path, api_url, api_key, model, usage_hook=operation.get("usage_hook"))
        if ocr_error:
            _finish_ai_operation(operation, "failed", ocr_error)
            os.remove(absolute_path)
            return jsonify(ok=False, error=ocr_error), 422
        solution, solution_error = manual_service.generate_solution(
            parsed["stem"], course["subject"], api_url, api_key, model,
            usage_hook=operation.get("usage_hook"))
        matches = manual_service.match_knowledge_nodes(
            db, student_id, course_id, course["subject"], parsed["stem"], limit=3)

        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,source_no,stem,answer,solution,image_path) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (student_id, course_id, course["subject"], parsed["source_no"], parsed["stem"], solution["answer"],
             solution["solution"], image_path))
        question_id = cursor.lastrowid
        for node in matches:
            db.execute("INSERT INTO student_manual_question_nodes(question_id,graph_id,node_id,relevance) "
                       "VALUES(?,?,?,?)", (question_id, node["graph_id"], node["node_id"], node["score"]))
            db.execute(
                "INSERT INTO student_weak_points(student_id,course_id,graph_id,node_id,tag,node_name,definition,"
                "source_submission_id,status,status_lecture_id,wrong_count,partial_count,right_count,total_count) "
                "VALUES(?,?,?,?,?,?,?,0,'weak',0,0,0,0,0) "
                "ON CONFLICT(student_id,course_id,tag) DO UPDATE SET graph_id=excluded.graph_id,"
                "node_id=excluded.node_id,node_name=excluded.node_name,definition=excluded.definition,"
                "status='weak',status_lecture_id=0,updated_at=CURRENT_TIMESTAMP",
                (student_id, course_id, node["graph_id"], node["node_id"], node["name"], node["name"], node["definition"]))
        db.commit()
        question_saved = True
        _sync_manual_weak_point_status(db, student_id, question_id)
        db.commit()
        warning = solution_error or ("未匹配到知识图谱节点；错题已保存，可稍后补充标签。" if not matches else "")
        _finish_ai_operation(operation, "success", result={
            "question_id": question_id, "kg_nodes": [node["node_id"] for node in matches],
            "solution_warning": warning})
        image_is_pdf = image_path.lower().endswith(".pdf")
        question = {
            "id": question_id, "record_id": question_id, "source_type": "manual",
            "source_label": "自主录题", "subject": course["subject"],
            "no": parsed["source_no"] or question_id, "stem": parsed["stem"],
            "answer": solution["answer"], "solution": solution["solution"],
            "tags": [node["name"] for node in matches], "status": "open",
            "answer_unverified": True,
            "context": course["name"], "course_id": course_id,
            "image_url": url_for("uploaded_file", filename=image_path, page=1 if image_is_pdf else None),
            "source_url": url_for("uploaded_file", filename=image_path) if image_is_pdf else "",
            "source_is_pdf": image_is_pdf, "source_page_no": 1 if image_is_pdf else None,
            "image_title": "自主上传题图",
            "detail_url": url_for("student_wrong_question_detail", source_type="manual", record_id=question_id),
            "csrf": csrf_token(),
            "created_at": db.execute("SELECT created_at FROM student_manual_wrong_questions WHERE id=?",
                                      (question_id,)).fetchone()[0],
        }
        return jsonify(ok=True, question=question, warning=warning,
                       message="已识别并关联知识点，错题已加入统一卡片流")
    except ValueError as exc:
        db.rollback()
        if operation:
            _finish_ai_operation(operation, "failed", str(exc))
        if image_path and not question_saved:
            try:
                os.remove(os.path.join(_upload_dir(), *image_path.split("/")))
            except OSError:
                pass
        return jsonify(ok=False, error=str(exc)), 400
    except Exception as exc:
        db.rollback()
        log.exception("学生自主错题识别失败 student=%s course=%s", student_id, course_id)
        if operation:
            _finish_ai_operation(operation, "failed", str(exc))
        if image_path and not question_saved:
            try:
                os.remove(os.path.join(_upload_dir(), *image_path.split("/")))
            except OSError:
                pass
        return jsonify(ok=False, error="错题识别暂时失败，请稍后重试"), 500


def _student_owned_question(db, question_id, student_id):
    """学生逐题入口共用归属检查，不接受表单中的其他学生身份。"""
    return db.execute(
        "SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "JOIN enrollments e ON e.course_id=l.course_id AND e.student_id=s.student_id "
        "WHERE q.id=? AND s.student_id=?", (question_id, student_id)).fetchone()


def _wrong_question_payload():
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        return payload
    payload = request.form.to_dict()
    if payload.get("items"):
        try:
            payload["items"] = json.loads(payload["items"])
        except (TypeError, ValueError):
            payload["items"] = None
    return payload


def _wrong_question_items(value):
    if not isinstance(value, list) or not value or len(value) > 100:
        return None
    items = []
    for item in value:
        if not isinstance(item, dict):
            return None
        source = item.get("source_type")
        record_id = item.get("id", item.get("record_id"))
        if source not in ("homework", "bank", "school", "manual"):
            return None
        try:
            record_id = int(record_id)
        except (TypeError, ValueError):
            return None
        if record_id <= 0:
            return None
        normalized = {"source_type": source, "id": record_id}
        if normalized not in items:
            items.append(normalized)
    return items


def _student_wrong_item_exists(db, student_id, item):
    source, record_id = item["source_type"], item["id"]
    if source == "homework":
        return db.execute(
            "SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            "JOIN lectures l ON l.id=s.lecture_id "
            "JOIN enrollments e ON e.course_id=l.course_id AND e.student_id=s.student_id "
            "WHERE q.id=? AND s.student_id=? AND q.verdict IN ('错','半对') AND s.report_published=1 "
            "AND s.id=(SELECT MAX(s2.id) FROM submissions s2 "
            "WHERE s2.lecture_id=s.lecture_id AND s2.student_id=s.student_id)",
            (record_id, student_id)).fetchone()
    if source == "bank":
        return db.execute(
            "SELECT r.id FROM student_bank_question_reviews r "
            "JOIN system_bank_questions q ON q.id=r.question_id "
            "WHERE r.id=? AND r.student_id=?", (record_id, student_id)).fetchone()
    if source == "manual":
        return db.execute(
            "SELECT r.id FROM student_manual_wrong_questions r "
            "JOIN enrollments e ON e.course_id=r.course_id AND e.student_id=r.student_id "
            "WHERE r.id=? AND r.student_id=?", (record_id, student_id)).fetchone()
    # Only published or the student's own exam snapshots are addressable.
    return db.execute(
        "SELECT r.id FROM student_exam_question_reviews r "
        "JOIN exam_publications p ON p.id=r.publication_id "
        "JOIN exams x ON x.id=r.exam_id JOIN enrollments e ON e.course_id=x.course_id "
        "AND e.student_id=r.student_id WHERE r.id=? AND r.student_id=? "
        "AND p.visibility IN ('students','self')",
        (record_id, student_id)).fetchone()


_WRONG_NOTE_GEOMETRY_WORDS = (
    "几何", "图形", "证明", "作图", "辅助线", "立体几何", "解析几何",
    "三角形", "四边形", "圆", "相似", "全等",
)


def _wrong_question_note_key(source_type, question_id):
    return f"{source_type}:{question_id}"


def _wrong_question_question_id(db, student_id, item):
    """把错题记录解析为稳定的题目 ID；题库/校内真题用题目 ID 而不是复习记录 ID。"""
    source, record_id = item["source_type"], item["id"]
    if source == "bank":
        row = db.execute(
            "SELECT question_id FROM student_bank_question_reviews "
            "WHERE id=? AND student_id=?", (record_id, student_id)).fetchone()
        return row["question_id"] if row else None
    if source == "school":
        row = db.execute(
            "SELECT publication_id,source_key FROM student_exam_question_reviews "
            "WHERE id=? AND student_id=?", (record_id, student_id)).fetchone()
        if not row:
            return None
        from utilities import student_school_exams as school_service
        publication = school_service.get_publication(db, student_id, row["publication_id"])
        question = school_service.question_view(publication, row["source_key"]) if publication else None
        return question["id"] if question else None
    return record_id


def _get_wrong_question_note(db, student_id, source_type, question_id):
    if not question_id:
        return None
    return db.execute(
        "SELECT * FROM student_wrong_question_notes "
        "WHERE student_id=? AND source_type=? AND source_key=?",
        (student_id, source_type, _wrong_question_note_key(source_type, question_id))).fetchone()


def _wrong_question_note_payload(row):
    if not row:
        return None
    data = dict(row)
    data["answer_image_url"] = (
        url_for("uploaded_file", filename=data["answer_image_path"])
        if data.get("answer_image_path") else "")
    return data


def _infer_figure_complexity(subject, tags, stem=""):
    """阶段 1 保守判断：数学题含几何/图形标签时默认按复杂图形处理，学生可改。"""
    subject = str(subject or "")
    tag_text = " ".join(str(tag) for tag in (tags or []))
    text = f"{subject} {tag_text} {stem or ''}"
    if "数学" in subject and any(word in text for word in _WRONG_NOTE_GEOMETRY_WORDS):
        return "complex"
    return "unknown"


def _sync_manual_weak_point_status(db, student_id, question_id):
    """自主录题掌握/移出后同步该题关联节点的薄弱点状态。"""
    question = db.execute("SELECT course_id FROM student_manual_wrong_questions WHERE id=? AND student_id=?",
                          (question_id, student_id)).fetchone()
    if not question:
        return
    course_id = question["course_id"]
    nodes = db.execute("SELECT graph_id,node_id FROM student_manual_question_nodes WHERE question_id=?",
                       (question_id,)).fetchall()
    for node in nodes:
        stats = db.execute(
            "SELECT COUNT(*) AS total,COALESCE(SUM(q.status='open'),0) AS open_count,"
            "COALESCE(SUM(q.status='reviewed'),0) AS reviewed_count "
            "FROM student_manual_wrong_questions q JOIN student_manual_question_nodes n ON n.question_id=q.id "
            "WHERE q.student_id=? AND q.course_id=? AND q.dismissed=0 AND n.graph_id=? AND n.node_id=?",
            (student_id, course_id, node["graph_id"], node["node_id"])).fetchone()
        point = db.execute("SELECT id,wrong_count,partial_count FROM student_weak_points "
                           "WHERE student_id=? AND course_id=? AND graph_id=? AND node_id=?",
                           (student_id, course_id, node["graph_id"], node["node_id"])).fetchone()
        if not point:
            continue
        if stats["open_count"]:
            status = "weak"
        elif stats["reviewed_count"]:
            status = "reviewed"
        elif point["wrong_count"] or point["partial_count"]:
            # Existing teacher-marked mistakes keep a node weak even when self-entered items are mastered.
            status = "weak"
        else:
            status = "mastered" if stats["total"] else "removed"
        db.execute("UPDATE student_weak_points SET status=?,status_lecture_id=0,updated_at=CURRENT_TIMESTAMP "
                   "WHERE id=?", (status, point["id"]))


def _student_wrong_item_undo_payload(db, student_id, item):
    """验证并读取本人主动收录在 5 秒内的撤销快照。"""
    row = db.execute(
        "SELECT payload_json FROM student_wrong_question_undo WHERE student_id=? "
        "AND source_type=? AND original_id=? AND created_at>=datetime('now','-5 seconds')",
        (student_id, item["source_type"], item["id"])).fetchone()
    if not row:
        return None
    try:
        saved = json.loads(row["payload_json"])
    except (TypeError, ValueError):
        return None
    if not isinstance(saved, dict) or saved.get("id") != item["id"]:
        return None
    if item["source_type"] == "bank":
        if not db.execute("SELECT 1 FROM system_bank_questions WHERE id=?", (saved.get("question_id"),)).fetchone():
            return None
        if db.execute("SELECT 1 FROM student_bank_question_reviews WHERE student_id=? AND question_id=?",
                      (student_id, saved.get("question_id"))).fetchone():
            return None
    else:
        accessible = db.execute(
            "SELECT 1 FROM exam_publications p JOIN exams x ON x.id=p.exam_id "
            "JOIN enrollments e ON e.course_id=x.course_id AND e.student_id=? "
            "WHERE p.id=? AND x.id=? AND p.visibility IN ('students','self')",
            (student_id, saved.get("publication_id"), saved.get("exam_id"))).fetchone()
        if not accessible:
            return None
        if db.execute("SELECT 1 FROM student_exam_question_reviews WHERE student_id=? AND exam_id=? "
                      "AND source_key=?", (student_id, saved.get("exam_id"), saved.get("source_key"))).fetchone():
            return None
    return saved


def _wrong_question_response(ok, status_code=200, **values):
    if _ajax_request():
        return jsonify(ok=ok, **values), status_code
    flash(values.get("message") if ok else values.get("error", "操作失败"))
    return redirect(url_for("student_wrong_questions"))


def _selected_wrong_question_cards(student_id, items):
    """按 API 所有权边界解析组卷题目，只返回学生当前可见的收录。"""
    db = get_db()
    if any(not _student_wrong_item_exists(db, student_id, item) for item in items):
        return None, "部分题目已不可见或不属于当前学生"
    by_course, _, _, _, _ = _get_wrong_questions_data(student_id)
    cards, _, _ = _student_wrong_question_cards(student_id, by_course)
    lookup = {(card["source_type"], card["record_id"]): card for card in cards}
    selected = []
    for item in items:
        card = lookup.get((item["source_type"], item["id"]))
        if not card:
            return None, "部分题目已不在当前错题列表中，请刷新后重新选择"
        # 作业页/自主录题原始扫描可能包含手写答案；空白重做卷只带题库或发布快照中的题目配图。
        selected.append({**card, "image_url": card["image_url"]
                         if item["source_type"] in ("bank", "school") else ""})
    return selected, ""


@_routes.route("/student/wrong-question/<source_type>/<int:record_id>")
@role_required("student")
def student_wrong_question_detail(source_type, record_id):
    """统一错题详情与上下文伴学入口；题目仍按来源服务端授权。"""
    items = _wrong_question_items([{"source_type": source_type, "id": record_id}])
    if not items or not _student_wrong_item_exists(get_db(), g.user["id"], items[0]):
        abort(404)
    questions, error = _selected_wrong_question_cards(g.user["id"], items)
    if error or not questions:
        abort(404)
    question = questions[0]
    question["assistant_url"] = url_for(
        "student_wrong_question_detail", source_type=source_type, record_id=record_id)
    corrections = []
    if source_type == "homework":
        corrections = [dict(row) for row in get_db().execute(
            "SELECT id,content,image_path,created_at FROM question_corrections "
            "WHERE student_id=? AND question_id=? ORDER BY created_at DESC",
            (g.user["id"], record_id))]
        for correction in corrections:
            if correction["image_path"]:
                correction["image_url"] = url_for("uploaded_file", filename=correction["image_path"])
    return render_template("student_wrong_question_detail.html", question=question,
                           corrections=corrections, correction_endpoint=(
                               url_for("student_question_correction_add", qid=record_id)
                               if source_type == "homework" else ""))


def _student_wrong_question_ai_course(db, student_id, card):
    course_id = card.get("course_id")
    if not course_id:
        row = db.execute("SELECT c.id FROM courses c JOIN enrollments e ON e.course_id=c.id "
                         "WHERE e.student_id=? ORDER BY CASE WHEN c.subject=? THEN 0 "
                         "WHEN instr(c.subject,?)>0 OR instr(?,c.subject)>0 THEN 1 ELSE 2 END,c.id LIMIT 1",
                         (student_id, card.get("subject", ""), card.get("subject", ""),
                          card.get("subject", ""))).fetchone()
        course_id = row["id"] if row else 0
    if not course_id or not db.execute(
            "SELECT 1 FROM enrollments WHERE student_id=? AND course_id=?", (student_id, course_id)).fetchone():
        return 0, ("", "", ""), "没有找到可用于本题学科的已加入课程"
    return _student_manual_ai_teacher(db, student_id, course_id)


@_routes.route("/student/wrong-question/<source_type>/<int:record_id>/variants", methods=["POST"])
@role_required("student")
def student_wrong_question_variants(source_type, record_id):
    """按本人当前可见错题生成三道变式练习，并实施小时/日配额。"""
    item = _wrong_question_items([{"source_type": source_type, "id": record_id}])
    db = get_db()
    if not item or not _student_wrong_item_exists(db, g.user["id"], item[0]):
        return jsonify(ok=False, error="题目不存在或无权访问"), 404
    questions, error = _selected_wrong_question_cards(g.user["id"], item)
    if error or not questions:
        return jsonify(ok=False, error=error or "题目当前不可见"), 404
    question = questions[0]
    teacher_id, endpoint, config_error = _student_wrong_question_ai_course(db, g.user["id"], question)
    if config_error:
        return jsonify(ok=False, error=config_error), 503
    db.execute("BEGIN IMMEDIATE")
    per_question = db.execute(
        "SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? AND source_type=? "
        "AND record_id=? AND created_at>=datetime('now','-1 hour')",
        (g.user["id"], source_type, record_id)).fetchone()[0]
    per_day = db.execute("SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? "
                         "AND created_at>=datetime('now','-1 day')", (g.user["id"],)).fetchone()[0]
    if per_question >= 3 or per_day >= 10:
        db.rollback()
        return jsonify(ok=False, error="变式题生成次数已达上限，请稍后再试"), 429
    db.execute("DELETE FROM student_variant_requests WHERE created_at<datetime('now','-30 days')")
    db.execute("INSERT INTO student_variant_requests(student_id,source_type,record_id) VALUES(?,?,?)",
               (g.user["id"], source_type, record_id))
    db.commit()

    api_url, api_key, model = endpoint
    operation = _start_ai_operation(teacher_id, "student_variants", model,
                                    course_id=question.get("course_id") or None,
                                    resource_key=f"wrong-question:{source_type}:{record_id}")
    from utilities import variant_service
    try:
        variants, generation_error = variant_service.generate_variant_questions(
            question["stem"], question.get("tags") or [], question.get("subject") or "学科",
            api_url, api_key, model, usage_hook=operation.get("usage_hook"))
    except Exception as exc:
        log.exception("学生错题变式生成异常 student=%s source=%s id=%s",
                      g.user["id"], source_type, record_id)
        _finish_ai_operation(operation, "failed", str(exc))
        return jsonify(ok=False, error="变式题生成暂时失败，请稍后重试"), 502
    if generation_error:
        _finish_ai_operation(operation, "failed", generation_error)
        return jsonify(ok=False, error=generation_error), 502
    _finish_ai_operation(operation, "success", result={"variant_count": len(variants)})
    return jsonify(ok=True, variants=variants, count=len(variants))


def _card_suggestion_decks(db, student_id):
    return [{"id": row["id"], "name": row["name"], "card_count": row["card_count"]}
            for row in _personal_decks(db, student_id)]


@_routes.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions", methods=["POST"])
@role_required("student")
def student_wrong_question_card_suggestions(source_type, record_id):
    """第一步：仅由 AI 判重并建立短期、会话绑定的生成 stage。"""
    item = _wrong_question_items([{"source_type": source_type, "id": record_id}])
    db = get_db()
    if not item or not _student_wrong_item_exists(db, g.user["id"], item[0]):
        return jsonify(ok=False, error="题目不存在或无权访问"), 404
    questions, error = _selected_wrong_question_cards(g.user["id"], item)
    if error or not questions:
        return jsonify(ok=False, error=error or "题目当前不可见"), 404
    question = questions[0]
    decks = _card_suggestion_decks(db, g.user["id"])
    default_deck_id = decks[0]["id"] if decks else 0
    note = question.get("answer_note") or {}
    if not question.get("has_answer_note"):
        return jsonify(ok=False, error="请先补录当时的答案，再生成建卡建议", need_answer=True), 400
    if question.get("figure_complexity") == "complex":
        return jsonify(ok=True, matches=[], decks=decks, default_deck_id=default_deck_id,
                       notice="这道题图形较复杂，暂不支持自动建卡；答案已保存")

    matches, catalog_fingerprint = card_suggestions.match_system_cards(
        db, g.user["id"], question.get("subject"), question.get("tags") or [],
        question.get("stem") or "", question.get("answer") or "",
        include_catalog_fingerprint=True)
    teacher_id, endpoint, config_error = _student_wrong_question_ai_course(db, g.user["id"], question)
    if config_error:
        return jsonify(ok=True, matches=matches, decks=decks,
                       default_deck_id=default_deck_id, local_only=True,
                       notice=f"{config_error}；以下仅为本地召回，未做 AI 语义判重，不能生成缺口卡")

    # 一次“查重→可选生成”流程只计一次限额，避免第二步再次扣额度。
    db.execute("BEGIN IMMEDIATE")
    per_question = db.execute(
        "SELECT COUNT(*) FROM student_card_suggestion_requests WHERE student_id=? "
        "AND source_type=? AND record_id=? AND created_at>=datetime('now','-1 hour')",
        (g.user["id"], source_type, record_id)).fetchone()[0]
    per_day = db.execute(
        "SELECT COUNT(*) FROM student_card_suggestion_requests WHERE student_id=? "
        "AND created_at>=datetime('now','-1 day')", (g.user["id"],)).fetchone()[0]
    if per_question >= 3 or per_day >= 10:
        db.rollback()
        return jsonify(ok=False, matches=matches, decks=decks, default_deck_id=default_deck_id,
                       error="建卡建议生成次数已达上限，请稍后再试"), 429
    db.execute("DELETE FROM student_card_suggestion_requests WHERE created_at<datetime('now','-30 days')")
    db.execute("INSERT INTO student_card_suggestion_requests(student_id,source_type,record_id) "
               "VALUES(?,?,?)", (g.user["id"], source_type, record_id))
    db.commit()

    api_url, api_key, model = endpoint
    operation = _start_ai_operation(teacher_id, "student_card_semantic_dedup", model,
                                    course_id=question.get("course_id") or None,
                                    resource_key=f"wrong-question:{source_type}:{record_id}")
    try:
        classified, uncovered_points, match_error = card_suggestions.judge_system_card_matches(
            question, note, matches, api_url, api_key, model,
            usage_hook=operation.get("usage_hook"))
    except Exception as exc:
        log.exception("学生错题系统卡语义查重异常 student=%s source=%s id=%s",
                      g.user["id"], source_type, record_id)
        _finish_ai_operation(operation, "failed", str(exc))
        return jsonify(ok=False, matches=matches, decks=decks, default_deck_id=default_deck_id,
                       error="系统卡语义查重暂时失败，请稍后重试"), 502
    if match_error:
        _finish_ai_operation(operation, "failed", match_error)
        return jsonify(ok=False, matches=matches, decks=decks, default_deck_id=default_deck_id,
                       error=match_error), 502

    # 即使模型漏写缺口，只要没有高置信度 full 命中，就按保守策略保留一个缺口，
    # 避免错误地把“相关卡”当作已覆盖并静默跳过建卡。
    fully_covered = bool(not uncovered_points and any(
        match.get("ai_confirmed") for match in classified))
    if not fully_covered and not uncovered_points:
        uncovered_points = ["当前错题的核心知识点与对应错因提醒"]

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    sid = str(session.get("sid") or "")
    if not sid:
        _finish_ai_operation(operation, "failed", "会话标识缺失")
        return jsonify(ok=False, error="登录会话已失效，请刷新页面后重试"), 401
    now_ts = int(time.time())
    decisions = {
        "matches": [{key: match.get(key) for key in (
            "card_id", "ai_coverage", "ai_confidence", "ai_confirmed")}
            for match in classified],
        "uncovered_points": uncovered_points,
        "fully_covered": fully_covered,
    }
    db.execute("DELETE FROM student_card_suggestion_stages WHERE expires_at<=?", (now_ts,))
    db.execute(
        "INSERT INTO student_card_suggestion_stages(token_hash,student_id,session_id,source_type,"
        "record_id,input_hash,candidate_hash,decisions_json,created_at,expires_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (token_hash, g.user["id"], sid, source_type, record_id,
         card_suggestions.question_fingerprint(question, note),
         catalog_fingerprint,
         json.dumps(decisions, ensure_ascii=False), now_ts, now_ts + 900))
    db.commit()
    _finish_ai_operation(operation, "success",
                         result={"match_count": len(classified),
                                 "uncovered_count": len(uncovered_points),
                                 "fully_covered": fully_covered})
    return jsonify(ok=True, stage_token=token, matches=classified,
                   uncovered_points=uncovered_points, fully_covered=fully_covered,
                   decks=decks, default_deck_id=default_deck_id)


@_routes.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions/generate",
               methods=["POST"])
@role_required("student")
def student_wrong_question_card_suggestion_generate(source_type, record_id):
    """第二步：校验 stage 与候选快照后，只生成尚未覆盖的缺口卡。"""
    item = _wrong_question_items([{"source_type": source_type, "id": record_id}])
    db = get_db()
    if not item or not _student_wrong_item_exists(db, g.user["id"], item[0]):
        return jsonify(ok=False, error="题目不存在或无权访问"), 404
    questions, error = _selected_wrong_question_cards(g.user["id"], item)
    if error or not questions:
        return jsonify(ok=False, error=error or "题目当前不可见"), 404
    question = questions[0]
    note = question.get("answer_note") or {}
    if not question.get("has_answer_note"):
        return jsonify(ok=False, error="请先补录当时的答案，再生成建卡建议", need_answer=True), 400
    if question.get("figure_complexity") == "complex":
        return jsonify(ok=False, error="这道题图形较复杂，暂不支持自动建卡"), 400
    payload = _wrong_question_payload()
    token = payload.get("stage_token")
    if not isinstance(token, str) or not token or len(token) > 128:
        return jsonify(ok=False, error="查重结果无效，请重新查重"), 400
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    teacher_id, endpoint, config_error = _student_wrong_question_ai_course(db, g.user["id"], question)
    if config_error:
        return jsonify(ok=False, error=config_error), 503

    # 锁住数据库核验并消费一次性 token；模型调用发生在事务提交之后。
    db.execute("BEGIN IMMEDIATE")
    stage = db.execute(
        "SELECT * FROM student_card_suggestion_stages WHERE token_hash=?",
        (token_hash,)).fetchone()
    now_ts = int(time.time())
    if (not stage or stage["student_id"] != g.user["id"]
            or stage["session_id"] != str(session.get("sid") or "")
            or stage["source_type"] != source_type or stage["record_id"] != record_id
            or stage["expires_at"] <= now_ts):
        db.rollback()
        return jsonify(ok=False, error="查重结果已失效或不属于当前会话，请重新查重"), 409
    if stage["input_hash"] != card_suggestions.question_fingerprint(question, note):
        db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
        db.commit()
        return jsonify(ok=False, error="错题或答案已变化，请重新查重后再生成"), 409
    current_candidates, catalog_fingerprint = card_suggestions.match_system_cards(
        db, g.user["id"], question.get("subject"), question.get("tags") or [],
        question.get("stem") or "", question.get("answer") or "",
        include_catalog_fingerprint=True)
    if stage["candidate_hash"] != catalog_fingerprint:
        db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
        db.commit()
        return jsonify(ok=False, error="可用系统卡已更新，请重新查重，避免沿用过期覆盖结论"), 409
    try:
        decisions = json.loads(stage["decisions_json"])
    except (TypeError, ValueError):
        decisions = None
    if not isinstance(decisions, dict) or not isinstance(decisions.get("matches"), list) \
            or not isinstance(decisions.get("uncovered_points"), list):
        db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
        db.commit()
        return jsonify(ok=False, error="查重结果格式无效，请重新查重"), 409
    if decisions.get("fully_covered") and not decisions["uncovered_points"]:
        db.rollback()
        return jsonify(ok=False, error="已有系统卡完整覆盖本题，无需生成重复卡片"), 409
    by_id = {candidate["card_id"]: candidate for candidate in current_candidates}
    classified = []
    for decision in decisions["matches"]:
        card_id = decision.get("card_id") if isinstance(decision, dict) else None
        if (not isinstance(card_id, int) or isinstance(card_id, bool)
                or card_id not in by_id):
            db.rollback()
            return jsonify(ok=False, error="查重候选已失效，请重新查重"), 409
        match = dict(by_id[card_id])
        match.update(
            ai_coverage=decision.get("ai_coverage"),
            ai_confidence=decision.get("ai_confidence"),
            ai_reason=decision.get("ai_reason"),
            ai_confirmed=bool(decision.get("ai_confirmed")),
        )
        classified.append(match)
    uncovered_points = decisions["uncovered_points"]
    db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
    db.commit()

    api_url, api_key, model = endpoint
    operation = _start_ai_operation(teacher_id, "student_card_suggestions", model,
                                    course_id=question.get("course_id") or None,
                                    resource_key=f"wrong-question:{source_type}:{record_id}")
    try:
        cards, generation_error = card_suggestions.generate_card_suggestions(
            question, note, classified, api_url, api_key, model,
            usage_hook=operation.get("usage_hook"), uncovered_points=uncovered_points)
    except Exception as exc:
        log.exception("学生错题缺口建卡生成异常 student=%s source=%s id=%s",
                      g.user["id"], source_type, record_id)
        _finish_ai_operation(operation, "failed", str(exc))
        return jsonify(ok=False, error="建卡建议生成暂时失败，请重新查重后重试"), 502
    if generation_error:
        _finish_ai_operation(operation, "failed", generation_error)
        return jsonify(ok=False, error=generation_error), 502
    _finish_ai_operation(operation, "success",
                         result={"card_count": len(cards), "match_count": len(classified),
                                 "uncovered_count": len(uncovered_points)})
    return jsonify(ok=True, cards=cards)


@_routes.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions/adopt",
               methods=["POST"])
@role_required("student")
def student_wrong_question_card_suggestion_adopt(source_type, record_id):
    """把系统卡或 AI 候选卡写入本人卡组；同一卡组按内容哈希去重。"""
    item = _wrong_question_items([{"source_type": source_type, "id": record_id}])
    db = get_db()
    if not item or not _student_wrong_item_exists(db, g.user["id"], item[0]):
        return jsonify(ok=False, error="题目不存在或无权访问"), 404
    questions, error = _selected_wrong_question_cards(g.user["id"], item)
    if error or not questions:
        return jsonify(ok=False, error=error or "题目当前不可见"), 404
    question = questions[0]
    payload = _wrong_question_payload()
    try:
        deck_id = int(payload.get("deck_id") or 0)
    except (TypeError, ValueError):
        return jsonify(ok=False, error="卡组参数无效"), 400
    if deck_id:
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
            (deck_id, g.user["id"])).fetchone()
        if not deck:
            return jsonify(ok=False, error="卡组不存在或无权访问"), 403
    else:
        deck = _ensure_personal_deck(db, g.user["id"], "错题卡片",
                                     subject=question.get("subject") or "")
        deck_id = deck["id"]

    system_card_id = payload.get("system_card_id")
    if system_card_id:
        try:
            system_card_id = int(system_card_id)
        except (TypeError, ValueError):
            return jsonify(ok=False, error="系统卡片参数无效"), 400
        if not _student_can_access_card(db, g.user["id"], system_card_id):
            return jsonify(ok=False, error="系统卡片不存在或无权访问"), 404
        row = db.execute(
            "SELECT c.front_html, c.back_html, COALESCE(n.tags,'') AS tags FROM flashcards c "
            "LEFT JOIN flashcard_notes n ON n.id=c.note_id WHERE c.id=?", (system_card_id,)).fetchone()
        if not row:
            return jsonify(ok=False, error="系统卡片已不存在"), 404
        front, back, tags, source = row["front_html"], row["back_html"], row["tags"], "system"
    else:
        front = str(payload.get("front") or "").strip()[:flashcard_utils.MAX_FRONT_CHARS]
        back = str(payload.get("back") or "").strip()[:flashcard_utils.MAX_BACK_CHARS]
        tags = card_suggestions.normalize_tags(payload.get("tags") or "")
        source = "manual"

    front_html = flashcard_utils.sanitize_html(front)
    back_html = flashcard_utils.sanitize_html(back)
    if not flashcard_utils.plain_text(front_html, 0) or not flashcard_utils.plain_text(back_html, 0):
        return jsonify(ok=False, error="卡片正面和背面都不能为空"), 400
    digest = flashcard_utils.content_hash(front_html, back_html)
    existing = db.execute("SELECT id FROM flashcards WHERE deck_id=? AND content_hash=?",
                          (deck_id, digest)).fetchone()
    if existing:
        return jsonify(ok=True, duplicate=True, card_id=existing["id"], deck_id=deck_id,
                       deck_name=deck["name"], message="这张卡片已在当前卡组中")
    note = db.execute(
        "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) VALUES(?,?,?,?,?)",
        (deck_id, front_html, back_html, tags, source))
    position = db.execute("SELECT COALESCE(MAX(position),0)+1 FROM flashcards WHERE deck_id=?",
                          (deck_id,)).fetchone()[0]
    card = db.execute(
        "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
        "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
        (note.lastrowid, deck_id, front_html, back_html, digest,
         secrets.token_hex(12), position))
    db.commit()
    return jsonify(ok=True, duplicate=False, card_id=card.lastrowid, deck_id=deck_id,
                   deck_name=deck["name"], message=f"已加入「{deck['name']}」")


@_routes.route("/student/paper-compose", methods=["GET", "POST"])
@role_required("student")
def student_paper_compose():
    """校验选中题目并呈现组卷配置；试卷不落库。"""
    if request.method == "GET":
        flash("请至少选择 1 道错题后再组卷")
        return redirect(url_for("student_wrong_questions"))
    payload = _wrong_question_payload()
    items = _wrong_question_items(payload.get("items"))
    if not items:
        flash("请至少选择 1 道错题后再组卷")
        return redirect(url_for("student_wrong_questions"))
    questions, error = _selected_wrong_question_cards(g.user["id"], items)
    if error:
        return _wrong_question_response(False, 404, error=error)
    today = now_beijing().strftime("%Y-%m-%d")
    return render_template(
        "student_paper_compose.html", questions=questions, items=items,
        items_json=json.dumps(items, ensure_ascii=False),
        default_title=f"错题巩固练习卷 · {today}", today=today)


def _paper_preview_context(questions, payload):
    """校验通用打印选项并构造预览模板上下文。"""
    answer_pos = str(payload.get("answer_pos", "end"))
    raw_include_answers = payload.get("include_answers", "0")
    include_answers = "1" if raw_include_answers in ("1", 1, True) else "0"
    columns = str(payload.get("columns", "1"))
    text_values = []
    for field, limit in (("title", 120), ("student_name", 80), ("student_class", 80)):
        value = payload.get(field) or ""
        if not isinstance(value, str):
            return None, "组卷文字选项格式无效"
        value = value.strip()
        if len(value) > limit or "\x00" in value:
            return None, "组卷文字选项过长或包含无效字符"
        text_values.append(value)
    title, student_name, student_class = text_values
    if answer_pos not in ("after", "end", "none") or columns not in ("1", "2"):
        return None, "组卷选项无效，请检查答案位置与版式"
    today = now_beijing().strftime("%Y-%m-%d")
    return {
        "paper_questions": questions,
        "paper_title": title or f"错题巩固练习卷 · {today}",
        "student_name": student_name,
        "student_class": student_class,
        "include_answers": include_answers == "1",
        "answer_pos": answer_pos,
        "columns": columns,
        "answer_space": payload.get("answer_space") in ("1", "true", True, "on"),
        "export_time": now_beijing().strftime("%Y-%m-%d %H:%M"),
        "paper_date": today,
    }, ""


@_routes.route("/student/paper-compose/preview", methods=["POST"])
@role_required("student")
def student_paper_compose_preview():
    payload = _wrong_question_payload()
    items = _wrong_question_items(payload.get("items"))
    if not items:
        flash("请至少选择 1 道错题后再组卷")
        return redirect(url_for("student_wrong_questions"))
    questions, error = _selected_wrong_question_cards(g.user["id"], items)
    if error:
        return _wrong_question_response(False, 404, error=error)

    context, error = _paper_preview_context(questions, payload)
    if error:
        abort(400, description=error)
    return render_template("wrong_questions_print.html", **context)


@_routes.route("/student/wrong-questions/answer", methods=["POST"])
@role_required("student")
def student_wrong_question_answer():
    """补录错题当时的答案；支持文字、照片与“记不清”状态。"""
    payload = _wrong_question_payload()
    items = _wrong_question_items([{
        "source_type": payload.get("source_type"),
        "id": payload.get("record_id", payload.get("id")),
    }])
    if not items:
        return jsonify(ok=False, error="错题参数无效"), 400
    item = items[0]
    db = get_db()
    if not _student_wrong_item_exists(db, g.user["id"], item):
        return jsonify(ok=False, error="找不到该题目或无权访问"), 404
    qid = _wrong_question_question_id(db, g.user["id"], item)
    if not qid:
        return jsonify(ok=False, error="题目已失效，请刷新后重试"), 404
    student_answer = str(payload.get("student_answer") or "").strip()[:5000]
    error_reason = str(payload.get("error_reason") or "").strip()[:1000]
    recall_status = payload.get("recall_status") or "remembered"
    figure_complexity = payload.get("figure_complexity") or "unknown"
    if recall_status not in ("remembered", "unsure", "blank"):
        return jsonify(ok=False, error="回忆状态无效"), 400
    if figure_complexity not in ("unknown", "none", "simple", "complex"):
        return jsonify(ok=False, error="图形情况无效"), 400
    existing = _get_wrong_question_note(db, g.user["id"], item["source_type"], qid)
    image_path = existing["answer_image_path"] if existing else ""
    file = request.files.get("answer_image")
    if file and file.filename:
        try:
            image_path = save_correction_image(file, g.user["id"])
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
    if recall_status == "remembered" and not student_answer and not image_path:
        return jsonify(ok=False, error="请填写当时的答案或上传照片；如果记不清，请选择“记得不太清楚”或“当时不会 / 空白”"), 400
    db.execute(
        "INSERT INTO student_wrong_question_notes(student_id,source_type,source_key,"
        "student_answer,answer_image_path,recall_status,figure_complexity,error_reason) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(student_id,source_type,source_key) DO UPDATE SET "
        "student_answer=excluded.student_answer,answer_image_path=excluded.answer_image_path,"
        "recall_status=excluded.recall_status,figure_complexity=excluded.figure_complexity,"
        "error_reason=excluded.error_reason,updated_at=CURRENT_TIMESTAMP",
        (g.user["id"], item["source_type"], _wrong_question_note_key(item["source_type"], qid),
         student_answer, image_path, recall_status, figure_complexity, error_reason))
    db.commit()
    note = _get_wrong_question_note(db, g.user["id"], item["source_type"], qid)
    return jsonify(ok=True, note=_wrong_question_note_payload(note), message="已保存我的答案")


@_routes.route("/student/wrong-questions/status", methods=["POST"])
@role_required("student")
def student_wrong_question_status():
    """统一更新本人作业、题库及校内真题错题的掌握状态。"""
    payload = _wrong_question_payload()
    items = _wrong_question_items([{
        "source_type": payload.get("source_type"),
        "id": payload.get("record_id", payload.get("id")),
    }])
    status = payload.get("status")
    if not items or status not in ("open", "reviewed", "mastered"):
        return _wrong_question_response(False, 400, error="错题或掌握状态无效")
    item = items[0]
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if not _student_wrong_item_exists(db, g.user["id"], item):
        db.rollback()
        return _wrong_question_response(False, 404, error="找不到该题目或无权访问")
    source, record_id = item["source_type"], item["id"]
    if status in ("reviewed", "mastered"):
        qid = _wrong_question_question_id(db, g.user["id"], item)
        if not _get_wrong_question_note(db, g.user["id"], source, qid):
            db.rollback()
            return _wrong_question_response(
                False, 400, error="请先补录当时的答案，再标记学习状态",
                need_answer=True, source_type=source, record_id=record_id, qid=qid)
    if source == "homework":
        db.execute(
            "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
            "VALUES(?,?,?,CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,CURRENT_TIMESTAMP) "
            "ON CONFLICT(student_id,question_id) DO UPDATE SET status=excluded.status,"
            "mastered_at=excluded.mastered_at,updated_at=CURRENT_TIMESTAMP",
            (g.user["id"], record_id, status, status))
    elif source == "bank":
        db.execute("UPDATE student_bank_question_reviews SET status=?,revision=revision+1,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, record_id, g.user["id"]))
    elif source == "school":
        db.execute("UPDATE student_exam_question_reviews SET status=?,revision=revision+1,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, record_id, g.user["id"]))
    else:
        db.execute("UPDATE student_manual_wrong_questions SET status=?,"
                   "mastered_at=CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, status, record_id, g.user["id"]))
        _sync_manual_weak_point_status(db, g.user["id"], record_id)
    db.commit()
    label = {"open": "未掌握", "reviewed": "学习中", "mastered": "熟练掌握"}[status]
    return _wrong_question_response(True, status=status, message=f"已标记为{label}")


@_routes.route("/student/wrong-questions/batch-status", methods=["POST"])
@role_required("student")
def student_wrong_questions_batch_status():
    payload = _wrong_question_payload()
    items = _wrong_question_items(payload.get("items"))
    status = payload.get("status")
    if not items or status not in ("open", "reviewed", "mastered"):
        return _wrong_question_response(False, 400, error="错题列表或掌握状态无效")
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    if any(not _student_wrong_item_exists(db, g.user["id"], item) for item in items):
        db.rollback()
        return _wrong_question_response(False, 404, error="部分错题不存在或无权访问")
    if status in ("reviewed", "mastered"):
        missing = []
        for item in items:
            qid = _wrong_question_question_id(db, g.user["id"], item)
            if not _get_wrong_question_note(db, g.user["id"], item["source_type"], qid):
                missing.append({"source_type": item["source_type"],
                                "record_id": item["id"], "qid": qid})
        if missing:
            db.rollback()
            return _wrong_question_response(
                False, 400, error=f"还有 {len(missing)} 道题未补录当时答案",
                need_answer=True, missing=missing)
    for item in items:
        source, record_id = item["source_type"], item["id"]
        if source == "homework":
            db.execute(
                "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
                "VALUES(?,?,?,CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,CURRENT_TIMESTAMP) "
                "ON CONFLICT(student_id,question_id) DO UPDATE SET status=excluded.status,"
                "mastered_at=excluded.mastered_at,updated_at=CURRENT_TIMESTAMP",
                (g.user["id"], record_id, status, status))
        elif source == "bank":
            db.execute("UPDATE student_bank_question_reviews SET status=?,revision=revision+1,"
                       "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                       (status, record_id, g.user["id"]))
        elif source == "school":
            db.execute("UPDATE student_exam_question_reviews SET status=?,revision=revision+1,"
                       "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                       (status, record_id, g.user["id"]))
        else:
            db.execute("UPDATE student_manual_wrong_questions SET status=?,"
                       "mastered_at=CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,"
                       "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                       (status, status, record_id, g.user["id"]))
            _sync_manual_weak_point_status(db, g.user["id"], record_id)
    db.commit()
    return _wrong_question_response(True, status=status, count=len(items), message=f"已更新 {len(items)} 道错题")


@_routes.route("/student/wrong-questions/dismiss", methods=["POST"])
@role_required("student")
def student_wrong_questions_dismiss():
    payload = _wrong_question_payload()
    items = _wrong_question_items(payload.get("items"))
    action = payload.get("action", "dismiss")
    if not items or action not in ("dismiss", "restore"):
        return _wrong_question_response(False, 400, error="错题列表或操作无效")
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM student_wrong_question_undo WHERE created_at<datetime('now','-5 seconds')")
    snapshots = {}
    if action == "restore":
        valid = True
        for item in items:
            if item["source_type"] == "manual":
                restored_in_time = db.execute(
                    "SELECT 1 FROM student_manual_wrong_questions WHERE id=? AND student_id=? "
                    "AND dismissed=1 AND updated_at>=datetime('now','-5 seconds')",
                    (item["id"], g.user["id"])).fetchone()
                valid = bool(restored_in_time) and valid
            elif item["source_type"] == "homework":
                valid = bool(_student_wrong_item_exists(db, g.user["id"], item)) and valid
            else:
                snapshot = _student_wrong_item_undo_payload(db, g.user["id"], item)
                snapshots[(item["source_type"], item["id"])] = snapshot
                valid = (snapshot is not None) and valid
    else:
        valid = all(_student_wrong_item_exists(db, g.user["id"], item) for item in items)
    if not valid:
        db.rollback()
        return _wrong_question_response(False, 404, error="部分错题不存在、撤销已过期或无权访问")
    for item in items:
        source, record_id = item["source_type"], item["id"]
        if source in ("homework", "manual"):
            if action == "dismiss":
                if source == "homework":
                    db.execute("INSERT INTO student_question_reviews(student_id,question_id,dismissed,updated_at) "
                               "VALUES(?,?,1,CURRENT_TIMESTAMP) ON CONFLICT(student_id,question_id) "
                               "DO UPDATE SET dismissed=1,updated_at=CURRENT_TIMESTAMP",
                               (g.user["id"], record_id))
                else:
                    db.execute("UPDATE student_manual_wrong_questions SET dismissed=1,updated_at=CURRENT_TIMESTAMP "
                               "WHERE id=? AND student_id=?", (record_id, g.user["id"]))
            else:
                if source == "homework":
                    db.execute("UPDATE student_question_reviews SET dismissed=0,updated_at=CURRENT_TIMESTAMP "
                               "WHERE student_id=? AND question_id=?", (g.user["id"], record_id))
                else:
                    db.execute("UPDATE student_manual_wrong_questions SET dismissed=0,updated_at=CURRENT_TIMESTAMP "
                               "WHERE id=? AND student_id=?", (record_id, g.user["id"]))
            if source == "manual":
                _sync_manual_weak_point_status(db, g.user["id"], record_id)
        elif action == "restore":
            table = "student_bank_question_reviews" if source == "bank" else "student_exam_question_reviews"
            snapshot = snapshots[(source, record_id)]
            columns = tuple(snapshot)
            placeholders = ",".join("?" for _ in columns)
            db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                       tuple(snapshot[column] for column in columns))
            db.execute("DELETE FROM student_wrong_question_undo WHERE student_id=? "
                       "AND source_type=? AND original_id=?", (g.user["id"], source, record_id))
        else:
            table = "student_bank_question_reviews" if source == "bank" else "student_exam_question_reviews"
            saved = db.execute(f"SELECT * FROM {table} WHERE id=? AND student_id=?",
                               (record_id, g.user["id"])).fetchone()
            db.execute("INSERT INTO student_wrong_question_undo(student_id,source_type,original_id,payload_json) "
                       "VALUES(?,?,?,?) ON CONFLICT(student_id,source_type,original_id) DO UPDATE SET "
                       "payload_json=excluded.payload_json,created_at=CURRENT_TIMESTAMP",
                       (g.user["id"], source, record_id, json.dumps(dict(saved), ensure_ascii=False)))
            db.execute(f"DELETE FROM {table} WHERE id=? AND student_id=?", (record_id, g.user["id"]))
    db.commit()
    message = f"成功{'移出' if action == 'dismiss' else '恢复'} {len(items)} 道错题"
    return _wrong_question_response(True, count=len(items), message=message)


@_routes.route("/student/wrong-questions/review", methods=["POST"])
@role_required("student")
def student_question_review():
    """学生标记单道错题是否已复习。"""
    status = (request.form.get("status") or "").strip()
    question_id = request.form.get("question_id", type=int) or 0
    if status not in ("open", "reviewed", "mastered"):
        flash("复习状态不合法")
        return redirect(url_for("student_wrong_questions"))
    db = get_db()
    owned = _student_owned_question(db, question_id, g.user["id"])
    if not owned:
        abort(404)
    db.execute(
        "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
        "VALUES(?,?,?,CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,CURRENT_TIMESTAMP) "
        "ON CONFLICT(student_id,question_id) DO UPDATE SET "
        "status=excluded.status,mastered_at=excluded.mastered_at,updated_at=CURRENT_TIMESTAMP",
        (g.user["id"], question_id, status, status))
    db.commit()
    flash({"open": "已标记为未掌握", "reviewed": "已标记为学习中",
           "mastered": "已标记为熟练掌握"}[status])
    args = {key: request.form.get(key) for key in
            ("course", "tags", "verdict", "review") if request.form.get(key)}
    return redirect(url_for("student_wrong_questions", **args))


@_routes.route("/student/question/<int:qid>/correction", methods=["POST"])
@role_required("student")
def student_question_correction_add(qid):
    """学生为自己的错题添加订正记录（文字或图片）。"""
    db = get_db()
    owned = _student_owned_question(db, qid, g.user["id"])
    if not owned:
        if _ajax_request():
            return jsonify(ok=False, error="找不到该题目或无权访问"), 404
        abort(404)
    content = (request.form.get("content") or "").strip()
    image_path = ""
    if "image" in request.files:
        f = request.files["image"]
        if f and f.filename:
            try:
                image_path = save_correction_image(f, g.user["id"])
            except ValueError as e:
                if _ajax_request():
                    return jsonify(ok=False, error=str(e)), 400
                flash(str(e))
                return redirect(url_for("student_wrong_questions"))
    if not content and not image_path:
        if _ajax_request():
            return jsonify(ok=False, error="请输入订正内容或上传订正图片"), 400
        flash("请输入订正内容或上传订正图片")
        return redirect(url_for("student_wrong_questions"))
    db.execute(
        "INSERT INTO question_corrections(question_id, student_id, content, image_path) "
        "VALUES(?, ?, ?, ?)",
        (qid, g.user["id"], content or None, image_path or None))
    db.commit()
    if _ajax_request():
        return jsonify(ok=True, message="订正已保存")
    flash("订正已保存")
    return redirect(url_for("student_wrong_questions"))


@_routes.route("/student/question/<int:qid>/corrections")
@role_required("student")
def student_question_corrections(qid):
    """获取学生自己对某题的全部订正历史。"""
    db = get_db()
    owned = _student_owned_question(db, qid, g.user["id"])
    if not owned:
        return jsonify(ok=False, error="找不到该题目或无权访问"), 404
    rows = db.execute(
        "SELECT id, content, image_path, created_at FROM question_corrections "
        "WHERE question_id=? AND student_id=? ORDER BY created_at DESC",
        (qid, g.user["id"])).fetchall()
    corrections = []
    for r in rows:
        item = {"id": r["id"], "content": r["content"],
                "created_at": _format_display_time(r["created_at"], "legacy")}
        if r["image_path"]:
            item["image_url"] = url_for("uploaded_file", filename=r["image_path"])
        corrections.append(item)
    return jsonify(ok=True, corrections=corrections)


@_routes.route("/student/question/<int:qid>/mastered", methods=["POST"])
@role_required("student")
def student_question_mastered(qid):
    """兼容旧入口，将某题明确标记为熟练掌握。"""
    db = get_db()
    owned = _student_owned_question(db, qid, g.user["id"])
    if not owned:
        if _ajax_request():
            return jsonify(ok=False, error="找不到该题目或无权访问"), 404
        abort(404)
    db.execute(
        "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
        "VALUES(?,?,'mastered',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) "
        "ON CONFLICT(student_id,question_id) DO UPDATE SET "
        "status='mastered',mastered_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP",
        (g.user["id"], qid))
    db.commit()
    if _ajax_request():
        return jsonify(ok=True, message="已标记为已掌握")
    flash("已标记为已掌握")
    return redirect(url_for("student_wrong_questions"))


@_routes.route("/student/wrong-questions/print")
@role_required("student")
def student_wrong_questions_print():
    """错题本打印/导出 PDF 页面：渲染打印友好的 HTML，用户可用浏览器打印到 PDF。"""
    course_filter = request.args.get("course", type=int) or 0
    tag_filter = [t.strip() for t in (request.args.get("tags") or "").split(",")
                  if t.strip()]
    verdict_filter = (request.args.get("verdict") or "").strip()
    review_filter = (request.args.get("review") or "").strip()
    compose_mode = any(key in request.args for key in
                       ("items", "include_answers", "answer_pos", "columns", "answer_space"))
    if compose_mode:
        if request.args.get("items"):
            try:
                raw_items = json.loads(request.args["items"])
            except (TypeError, ValueError):
                raw_items = None
            items = _wrong_question_items(raw_items)
            if not items:
                flash("请至少选择 1 道错题后再组卷")
                return redirect(url_for("student_wrong_questions"))
            questions, error = _selected_wrong_question_cards(g.user["id"], items)
            if error:
                abort(404, description=error)
        else:
            by_course, _, _, _, _ = _get_wrong_questions_data(
                g.user["id"], course_filter, tag_filter, verdict_filter, review_filter)
            questions, _, _ = _student_wrong_question_cards(
                g.user["id"], by_course, source_filter="homework", review_filter=review_filter,
                tag_filter=tag_filter, verdict_filter=verdict_filter, course_filter=course_filter)
            questions = [{**question, "image_url": ""} for question in questions]
        if not questions:
            flash("当前筛选条件下暂无题目可组卷")
            return redirect(url_for("student_wrong_questions"))
        context, error = _paper_preview_context(questions, request.args)
        if error:
            abort(400, description=error)
        return render_template("wrong_questions_print.html", **context)

    by_course, _, _, filters, course_name = _get_wrong_questions_data(
        g.user["id"], course_filter, tag_filter, verdict_filter, review_filter,
        include_source=False)
    total_count = sum(c["count"] for c in by_course)
    if not by_course:
        flash("当前筛选条件下暂无错题可导出")
        return redirect(url_for("student_wrong_questions", **filters))
    return render_template(
        "wrong_questions_print.html",
        by_course=by_course,
        filters=filters,
        tag_filter=tag_filter,
        verdict_filter=verdict_filter,
        review_filter=review_filter,
        course_name=course_name,
        total_count=total_count,
        export_time=now_beijing().strftime("%Y-%m-%d %H:%M"))


def _consistency_issues():
    """扫描数据库记录与磁盘文件的偏差。fixable=True 的项可在页面上安全自动修复。"""
    db = get_db()
    issues = []

    def add(code, level, msg, rows, fixable=False, detail=""):
        if rows:
            issues.append({"code": code, "level": level, "msg": msg, "count": len(rows),
                           "sample": ", ".join(str(r[0]) for r in rows[:8]) or detail,
                           "fixable": fixable})

    def missing(rows, col):
        return [r for r in rows
                if r[col] and not os.path.exists(os.path.join(_upload_dir(), r[col]))]

    add("orphan_questions", "error", "题目记录指向已删除的提交",
        [(r["id"],) for r in db.execute(
            "SELECT q.id FROM questions q LEFT JOIN submissions s ON s.id=q.submission_id "
            "WHERE s.id IS NULL")], fixable=True, detail="可安全删除")

    add("missing_submission_file", "error", "提交记录对应的学生文件已丢失",
        [(r["id"],) for r in db.execute("SELECT id, file_path FROM submissions").fetchall()
         if file_list(r["file_path"])
         and not all(os.path.exists(os.path.join(_upload_dir(), p))
                     for p in file_list(r["file_path"]))],
        detail="原文件不可下载，批改结果仍在")

    add("missing_answer_pdf", "warn", "作业的教师版 PDF 丢失",
        [(r["id"],) for r in missing(
            db.execute("SELECT id, answer_pdf FROM lectures WHERE answer_pdf != ''").fetchall(),
            "answer_pdf")], detail="缺少标准答案 PDF 时无法进行 AI 批阅")
    return issues


@_routes.route("/admin/consistency")
@role_required("admin")
def consistency_page():
    stats = {t: get_db().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
             for t in ("users", "courses", "lectures", "exams", "submissions", "questions",
                       "system_bank_papers", "system_bank_questions")}
    backups = []
    if os.path.isdir(_backup_dir()):
        for name in sorted(os.listdir(_backup_dir()), reverse=True):
            path = os.path.join(_backup_dir(), name)
            if BACKUP_RE.fullmatch(name):
                backups.append({
                    "name": name,
                    "size": storage.human_size(os.path.getsize(path)),
                    "mtime": datetime.fromtimestamp(os.path.getmtime(path), BEIJING_TZ)
                    .isoformat(sep=" ", timespec="minutes")})
    return render_template("consistency.html", issues=_consistency_issues(), stats=stats,
                           data_dir=cfg.get("DATA_DIR"), db_path=_db_path(), backups=backups,
                           auto_backup=cfg.get("AUTO_BACKUP"), backup_keep=cfg.get("BACKUP_KEEP"))


@_routes.route("/admin/consistency/fix", methods=["POST"])
@role_required("admin")
def consistency_fix():
    db = get_db()
    n1 = db.execute("DELETE FROM questions WHERE submission_id NOT IN "
                    "(SELECT id FROM submissions)").rowcount
    db.commit()
    log.info("一致性修复：孤儿题目 %s 条", n1)
    flash(f"已修复：清理孤儿题目 {n1} 条")
    return redirect(url_for("consistency_page"))


def _build_backup_zip(dest):
    """把数据库在线快照 + 全部附件 + manifest 打包到 dest，返回 manifest。"""
    snap = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    snap.close()
    src = sqlite3.connect(_db_path())
    dst = sqlite3.connect(snap.name)
    try:
        with dst:
            src.backup(dst)  # 在线备份，避免 WAL 下拷到半截数据
    finally:
        src.close()
        dst.close()

    con = sqlite3.connect(_db_path())
    try:
        counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("users", "courses", "lectures", "exams", "submissions",
                             "questions", "knowledge_graphs", "kg_materials",
                             "kg_nodes", "kg_edges", "course_knowledge_graphs",
                             "system_bank_papers", "system_bank_questions",
                             "system_bank_question_tags", "student_bank_question_reviews")}
    finally:
        con.close()
    manifest = {"app": "GradeLogy", "version": cfg.APP_VERSION,
                "exported_at": now_beijing().isoformat(timespec="seconds"),
                "counts": counts}
    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap.name, "data.sqlite")
            for root, dirs, files in os.walk(_upload_dir()):
                if os.path.normpath(root) == os.path.normpath(os.path.join(_upload_dir(), "system_bank")):
                    # 尚未提交的题库导入/编辑暂存区不进入整站备份。
                    dirs[:] = [name for name in dirs if not name.startswith((".import_", ".edit_", ".pipeline_"))]
                for name in files:
                    full = os.path.join(root, name)
                    z.write(full, os.path.join("uploads", os.path.relpath(full, _upload_dir())))
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    finally:
        os.remove(snap.name)
    return manifest


def _prune_backups():
    """只保留最近 BACKUP_KEEP 份自动/手动备份（不含恢复前的 pre_restore 快照）。"""
    os.makedirs(_backup_dir(), exist_ok=True)
    items = sorted((os.path.join(_backup_dir(), n) for n in os.listdir(_backup_dir())
                    if BACKUP_RE.fullmatch(n)), key=os.path.getmtime, reverse=True)
    for path in items[cfg.get("BACKUP_KEEP"):]:
        try:
            os.remove(path)
        except OSError:
            pass
    return items[:cfg.get("BACKUP_KEEP")]


def _run_auto_backup():
    """当天还没有备份就生成一份；命名为 gradelogy_YYYYMMDD_HHMMSS.zip。"""
    os.makedirs(_backup_dir(), exist_ok=True)
    today = now_beijing().strftime("%Y%m%d")
    if any(n.startswith(f"gradelogy_{today}_") for n in os.listdir(_backup_dir())):
        return None
    path = os.path.join(_backup_dir(), now_beijing().strftime("gradelogy_%Y%m%d_%H%M%S.zip"))
    _build_backup_zip(path)
    _prune_backups()
    log.info("自动备份完成：%s", path)
    return path


_backup_lock = None
_backup_started = False


def _backup_loop():
    while True:
        try:
            _run_auto_backup()
        except Exception:
            log.exception("自动备份失败")
        time.sleep(1800)


def start_auto_backup():
    """启动每日自动备份线程；多进程部署时用文件锁保证只有一个进程执行。"""
    global _backup_lock, _backup_started
    if _backup_started or not cfg.get("AUTO_BACKUP"):
        return
    _backup_started = True
    try:
        os.makedirs(_backup_dir(), exist_ok=True)
        if fcntl is not None:
            _backup_lock = open(os.path.join(_backup_dir(), ".auto.lock"), "w")
            fcntl.flock(_backup_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info("自动备份未启动：另一个进程已在执行")
        return
    application = current_app._get_current_object() if has_app_context() else app
    def run():
        with application.app_context():
            _backup_loop()
    threading.Thread(target=run, daemon=True, name="auto-backup").start()
    log.info("自动备份已启用：每 30 分钟检查一次，保留最近 %s 份", cfg.get("BACKUP_KEEP"))


@_routes.route("/admin/export")
@role_required("admin")
def admin_export():
    """整体导出数据库快照 + 全部附件 + manifest，用于备份或迁移到新机器。"""
    out = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    out.close()
    _build_backup_zip(out.name)
    log.info("导出系统数据：%s", out.name)
    return send_file(out.name, as_attachment=True,
                     download_name=now_beijing().strftime("gradelogy_%Y%m%d_%H%M%S.zip"))


@_routes.route("/admin/backup/now", methods=["POST"])
@role_required("admin")
def admin_backup_now():
    """立即生成一份备份，存到数据目录的 backups/ 下。"""
    path = os.path.join(_backup_dir(), now_beijing().strftime("gradelogy_%Y%m%d_%H%M%S.zip"))
    try:
        _build_backup_zip(path)
    except Exception:
        log.exception("手动备份失败")
        flash("备份失败，请查看日志")
        return redirect(url_for("consistency_page"))
    _prune_backups()
    log.info("手动备份完成：%s", path)
    flash(f"已生成备份 {os.path.basename(path)}")
    return redirect(url_for("consistency_page"))


@_routes.route("/admin/backup/<name>")
@role_required("admin")
def admin_backup_download(name):
    if not BACKUP_RE.fullmatch(name or ""):
        abort(404)
    path = os.path.join(_backup_dir(), name)
    if not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=name)


def _extract_backup_zip(zpath, extract_root):
    """校验 zip 路径安全 / 数据库结构 / 完整性后解压，返回 (src_db, 错误提示)。"""
    if not zipfile.is_zipfile(zpath):
        return None, "不是有效的 zip 备份包"
    os.makedirs(extract_root, exist_ok=True)
    limit = cfg.get("MAX_RESTORE_MB") * 1024 * 1024
    total = 0
    with zipfile.ZipFile(zpath) as z:
        members = z.infolist()
        if len(members) > 50000:
            return None, "备份包文件数量异常，已拒绝导入"
        for info in members:
            target = os.path.abspath(os.path.join(extract_root, info.filename))
            if target != extract_root and not target.startswith(extract_root + os.sep):
                security_log.warning("备份包含越界路径：%s", info.filename)
                return None, "备份包包含非法路径，已拒绝导入"
            total += info.file_size
            if total > limit:
                return None, f"备份包解压后超过 {cfg.get('MAX_RESTORE_MB')}MB 上限，已拒绝导入"
        z.extractall(extract_root)

    src_db = os.path.join(extract_root, "data.sqlite")
    if not os.path.isfile(src_db):
        return None, "备份包缺少 data.sqlite，不是本系统导出的备份"
    con = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # 旧备份里作业表叫 homeworks，恢复后由 init_db 迁移为 lectures
        if not ({"users", "submissions"} <= tables and ({"lectures", "homeworks"} & tables)):
            return None, "备份包里的数据库结构不符合本系统，已拒绝导入"
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return None, "备份包里的数据库未通过完整性检查，已拒绝导入"
    except sqlite3.DatabaseError:
        log.exception("备份数据库不可用")
        return None, "备份包里的数据库文件损坏，无法恢复"
    finally:
        con.close()
    return src_db, None


def _apply_restore(extract_root):
    """用已解压的备份覆盖当前数据库与附件，返回 (账号数, 提交数, 旧数据备份目录)。"""
    src_db = os.path.join(extract_root, "data.sqlite")
    # 破坏性操作前，先把当前数据完整备份一份，失败可人工回退
    ts = now_beijing().strftime("%Y%m%d_%H%M%S")
    bdir = os.path.join(cfg.get("DATA_DIR"), "backups")
    os.makedirs(bdir, exist_ok=True)
    cur = sqlite3.connect(_db_path(), timeout=10)
    bk = sqlite3.connect(os.path.join(bdir, f"pre_restore_{ts}.sqlite"))
    src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    try:
        cur.backup(bk)
        # 先撤销所有旧会话，避免数据库编号重用后 Cookie 变成另一个账号。
        revoke_sessions(cfg.get("DATA_DIR"))
        src.backup(cur)  # 用 backup API 覆盖，避免替换文件句柄影响正在处理的请求
    finally:
        src.close()
        bk.close()
        cur.close()

    # 附件整体替换：旧目录先移入备份，再把包内的 uploads 放回原位
    if os.path.isdir(_upload_dir()):
        shutil.move(_upload_dir(), os.path.join(bdir, f"uploads_{ts}"))
    new_uploads = os.path.join(extract_root, "uploads")
    if os.path.isdir(new_uploads):
        shutil.move(new_uploads, _upload_dir())
    cfg.ensure_dirs()
    # 旧备份可能缺后续版本新增的列/表，恢复后立刻跑一次迁移
    init_db()

    db = get_db()
    n_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    n_subs = db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
    log.info("从备份恢复：%s 个账号、%s 份提交，旧数据备份于 %s", n_users, n_subs, bdir)
    session.clear()
    return n_users, n_subs, bdir


@_routes.route("/admin/restore", methods=["POST"])
@role_required("admin")
def admin_restore():
    """从导出的 zip 恢复：先校验包结构与路径安全，备份当前数据，再替换附件与数据库。"""
    up = request.files.get("backup")
    if not up or not up.filename:
        flash("请选择此前导出的 zip 备份文件")
        return redirect(url_for("consistency_page"))

    tmpdir = tempfile.mkdtemp(prefix=".restore_", dir=cfg.get("DATA_DIR"))
    try:
        zpath = os.path.join(tmpdir, "backup.zip")
        up.save(zpath)
        extract_root = os.path.join(tmpdir, "data")
        _, err = _extract_backup_zip(zpath, extract_root)
        if err:
            flash(err)
            return redirect(url_for("consistency_page"))
        n_users, n_subs, bdir = _apply_restore(extract_root)
        flash(f"恢复完成：{n_users} 个账号、{n_subs} 份提交。旧数据已备份到 {bdir}，请重新登录。")
        return redirect(url_for("login"))
    except sqlite3.DatabaseError:
        log.exception("备份数据库不可用")
        flash("备份包里的数据库文件损坏，无法恢复，当前数据未改动")
        return redirect(url_for("consistency_page"))
    except OSError:
        log.exception("恢复失败（磁盘/权限）")
        flash(f"恢复失败，当前数据已备份到 {os.path.join(cfg.get('DATA_DIR'), 'backups')}，请检查磁盘与权限")
        return redirect(url_for("consistency_page"))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------- 初始化导入向导（仅全新空系统可用） ----------
SETUP_TMP_ROOT = os.path.join(cfg.get("DATA_DIR"), "tmp_setup")


def _is_pristine():
    """系统是否全新全空：没有教学数据或系统题库；内置图谱不参与判定。"""
    row = get_db().execute("""
        SELECT (SELECT COUNT(*) FROM users WHERE role!='admin') AS users,
               (SELECT COUNT(*) FROM courses) AS courses,
               (SELECT COUNT(*) FROM lectures) AS lectures,
               (SELECT COUNT(*) FROM exams) AS exams,
               (SELECT COUNT(*) FROM submissions) AS submissions,
               (SELECT COUNT(*) FROM enrollments) AS enrollments,
               (SELECT COUNT(*) FROM course_teachers) AS course_teachers,
               (SELECT COUNT(*) FROM system_bank_papers) AS system_bank_papers
        """).fetchone()
    return all(row[k] == 0 for k in row.keys())


def _purge_setup_stash():
    """清掉上一轮向导上传的临时目录，避免占用磁盘。"""
    stash = session.pop("setup_import", None)
    if not stash:
        return
    path = os.path.abspath(stash.get("dir") or "")
    root = os.path.abspath(_setup_tmp_root())
    if path.startswith(root + os.sep):
        shutil.rmtree(path, ignore_errors=True)


def _backup_summary(extract_root):
    """统计包内数据库与附件，供确认页展示。"""
    con = sqlite3.connect(f"file:{os.path.join(extract_root, 'data.sqlite')}?mode=ro", uri=True)
    try:
        counts = {}
        for table in ("users", "courses", "lectures", "exams", "submissions", "questions"):
            try:
                counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                counts[table] = 0
        try:
            teachers = con.execute("SELECT COUNT(*) FROM users WHERE role='teacher'").fetchone()[0]
            students = con.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0]
        except sqlite3.Error:
            teachers = students = 0
    finally:
        con.close()

    manifest = {}
    mpath = os.path.join(extract_root, "manifest.json")
    if os.path.isfile(mpath):
        try:
            with open(mpath, encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, ValueError):
            manifest = {}
    n_files = total = 0
    for root, _, files in os.walk(os.path.join(extract_root, "uploads")):
        for name in files:
            n_files += 1
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return {"counts": counts, "teachers": teachers, "students": students,
            "files": n_files, "bytes": total, "manifest": manifest}


@_routes.route("/setup")
@role_required("admin")
def setup_import():
    if not _is_pristine():
        flash("系统里已有数据，初始化导入向导仅限全新空系统使用；如需恢复旧备份，请到「系统维护」页")
        return redirect(url_for("index"))
    return render_template("setup_import.html", step="upload")


@_routes.route("/setup/upload", methods=["POST"])
@role_required("admin")
def setup_upload():
    if not _is_pristine():
        flash("系统里已有数据，初始化导入向导仅限全新空系统使用")
        return redirect(url_for("index"))
    up = request.files.get("backup")
    if not up or not up.filename:
        flash("请选择备份 zip 文件")
        return redirect(url_for("setup_import"))
    if not up.filename.lower().endswith(".zip"):
        flash("请上传 .zip 备份包")
        return redirect(url_for("setup_import"))

    _purge_setup_stash()
    os.makedirs(_setup_tmp_root(), exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="import_", dir=_setup_tmp_root())
    try:
        zpath = os.path.join(tmpdir, "backup.zip")
        up.save(zpath)
        extract_root = os.path.join(tmpdir, "data")
        _, err = _extract_backup_zip(zpath, extract_root)
        if err:
            shutil.rmtree(tmpdir, ignore_errors=True)
            flash(err)
            return redirect(url_for("setup_import"))
        session["setup_import"] = {"dir": tmpdir, "summary": _backup_summary(extract_root)}
    except OSError:
        log.exception("初始化导入：保存上传文件失败")
        shutil.rmtree(tmpdir, ignore_errors=True)
        flash("上传失败，请检查磁盘空间与权限")
        return redirect(url_for("setup_import"))
    return redirect(url_for("setup_preview"))


@_routes.route("/setup/preview")
@role_required("admin")
def setup_preview():
    stash = session.get("setup_import")
    if not stash or not os.path.isdir(stash.get("dir", "")):
        flash("请先选择备份包")
        return redirect(url_for("setup_import"))
    if not _is_pristine():
        _purge_setup_stash()
        flash("系统里已有数据，初始化导入已取消")
        return redirect(url_for("index"))
    return render_template("setup_import.html", step="preview", summary=stash["summary"])


@_routes.route("/setup/confirm", methods=["POST"])
@role_required("admin")
def setup_confirm():
    stash = session.get("setup_import")
    if not stash or not os.path.isdir(stash.get("dir", "")):
        flash("上传的备份已失效，请重新选择")
        return redirect(url_for("setup_import"))
    tmpdir = stash["dir"]
    if not os.path.abspath(tmpdir).startswith(os.path.abspath(_setup_tmp_root()) + os.sep):
        _purge_setup_stash()
        abort(400)
    if not _is_pristine():
        _purge_setup_stash()
        flash("系统里已有数据，初始化导入已取消")
        return redirect(url_for("index"))

    try:
        n_users, n_subs, _ = _apply_restore(os.path.join(tmpdir, "data"))
    except sqlite3.DatabaseError:
        log.exception("初始化导入失败：数据库不可用")
        flash("备份包里的数据库无法使用，系统未改动")
        return redirect(url_for("setup_import"))
    except OSError:
        log.exception("初始化导入失败（磁盘/权限）")
        flash("导入失败，请检查磁盘空间与权限")
        return redirect(url_for("setup_import"))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    log.info("初始化导入完成：%s 个账号、%s 份提交", n_users, n_subs)
    flash(f"初始化导入完成：{n_users} 个账号、{n_subs} 份提交。请用原系统的账号登录。")
    return redirect(url_for("login"))


@_routes.route("/setup/cancel", methods=["POST"])
@role_required("admin")
def setup_cancel():
    _purge_setup_stash()
    flash("已取消，上传的备份包已删除")
    return redirect(url_for("setup_import"))


@_routes.route("/files/<path:filename>")
@login_required
def uploaded_file(filename):
    if not can_read_file(get_db(), g.user, filename):
        security_log.warning("越权访问文件 user=%s path=%s", g.user["id"], filename)
        abort(403)
    full = os.path.abspath(os.path.join(_upload_dir(), filename))
    if not full.startswith(os.path.abspath(_upload_dir()) + os.sep):
        abort(404)
    # 手机端 PDF 预览：iframe 在 iOS 上只能显示第一页，改由服务端逐页渲染成图片
    if request.args.get("meta"):
        return jsonify(pages=pdf_page_count(full))
    page = request.args.get("page", type=int)
    if page:
        # box=x,y,w,h（0~1 比例），用于逐题复核时裁剪学生答案/标准答案区域
        box = None
        box_str = request.args.get("box", "")
        if box_str:
            try:
                parts = [float(v) for v in box_str.split(",")]
                if len(parts) == 4:
                    box = parts
            except ValueError:
                box = None
        data = render_page_jpeg(full, page, scale=1.8, quality=80, box=box)
        if not data:
            abort(404)
        return send_file(io.BytesIO(data), mimetype="image/jpeg", max_age=3600)
    return send_from_directory(_upload_dir(), filename)


@_routes.route("/healthz")
def healthz():
    """容器健康检查：不要求登录，只报告数据库与存储是否可用。"""
    checks, ok = {}, True
    try:
        get_db().execute("SELECT 1").fetchone()
        checks["db"] = "ok"
    except Exception as e:  # noqa: BLE001 健康检查需要兜住一切异常
        checks["db"] = f"error: {e}"
        ok = False
    checks["storage"] = "ok" if os.access(_upload_dir(), os.W_OK) else "readonly"
    ok = ok and checks["storage"] == "ok"
    return {"status": "ok" if ok else "degraded",
            "version": cfg.APP_VERSION, "checks": checks}, (200 if ok else 503)


def _lan_ip():
    """取本机在局域网中的 IP（不实际发包，只是让系统选路由）。取不到返回 None。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def sync_models_for_teacher(teacher_id, force=False):
    """同步入口：把本模块的 fetch_* 注入给实现，保留测试对 app 层的 patch 点。"""
    operation = None
    if (force and has_request_context() and g.get("user") and
            g.user["role"] == "teacher" and g.user["id"] == teacher_id):
        conf = llm.resolve_config(teacher_id)
        operation = _start_ai_operation(teacher_id, "model_sync", conf["model"])
    try:
        count, err = _sync_models_for_teacher(
            teacher_id, force=force, fetch_models=fetch_available_models,
            fetch_prices=fetch_tokenhub_prices,
            usage_hook=operation["usage_hook"] if operation else None)
    except Exception as exc:
        if operation:
            _finish_ai_operation(operation, "failed", str(exc))
        raise
    if operation:
        _finish_ai_operation(operation, "failed" if err else "success", err,
                             result={"model_count": count})
    return count, err


def _ai_route_deps():
    """交给 ai_routes 的依赖。

    可调用项统一包成惰性代理，调用时才从本模块全局取值，
    这样测试里 patch app.get_setting / app._probe_ai_config 仍然作用于这些路由。
    """
    def lazy(name):
        return lambda *args, **kwargs: globals()[name](*args, **kwargs)

    return {
        "role_required": role_required,
        "get_db": lazy("get_db"),
        "get_setting": lazy("get_setting"),
        "save_setting": lazy("save_setting"),
        "now_text": lazy("_now_text"),
        "beijing_iso": lazy("_beijing_iso"),
        "api_key_rows": lazy("_api_key_rows"),
        "activate_api_key": lazy("_activate_api_key"),
        "build_model_rows": lazy("build_model_rows"),
        "sync_models_for_teacher": lazy("sync_models_for_teacher"),
        "start_ai_operation": lazy("_start_ai_operation"),
        "finish_ai_operation": lazy("_finish_ai_operation"),
        "probe_ai_config": lazy("_probe_ai_config"),
        "ai_dashboard_data": lazy("_ai_dashboard_data"),
        "model_catalog": MODEL_CATALOG,
        "est_tokens_input": EST_TOKENS_INPUT,
        "est_tokens_output": EST_TOKENS_OUTPUT,
        "env_ai_settings": ENV_AI_SETTINGS,
        "ai_operation_label": AI_OPERATION_LABEL,
        "ai_status_label": AI_STATUS_LABEL,
    }


def _bank_route_deps():
    return {"role_required": role_required,
            "ai_endpoint": lambda uid: _ai_endpoint(uid),
            "offpeak": lambda uid: _offpeak_block_if_enabled(uid),
            "submit_task": lambda *args, **kwargs: _ai_task_queue.submit(*args, **kwargs),
            "finish_operation": lambda *args, **kwargs: _finish_ai_operation(*args, **kwargs),
            "progress": lambda *args, **kwargs: _log_ai_progress(*args, **kwargs)}


def create_app(config_overrides=None):
    """应用工厂：集中创建 Flask 实例，并挂载路由、请求钩子与模板扩展。"""
    app = Flask(__name__)
    app.request_class = GradeLogyRequest
    overrides = dict(config_overrides or {})
    if "DATA_DIR" in overrides:
        root = os.path.abspath(overrides["DATA_DIR"])
        overrides["DATA_DIR"] = root
        for key, name in (("DB_PATH", "data.sqlite"), ("STORAGE_DIR", "uploads"),
                          ("BACKUP_DIR", "backups"), ("EXPORT_DIR", "exports"),
                          ("LOG_DIR", "logs"), ("AI_DEBUG_DIR", "ai_debug"),
                          ("SECRET_KEY_FILE", ".secret_key")):
            overrides.setdefault(key, os.path.join(root, name))
    app.config["GRADELOGY_SETTINGS"] = overrides
    app.config.update(overrides)
    with app.app_context():
        cfg.ensure_dirs()
        app.config["SECRET_KEY"] = overrides.get("SECRET_KEY") or cfg.SECRET_KEY or load_secret_key()
        cfg.setup_logging()
        app.config["MAX_CONTENT_LENGTH"] = max(
            cfg.get("MAX_UPLOAD_MB"), cfg.get("MAX_RESTORE_MB"), cfg.get("KG_MAX_UPLOAD_MB")) * 1024 * 1024
    # Cookie 加固：禁止 JS 读取；SameSite 阻断跨站携带；HTTPS 部署时用 COOKIE_SECURE=1 打开 Secure
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = cfg.COOKIE_SECURE
    app.config.update(overrides)
    app.config.setdefault("SESSION_IDLE_TIMEOUT_SECONDS", cfg.SESSION_IDLE_TIMEOUT_SECONDS)
    app.config.setdefault("SESSION_IDLE_WARNING_SECONDS", cfg.SESSION_IDLE_WARNING_SECONDS)
    idle_timeout = int(app.config["SESSION_IDLE_TIMEOUT_SECONDS"])
    idle_warning = int(app.config["SESSION_IDLE_WARNING_SECONDS"])
    if idle_timeout <= 0 or idle_warning < 0 or idle_warning >= idle_timeout:
        raise ValueError(
            "SESSION_IDLE_TIMEOUT_SECONDS must be positive and "
            "SESSION_IDLE_WARNING_SECONDS must be smaller")
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        seconds=idle_timeout)
    # Cookie 只在已验证的活动请求上滚动，后台轮询不能延长浏览器会话。
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    app.teardown_appcontext(close_db)

    app.url_map.gradelogy_signer = URLSafeSerializer(app.config["SECRET_KEY"], salt="gradelogy-url-id")
    app.url_map.converters["oid"] = SignedIdConverter

    routes = AppRoutes()
    routes._items = list(_routes._items)
    ai_routes.register(routes, _ai_route_deps())
    system_bank_routes.register(routes, _bank_route_deps())
    student_bank_routes.register(routes, role_required)
    student_school_routes.register(routes, role_required)
    practice_routes.register(routes, role_required)
    routes.apply(app)
    app.register_blueprint(anki_routes.create_blueprint(role_required))
    _configure_queues(app)

    app.jinja_env.filters["fromjson"] = _json_or_none
    app.jinja_env.filters["file_list"] = file_list
    app.jinja_env.filters["bank_parts"] = lambda question: list(student_bank_service.bank.walk_parts(question))
    app.jinja_env.filters["markdown_safe"] = _md_safe
    from utilities.subject_icons import icon_for as _subject_icon
    app.jinja_env.filters["subject_icon"] = _subject_icon
    app.jinja_env.globals["subject_icon"] = _subject_icon
    app.jinja_env.globals["accuracy"] = accuracy_text
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["normalize_ai_attribution"] = normalize_ai_attribution
    app.jinja_env.globals["ai_operation_label"] = AI_OPERATION_LABEL.get
    app.jinja_env.globals["ai_status_label"] = AI_STATUS_LABEL.get
    app.jinja_env.globals["ai_usage_text"] = _ai_usage_text
    app.jinja_env.globals["compact_number"] = _compact_number

    # ------------------------------------------------------------------
    # 临时 MCP HTTP 端点：在现有 7000 端口上暴露 JSON-RPC over HTTP POST
    # 与 stdio mcp_server.py 共用 assistant 层，不重复实现工具逻辑。
    # 出于安全考虑默认关闭；需要时设置 MCP_HTTP_ENABLED=1 才启用。
    # 启用后默认不鉴权；如需收紧，设置 MCP_BEARER_TOKEN 即强制 Bearer。
    # 身份：MCP_USER / GRADELOGY_USER，未配置时回退到首个启用的管理员。
    # ------------------------------------------------------------------
    _mcp_identity_cache = {}  # {username: (user_id, role)}

    def _mcp_identity():
        username = os.environ.get("MCP_USER") or os.environ.get("GRADELOGY_USER") or ""
        cache_key = username or "<first-admin>"
        cached = _mcp_identity_cache.get(cache_key)
        if cached:
            return cached
        con = sqlite3.connect(cfg.DB_PATH)
        try:
            if username:
                row = con.execute("SELECT id,role FROM users WHERE username=?",
                                  (username,)).fetchone()
            else:
                row = con.execute("SELECT id,role FROM users WHERE role='admin' AND active=1 "
                                  "ORDER BY id LIMIT 1").fetchone()
        finally:
            con.close()
        if not row:
            raise LookupError("没有可用的 MCP 身份（请配置 MCP_USER 或先创建启用的管理员）")
        if row[1] not in ("teacher", "admin"):
            raise PermissionError(f"MCP 身份 {username or row[0]} 的角色 {row[1]} 无权限")
        _mcp_identity_cache[cache_key] = (row[0], row[1])
        return row[0], row[1]

    def _mcp_respond(req, user_id, role):
        method = req.get("method", "")
        rid = req.get("id")
        if method == "initialize":
            return {"protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "gradelogy-http", "version": "0.1.0"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": assistant.tools_for_role(role, surface="mcp")}
        if method == "tools/call":
            params = req.get("params") or {}
            text = assistant.call_tool(
                params.get("name", ""), params.get("arguments") or {},
                user_id, role=role, surface="mcp")
            return {"content": [{"type": "text", "text": text}], "isError": False}
        return None  # 通知类请求无响应

    @app.route("/mcp", methods=["POST"])
    def mcp_http():
        # 出于安全考虑默认关闭；显式设置 MCP_HTTP_ENABLED=1 才对外提供。
        if os.environ.get("MCP_HTTP_ENABLED", "").strip().lower() not in (
                "1", "true", "yes", "on"):
            return jsonify(error="HTTP MCP 已关闭（设置 MCP_HTTP_ENABLED=1 可启用）"), 404
        expected_token = os.environ.get("MCP_BEARER_TOKEN", "").strip()
        if expected_token:
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:].strip() != expected_token:
                return jsonify(jsonrpc="2.0", id=None,
                               error={"code": -32001, "message": "未授权"}), 401
        try:
            user_id, role = _mcp_identity()
        except (LookupError, PermissionError) as e:
            return jsonify(jsonrpc="2.0", id=None,
                           error={"code": -32002, "message": str(e)}), 503

        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify(jsonrpc="2.0", id=None,
                           error={"code": -32700, "message": "JSON 解析失败"}), 400

        def _handle_one(req):
            rid = req.get("id") if isinstance(req, dict) else None
            try:
                result = _mcp_respond(req, user_id, role)
            except Exception as e:
                return {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
            if result is None:
                return None  # notification
            return {"jsonrpc": "2.0", "id": rid, "result": result}

        if isinstance(payload, list):
            out = [_handle_one(r) for r in payload if isinstance(r, dict)]
            out = [o for o in out if o is not None]
            if not out:
                return ("", 204)
            return jsonify(out)
        single = _handle_one(payload)
        if single is None:
            return ("", 204)
        return jsonify(single)

    # ------------------------------------------------------------------
    # 考试包草稿 HTTP 接口：与 MCP 共用 assistant 数据层，方便外部系统接入。
    # A. 平台异步补全：POST /api/exam-drafts/<id>/enrich → 返回 operation_id
    #    GET /api/ai-operations/<id> 轮询 queued/running/success/failed
    # B. 外部模型生成读写：GET 列表/整卷、POST 按题目 key 写回
    # 鉴权：GRADELOGY_API_TOKEN（回退 MCP_BEARER_TOKEN）；两者都未设置则不校验。
    # 身份：GRADELOGY_USER / MCP_USER；未配置时回退首个启用的管理员。
    # ------------------------------------------------------------------
    def _api_token_ok():
        expected = (os.environ.get("GRADELOGY_API_TOKEN")
                    or os.environ.get("MCP_BEARER_TOKEN") or "").strip()
        if not expected:
            return True
        auth = request.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and auth[7:].strip() == expected

    def _api_identity():
        """返回 ((user_id, role), None) 或 (None, 错误响应)。"""
        if not _api_token_ok():
            return None, (jsonify(error="未授权"), 401)
        username = (os.environ.get("GRADELOGY_USER")
                    or os.environ.get("MCP_USER") or "").strip()
        db = get_db()
        if username:
            row = db.execute("SELECT * FROM users WHERE username=?",
                             (username,)).fetchone()
        else:
            row = db.execute("SELECT * FROM users WHERE role='admin' AND active=1 "
                             "ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None, (jsonify(error="没有可用的接口身份（请配置 GRADELOGY_USER）"), 503)
        if row["role"] not in ("teacher", "admin"):
            return None, (jsonify(error=f"接口身份 {username or row['id']} 的角色无权限"), 403)
        return (row["id"], row["role"]), None

    @app.route("/api/exam-drafts", methods=["GET"])
    def api_exam_drafts():
        identity, err = _api_identity()
        if err:
            return err
        return jsonify(assistant.list_exam_drafts(identity[0]))

    @app.route("/api/exam-drafts/<int:eid>", methods=["GET"])
    def api_exam_draft(eid):
        identity, err = _api_identity()
        if err:
            return err
        try:
            # 默认返回图片 base64 实体；?images=0 可只要路径，避免整卷过大。
            include_images = request.args.get("images", "1").strip().lower() not in (
                "0", "false", "no", "none")
            return jsonify(assistant.get_exam_draft(
                identity[0], str(eid), images=include_images))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @app.route("/api/exam-drafts/<int:eid>/updates", methods=["POST"])
    def api_exam_draft_updates(eid):
        identity, err = _api_identity()
        if err:
            return err
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error="请求体必须是 JSON 对象"), 400
        try:
            out = assistant.update_exam_draft(
                identity[0], str(eid), payload.get("updates"), payload.get("ai_marks"))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409
        return jsonify(out)

    @app.route("/api/exam-drafts/<int:eid>/enrich", methods=["POST"])
    def api_exam_draft_enrich(eid):
        identity, err = _api_identity()
        if err:
            return err
        user_id = identity[0]
        owned = get_db().execute(
            "SELECT 1 FROM exams e JOIN courses c ON c.id=e.course_id "
            "WHERE e.id=? AND COALESCE(c.workspace_owner_id,0)=?", (eid, user_id)).fetchone()
        if not owned:
            return jsonify(error="未找到考试包草稿"), 404
        # 复用网页「AI 生成/补全全部」的异步队列；_queue_exam_analysis 通过 g.user 取教师身份。
        g.user = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        result = _queue_exam_analysis(eid, auto_answer=True)
        return jsonify(result), 202 if result.get("queued") else 409

    @app.route("/api/ai-operations/<int:operation_id>", methods=["GET"])
    def api_ai_operation(operation_id):
        identity, err = _api_identity()
        if err:
            return err
        row = get_db().execute(
            "SELECT id,operation_type,status,model,error,result_json,progress_log,"
            "metadata_json,started_at,finished_at FROM ai_operations "
            "WHERE id=? AND teacher_id=?", (operation_id, identity[0])).fetchone()
        if not row:
            return jsonify(error="未找到任务"), 404
        out = dict(row)
        for column, key in (("result_json", "result"), ("metadata_json", "metadata")):
            raw = out.pop(column) or ""
            try:
                out[key] = json.loads(raw) if raw else None
            except ValueError:
                out[key] = raw
        return jsonify(out)

    return app


def initialize_app(application, start_workers=True):
    """显式运行迁移与后台启动；读取 app 模块不迁移数据库或启动任务。"""
    with application.app_context():
        init_db(recover_interrupted=start_workers)
        # 首次启动自动灌入 cn-math-taxonomy 11 学科内置知识图谱（幂等）
        try:
            from db import get_db
            seed_result = kg_seed.seed_cn_taxonomy_graphs(
                db=get_db(),
                upload_dir=_upload_dir(),
            )
            if not seed_result["skipped"]:
                print(f"  ✓ 内置知识图谱已灌入 {seed_result['imported']}/11 张"
                      f"  (owner_id={seed_result['owner_id']})")
        except Exception:
            # 种子失败不阻塞启动，kg_seed 内部已打详细日志
            log.exception("内置知识图谱种子执行异常（不阻塞启动）")
        if start_workers:
            start_kg_recovery()
            start_exam_recovery()
            start_auto_backup()
            start_model_sync()
            start_auto_grade()
    return application


# 保留 app 对象供测试和工具使用；生产启动由 wsgi.py 负责。
app = create_app()


if __name__ == "__main__":
    initialize_app(app)
    host = cfg.HOST
    port = cfg.PORT
    ip = _lan_ip()
    print("\n  本机访问：http://127.0.0.1:%d" % port)
    if ip:
        print("  手机/其他电脑（同一 WiFi）：http://%s:%d\n" % (ip, port))
    # debug=False 避免 stat watcher 触发代码重载把长耗时批改请求掐掉
    app.run(host=host, port=port, debug=False)
