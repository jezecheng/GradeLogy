"""Flask instance construction and explicit startup lifecycle."""
from datetime import timedelta
import os

from flask import Flask


def create_app(*, import_name, config_overrides=None, settings, request_class,
               secret_key_loader, signer_serializer, id_converter, close_db,
               register_routes, configure_queues, configure_templates):
    """Create an isolated Flask app; database migration and workers stay explicit."""
    app = Flask(import_name)
    app.request_class = request_class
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
    app.config["SECRET_KEY"] = (overrides.get("SECRET_KEY") or settings.SECRET_KEY
                                or secret_key_loader(persist=False))
    app.config["_GRADELOGY_SECRET_KEY_CONFIGURED"] = bool(
        overrides.get("SECRET_KEY") or settings.SECRET_KEY)
    with app.app_context():
        app.config["MAX_CONTENT_LENGTH"] = max(
            settings.get("MAX_UPLOAD_MB"), settings.get("MAX_RESTORE_MB"),
            settings.get("KG_MAX_UPLOAD_MB")) * 1024 * 1024

    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = settings.COOKIE_SECURE
    app.config.update(overrides)
    # These student-image controls are read through current_app.config in routes
    # and templates; copy their environment-backed config-module defaults while
    # preserving explicit app/test overrides.
    for key in (
        "STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED",
        "STUDENT_IMAGE_SOLVE_RATE_LIMIT_PER_MINUTE",
        "STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED",
        "STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS",
        "STUDENT_IMAGE_SOLVE_DISABLE_THINKING",
        "STUDENT_IMAGE_SOLVE_MAX_UPLOAD_MB",
    ):
        if key not in overrides and hasattr(settings, key):
            app.config[key] = getattr(settings, key)
    app.config.setdefault("SESSION_IDLE_TIMEOUT_SECONDS", settings.SESSION_IDLE_TIMEOUT_SECONDS)
    app.config.setdefault("SESSION_IDLE_WARNING_SECONDS", settings.SESSION_IDLE_WARNING_SECONDS)
    idle_timeout = int(app.config["SESSION_IDLE_TIMEOUT_SECONDS"])
    idle_warning = int(app.config["SESSION_IDLE_WARNING_SECONDS"])
    if idle_timeout <= 0 or idle_warning < 0 or idle_warning >= idle_timeout:
        raise ValueError(
            "SESSION_IDLE_TIMEOUT_SECONDS must be positive and "
            "SESSION_IDLE_WARNING_SECONDS must be smaller")
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=idle_timeout)
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    app.teardown_appcontext(close_db)

    app.url_map.gradelogy_signer = signer_serializer(
        app.config["SECRET_KEY"], salt="gradelogy-url-id")
    app.url_map.converters["oid"] = id_converter

    register_routes(app)
    configure_queues(app)
    configure_templates(app)
    return app


def initialize_app(application, *, start_workers=True, now, initialize_database,
                   seed_graphs, start_services, logger, settings,
                   secret_key_loader, signer_serializer):
    """Run database migration, optional seed hook, and production workers."""
    application.extensions.setdefault("gradelogy_started_at", now())
    with application.app_context():
        settings.ensure_dirs()
        settings.setup_logging()
        if not application.config.get("_GRADELOGY_SECRET_KEY_CONFIGURED"):
            key = secret_key_loader(persist=True)
            application.config["SECRET_KEY"] = key
            application.url_map.gradelogy_signer = signer_serializer(
                key, salt="gradelogy-url-id")
        initialize_database(recover_interrupted=start_workers)
        try:
            seed_result = seed_graphs()
            if not seed_result["skipped"]:
                print(f"  ✓ 内置知识图谱已灌入 {seed_result['imported']}/11 张"
                      f"  (owner_id={seed_result['owner_id']})")
        except Exception:  # pragma: no cover - startup resilience is exercised with a stub
            logger.exception("内置知识图谱种子执行异常（不阻塞启动）")
        if start_workers:
            start_services()
    return application
