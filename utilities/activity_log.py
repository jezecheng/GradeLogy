# -*- coding: utf-8 -*-
"""学生操作日志：集中记录页面访问、写操作与数字助手真实调用。

目的：沉淀学生在平台内的真实使用路径，尤其是数字助手的模型/工具调用，
为后续改进 MCP 工具提供依据。日志只追加、不参与业务判断；写入失败时只记
应用日志，绝不影响正常请求。所有文本字段都会截断，避免把大段题目或报告
内容写进日志表。
"""
import json
import logging
import sqlite3
from urllib.parse import urlsplit

from flask import g, has_request_context, request

from db import database_path

_log = logging.getLogger("gradelogy.user")

MAX_TEXT = 500
MAX_JSON = 8000
MAX_QUERY_VALUE = 200

# 端点 → 中文动作名。未列出的端点回退为端点名，便于以后新增页面时仍能留痕。
ACTION_LABELS = {
    "index": "访问首页",
    "login": "登录",
    "logout": "退出登录",
    "change_password": "修改密码",
    "student_home": "访问学生首页",
    "student_lecture": "打开讲次作业",
    "student_lecture_page": "查看/提交讲次作业",
    "student_lecture_mini_graph": "查看作业知识图",
    "student_report": "查看批改报告",
    "student_weak_points": "查看薄弱点",
    "student_weak_points_galaxy": "查看薄弱点星图",
    "student_weak_point_status": "更新薄弱点状态",
    "student_weak_point_remove": "移除薄弱点",
    "student_wrong_questions": "查看错题本",
    "student_question_review": "标记错题复习状态",
    "student_question_correction_add": "提交错题订正",
    "student_question_corrections": "查看错题订正",
    "student_question_mastered": "标记错题已掌握",
    "student_wrong_questions_print": "打印错题本",
    "student_bank": "浏览系统题库",
    "student_bank_paper": "查看系统题库试卷",
    "student_bank_question": "查看系统题库题目",
    "student_bank_selection": "勾选系统题库错题",
    "student_bank_notebook": "查看系统题库错题本",
    "student_bank_review": "标记系统题库错题复习状态",
    "student_bank_feedback": "提交系统题库错题反馈",
    "student_bank_feedbacks": "查看系统题库反馈记录",
    "student_bank_file": "下载系统题库附件",
    "student_school_exams": "浏览校内真题",
    "student_school_paper": "查看校内试卷",
    "student_school_question": "查看校内题目",
    "student_school_selection": "勾选校内错题",
    "student_school_notebook": "查看校内错题本",
    "student_school_review": "标记校内错题复习状态",
    "student_school_feedback": "提交校内题目反馈",
    "student_school_file": "下载校内真题附件",
    "assistant_chat": "数字助手对话",
    "student_assistant_image_solve": "分析题目图片",
    "student_assistant_image_solve_save": "保存图片题解到个人错题本",
}

# 这些端点不记录通用请求行：静态资源/健康检查/会话轮询属于页面内部噪声，
# 数字助手由 record_assistant_call 记录更完整的模型与工具调用明细。
SKIP_ENDPOINTS = {
    "", "static", "healthz", "session_status", "session_activity",
    "favicon", "assistant_chat", "student_assistant_image_solve",
    # 页面内的图片/附件渲染不单独记行，避免一次浏览产生大量噪声；
    # 题库/真题的显式下载仍由 student_bank_file / student_school_file 记录。
    "uploaded_file",
}

# 表单里可安全落库的字段；其余字段（含密码）直接跳过，避免敏感信息泄漏。
SAFE_FORM_KEYS = {
    "status", "review", "verdict", "course", "course_id", "tags", "subject",
    "kind", "part_key", "group", "return_to", "revision", "source", "scope",
    "confirm_replace", "page", "sort", "mode",
}
# 学生自己填写的内容只记录长度，不记录正文。
CONTENT_FORM_KEYS = ("content", "comment", "feedback", "note")


def action_label(endpoint):
    return ACTION_LABELS.get(endpoint) or endpoint or ""


