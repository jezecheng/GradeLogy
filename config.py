# -*- coding: utf-8 -*-
"""配置中心：所有部署相关参数都从环境变量读取。

本地开发不设任何环境变量时，行为与之前完全一致（数据都在项目目录下）；
Docker 部署时只需挂一个 /data 卷，并设置 DATA_DIR=/data。
"""
import logging
import os
from datetime import datetime
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo


def _env(name, default=""):
    value = os.environ.get(name)
    return value if value not in (None, "") else default


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read_version():
    """版本号放在仓库根目录的 VERSION 文件里，发布时改这一处即可。"""
    try:
        with open(os.path.join(BASE_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "1.0.0"
    except OSError:
        return "1.0.0"


APP_VERSION = _env("APP_VERSION", _read_version())
# 容器里没有 .git，构建时通过 build arg 注入；本地开发则由 app.py 直接读 .git
GIT_COMMIT = _env("GIT_COMMIT", "")
GIT_BRANCH = _env("GIT_BRANCH", "")
GIT_COMMIT_DATE = _env("GIT_COMMIT_DATE", "")

# 数据根目录：数据库、附件、日志默认都放在这里，容器里挂一个卷即可整体迁移
DATA_DIR = os.path.abspath(_env("DATA_DIR", BASE_DIR))

DB_PATH = os.path.abspath(_env("DB_PATH", os.path.join(DATA_DIR, "data.sqlite")))
STORAGE_DIR = os.path.abspath(_env("STORAGE_DIR", os.path.join(DATA_DIR, "uploads")))
LOG_DIR = os.path.abspath(_env("LOG_DIR", os.path.join(DATA_DIR, "logs")))
AI_DEBUG_DIR = os.path.abspath(_env("AI_DEBUG_DIR", os.path.join(DATA_DIR, "ai_debug")))
# 老师导出的课程备份包，保留 1 天后自动清理
EXPORT_DIR = os.path.abspath(_env("EXPORT_DIR", os.path.join(DATA_DIR, "exports")))

HOST = _env("HOST", "0.0.0.0")
PORT = int(_env("PORT", "5000"))
MAX_UPLOAD_MB = int(_env("MAX_UPLOAD_MB", "20"))
STUDENT_DIALOG_HOME_V1 = _env("STUDENT_DIALOG_HOME_V1", "1").lower() not in (
    "0", "false", "no", "off")
# Multi-image student solving ships behind a flag until provider and batch-SSE
# contracts have been verified in a non-production environment.
STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED = _env(
    "STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED", "0").lower() not in (
        "0", "false", "no", "off")
STUDENT_IMAGE_SOLVE_RATE_LIMIT_PER_MINUTE = max(1, min(10, int(
    _env("STUDENT_IMAGE_SOLVE_RATE_LIMIT_PER_MINUTE", "3"))))
# Explicit thinking-mode A/B controls are test-only; production keeps this disabled.
STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED = _env(
    "STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED", "0").lower() not in (
        "0", "false", "no", "off")
STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS = max(256, min(2048, int(
    _env("STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS", "2048"))))
# 图片解题默认请求上游关闭"思考"，优先把题干和答案尽早流给学生。
# 网关不支持该参数时可通过环境变量关闭，回退为不发送任何思考相关选项。
STUDENT_IMAGE_SOLVE_DISABLE_THINKING = _env(
    "STUDENT_IMAGE_SOLVE_DISABLE_THINKING", "1").lower() not in (
        "0", "false", "no", "off")
# 题图解题允许上传的原图上限，独立于通用附件上限；超过模型需要的尺寸时
# 由服务端再压缩一次，避免学生手机直出的照片被直接拒绝。
STUDENT_IMAGE_SOLVE_MAX_UPLOAD_MB = max(1, min(100, int(
    _env("STUDENT_IMAGE_SOLVE_MAX_UPLOAD_MB", "40"))))
# 系统题库 ZIP 单独限额；解压总量另限，不能只检查压缩包大小。
SYSTEM_BANK_MAX_UPLOAD_MB = int(_env("SYSTEM_BANK_MAX_UPLOAD_MB", "100"))
SYSTEM_BANK_MAX_EXTRACT_MB = int(_env("SYSTEM_BANK_MAX_EXTRACT_MB", "500"))
SYSTEM_BANK_MAX_BATCH_PAPERS = int(_env("SYSTEM_BANK_MAX_BATCH_PAPERS", "20"))
# 知识图谱资料通常是整本教材或考纲，单独放宽；仍保留上限防止磁盘被占满
KG_MAX_UPLOAD_MB = int(_env("KG_MAX_UPLOAD_MB", "500"))
# 智能去重候选组之间无依赖，可并发判定；受模型限流约束，默认 3，最高 8
KG_DEDUP_CONCURRENCY = max(1, min(8, int(_env("KG_DEDUP_CONCURRENCY", "3"))))
# 备份包解压后的总大小上限（MB），防止恶意 zip 撑爆磁盘
MAX_RESTORE_MB = int(_env("MAX_RESTORE_MB", "2048"))
LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()
# 所有界面与新日志固定显示北京时间；忽略旧环境变量覆盖。
DISPLAY_TIMEZONE = "Asia/Shanghai"
LEGACY_TIMEZONE = _env("LEGACY_TIMEZONE", _env("TZ", "Asia/Shanghai"))
# HTTPS 部署时设为 1：会话 Cookie 只通过加密连接传输（本地 http 访问时保持 0）
COOKIE_SECURE = _env("COOKIE_SECURE", "0").lower() in ("1", "true", "yes", "on")

# 所有角色使用同一连续空闲会话期限；服务端为最终判定依据。
SESSION_IDLE_TIMEOUT_SECONDS = int(_env("SESSION_IDLE_TIMEOUT_SECONDS", "2700"))
SESSION_IDLE_WARNING_SECONDS = int(_env("SESSION_IDLE_WARNING_SECONDS", "2400"))

# 临时开放模式：所有教师都可查看/编辑任意课程内容和知识图谱。
# 部署稳定后设为 0 即恢复课程成员与图谱协作角色限制。
TEMPORARY_GLOBAL_TEACHER_ACCESS = _env(
    "TEMPORARY_GLOBAL_TEACHER_ACCESS", "1").lower() not in ("0", "false", "no", "off")

# 密钥：优先环境变量，其次读文件；都没有时由应用生成并写回文件
SECRET_KEY = _env("SECRET_KEY", "")
SECRET_KEY_FILE = os.path.abspath(_env("SECRET_KEY_FILE",
                                       os.path.join(DATA_DIR, ".secret_key")))

# AI 配置：环境变量优先于数据库 settings，容器部署时无需把 Key 写进数据库
AI_API_URL = _env("AI_API_URL", "")
AI_API_KEY = _env("AI_API_KEY", "")
AI_MODEL = _env("AI_MODEL", "")
# 配图关联信心与答案正确率分开；未达阈值不自动保存附图，保留人工截图入口。
EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE = max(1, min(100, int(_env("EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE", "90"))))
EXAM_ANALYSIS_AUTO_CONFIDENCE = max(1, min(100, int(_env("EXAM_ANALYSIS_AUTO_CONFIDENCE", "90"))))
# 题目分析并行度：不同大题可并行分析，同一大题的小问仍串行（上下文依赖）
EXAM_ANALYSIS_PARALLEL = max(1, min(8, int(_env("EXAM_ANALYSIS_PARALLEL", "4"))))

# 备份：恢复前快照与每日自动备份都放这里
BACKUP_DIR = os.path.abspath(_env("BACKUP_DIR", os.path.join(DATA_DIR, "backups")))
# 知识图谱资料归档目录：归档后的源文件移出 uploads/，不进系统备份，但可还原
ARCHIVE_DIR = os.path.abspath(_env("ARCHIVE_DIR", os.path.join(DATA_DIR, "archives")))
BACKUP_KEEP = int(_env("BACKUP_KEEP", "7"))
AUTO_BACKUP = _env("AUTO_BACKUP", "1").lower() not in ("0", "false", "no", "off")
# 模型清单自动同步：每天通过 GET /v1/models 刷新一次各老师 TokenHub 入口的可用模型
AUTO_MODEL_SYNC = _env("AUTO_MODEL_SYNC", "1").lower() not in ("0", "false", "no", "off")
MODEL_SYNC_HOURS = float(_env("MODEL_SYNC_HOURS", "24"))
# 自动批阅：每 6 小时扫描一次「已提交」且作业已上传教师版答案的作业
AUTO_GRADE = _env("AUTO_GRADE", "1").lower() not in ("0", "false", "no", "off")
AUTO_GRADE_HOURS = float(_env("AUTO_GRADE_HOURS", "6"))
# Make the unified card catalog the default user entry; deployments that still
# need the legacy public Anki index can temporarily opt out explicitly.
UNIFIED_CARD_LIBRARY_ENTRY = _env("UNIFIED_CARD_LIBRARY_ENTRY", "1").lower() not in (
    "0", "false", "no", "off")
# Debug DB 查询 API：只读 SQL 查询接口，需 admin 登录才能访问；生产默认关闭。
DEBUG_DB_API = _env("DEBUG_DB_API", "0").lower() not in ("0", "false", "no", "off")


def get(name, default=None):
    """实例覆盖优先，模块默认值兼容命令行和现有测试。"""
    from flask import current_app, has_app_context
    if has_app_context() and name in current_app.config.get("GRADELOGY_SETTINGS", {}):
        return current_app.config["GRADELOGY_SETTINGS"][name]
    return globals().get(name, default)


def ensure_dirs():
    """确保所有数据目录存在；容器首次启动、只读镜像下都靠它兜底。"""
    for path in (get("DATA_DIR"), get("STORAGE_DIR"), get("LOG_DIR"), get("BACKUP_DIR"),
                 get("EXPORT_DIR"), get("AI_DEBUG_DIR"), get("ARCHIVE_DIR"),
                 os.path.join(get("ARCHIVE_DIR"), "kg"),
                 os.path.dirname(get("DB_PATH"))):
        os.makedirs(path, exist_ok=True)


LOG_CATEGORIES = {
    "gradelogy.system": "system.log",
    "gradelogy.user": "user.log",
    "gradelogy.ai": "ai.log",
    "gradelogy.kg": "kg.log",
    "gradelogy.grading": "grading.log",
    "gradelogy.security": "security.log",
}


def setup_logging():
    """控制台 + 聚合/分类轮转文件输出。重复调用只生效一次。"""
    root = logging.getLogger()
    if getattr(root, "_gradelogy_ready", False):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S%z")
    fmt.converter = lambda stamp: datetime.fromtimestamp(
        stamp, ZoneInfo("Asia/Shanghai")).timetuple()
    root.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        file_handler = RotatingFileHandler(os.path.join(LOG_DIR, "app.log"),
                                           maxBytes=5 * 1024 * 1024,
                                           backupCount=5, encoding="utf-8",
                                           delay=True)
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
        for logger_name, filename in LOG_CATEGORIES.items():
            category = logging.getLogger(logger_name)
            handler = RotatingFileHandler(os.path.join(LOG_DIR, filename),
                                          maxBytes=5 * 1024 * 1024,
                                          backupCount=5, encoding="utf-8",
                                          delay=True)
            handler.setFormatter(fmt)
            category.addHandler(handler)
            category.propagate = True
    except OSError:
        # 日志目录不可写不应阻断启动，控制台输出仍然可用
        root.warning("日志目录不可写，已降级为仅控制台输出：%s", LOG_DIR)
    root._gradelogy_ready = True
