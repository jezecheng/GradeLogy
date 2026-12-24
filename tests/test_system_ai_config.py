"""Administrator-only shared AI configuration; all transports remain mocked."""
import sqlite3
from unittest import mock

import pytest

import ai_config
import app as a
import model_catalog
from utilities import exam_workspace
from utilities.ai_schema_migrations import create_ai_keys_and_import_legacy

TOKEN = {"X-CSRF-Token": "regression-token"}


def create_key(client, name="主连接", api_url="https://system.example/v1",
               api_key="synthetic-system-key", model="test-model", key_id=""):
    data = {"action": "save_key", "key_name": name, "key_api_url": api_url,
            "key_api_key": api_key, "key_model": model}
    if key_id:
        data["key_id"] = str(key_id)
    return client.post("/admin/ai-settings", data=data, headers=TOKEN)


def bind(client, main="", ocr="", review="", **changes):
    data = {"action": "save_settings", "ai_binding_main": main,
            "ai_binding_ocr": ocr, "ai_binding_review": review,
            "ai_auto_grade_attempts": "3", **changes}
    return client.post("/admin/ai-settings", data=data, headers=TOKEN)


def delete_key(client, key_id):
    return client.post("/admin/ai-settings",
                       data={"action": "delete_key", "key_id": str(key_id)},
                       headers=TOKEN)


@pytest.mark.parametrize("user_id", [2, 3])
def test_teacher_and_student_cannot_read_or_modify_system_config(client_for, user_id):
    client = client_for(user_id)
    assert client.get("/admin/ai-settings").status_code == 403
    assert create_key(client).status_code == 403
    assert bind(client).status_code == 403
    assert client.post("/admin/ai-settings/test", headers=TOKEN).status_code == 403


