"""薄弱点针对性练习路由。

注册模式：practice_routes.register(routes, role_required)，
其中 role_required 是一个 decorator，把 g.user 注入请求上下文。

endpoint 统一取视图函数名（遵循 AppRoutes.apply 的约定）：
  prepare           → /student/practice/prepare (POST)
  session_page      → /student/practice/sessions/<sid> (GET)
  save_item         → /student/practice/sessions/<sid>/items/<idx>/save (POST)
  finish            → /student/practice/sessions/<sid>/finish (POST)
  abandon           → /student/practice/sessions/<sid>/abandon (POST)
  summary_json      → /student/practice/sessions/<sid>/summary (GET)
"""
from flask import g, jsonify, render_template, request, abort, url_for

from db import get_db
from utilities import practice_service as ps


def _get_ai_endpoint(db, course_id):
    """复用现有 AI endpoint 查找逻辑。courses.ai_config_id 可能尚未建列。"""
    try:
        row = db.execute("""
            SELECT model_name, api_url, api_key FROM ai_model_configs
            WHERE id=(SELECT ai_config_id FROM courses WHERE id=?)
        """, (course_id,)).fetchone()
    except Exception:
        return None
    if row and row["api_url"] and row["api_key"]:
        return (row["api_url"], row["api_key"], row["model_name"])
    return None


def _get_weak_group(db, student_id, group_key):
    """查指定 group_key 对应的薄弱点聚合。lazy import 避免循环依赖。"""
    from app import _weak_point_groups
    groups = _weak_point_groups(db, student_id)
    return groups.get(group_key)


def register(routes, role_required):
    """注册全部练习相关路由。"""

    @routes.route("/student/practice/prepare", methods=["POST"])
    @role_required("student")
    def prepare():
        """准备练习包（AJAX）。"""
        db = get_db()
        data = request.get_json(force=True, silent=True) or {}
        course_id = data.get("course_id")
        group_key = data.get("group")

        if not course_id or not group_key:
            return jsonify(ok=False, error="参数不完整"), 400

        group = _get_weak_group(db, g.user["id"], group_key)
        if not group:
            return jsonify(ok=False, error="该薄弱点不存在或已被移除"), 404

        course = db.execute(
            "SELECT subject FROM courses WHERE id=?", (course_id,)
        ).fetchone()
        if not course:
            return jsonify(ok=False, error="课程不存在"), 404

        tag_list = group["tags"] or [group["title"]]
        api_endpoint = _get_ai_endpoint(db, course_id)

        try:
            result = ps.prepare_session(
                db, g.user["id"], course_id,
                group_key, group.get("title") or group.get("node_name") or group_key,
                tag_list, course["subject"],
                api_endpoint=api_endpoint,
            )
        except PermissionError as e:
            return jsonify(ok=False, error=str(e)), 429
        except RuntimeError as e:
            return jsonify(ok=False, error=str(e)), 503
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            return jsonify(ok=False, error=f"服务器错误: {e}", traceback=tb), 500

        return jsonify(ok=True, **result)

    @routes.route("/student/practice/sessions/<int:sid>")
    @role_required("student")
    def session_page(sid):
        """练习会话页（GET）。支持 ?item=N 跳转到指定题。"""
        db = get_db()
        preferred_idx = request.args.get("item", type=int)
        detail = ps.get_session(db, sid, student_id=g.user["id"],
                                preferred_item_index=preferred_idx)
        if not detail:
            abort(404)

        mode = request.args.get("mode")
        if mode == "summary" or detail["session"]["status"] == "done":
            summary = ps.get_summary(db, sid, student_id=g.user["id"])
            return render_template(
                "student_practice_session.html",
                detail=detail, summary=summary,
                mode="summary",
                page_back_url=url_for("student_weak_points"),
            )

        return render_template(
            "student_practice_session.html",
            detail=detail, summary=None,
            mode="session",
            page_back_url=url_for("student_weak_points"),
        )

    @routes.route("/student/practice/sessions/<int:sid>/items/<int:idx>/save",
                 methods=["POST"])
    @role_required("student")
    def save_item(sid, idx):
        """保存单题（AJAX）。"""
        db = get_db()
        data = request.get_json(force=True, silent=True) or {}
        my_answer = (data.get("my_answer") or "")[:5000]
        my_judge = data.get("my_judge")
        if my_judge not in ("right", "partial", "wrong", "skip"):
            return jsonify(ok=False, error="判定值无效"), 400

        try:
            result = ps.save_item(
                db, sid, idx, my_answer, my_judge,
                student_id=g.user["id"],
            )
        except PermissionError:
            return jsonify(ok=False, error="无权修改此练习"), 403
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400

        return jsonify(ok=True, **result)

    @routes.route("/student/practice/sessions/<int:sid>/finish",
                 methods=["POST"])
    @role_required("student")
    def finish(sid):
        """完成练习（AJAX）。"""
        db = get_db()
        try:
            ps.finish_session(db, sid, student_id=g.user["id"])
        except PermissionError:
            return jsonify(ok=False, error="无权操作此练习"), 403
        url = url_for("session_page", sid=sid, mode="summary")
        return jsonify(ok=True, redirect=url)

    @routes.route("/student/practice/sessions/<int:sid>/abandon",
                 methods=["POST"])
    @role_required("student")
    def abandon(sid):
        """放弃练习（AJAX）。"""
        db = get_db()
        try:
            ps.abandon_session(db, sid, student_id=g.user["id"])
        except PermissionError:
            return jsonify(ok=False, error="无权操作此练习"), 403
        return jsonify(ok=True, redirect=url_for("student_weak_points"))

    @routes.route("/student/practice/sessions/<int:sid>/summary")
    @role_required("student")
    def summary_json(sid):
        """汇总数据 JSON（前端按需获取）。"""
        db = get_db()
        summary = ps.get_summary(db, sid, student_id=g.user["id"])
        if not summary:
            return jsonify(ok=False, error="未找到汇总数据"), 404
        return jsonify(ok=True, summary=summary)
