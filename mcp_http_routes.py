"""Optional HTTP transport for the same MCP tools exposed by mcp_server.py."""
import os

from flask import Blueprint, jsonify, request


def create_blueprint(*, assistant, get_db):
    """Build the per-app HTTP endpoint; disabled unless explicitly enabled."""
    bp = Blueprint("mcp_http", __name__)
    identity_cache = {}

    def identity():
        username = os.environ.get("MCP_USER") or os.environ.get("GRADELOGY_USER") or ""
        cache_key = username or "<first-admin>"
        if cache_key in identity_cache:
            return identity_cache[cache_key]
        if username:
            row = get_db().execute(
                "SELECT id,role FROM users WHERE username=?", (username,)).fetchone()
        else:
            row = get_db().execute(
                "SELECT id,role FROM users WHERE role='admin' AND active=1 ORDER BY id LIMIT 1"
            ).fetchone()
        if not row:
            raise LookupError("没有可用的 MCP 身份（请配置 MCP_USER 或先创建启用的管理员）")
        if row["role"] not in ("teacher", "admin", "student"):
            raise PermissionError(f"MCP 身份 {username or row['id']} 的角色 {row['role']} 无权限")
        identity_cache[cache_key] = (row["id"], row["role"])
        return identity_cache[cache_key]

    def respond(message, user_id, role):
        method = message.get("method", "")
        if method == "initialize":
            return {"protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "gradelogy-http", "version": "0.1.0"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": assistant.tools_for_role(role, surface="mcp")}
        if method == "tools/call":
            params = message.get("params") or {}
            text = assistant.call_tool(
                params.get("name", ""), params.get("arguments") or {},
                user_id, role=role, surface="mcp")
            return {"content": [{"type": "text", "text": text}], "isError": False}
        return None

    @bp.route("/mcp", methods=["POST"])
    def mcp_http():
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
            user_id, role = identity()
        except (LookupError, PermissionError) as exc:
            return jsonify(jsonrpc="2.0", id=None,
                           error={"code": -32002, "message": str(exc)}), 503

        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify(jsonrpc="2.0", id=None,
                           error={"code": -32700, "message": "JSON 解析失败"}), 400

        def handle_one(message):
            request_id = message.get("id") if isinstance(message, dict) else None
            try:
                result = respond(message, user_id, role)
            except Exception as exc:  # noqa: BLE001
                return {"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32603,
                                  "message": f"{type(exc).__name__}: {exc}"}}
            if result is None:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "result": result}

        if isinstance(payload, list):
            output = [handle_one(message) for message in payload if isinstance(message, dict)]
            output = [item for item in output if item is not None]
            return ("", 204) if not output else jsonify(output)
        result = handle_one(payload)
        return ("", 204) if result is None else jsonify(result)

    return bp