def test_retired_teacher_settings_routes_are_absent(client_for):
    teacher = client_for(2)
    for path in ("/settings", "/settings/api-keys/add", "/settings/api-keys/1/activate",
                 "/settings/test", "/settings/models/sync", "/settings/prices/save"):
        response = teacher.get(path) if path == "/settings" else teacher.post(
            path, headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 404
    assert "AI 设置" not in teacher.get("/courses").text


def test_legacy_teacher_credentials_are_not_adopted(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO ai_api_keys(teacher_id,base_url,api_key,model,is_active) "
                   "VALUES(2,'https://legacy.example/v1','legacy-secret','legacy-model',1)")
        a.save_setting(2, "ai_api_key", "legacy-setting-secret")
        db.commit()
        for actor in (None, 1, 2, 3):
            assert ai_config.resolve(actor, db=db)["api_key"] == ""
        assert db.execute("SELECT api_key FROM ai_api_keys WHERE teacher_id=2").fetchone()[0] == "legacy-secret"


def test_admin_saves_a_key_then_binds_it_to_the_main_scene(teaching_app, client_for):
    admin = client_for(1)
    assert create_key(admin).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        key_id = db.execute("SELECT id FROM ai_keys WHERE name='主连接'").fetchone()[0]
        # 只保存密钥还不生效：必须显式绑定到场景。
        assert ai_config.resolve(2, db=db)["api_key"] == ""
    assert bind(admin, main=str(key_id)).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        for actor in (None, 1, 2, 3):
            connection = ai_config.resolve(actor, db=db)
            assert (connection["api_url"], connection["api_key"], connection["model"]) == (
                "https://system.example/v1", "synthetic-system-key", "test-model")
        assert db.execute("SELECT updated_by FROM system_ai_settings "
                          "WHERE key='ai_binding_main'").fetchone()[0] == 1
        operation = a._start_ai_operation(2, "exam_analysis", "test-model")
        assert db.execute("SELECT teacher_id FROM ai_operations WHERE id=?",
                          (operation["id"],)).fetchone()[0] == 2
    page = admin.get("/admin/ai-settings").text
    assert "密钥库" in page and "场景绑定" in page and "试卷·单题资料生成" in page


def test_scene_bindings_choose_different_keys(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    create_key(admin, name="视觉识别", api_url="https://vision.example/v1",
               api_key="synthetic-vision-key", model="vl-ocr")
    with teaching_app.app_context():
        db = a.get_db()
        main_id, vision_id = [row[0] for row in db.execute("SELECT id FROM ai_keys ORDER BY id")]
    assert bind(admin, main=str(main_id), ocr=str(vision_id)).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.resolve(2, db=db)["model"] == "test-model"
        assert ai_config.resolve_ocr(db) == {
            "api_url": "https://vision.example/v1",
            "api_key": "synthetic-vision-key", "model": "vl-ocr"}
        assert ai_config.resolve_review(db) is None
    assert bind(admin, main=str(vision_id), ocr="", review=str(vision_id)).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.resolve(2, db=db)["model"] == "vl-ocr"
        assert ai_config.resolve_ocr(db) is None
        assert ai_config.resolve_review(db)["model"] == "vl-ocr"


def test_output_limits_only_change_when_submitted(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    bind(admin, main="1", max_tokens_report="1234")
    with teaching_app.app_context():
        assert a._get_max_tokens(2, "max_tokens_report") == 1234
        assert a._get_max_tokens(2, "max_tokens_exam_analysis") == 32768
    bind(admin)
    with teaching_app.app_context():
        assert a._get_max_tokens(2, "max_tokens_report") == 1234
    bind(admin, main="1", max_tokens_exam_analysis="40960")
    with teaching_app.app_context():
        assert a._get_max_tokens(2, "max_tokens_exam_analysis") == 40960
        assert ai_config.resolve(2, db=a.get_db())["api_key"] == "synthetic-system-key"


def test_key_never_renders_and_empty_field_preserves_it(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    page = admin.get("/admin/ai-settings").text
    assert "synthetic-system-key" not in page
    assert create_key(admin, key_id=1, api_key="", model="new-model").status_code == 302
    with teaching_app.app_context():
        key = ai_config.get_key(a.get_db(), 1)
        assert key["api_key"] == "synthetic-system-key"
        assert key["model"] == "new-model"
    assert "new-model" in admin.get("/admin/ai-settings").text
    edit_page = admin.get("/admin/ai-settings?edit=1").text
    assert "编辑密钥：主连接" in edit_page
    assert "synthetic-system-key" not in edit_page


def test_delete_key_clears_scene_bindings(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    bind(admin, main="1", ocr="1")
    assert delete_key(admin, 1).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.list_keys(db) == []
        assert ai_config.binding_key_id(db, "main") is None
        assert ai_config.binding_key_id(db, "ocr") is None
        assert ai_config.resolve(2, db=db)["api_key"] == ""
    assert "还没有保存任何密钥" in admin.get("/admin/ai-settings").text
    # 删除后名称可以复用。
    assert create_key(admin).status_code == 302


def test_connection_test_probes_the_selected_key(client_for):
    admin = client_for(1)
    create_key(admin)
    create_key(admin, name="终审", api_url="https://review.example/v1",
               api_key="synthetic-review-key", model="qwen4-max")
    with mock.patch.object(a, "_probe_ai_config", return_value="模拟连接测试通过") as probe:
        assert admin.post("/admin/ai-settings/test", data={"key_id": "2"},
                          headers=TOKEN).status_code == 302
    probe.assert_called_once_with("https://review.example/v1", "synthetic-review-key",
                                  "qwen4-max")
    bind(admin, main="1")
    with mock.patch.object(a, "_probe_ai_config", return_value="模拟连接测试通过") as probe:
        assert admin.post("/admin/ai-settings/test", headers=TOKEN).status_code == 302
    probe.assert_called_once_with("https://system.example/v1", "synthetic-system-key",
                                  "test-model")
    with mock.patch.object(a, "_probe_ai_config") as probe:
        admin.post("/admin/ai-settings/test", data={"key_id": "999"}, headers=TOKEN)
    probe.assert_not_called()


def test_invalid_key_input_and_bindings_are_rejected(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin, api_url="ftp://not-http")
    create_key(admin, api_key="")
    create_key(admin, model="bad model!")
    with teaching_app.app_context():
        assert ai_config.list_keys(a.get_db()) == []
    create_key(admin)
    create_key(admin)  # 名称重复
    with teaching_app.app_context():
        assert len(ai_config.list_keys(a.get_db())) == 1
    bind(admin, main="999")
    with teaching_app.app_context():
        assert ai_config.binding_key_id(a.get_db(), "main") is None


def test_invalid_output_limit_keeps_bindings(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    bind(admin, main="1")
    assert bind(admin, main="", max_tokens_report="-1").status_code == 302
    with teaching_app.app_context():
        assert ai_config.binding_key_id(a.get_db(), "main") == 1


def test_legacy_settings_still_apply_until_a_binding_exists(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        for key, value in (("ai_api_url", "https://legacy.example/v1"),
                           ("ai_api_key", "legacy-key"), ("ai_model", "legacy-model")):
            db.execute("INSERT INTO system_ai_settings(key,value) VALUES(?,?)", (key, value))
        db.commit()
        assert ai_config.resolve(2, db=db)["api_key"] == "legacy-key"
    admin = client_for(1)
    create_key(admin)
    bind(admin, main="1")
    with teaching_app.app_context():
        assert ai_config.resolve(2, db=a.get_db())["api_key"] == "synthetic-system-key"


def test_environment_key_keeps_complete_environment_precedence(teaching_app, client_for):
    admin = client_for(1)
    create_key(admin)
    bind(admin, main="1")
    with mock.patch.dict(ai_config.ENV_AI_SETTINGS, {"ai_api_key": "synthetic-env-key",
                                                     "ai_api_url": "", "ai_model": "env-model"}):
        with teaching_app.app_context():
            connection = ai_config.resolve(2, db=a.get_db())
            assert connection["api_key"] == "synthetic-env-key"
            assert connection["api_url"] == ""
            assert connection["model"] == "env-model"
            assert ai_config.get_key(a.get_db(), 1)["api_key"] == "synthetic-system-key"


def test_migration_moves_legacy_connections_into_the_key_library():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE system_ai_settings(key TEXT PRIMARY KEY, "
                "value TEXT NOT NULL DEFAULT '', updated_by INTEGER, "
                "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    for key, value in (("ai_api_url", "https://main.example/v1"),
                       ("ai_api_key", "main-key"), ("ai_model", "main-model"),
                       ("ai_ocr_api_url", "https://ocr.example/v1"),
                       ("ai_ocr_api_key", "ocr-key"), ("ai_ocr_model", "ocr-model"),
                       ("ai_review_model", "review-model")):
        con.execute("INSERT INTO system_ai_settings(key,value) VALUES(?,?)", (key, value))
    create_ai_keys_and_import_legacy(con)
    assert con.execute("SELECT name,api_url,api_key,model FROM ai_keys ORDER BY id").fetchall() == [
        ("默认连接", "https://main.example/v1", "main-key", "main-model"),
        ("图片题干识别", "https://ocr.example/v1", "ocr-key", "ocr-model"),
        # 终审只填模型时沿用主连接。
        ("终审", "https://main.example/v1", "main-key", "review-model"),
    ]
    assert dict(con.execute("SELECT key,value FROM system_ai_settings "
                            "WHERE key LIKE 'ai_binding_%'").fetchall()) == {
        "ai_binding_main": "1", "ai_binding_ocr": "2", "ai_binding_review": "3"}
    # 旧字段已搬走，避免解绑后旧连接又复活。
    assert con.execute("SELECT value FROM system_ai_settings "
                       "WHERE key='ai_api_key'").fetchone()[0] == ""
    # 修复型迁移会反复执行，不能重复建密钥。
    create_ai_keys_and_import_legacy(con)
    assert con.execute("SELECT COUNT(*) FROM ai_keys").fetchone()[0] == 3


def test_recovery_ignores_course_tasks_and_uses_shared_connection(teaching_app, client_for):
    create_key(client_for(1))
    bind(client_for(1), main="1")
    with teaching_app.app_context():
        db = a.get_db()
        workspace = exam_workspace.ensure_course(db, 2, "物理")
        eid = db.execute("INSERT INTO exams(course_id,title,exam_pdf) VALUES(?,'待恢复草稿','mock-paper.pdf')",
                         (workspace["id"],)).lastrowid
        db.execute("INSERT INTO ai_api_keys(teacher_id,base_url,api_key,model,is_active) "
                   "VALUES(2,'https://legacy.example','legacy-secret','legacy-model',1)")
        for exam_id, course_id in ((eid, workspace["id"]), (50, 10)):
            db.execute("INSERT INTO ai_operations(teacher_id,operation_type,status,exam_id,course_id,started_at) "
                       "VALUES(2,'exam_scope','interrupted',?,?,CURRENT_TIMESTAMP)", (exam_id, course_id))
        db.commit()
        submitted = []

        def submit(actor, kind, **kwargs):
            submitted.append((actor, kind, kwargs))
            return {"id": 99999}, ""

        with mock.patch.object(a._ai_task_queue, "submit", side_effect=submit):
            assert a.start_exam_recovery() == 1
        assert [(actor, kind) for actor, kind, _ in submitted] == [(2, "exam_scope")]
        assert submitted[0][2]["course_id"] == workspace["id"]
        assert submitted[0][2]["model"] == "test-model"
        with mock.patch.object(a, "_exam_scope_runner") as runner:
            submitted[0][2]["runner"](db, {})
        assert runner.call_args.kwargs["ai_endpoint"] == (
            "https://system.example/v1", "synthetic-system-key", "test-model")
        assert a.get_db().execute("SELECT status FROM ai_operations WHERE exam_id=50").fetchone()[0] == "interrupted"


def test_exam_analysis_queue_runs_without_request_context(teaching_app):
    """启动恢复没有 g.user；排队与取密钥都应回落到课程负责人。"""
    with teaching_app.app_context():
        db = a.get_db()
        workspace = exam_workspace.ensure_course(db, 2, "物理")
        eid = db.execute(
            "INSERT INTO exams(course_id,title,exam_pdf,scope_candidates) "
            "VALUES(?,'启动恢复草稿','mock-paper.pdf','[]')", (workspace["id"],)).lastrowid
        db.commit()
        submitted = []

        def submit(actor, kind, **kwargs):
            submitted.append((actor, kind))
            return {"id": 4242}, ""

        with mock.patch("utilities.exam_analysis.pending_questions",
                        return_value=([{"page": 1}], {})), \
             mock.patch.object(a, "_ai_endpoint",
                               return_value=("https://system.example/v1", "k", "m", "")), \
             mock.patch.object(a._ai_task_queue, "submit", side_effect=submit):
            result = a._queue_exam_analysis(eid)

        assert result.get("queued") is True
        assert submitted == [(2, "exam_analysis")]


def test_model_sync_loop_uses_one_admin_not_every_teacher(teaching_app):
    with teaching_app.app_context(), mock.patch.object(model_catalog, "sync_models_for_teacher") as sync, \
            mock.patch.object(model_catalog.time, "sleep", side_effect=RuntimeError("end synthetic iteration")):
        with pytest.raises(RuntimeError, match="end synthetic iteration"):
            model_catalog._model_sync_loop()
    sync.assert_called_once_with(1)
