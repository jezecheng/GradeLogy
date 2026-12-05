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


def _parts_with_depth(question, depth=0):
    yield question, depth
    for child in question.get("subquestions") or []:
        yield from _parts_with_depth(child, depth + 1)


def _editor_parts(question, form=None):
    result = []
    for index, (part, depth) in enumerate(_parts_with_depth(question["data"])):
        prefix = f"part_{index}_"
        values = dict(part)
        tags_text = "\n".join(part.get("tags") or [])
        keep = {field: part[field] for field in bank.IMAGE_FIELDS}
        if form is not None:
            for field in bank.QUESTION_EDIT_FIELDS:
                if prefix + field in form:
                    values[field] = form[prefix + field]
            tags_text = form.get(prefix + "tags", tags_text)
            for field in bank.IMAGE_FIELDS:
                if form.get(prefix + field + "_present") == "1":
                    keep[field] = form.getlist(prefix + field + "_keep")
        result.append({"prefix": prefix, "depth": depth, "original": part,
                       "fields": values, "tags_text": tags_text, "keep": keep})
    return result


def _question_changes(question):
    parts = list(_parts_with_depth(question["data"]))
    if request.form.get("part_count", type=int) != len(parts):
        raise bank.PackageError("题目结构已变化或表单不完整，请重新打开编辑页面")
    changes, uploads = {}, {}
    for index, (part, _) in enumerate(parts):
        prefix = f"part_{index}_"
        if request.form.get(prefix + "key") != part["key"]:
            raise bank.PackageError("不能修改母题/小问 key，或编辑其他母题的小问")
        values = {}
        for field in bank.QUESTION_EDIT_FIELDS:
            if prefix + field in request.form:
                value = request.form[prefix + field]
                values[field] = [tag.strip() for tag in value.splitlines() if tag.strip()] if field == "tags" else value
        for field in bank.IMAGE_FIELDS:
            present = request.form.get(prefix + field + "_present")
            keep = request.form.getlist(prefix + field + "_keep")
            if present not in (None, "1") or (keep and present != "1"):
                raise bank.PackageError("附图保留表单无效")
            if present == "1":
                values[field] = keep
            files = [file for file in request.files.getlist(prefix + field + "_upload") if file.filename]
            if files:
                uploads.setdefault(part["key"], {})[field] = files
        changes[part["key"]] = values
    return changes, uploads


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
    @role_required("admin", "teacher")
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
    @role_required("admin", "teacher")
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
        return render_template("system_bank_paper.html", paper=paper, questions=questions,
                               can_read_source=bank.can_read_source(g.user, paper))

    @registry.route("/system-bank/papers/<oid:pid>/edit", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_paper_edit(pid):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        fields = {field: request.form.get(field, paper[field]) for field in bank.PAPER_EDIT_FIELDS}
        version = request.form.get("version", "") if request.method == "POST" else paper["content_hash"]
        error, status = "", 200
        if request.method == "POST":
            try:
                bank.edit_paper(get_db(), cfg.get("STORAGE_DIR"), pid, fields,
                                edited_by=g.user["id"], expected_version=version)
            except bank.EditConflict as exc:
                error, status = str(exc), 409
            except bank.PackageError as exc:
                error, status = str(exc), 400
            except LookupError:
                abort(404)
            except (OSError, sqlite3.Error):
                log.exception("系统题库试卷编辑失败 user=%s paper=%s", g.user["id"], pid)
                error, status = "保存失败，本次修改未写入；请稍后重试", 500
            else:
                log.info("系统题库试卷编辑 user=%s paper=%s", g.user["id"], pid)
                flash("试卷信息已保存，分类目录已更新")
                return redirect(url_for("system_bank_paper", pid=pid))
        return render_template("system_bank_paper_edit.html", paper=paper, fields=fields, version=version,
                               error=error, status=status, subjects=bank.SUBJECTS, exam_types=bank.EXAM_TYPES), status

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

    @registry.route("/system-bank/questions/<oid:qid>/edit", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_question_edit(qid):
        question = bank.get_question(get_db(), qid)
        if question is None:
            abort(404)
        paper = bank.get_paper(get_db(), question["paper_id"])
        if paper is None:
            abort(404)
        version = request.form.get("version", "") if request.method == "POST" else paper["content_hash"]
        error, status = "", 200
        if request.method == "POST":
            try:
                changes, uploads = _question_changes(question)
                bank.edit_question(get_db(), cfg.get("STORAGE_DIR"), qid, changes, uploads=uploads,
                                   edited_by=g.user["id"], expected_version=version)
            except bank.EditConflict as exc:
                error, status = str(exc), 409
            except bank.PackageError as exc:
                error, status = str(exc), 400
            except LookupError:
                abort(404)
            except (OSError, sqlite3.Error):
                log.exception("系统题库母题编辑失败 user=%s question=%s", g.user["id"], qid)
                error, status = "保存失败，本次修改未写入；请稍后重试", 500
            else:
                log.info("系统题库母题编辑 user=%s question=%s", g.user["id"], qid)
                flash("母题与小问已保存，标签和难度索引已更新")
                return redirect(url_for("system_bank_question", qid=qid))
        return render_template("system_bank_question_edit.html", paper=paper, question=question, version=version,
                               parts=_editor_parts(question, request.form if request.method == "POST" else None),
                               error=error, status=status, max_upload_mb=cfg.get("MAX_UPLOAD_MB")), status

    @registry.route("/system-bank/papers/<oid:pid>/files/<filename>")
    @role_required("admin", "teacher")
    def system_bank_file(pid, filename):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        if filename == "source.zip":
            # 完整包可能含私有 AI 记录，只给管理员和原导入教师，不随共享编辑开放。
            if not bank.can_read_source(g.user, paper):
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
