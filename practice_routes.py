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
import logging

from flask import g, jsonify, render_template, request, abort, url_for

from db import get_db
from utilities import practice_service as ps

log = logging.getLogger("gradelogy.system")

def _get_weak_group(db, student_id, group_key, weak_point_groups):
    """通过显式注入的薄弱点查询读取分组，避免反向导入 app.py。"""
    groups = weak_point_groups(db, student_id)
    return groups.get(group_key)


def register(routes, role_required, *, weak_point_groups, student_ai_teacher,
             start_ai_operation, finish_ai_operation):
    """注册全部练习相关路由。"""

    def chat_json(payload, status=200):
        response = jsonify(payload)
        response.status_code = status
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @routes.route("/student/assistant/practice/options")
    @role_required("student")
    def assistant_practice_options():
        """Return only labels/statistics for this student's selectable weak-point ranges."""
        db = get_db()
        groups = weak_point_groups(db, g.user["id"])
        options = []
        for group in groups.values():
            course_id = group.get("course_id")
            title = str(group.get("title") or "").strip()
            group_key = str(group.get("key") or "")
            if (type(course_id) is not int or course_id <= 0 or not title
                    or not group_key or len(group_key) > 200):
                continue
            tags = group.get("tags") if isinstance(group.get("tags"), list) else []
            options.append({
                "group_key": group_key, "course_id": course_id,
                "course_name": str(group.get("course_name") or "")[:160],
                "subject": str(group.get("subject") or "")[:60],
                "title": title[:200],
                "tags": [tag[:100] for tag in tags[:20]
                         if isinstance(tag, str) and tag.strip()],
                "wrong_count": max(0, int(group.get("wrong_count") or 0)),
                "partial_count": max(0, int(group.get("partial_count") or 0)),
                "total_count": max(0, int(group.get("total_count") or 0)),
            })
        options.sort(key=lambda item: (item["course_name"], item["title"], item["group_key"]))
        return chat_json({"ok": True, "options": options[:40]})

    @routes.route("/student/assistant/practice/start", methods=["POST"])
    @role_required("student")
    def assistant_practice_start():
        """Prepare a server-held practice pack after the student chooses one weak-point range."""
        db = get_db()
        student_id = g.user["id"]
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"course_id", "group_key"}:
            return chat_json({"ok": False, "error": "练习范围参数无效"}, 400)
        course_id, group_key = data.get("course_id"), data.get("group_key")
        if (type(course_id) is not int or course_id <= 0 or not isinstance(group_key, str)
                or not group_key.strip() or len(group_key) > 200):
            return chat_json({"ok": False, "error": "练习范围参数无效"}, 400)
        group = weak_point_groups(db, student_id).get(group_key)
        if not group or int(group.get("course_id") or 0) != course_id:
            return chat_json({"ok": False, "error": "该练习范围不存在或不属于你的课程"}, 404)
        course = db.execute(
            "SELECT c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
            "WHERE c.id=? AND e.student_id=?", (course_id, student_id)).fetchone()
        if not course:
            return chat_json({"ok": False, "error": "课程不存在或你尚未加入该课程"}, 404)
        raw_tags = group.get("tags") if isinstance(group.get("tags"), list) else []
        if not raw_tags:
            raw_tags = [group.get("title")]
        tags = list(dict.fromkeys(str(tag).strip() for tag in raw_tags
                                  if isinstance(tag, str) and str(tag).strip()))[:30]
        if not tags:
            return chat_json({"ok": False, "error": "该范围暂时没有可用于练习的知识点"}, 409)
        try:
            request_id = ps.reserve_request(db, student_id, group_key)
        except PermissionError as exc:
            return chat_json({"ok": False, "error": str(exc)}, 429)
        try:
            prepared = ps.prepare_session(
                db, student_id, course_id, group_key,
                str(group.get("title") or group_key)[:200], tags,
                str(course["subject"] or ""), api_endpoint=None, request_id=request_id,
                chat_mode=True)
            item = ps.get_chat_item(db, prepared["session_id"], student_id=student_id)
            if not item or item.get("done") or not item.get("stem"):
                ps.abandon_session(db, prepared["session_id"], student_id=student_id)
                return chat_json({"ok": False,
                                  "error": "暂时找不到此范围的练习题，请换个范围试试"}, 404)
        except PermissionError as exc:
            ps.release_request(db, student_id, request_id)
            return chat_json({"ok": False, "error": str(exc)}, 429)
        except RuntimeError as exc:
            ps.release_request(db, student_id, request_id)
            return chat_json({"ok": False, "error": str(exc)[:240]}, 409)
        except Exception:
            ps.release_request(db, student_id, request_id)
            log.exception("准备助手对话练习失败 student=%s course=%s", student_id, course_id)
            return chat_json({"ok": False, "error": "准备练习失败，请稍后重试"}, 500)
        return chat_json({"ok": True, "session_id": prepared["session_id"],
                          "item_count": prepared["item_count"], "item": item,
                          "ai_used": False})

    @routes.route("/student/assistant/practice/<int:session_id>/current")
    @role_required("student")
    def assistant_practice_current(session_id):
        db = get_db()
        item = ps.get_chat_item(db, session_id, student_id=g.user["id"])
        if item is None:
            return chat_json({"ok": False, "error": "练习不存在或无权访问"}, 404)
        return chat_json({"ok": True, "item": item})

    @routes.route("/student/assistant/practice/<int:session_id>/answer", methods=["POST"])
    @role_required("student")
    def assistant_practice_answer(session_id):
        db = get_db()
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"item_index", "answer", "self_judge"}:
            return chat_json({"ok": False, "error": "作答格式无效"}, 400)
        item_index, answer, self_judge = (data.get("item_index"), data.get("answer"),
                                          data.get("self_judge"))
        if (type(item_index) is not int or item_index <= 0 or not isinstance(answer, str)
                or len(answer) > 5000 or self_judge not in ("right", "partial", "wrong", "skip")
                or (not answer.strip() and self_judge != "skip")):
            return chat_json({"ok": False, "error": "作答或自评无效"}, 400)
        try:
            result = ps.submit_chat_item(db, session_id, item_index, answer.strip(), self_judge,
                                         student_id=g.user["id"])
        except PermissionError:
            return chat_json({"ok": False, "error": "练习不存在或无权访问"}, 404)
        except ValueError as exc:
            return chat_json({"ok": False, "error": str(exc)}, 409)
        return chat_json({"ok": True, **result})

    @routes.route("/student/assistant/practice/<int:session_id>/end", methods=["POST"])
    @role_required("student")
    def assistant_practice_end(session_id):
        db = get_db()
        try:
            ps.abandon_session(db, session_id, student_id=g.user["id"])
        except PermissionError:
            return chat_json({"ok": False, "error": "练习不存在或无权访问"}, 404)
        return chat_json({"ok": True, "ended": True,
                          "message": "已结束练习；不会自动把未答或自评错误的题目加入错题本。"})

    @routes.route("/student/practice/prepare", methods=["POST"])
    @role_required("student")
    def prepare():
        """准备练习包（AJAX）。"""
        db = get_db()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(ok=False, error="请求体必须是 JSON 对象"), 400
        course_id = data.get("course_id")
        group_key = str(data.get("group") or "").strip()

        if type(course_id) is not int or course_id <= 0 or not group_key or len(group_key) > 200:
            return jsonify(ok=False, error="参数不完整"), 400

        group = _get_weak_group(db, g.user["id"], group_key, weak_point_groups)
        if not group:
            return jsonify(ok=False, error="该薄弱点不存在或已被移除"), 404
        if int(group.get("course_id") or 0) != course_id:
            return jsonify(ok=False, error="该薄弱点不属于所选课程"), 404

        course = db.execute(
            "SELECT c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
            "WHERE c.id=? AND e.student_id=?", (course_id, g.user["id"])
        ).fetchone()
        if not course:
            return jsonify(ok=False, error="课程不存在或你尚未加入该课程"), 404

        tag_list = list(dict.fromkeys(
            str(tag).strip() for tag in (group.get("tags") or [group.get("title", "")])
            if str(tag).strip()))[:30]
        teacher_id, endpoint, config_error = student_ai_teacher(
            db, g.user["id"], course_id)
        api_endpoint, seed_stem, operation, ai_error = None, None, None, config_error
        endpoint_ready = (not config_error and isinstance(endpoint, (tuple, list))
                          and len(endpoint) == 3 and all(str(value or "").strip() for value in endpoint))
        if endpoint_ready and ps.variant_service.supports_subject(course["subject"]):
            seed_stem = ps.find_seed_stem(
                db, g.user["id"], course_id, group_key, tag_list)
            if seed_stem:
                api_endpoint = endpoint
                ai_error = ""
            else:
                ai_error = "未找到本人已发布错题题干，已跳过 AI 变式题"
        elif endpoint_ready and not ps.variant_service.supports_subject(course["subject"]):
            ai_error = "针对性练习的 AI 变式目前仅开放英语；仍可使用题库和校内真题。"

        try:
            request_id = ps.reserve_request(db, g.user["id"], group_key)
        except PermissionError as e:
            return jsonify(ok=False, error=str(e)), 429

        if api_endpoint and seed_stem:
            try:
                operation = start_ai_operation(
                    teacher_id, "student_variants", endpoint[2], course_id=course_id,
                    resource_key=f"practice:{g.user['id']}:{course_id}:{group_key}")
            except Exception as e:
                ps.release_request(db, g.user["id"], request_id)
                log.exception("记录针对性练习 AI 操作失败 student=%s course=%s",
                              g.user["id"], course_id)
                return jsonify(ok=False, error="练习暂时无法启动，请稍后重试"), 503

        try:
            result = ps.prepare_session(
                db, g.user["id"], course_id,
                group_key, group.get("title") or group.get("node_name") or group_key,
                tag_list, course["subject"],
                api_endpoint=api_endpoint,
                seed_stem=seed_stem,
                request_id=request_id,
                usage_hook=operation.get("usage_hook") if operation else None,
            )
        except PermissionError as e:
            ps.release_request(db, g.user["id"], request_id)
            if operation:
                finish_ai_operation(operation, "failed", str(e))
            return jsonify(ok=False, error=str(e)), 429
        except RuntimeError as e:
            ps.release_request(db, g.user["id"], request_id)
            if operation:
                finish_ai_operation(operation, "failed", str(e))
            return jsonify(ok=False, error=str(e)), 503
        except Exception as e:
            ps.release_request(db, g.user["id"], request_id)
            if operation:
                finish_ai_operation(operation, "failed", str(e))
            log.exception("准备针对性练习失败 student=%s course=%s group=%s",
                          g.user["id"], course_id, group_key)
            return jsonify(ok=False, error="准备练习失败，请稍后重试"), 500

        ai_error = result.get("variant_error") or ai_error
        if operation:
            if result.get("has_ai"):
                finish_ai_operation(operation, "success", result={
                    "variant_count": result["sources"].get(ps.SOURCE_VARIANT, 0)})
            else:
                finish_ai_operation(operation, "failed", ai_error or "未生成 AI 变式题")
        result["ai_operation_id"] = operation.get("id") if operation else None
        result["ai_error"] = ai_error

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