def _clip(value, limit=MAX_TEXT):
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _dump(data):
    try:
        text = json.dumps(data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = "{}"
    return _clip(text, MAX_JSON)


def _safe_url_part(value):
    """只保留站内路径，去掉域名与查询串，避免日志里出现外部地址。"""
    if not value:
        return ""
    try:
        return _clip(urlsplit(str(value)).path or "", 300)
    except ValueError:
        return ""


def record(student_id, action, *, action_label=None, method="", path="",
           status_code=0, success=True, target_type="", target_id=0,
           course_id=0, lecture_id=0, exam_id=0, submission_id=0,
           question_id=0, duration_ms=0, detail=None, ip="", user_agent="",
           referer="", model="", tool_calls=None, round_count=0,
           prompt_tokens=0, completion_tokens=0, total_tokens=0, error=""):
    """写入一条学生操作日志；任何异常都只写应用日志，不向上抛出。"""
    if not student_id:
        return
    try:
        db_path = database_path()
        # 独立连接看不到 in-memory 测试库，直接跳过以免产生无意义的异常日志。
        if not db_path or str(db_path) == ":memory:":
            return
        con = sqlite3.connect(db_path, timeout=10)
        try:
            con.execute("""
                INSERT INTO student_activity_logs(
                  student_id, action, action_label, method, path, status_code,
                  success, target_type, target_id, course_id, lecture_id, exam_id,
                  submission_id, question_id, duration_ms, detail_json, ip,
                  user_agent, referer, model, tool_calls_json, round_count,
                  prompt_tokens, completion_tokens, total_tokens, error)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                _as_int(student_id), action or "", action_label or "",
                method or "", _clip(path, 300), _as_int(status_code),
                1 if success else 0, target_type or "", _as_int(target_id),
                _as_int(course_id), _as_int(lecture_id), _as_int(exam_id),
                _as_int(submission_id), _as_int(question_id), _as_int(duration_ms),
                _dump(detail or {}), _clip(ip, 100), _clip(user_agent, 300),
                _clip(referer, 300), _clip(model, 120), _dump(tool_calls or []),
                _as_int(round_count), _as_int(prompt_tokens),
                _as_int(completion_tokens), _as_int(total_tokens), _clip(error, 500)))
            con.commit()
        finally:
            con.close()
    except Exception:  # 日志失败不能影响业务请求
        _log.exception("学生操作日志写入失败 student=%s action=%s", student_id, action)


def _targets(endpoint, view_args):
    """按端点提取业务对象 ID，返回统一的字段字典。"""
    args = dict(view_args or {})
    if has_request_context():
        # 有的写操作把 ID 放在表单/查询串里（如复习标记），同样纳入日志。
        for key in ("cid", "eid", "hid", "sid", "qid", "pid", "course_id",
                    "course", "lecture_id", "exam_id", "submission_id",
                    "question_id"):
            if key not in args:
                value = request.values.get(key)
                if value not in (None, ""):
                    args[key] = value
    info = {"target_type": "", "target_id": 0,
            "course_id": _as_int(args.get("cid") or args.get("course_id")
                                 or args.get("course")),
            "lecture_id": _as_int(args.get("hid") or args.get("lecture_id")),
            "exam_id": _as_int(args.get("eid") or args.get("exam_id")),
            "submission_id": _as_int(args.get("sid") or args.get("submission_id")),
            "question_id": _as_int(args.get("qid") or args.get("question_id"))}

    def pick(value, target_type):
        if not info["target_type"] and value:
            info.update(target_type=target_type, target_id=_as_int(value))

    if info["submission_id"]:
        pick(info["submission_id"], "submission")
    if info["lecture_id"]:
        pick(info["lecture_id"], "lecture")
    if info["question_id"]:
        target_type = ("bank_question" if endpoint.startswith("student_bank_")
                       else "question")
        pick(info["question_id"], target_type)
    if "pid" in args:
        target_type = ("school_publication" if endpoint.startswith("student_school_")
                       else "bank_paper")
        pick(args.get("pid"), target_type)
    if info["course_id"] and not info["target_type"]:
        pick(info["course_id"], "course")
    return info


def _request_detail():
    """收集请求参数明细；密码等非白名单字段直接跳过，学生正文只记录长度。"""
    detail = {}
    view_args = dict(request.view_args or {})
    if view_args:
        detail["view_args"] = {k: _clip(v, MAX_QUERY_VALUE) for k, v in view_args.items()}
    query = {}
    for key, value in request.args.items():
        if key in ("_csrf", "password", "token", "api_key"):
            continue
        query[key] = _clip(value, MAX_QUERY_VALUE)
    if query:
        detail["query"] = query
    form = {}
    for key in request.form.keys():
        if key == "_csrf":
            continue
        if key in SAFE_FORM_KEYS:
            form[key] = _clip(request.form.get(key), MAX_QUERY_VALUE)
        elif key in CONTENT_FORM_KEYS:
            form[f"{key}_chars"] = len(request.form.get(key) or "")
    if form:
        detail["form"] = form
    files = [{"field": name, "filename": _clip(item.filename, 200)}
             for name, item in request.files.items(multi=True)]
    if files:
        detail["files"] = files
    return detail


def record_student_request(resp, duration_ms=0):
    """在 after_request 中为所有学生请求写一条操作日志。"""
    if not has_request_context():
        return
    try:
        user = getattr(g, "user", None)
        if not user or user["role"] != "student":
            return
        endpoint = request.endpoint or ""
        if endpoint in SKIP_ENDPOINTS:
            return
        # 题库/真题的内页图片和页数探测是页面渲染细节，不逐张记行；
        # 文件本身或整份 PDF 的访问仍会留下记录。
        if (endpoint in ("student_bank_file", "student_school_file")
                and request.method == "GET"
                and ("page" in request.args or request.args.get("meta") == "1")):
            return
        targets = _targets(endpoint, request.view_args)
        status = getattr(resp, "status_code", 0) or 0
        record(
            user["id"], endpoint,
            action_label=action_label(endpoint),
            method=request.method, path=request.path, status_code=status,
            success=status and status < 400,
            duration_ms=round(duration_ms or 0),
            detail=_request_detail(),
            ip=request.remote_addr or "",
            user_agent=request.user_agent.string if request.user_agent else "",
            referer=_safe_url_part(request.referrer),
            **targets)
    except Exception:
        _log.exception("学生请求日志写入失败 path=%s", request.path)


def _sum_usage(usage_events):
    """汇总 llm.chat_completion 的用量事件；跳过 running 中间态。"""
    prompt = completion = total = 0
    rounds = 0
    for event in usage_events or []:
        if not isinstance(event, dict) or event.get("status") == "running":
            continue
        rounds += 1
        prompt += _as_int(event.get("prompt_tokens"))
        completion += _as_int(event.get("completion_tokens"))
        total += _as_int(event.get("total_tokens"))
    return prompt, completion, total, rounds


def _tool_call_details(trace):
    """把助手工具轨迹压缩成可分析的调用记录。"""
    calls = []
    for step in trace or []:
        if not isinstance(step, dict):
            continue
        result = step.get("result")
        result_text = "" if result is None else str(result)
        parsed, is_error = None, False
        try:
            parsed = json.loads(result_text)
            is_error = isinstance(parsed, dict) and bool(parsed.get("error"))
        except (TypeError, ValueError):
            pass
        calls.append({
            "tool": step.get("tool") or "",
            "round": _as_int(step.get("round")),
            "args": _clip(step.get("args") or {}, 400),
            "latency_ms": _as_int(step.get("latency_ms")),
            "result_status": "error" if is_error else "ok",
            "result_chars": len(result_text),
            "result_preview": _clip(result_text, 400),
        })
    return calls


def record_assistant_call(student_id, *, role, question, reply="", trace=None,
                          usage_events=None, duration_ms=0, model="", error="",
                          status_code=200, action="assistant_chat", path="/assistant/chat"):
    """记录一次数字助手的真实调用：模型、工具、参数、结果摘要与 Token。"""
    if role != "student":
        return
    tool_calls = _tool_call_details(trace)
    prompt, completion, total, rounds = _sum_usage(usage_events)
    if not rounds:
        # 部分模型/测试桩不会回传用量事件，用工具轮次兜底，至少保留调用轮数。
        rounds = max([_as_int(step.get("round")) for step in (trace or [])
                      if isinstance(step, dict)] or [0]) + 1
    detail = {"question": _clip(question), "reply_preview": _clip(reply),
              "reply_chars": len(reply or "")}
    if error:
        detail["error"] = _clip(error)
    record(
        student_id, action,
        action_label=action_label(action),
        method="POST", path=path, status_code=status_code,
        success=not error, detail=detail,
        ip=(request.remote_addr if has_request_context() else "") or "",
        user_agent=(request.user_agent.string
                    if has_request_context() and request.user_agent else ""),
        referer=(_safe_url_part(request.referrer)
                 if has_request_context() else ""),
        model=model, tool_calls=tool_calls, round_count=rounds,
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
        duration_ms=round(duration_ms or 0), error=error or "")


def assistant_summary(trace, usage_events):
    """给应用日志用的一行摘要，便于在日志页快速查看真实调用。"""
    prompt, completion, total, rounds = _sum_usage(usage_events)
    tools = ",".join(f"{_clip(step.get('tool'), 40)}"
                     for step in (trace or [])
                     if isinstance(step, dict) and step.get("tool"))
    return (f"rounds={rounds or 1} tools={tools or '-'} "
            f"tokens={prompt}+{completion}={total}")
