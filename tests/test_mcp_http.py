# -*- coding: utf-8 -*-
"""HTTP MCP 端点：默认关闭，仅显式开启后可用。"""
from unittest import mock

import app as a


def _initialize(client):
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})


def test_http_mcp_disabled_by_default(teaching_app, monkeypatch):
    monkeypatch.delenv("MCP_HTTP_ENABLED", raising=False)
    resp = _initialize(teaching_app.test_client())
    assert resp.status_code == 404
    assert "已关闭" in resp.get_json()["error"]


def test_http_mcp_enabled_requires_opt_in(teaching_app, monkeypatch):
    monkeypatch.setenv("MCP_HTTP_ENABLED", "1")
    monkeypatch.setenv("MCP_USER", "reg_teacher")
    monkeypatch.delenv("GRADELOGY_USER", raising=False)
    monkeypatch.delenv("MCP_BEARER_TOKEN", raising=False)
    with mock.patch.object(a.cfg, "DB_PATH", teaching_app.config["DB_PATH"]):
        resp = _initialize(teaching_app.test_client())
    assert resp.status_code == 200
    assert resp.get_json()["result"]["serverInfo"]["name"] == "gradelogy-http"


def test_http_mcp_student_identity_only_exposes_own_tools(teaching_app, monkeypatch):
    monkeypatch.setenv("MCP_HTTP_ENABLED", "1")
    monkeypatch.setenv("MCP_USER", "reg_student")
    monkeypatch.delenv("GRADELOGY_USER", raising=False)
    monkeypatch.delenv("MCP_BEARER_TOKEN", raising=False)
    client = teaching_app.test_client()
    with mock.patch.object(a.cfg, "DB_PATH", teaching_app.config["DB_PATH"]):
        assert _initialize(client).status_code == 200
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert resp.status_code == 200
    names = {tool["name"] for tool in resp.get_json()["result"]["tools"]}
    assert "my_courses" in names and "my_wrong_questions" in names
    assert "list_courses" not in names
    assert "review_bank_answer" not in names
    assert "get_exam_draft" not in names
