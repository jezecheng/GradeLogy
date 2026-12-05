# -*- coding: utf-8 -*-
"""系统题库 HTTP 边界；学生功能尚未开放，课程权限不影响系统共享题库。"""
import json
import logging
import os
import re
import sqlite3

from flask import (Response, abort, flash, g, redirect, render_template, request,
                   send_from_directory, url_for)

import config as cfg
from db import get_db
from utilities import system_bank as bank

log = logging.getLogger("gradelogy.system")


def _filters():
    values = {key: request.args.get(key, "").strip() for key in ("q", "subject", "year", "exam_type")}
    if any("\x00" in value for value in values.values()):
        abort(400, description="搜索或分类条件包含无效字符。")
    if len(values["q"]) > 200 or any(len(values[key]) > 40 for key in ("subject", "exam_type")):
        abort(400, description="搜索或分类条件过长。")
    if values["year"] and (not re.fullmatch(r"\d{4}", values["year"]) or
                           not 1900 <= int(values["year"]) <= 2100):
        abort(400, description="年份须为 1900～2100 的四位数字。")
    return values


def register(registry, deps):
    role_required = deps["role_required"]

    @registry.route("/system-bank")
    @role_required("admin", "teacher")
    def system_bank():
        filters = _filters()
        db = get_db()
        result = bank.list_papers(db, **dict(filters, year=int(filters["year"] or 0)),
                                  page=request.args.get("page", 1, type=int) or 1)
        catalog = bank.tree(db)

        def bank_url(**changes):
            values = dict(filters, **changes)
            return url_for("system_bank", **{key: value for key, value in values.items() if value})

        return render_template(
            "system_bank.html", result=result, catalog=catalog, filters=filters,
            stats=bank.stats(db), bank_url=bank_url,
            years=sorted({year["year"] for subject in catalog for year in subject["years"]}, reverse=True),
            exam_types=sorted({item["name"] for subject in catalog for year in subject["years"] for item in year["types"]}))

    @registry.route("/system-bank/import", methods=["GET", "POST"])
    @role_required("admin")
    def system_bank_import():
        fields = {key: request.form.get(key, "").strip() for key in ("subject", "year", "exam_type")}
        error, status = "", 200
        if request.method == "POST":
            package = request.files.get("package")
            if not package or not package.filename:
                error = "请选择 ZIP 试卷包"
            else:
                try:
                    result = bank.import_package(
                        get_db(), cfg.get("STORAGE_DIR"), package.stream,
                        package_name=package.filename, imported_by=g.user["id"], metadata=fields)
                except bank.PackageError as exc:
                    error = str(exc)
                except (OSError, sqlite3.Error):
                    log.exception("系统题库 ZIP 导入失败 user=%s", g.user["id"])
                    error = "导入失败，本次资料未收录；请检查存储空间或稍后重试"
                else:
                    log.info("系统题库 ZIP 导入 user=%s paper=%s questions=%s duplicate=%s",
                             g.user["id"], result.paper_id, result.question_count, result.duplicate)
                    flash("该试卷已收录，未重复导入或覆盖原有内容" if result.duplicate else
                          f"已导入试卷，建立 {result.question_count} 道母题索引")
                    return redirect(url_for("system_bank_paper", pid=result.paper_id))
            status = 400
        return render_template("system_bank_import.html", fields=fields, error=error,
                               subjects=bank.SUBJECTS, exam_types=bank.EXAM_TYPES,
                               max_upload_mb=cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB"),
                               max_extract_mb=cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB")), status

    @registry.route("/system-bank/template.zip")
    @role_required("admin")
    def system_bank_template():
        return Response(bank.example_package(), mimetype="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="system_bank_example.zip"'})

    @registry.route("/system-bank/papers/<oid:pid>")
    @role_required("admin", "teacher")
    def system_bank_paper(pid):
        db = get_db()
        paper = bank.get_paper(db, pid)
        if paper is None:
            abort(404)
        questions = bank.paper_questions(db, pid, page=request.args.get("page", 1, type=int) or 1)
        return render_template("system_bank_paper.html", paper=paper, questions=questions)

    @registry.route("/system-bank/questions/<oid:qid>")
    @role_required("admin", "teacher")
    def system_bank_question(qid):
        db = get_db()
        question = bank.get_question(db, qid)
        if question is None:
            abort(404)
        return render_template("system_bank_question.html", question=question,
                               paper=bank.get_paper(db, question["paper_id"]),
                               paper_page=(question["ordinal"] - 1) // 20 + 1)

    @registry.route("/system-bank/papers/<oid:pid>/files/<filename>")
    @role_required("admin", "teacher")
    def system_bank_file(pid, filename):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        if filename == "source.zip":
            # 完整包可能含教师私有 AI 历史/载荷；不随题库共享。
            if g.user["role"] != "admin":
                abort(403)
            attachment, download_name = True, paper["package_name"]
        else:
            allowed = {asset["name"] for asset in json.loads(paper["assets_json"])}
            if filename not in allowed:
                abort(404)
            attachment, download_name = False, filename
        response = send_from_directory(
            os.path.join(cfg.get("STORAGE_DIR"), "system_bank", paper["storage_key"]),
            filename, as_attachment=attachment, download_name=download_name, max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        return response
