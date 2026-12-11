from flask import Flask
from unittest import mock

import app as a
from application.route_registry import AppRoutes


def test_route_registries_are_isolated_per_app_and_keep_endpoint_names():
    first_routes, second_routes = AppRoutes(), AppRoutes()

    @first_routes.route("/first")
    def first_endpoint():
        return "first"

    @second_routes.route("/second")
    def second_endpoint():
        return "second"

    first_app, second_app = Flask("first"), Flask("second")
    first_routes.apply(first_app)
    second_routes.apply(second_app)

    assert first_app.test_client().get("/first").text == "first"
    assert first_app.test_client().get("/second").status_code == 404
    assert second_app.test_client().get("/second").text == "second"
    assert second_app.test_client().get("/first").status_code == 404
    assert "first_endpoint" in first_app.view_functions
    assert "second_endpoint" in second_app.view_functions


def test_route_registration_policies_are_injected_not_global():
    routes = AppRoutes()

    @routes.route("/hidden")
    def hidden_endpoint():
        return "hidden"

    @routes.route("/wrapped")
    def wrapped_endpoint():
        return "value"

    app = Flask("policy")

    def wrap(view):
        def decorated():
            return "wrapped:" + view()
        return decorated

    routes.apply(app,
                 skip_route=lambda view: view.__name__ == "hidden_endpoint",
                 wrap_route=lambda view: wrap(view) if view.__name__ == "wrapped_endpoint" else view)

    client = app.test_client()
    assert client.get("/hidden").status_code == 404
    assert client.get("/wrapped").text == "wrapped:value"


def test_independent_apps_resolve_mcp_identity_from_their_own_database(tmp_path, monkeypatch):
    settings = {"SECRET_KEY": "isolated-app-secret", "TESTING": True,
                "AUTO_BACKUP": False, "AUTO_MODEL_SYNC": False, "AUTO_GRADE": False}
    first = a.create_app({**settings, "DATA_DIR": str(tmp_path / "first"),
                          "ARCHIVE_DIR": str(tmp_path / "first-archives")})
    second = a.create_app({**settings, "DATA_DIR": str(tmp_path / "second"),
                           "ARCHIVE_DIR": str(tmp_path / "second-archives")})
    with mock.patch.object(a.kg_seed, "seed_cn_taxonomy_graphs",
                           return_value={"skipped": True}):
        a.initialize_app(first, start_workers=False)
        a.initialize_app(second, start_workers=False)
    with first.app_context():
        a.get_db().execute(
            "INSERT INTO users(username,password_hash,display_name,role,active) "
            "VALUES('isolated-mcp','unused','MCP 合成账号','admin',1)")
        a.get_db().commit()

    monkeypatch.setenv("MCP_HTTP_ENABLED", "1")
    monkeypatch.setenv("MCP_USER", "isolated-mcp")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "")
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    first_response = first.test_client().post("/mcp", json=payload)
    second_response = second.test_client().post("/mcp", json=payload)

    assert first_response.status_code == 200
    assert first_response.json["result"]["serverInfo"]["name"] == "gradelogy-http"
    assert second_response.status_code == 503


def test_create_app_defers_storage_and_secret_file_creation_until_initialize(tmp_path, monkeypatch):
    monkeypatch.setattr(a.cfg, "SECRET_KEY", "")
    root = tmp_path / "lazy-app"
    application = a.create_app({
        "DATA_DIR": str(root), "ARCHIVE_DIR": str(root / "archives"),
        "SECRET_KEY": "", "SECRET_KEY_FILE": str(root / ".secret_key"),
        "TESTING": True, "AUTO_BACKUP": False,
        "AUTO_MODEL_SYNC": False, "AUTO_GRADE": False,
    })
    assert not root.exists()

    with mock.patch.object(a.kg_seed, "seed_cn_taxonomy_graphs",
                           return_value={"skipped": True}):
        a.initialize_app(application, start_workers=False)
    assert root.is_dir()
    assert (root / ".secret_key").is_file()
    assert application.config["SECRET_KEY"] == (root / ".secret_key").read_text()
