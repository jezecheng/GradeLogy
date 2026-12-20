"""Administrator-only shared AI configuration; all transports remain mocked."""
from unittest import mock

import pytest

import ai_config
import app as a
import model_catalog
from utilities import exam_workspace


def save(client, **changes):
    data = {"ai_api_url": "https://system.example/v1", "ai_api_key": "synthetic-system-key",
            "ai_model": "test-model", "ai_auto_grade_attempts": "3", **changes}
    return client.post("/admin/ai-settings", data=data,
                       headers={"X-CSRF-Token": "regression-token"})


@pytest.mark.parametrize("user_id", [2, 3])
def test_teacher_and_student_cannot_read_or_modify_system_config(client_for, user_id):
    client = client_for(user_id)
    assert client.get("/admin/ai-settings").status_code == 403
    assert save(client).status_code == 403
    assert client.post("/admin/ai-settings/test", headers={"X-CSRF-Token": "regression-token"}).status_code == 403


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


def test_admin_config_is_shared_but_usage_keeps_initiating_actor(teaching_app, client_for):
    assert save(client_for(1), max_tokens_report="1234").status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        for actor in (None, 1, 2, 3):
            connection = ai_config.resolve(actor, db=db)
            assert (connection["api_url"], connection["api_key"], connection["model"]) == (
                "https://system.example/v1", "synthetic-system-key", "test-model")
        assert a._get_max_tokens(2, "max_tokens_report") == 1234
        assert a._get_max_tokens(2, "max_tokens_exam_analysis") == 32768
        assert "试卷·单题资料生成" in client_for(1).get("/admin/ai-settings").text
        assert save(client_for(1), max_tokens_exam_analysis="40960").status_code == 302
        assert a._get_max_tokens(2, "max_tokens_exam_analysis") == 40960
        assert db.execute("SELECT updated_by FROM system_ai_settings WHERE key='ai_api_key'").fetchone()[0] == 1
        operation = a._start_ai_operation(2, "exam_analysis", "test-model")
        assert db.execute("SELECT teacher_id FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0] == 2


def test_key_never_renders_and_empty_field_preserves_it(teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    assert "synthetic-system-key" not in admin.get("/admin/ai-settings").text
    assert save(admin, ai_api_key="", ai_model="new-model").status_code == 302
    with teaching_app.app_context():
        assert ai_config.resolve(2, db=a.get_db())["api_key"] == "synthetic-system-key"
        assert ai_config.resolve(2, db=a.get_db())["model"] == "new-model"


def test_review_model_inherits_main_connection_or_uses_its_own_credentials(
        teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    with teaching_app.app_context():
        assert ai_config.resolve_review(a.get_db()) is None

    # 只填终审模型：地址与密钥沿用主连接。
    assert save(admin, ai_review_model="qwen4-max").status_code == 302
    with teaching_app.app_context():
        assert ai_config.resolve_review(a.get_db()) == {
            "api_url": "https://system.example/v1",
            "api_key": "synthetic-system-key", "model": "qwen4-max"}

    # 独立地址 + 独立密钥：终审可以走另一家供应商。
    assert save(admin, ai_review_api_url="https://dashscope.example/v1",
                ai_review_api_key="synthetic-review-key",
                ai_review_model="qwen4-max").status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.resolve_review(db) == {
            "api_url": "https://dashscope.example/v1",
            "api_key": "synthetic-review-key", "model": "qwen4-max"}
    page = admin.get("/admin/ai-settings").text
    assert "qwen4-max" in page and "synthetic-review-key" not in page

    # 清空接口地址和模型即停用终审，不影响主连接。
    assert save(admin, ai_review_api_url="", ai_review_api_key="",
                ai_review_model="").status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.resolve_review(db) is None
        assert ai_config.resolve(1, db=db)["model"] == "test-model"


def test_review_model_rejects_an_independent_endpoint_without_a_key(
        teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    assert save(admin, ai_review_api_url="https://dashscope.example/v1",
                ai_review_model="qwen4-max").status_code == 302
    with teaching_app.app_context():
        assert ai_config.resolve_review(a.get_db()) is None


def test_invalid_settings_and_missing_csrf_do_not_change_connection(teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    assert save(admin, ai_api_key="replacement", max_tokens_report="-1").status_code == 302
    rejected = admin.post("/admin/ai-settings", data={"action": "clear_connection"})
    assert rejected.status_code == 302 and rejected.location.endswith("/")
    with teaching_app.app_context():
        assert ai_config.resolve(2, db=a.get_db())["api_key"] == "synthetic-system-key"


def test_explicit_clear_leaves_legacy_credentials_untouched(teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    with teaching_app.app_context():
        a.save_setting(2, "ai_api_key", "legacy-secret")
        a.get_db().commit()
    assert save(admin, action="clear_connection").status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert ai_config.resolve(2, db=db)["api_key"] == ""
        assert db.execute("SELECT value FROM settings WHERE teacher_id=2 AND key='ai_api_key'").fetchone()[0] == "legacy-secret"


def test_environment_key_keeps_complete_environment_precedence(teaching_app, client_for):
    admin = client_for(1)
    save(admin)
    with mock.patch.dict(ai_config.ENV_AI_SETTINGS, {"ai_api_key": "synthetic-env-key", "ai_api_url": "", "ai_model": "env-model"}):
        assert save(admin, ai_api_key="attempted-override").status_code == 302
        with teaching_app.app_context():
            connection = ai_config.resolve(2, db=a.get_db())
            assert connection["api_key"] == "synthetic-env-key"
            assert connection["api_url"] == ""
            assert connection["model"] == "env-model"
            assert ai_config.get_system_setting(a.get_db(), "ai_api_key") == "synthetic-system-key"


def test_admin_connection_test_uses_mocked_shared_transport(client_for):
    admin = client_for(1)
    save(admin)
    with mock.patch.object(a, "_probe_ai_config", return_value="模拟连接测试通过") as probe:
        response = admin.post("/admin/ai-settings/test", headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 302
    probe.assert_called_once_with("https://system.example/v1", "synthetic-system-key", "test-model")


def test_recovery_ignores_course_tasks_and_uses_shared_connection(teaching_app, client_for):
    save(client_for(1))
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


def test_model_sync_loop_uses_one_admin_not_every_teacher(teaching_app):
    with teaching_app.app_context(), mock.patch.object(model_catalog, "sync_models_for_teacher") as sync, \
            mock.patch.object(model_catalog.time, "sleep", side_effect=RuntimeError("end synthetic iteration")):
        with pytest.raises(RuntimeError, match="end synthetic iteration"):
            model_catalog._model_sync_loop()
    sync.assert_called_once_with(1)
