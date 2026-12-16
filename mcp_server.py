# -*- coding: utf-8 -*-
"""GradeLogy MCP 服务器（stdio）：把课程和系统题库数据以工具的形式提供给 AI 客户端。

用法：在 MCP 客户端（Trae / Claude Desktop / Cursor）里配置

    {
      "mcpServers": {
        "gradelogy": {
          "command": "/path/to/.venv/bin/python",
          "args": ["/path/to/mcp_server.py"],
          "env": { "GRADELOGY_USER": "teacher1" }
        }
      }
    }

对老师、管理员和学生账号开放：启动时校验 users.role，允许 teacher / admin / student，
否则直接退出。学生身份只暴露 my_* 系列本人数据工具，不包含教师工具与题库核对写操作。
一个进程固定使用 GRADELOGY_USER（兼容旧变量 GRADELOGY_TEACHER），不提供 MCP 用户级
登录或身份映射。老师工具课程范围由 TEMPORARY_GLOBAL_TEACHER_ACCESS 控制（默认开启
全局课程访问；设为 0 后按课程成员关系过滤）。系统题库工具（bank_*）为只读查询，
便于外部 AI 校验试卷与试题并形成报告。考试包草稿工具（list_exam_drafts /
get_exam_draft / update_exam_draft）允许外部 AI 读取草稿箱里的整卷，生成完成后按题目
key 写回答案、讲解、难度、标签与附图（base64）；其余工具不提供写操作。
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from utilities import assistant

SERVER_INFO = {"name": "gradelogy", "version": "0.3.0"}
PROTOCOL_VERSION = "2024-11-05"


def _identity():
    username = (os.environ.get("GRADELOGY_USER")
                or os.environ.get("GRADELOGY_TEACHER") or "").strip()
    if not username:
        sys.stderr.write("缺少环境变量 GRADELOGY_USER（老师、管理员或学生登录名），"
                         "例如 GRADELOGY_USER=teacher1\n")
        sys.exit(1)
    if not os.path.exists(config.DB_PATH):
        sys.stderr.write(f"数据库不存在：{config.DB_PATH}\n")
        sys.exit(1)
    con = sqlite3.connect(config.DB_PATH)
    try:
        row = con.execute("SELECT id, role FROM users WHERE username=?", (username,)).fetchone()
    finally:
        con.close()
    if not row:
        sys.stderr.write(f"账号不存在：{username}\n")
        sys.exit(1)
    if row[1] not in ("teacher", "admin", "student"):
        sys.stderr.write(f"该 MCP 服务器只对老师、管理员和学生开放，{username} 的角色是 {row[1]}\n")
        sys.exit(1)
    return row[0], row[1]


def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle(req, user_id, role):
    method = req.get("method", "")
    rid = req.get("id")

    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"tools": assistant.tools_for_role(role, surface="mcp")}}
    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        text = assistant.call_tool(name, args, user_id, role=role, surface="mcp")
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": text}],
            "isError": False}}
    if method.startswith("notifications/"):
        return None
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": f"未实现的方法：{method}"}}


def main():
    user_id, role = _identity()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _send({"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "JSON 解析失败"}})
            continue
        try:
            resp = _handle(req, user_id, role)
        except Exception as e:  # 单次失败不应让整个服务退出
            resp = {"jsonrpc": "2.0", "id": req.get("id"),
                    "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
        if resp:
            _send(resp)


if __name__ == "__main__":
    main()
