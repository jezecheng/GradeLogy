"""Authenticated HTTP API for external exam-draft clients."""
import json
import os

from flask import Blueprint, g, jsonify, request


def create_blueprint(*, assistant, get_db, queue_exam_analysis):
    bp = Blueprint("exam_draft_api", __name__)

    def identity():
        expected = (os.environ.get("GRADELOGY_API_TOKEN")
                    or os.environ.get("MCP_BEARER_TOKEN") or "").strip()
        if expected:
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:].strip() != expected:
                return None, (jsonify(error="未授权"), 401)
        username = (os.environ.get("GRADELOGY_USER")
                    or os.environ.get("MCP_USER") or "").strip()
        db = get_db()
        if username:
            row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        else:
            row = db.execute("SELECT * FROM users WHERE role='admin' AND active=1 "
                             "ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None, (jsonify(error="没有可用的接口身份（请配置 GRADELOGY_USER）"), 503)
        if row["role"] not in ("teacher", "admin"):
            return None, (jsonify(error=f"接口身份 {username or row['id']} 的角色无权限"), 403)
        return (row["id"], row["role"]), None

    def authorized_identity():
        return identity()

    @bp.route("/api/exam-drafts", methods=["GET"])
    def api_exam_drafts():
        current, error = authorized_identity()
        if error:
            return error
        return jsonify(assistant.list_exam_drafts(current[0]))

    @bp.route("/api/exam-drafts/<int:eid>", methods=["GET"])
    def api_exam_draft(eid):
        current, error = authorized_identity()
        if error:
            return error
        include_images = request.args.get("images", "1").strip().lower() not in (
            "0", "false", "no", "none")
        try:
            return jsonify(assistant.get_exam_draft(
                current[0], str(eid), images=include_images))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @bp.route("/api/exam-drafts/<int:eid>/updates", methods=["POST"])
    def api_exam_draft_updates(eid):
        current, error = authorized_identity()
        if error:
            return error
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error="请求体必须是 JSON 对象"), 400
        try:
            result = assistant.update_exam_draft(
                current[0], str(eid), payload.get("updates"), payload.get("ai_marks"))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409
        return jsonify(result)

    @bp.route("/api/exam-drafts/<int:eid>/enrich", methods=["POST"])
    def api_exam_draft_enrich(eid):
        current, error = authorized_identity()
        if error:
            return error
        user_id = current[0]
        db = get_db()
        owned = db.execute(
            "SELECT 1 FROM exams e JOIN courses c ON c.id=e.course_id "
            "WHERE e.id=? AND COALESCE(c.workspace_owner_id,0)=?", (eid, user_id)).fetchone()
        if not owned:
            return jsonify(error="未找到考试包草稿"), 404
        g.user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        result = queue_exam_analysis(eid, auto_answer=True)
        return jsonify(result), 202 if result.get("queued") else 409

    @bp.route("/api/ai-operations/<int:operation_id>", methods=["GET"])
    def api_ai_operation(operation_id):
        current, error = authorized_identity()
        if error:
            return error
        row = get_db().execute(
            "SELECT id,operation_type,status,model,error,result_json,progress_log,"
            "metadata_json,started_at,finished_at FROM ai_operations "
            "WHERE id=? AND teacher_id=? AND operation_type<>'exam_grading'",
            (operation_id, current[0])).fetchone()
        if not row:
            return jsonify(error="未找到任务"), 404
        output = dict(row)
        for column, key in (("result_json", "result"), ("metadata_json", "metadata")):
            raw = output.pop(column) or ""
            try:
                output[key] = json.loads(raw) if raw else None
            except ValueError:
                output[key] = raw
        return jsonify(output)

    return bp
