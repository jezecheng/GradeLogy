# -*- coding: utf-8 -*-
"""系统题库 HTTP 边界；学生功能尚未开放，课程权限不影响系统共享题库。"""
import json
import logging
import os
import re
import sqlite3
import tempfile

from flask import (Response, abort, flash, g, redirect, render_template, request,
                   jsonify, send_file, send_from_directory, url_for)

import config as cfg
from db import get_db
from utilities import ai_marks
from utilities import system_bank as bank
from utilities import system_bank_duplicates as duplicates
from utilities import system_bank_workflow as workflow
from utilities.pdfgrade import MAX_FILE_MB, MAX_PAGES, pdf_page_count, render_page_jpeg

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
        tags_text = "\n".join(bank.tag_names(part.get("tags")))
        keep = {field: part[field] for field in bank.IMAGE_FIELDS}
        if form is not None:
            for field in bank.QUESTION_EDIT_FIELDS:
                if field == "needs_image":
                    continue
                if prefix + field in form:
                    values[field] = form[prefix + field]
            if form.get(prefix + "needs_image_present") == "1":
                values["needs_image"] = form.get(prefix + "needs_image") == "1"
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
            if field == "needs_image":
                continue
            if prefix + field in request.form:
                value = request.form[prefix + field]
                values[field] = [tag.strip() for tag in value.splitlines() if tag.strip()] if field == "tags" else value
        if prefix + "needs_image_present" in request.form:
            if request.form[prefix + "needs_image_present"] != "1" or request.form.get(prefix + "needs_image") not in (None, "1"):
                raise bank.PackageError("配图需求表单无效")
            values["needs_image"] = request.form.get(prefix + "needs_image") == "1"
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

    def ai_endpoint():
        block = deps["offpeak"](g.user["id"])
        if block:
            raise bank.PackageError(block)
        url, key, model, error = deps["ai_endpoint"](g.user["id"])
        if error:
            raise bank.PackageError(error + "；本步骤需要可用的图片模型 AI 配置")
        return url, key, model

    def submit(reservation, endpoint):
        phase = reservation["phase"]
        if phase == "parse":
            runner_fn = workflow.run_parse
            task_name = "bank_deconstruct"
        elif phase == "tagify":
            runner_fn = workflow.run_tagify
            task_name = "bank_tagify"
        elif phase == "complement":
            runner_fn = workflow.run_complement
            task_name = "bank_complement"
        else:
            runner_fn = workflow.run_generate
            task_name = "bank_generate"
        def runner(database, operation):
            runner_fn(database, operation, reservation, endpoint, deps["finish_operation"], deps["progress"])
        try:
            operation, error = deps["submit_task"](
                g.user["id"], task_name,
                model=endpoint[2], runner=runner, resource_key=f"system_bank:{reservation['paper_id']}",
                dedup_key=f"system_bank|{reservation['paper_id']}")
        except Exception:
            log.exception("题库任务入队失败")
            operation, error = None, "任务入队失败，请稍后重试"
        if error or not operation:
            workflow.fail(get_db(), reservation, error or "任务入队失败", enqueue_failure=True)
            raise bank.PackageError(error or "任务入队失败")
        workflow.link_operation(get_db(), reservation, operation)
        return operation

    def render_paper(pid, page=None, status=200, **extra):
        """整卷预览与页内编辑共用：每题附带表单 parts，保存后回跳同一页。"""
        db = get_db()
        paper = bank.get_paper(db, pid)
        if paper is None:
            abort(404)
        if page is None:
            page = request.args.get("page", 1, type=int) or 1
        questions = bank.paper_questions(db, pid, page=page)
        for row in questions["rows"]:
            row["edit_parts"] = _editor_parts(row)
        pipeline = workflow.status_data(db, paper)
        context = dict(
            paper=paper, questions=questions, pipeline=pipeline, can_edit=not pipeline["active"],
            selection_items=db.execute("SELECT id,question_no,stem FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal", (pid,)).fetchall(),
            return_page=questions["page"], max_upload_mb=cfg.get("MAX_UPLOAD_MB"),
            ai_vendors=ai_marks.AI_VENDORS)
        context.update(extra)
        return render_template("system_bank_paper.html", **context), status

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
                    result = bank.import_zip_package(
                        get_db(), cfg.get("STORAGE_DIR"), package.stream,
                        package_name=package.filename, imported_by=g.user["id"], metadata=fields,
                        override_batch_metadata=request.form.get("override_batch_metadata") == "1")
                except bank.PackageError as exc:
                    error = str(exc)
                except (OSError, sqlite3.Error):
                    log.exception("系统题库 ZIP 导入失败 user=%s", g.user["id"])
                    error = "导入失败，本次资料未收录；请检查存储空间或稍后重试"
                else:
                    if result.mode == "batch":
                        log.info("系统题库集合导入 user=%s total=%s imported=%s duplicates=%s failed=%s",
                                 g.user["id"], result.total, result.imported, result.duplicates, result.failed)
                        return render_template("system_bank_import_result.html", result=result)
                    item = result.items[0]
                    log.info("系统题库 ZIP 导入 user=%s paper=%s questions=%s duplicate=%s",
                             g.user["id"], item.paper_id, item.question_count, item.status == "duplicate")
                    flash("该试卷已收录，未重复导入或覆盖原有内容" if item.status == "duplicate" else
                          f"已导入试卷，建立 {item.question_count} 道母题索引")
                    return redirect(url_for("system_bank_paper", pid=item.paper_id))
            status = 400
        return render_template("system_bank_import.html", fields=fields, error=error,
                               subjects=bank.SUBJECTS, exam_types=bank.EXAM_TYPES,
                                max_upload_mb=cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB"),
                                max_batch_papers=cfg.get("SYSTEM_BANK_MAX_BATCH_PAPERS"),
                               max_extract_mb=cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB")), status

    @registry.route("/system-bank/template.zip")
    @role_required("admin", "teacher")
    def system_bank_template():
        return Response(bank.example_package(), mimetype="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="system_bank_example.zip"'})

    @registry.route("/system-bank/batch-template.zip")
    @role_required("admin", "teacher")
    def system_bank_batch_template():
        return Response(bank.example_batch_package(), mimetype="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="system_bank_batch_example.zip"'})

    @registry.route("/system-bank/import/pdf", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_pdf_import():
        fields = {field: request.form.get(field, "100" if field == "full_score" else "") for field in bank.PAPER_EDIT_FIELDS}
        error, status = "", 200
        if request.method == "POST":
            file = request.files.get("exam_pdf")
            try:
                if not file or not file.filename:
                    raise bank.PackageError("请选择一份试卷 PDF")
                endpoint = ai_endpoint()
                result = workflow.create_pdf(get_db(), cfg.get("STORAGE_DIR"), file, fields, g.user["id"])
                if result.duplicate:
                    flash("该 PDF 已存在，未重复入队或覆盖编辑；如解构失败，可在试卷页手动重试")
                else:
                    reservation = workflow.reserve(get_db(), result.paper_id, g.user["id"], "parse")
                    submit(reservation, endpoint)
                    flash("PDF 已上传并进入解构队列；解构后停在人工核对，不自动配图、不自动生成答案")
                return redirect(url_for("system_bank_paper", pid=result.paper_id))
            except (bank.PackageError, bank.EditConflict) as exc:
                error, status = str(exc), 400
            except (OSError, sqlite3.Error):
                log.exception("单试卷题库导入失败 user=%s", g.user["id"])
                error, status = "单试卷导入失败，请检查 PDF 或存储空间后重试", 500
        return render_template("system_bank_pdf_import.html", fields=fields, error=error, subjects=bank.SUBJECTS,
                               exam_types=bank.EXAM_TYPES, max_upload_mb=min(MAX_FILE_MB, cfg.get("MAX_UPLOAD_MB")), max_pages=MAX_PAGES), status

    @registry.route("/system-bank/papers/<oid:pid>/parse", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_parse_retry(pid):
        try:
            paper = bank.get_paper(get_db(), pid)
            if paper is None:
                abort(404)
            bank._check_edit_version(paper, request.form.get("version", ""))
            endpoint = ai_endpoint()
            reservation = workflow.reserve(get_db(), pid, g.user["id"], "parse")
            submit(reservation, endpoint)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except bank.PackageError as exc:
            abort(400, description=str(exc))
        flash("已手动重试解构；完成后仍停在核对步骤")
        return redirect(url_for("system_bank_paper", pid=pid))

    @registry.route("/system-bank/papers/<oid:pid>/generate", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_generate(pid):
        try:
            if request.form.get("review_confirmed") != "1":
                raise bank.PackageError("请先核对解构结果，并勾选人工确认；未确认不会调用 AI")
            selected = workflow._selected_ids(request.form.getlist("mother_id"))
            endpoint = ai_endpoint()
            reservation = workflow.reserve(get_db(), pid, g.user["id"], "generate", selected=selected,
                                           version=request.form.get("version", ""), confirmed=True)
            submit(reservation, endpoint)
        except LookupError:
            abort(404)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except (bank.PackageError, ValueError) as exc:
            abort(400, description=str(exc))
        flash(f"已手动提交 {len(selected)} 道母题，按整道母题（含全部小问）生成资料；未选题目不调用 AI")
        return redirect(url_for("system_bank_paper", pid=pid))

    @registry.route("/system-bank/papers/<oid:pid>/tagify", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_tagify(pid):
        """为试卷中已有答案+解析的母题批量补全知识点 tags / method_tags。

        - 使用教师配置的默认 AI 模型
        - 不触碰 answer/solution/difficulty 等已有人工或 AI 字段
        - 小问级 tags 直接写入 question_json.parts[i].tags，独立表同步刷新
        - 模型名记录在 parts[i].tagified_by 和母题 .tagified_by
        """
        try:
            selected = workflow._selected_ids(request.form.getlist("mother_id"))
            endpoint = ai_endpoint()
            reservation = workflow.reserve(get_db(), pid, g.user["id"], "tagify", selected=selected or None)
            submit(reservation, endpoint)
        except LookupError:
            abort(404)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except (bank.PackageError, ValueError) as exc:
            abort(400, description=str(exc))
        flash(f"已提交知识点标签补全任务（{endpoint[2]}）；试卷进入处理队列后可在状态面板查看进度")
        return redirect(url_for("system_bank_paper", pid=pid))

    @registry.route("/system-bank/papers/<oid:pid>/complement", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_complement(pid):
        """勾选母题/小问 → 批量补齐缺失内容，并补全知识点/方法论标签。

        - 默认不覆盖已有 answer/solution/difficulty/tags 等字段，只填空
        - 没有答案时会生成答案
        - 勾选小问只处理该小问；勾选母题处理整道母题
        - LLM 调用计入 ai_operations 用量统计
        """
        try:
            payload = request.get_json(silent=True) or {}
            values = payload.get("selected") if isinstance(payload, dict) and payload.get("selected") is not None else None
            if values is None:
                values = request.form.getlist("selected") or request.form.getlist("item")
            selected = [value for value in values if str(value).strip()]
            endpoint = ai_endpoint()
            reservation = workflow.reserve(get_db(), pid, g.user["id"], "complement", selected=selected)
            submit(reservation, endpoint)
        except LookupError:
            abort(404)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except (bank.PackageError, ValueError) as exc:
            abort(400, description=str(exc))
        flash(f"已提交补齐任务（{endpoint[2]}）：仅填充空白字段，已有答案等内容保持不变；缺少的标签会一并生成")
        return redirect(url_for("system_bank_paper", pid=pid))

    @registry.route("/system-bank/tagify/batch", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_tagify_batch():
        """批量对系统题库全部试卷执行 tagify（每张独立排队，失败不影响下一张）。

        仅选 workflow_status 非 BUSY、且至少有一道母题带 answer+solution 的试卷。
        逐张调用 reserve(tagify) + submit，资源上每张独立 dedup_key，避免互锁。
        """
        db = get_db()
        busy = workflow.BUSY
        candidates = db.execute(f"""
            SELECT id, title
            FROM system_bank_papers
            WHERE workflow_status NOT IN ({','.join('?' * len(busy))})
            ORDER BY id""", tuple(sorted(busy))).fetchall()
        queued = 0
        skipped = 0
        errors = []
        endpoint = ai_endpoint()
        for pid, title in candidates:
            try:
                reservation = workflow.reserve(db, pid, g.user["id"], "tagify", selected=None)
                submit(reservation, endpoint)
                queued += 1
            except (bank.EditConflict, bank.PackageError, ValueError) as exc:
                skipped += 1
                errors.append(f"#{pid} {title[:20]}: {exc}")
        flash(f"tagify 批量入队：{queued} 张试卷成功排队，{skipped} 张因状态冲突跳过" +
              (f"（失败 {len(errors)}: {'; '.join(errors[:3])}）" if errors else ""))
        return redirect(url_for("system_bank"))

    @registry.route("/system-bank/duplicates")
    @role_required("admin")
    def system_bank_duplicates():
        """只读核对入口：可直接查看候选，不运行完整性写回。"""
        result = duplicates.find_duplicate_papers(get_db())
        return render_template("system_bank_scan_result.html", summary=None, duplicate_report=result,
                               target_label="只读查重（未运行完整性写回）", target_pid=None)

    @registry.route("/system-bank/completeness/scan", methods=["POST"])
    @role_required("admin")
    def system_bank_completeness_scan():
        """管理员触发：扫描系统题库所有试卷的完整性（答案/解析/知识点标签/方法论标签/难度）。

        - 纯计算任务，不走 LLM、不进 workflow 状态机、不触发 _persist 校验
        - 直接 UPDATE question_json，给每个母题和叶子小问写 completeness_issues + is_complete
        - 请求参数可选 pid：不传=全量；传=只扫指定试卷
        """
        db = get_db()
        pid_raw = request.form.get("pid") or request.args.get("pid")
        if pid_raw:
            if not re.fullmatch(r"[1-9][0-9]{0,18}", pid_raw) or int(pid_raw) > 2 ** 63 - 1:
                abort(400, description="试卷编号无效")
            paper_ids = [int(pid_raw)]
            title = db.execute("SELECT title FROM system_bank_papers WHERE id=?", (paper_ids[0],)).fetchone()
            if not title:
                abort(404, description="试卷不存在")
            target_label = f"试卷 #{paper_ids[0]} {title[0]}"
        else:
            paper_ids = [r[0] for r in db.execute("SELECT id FROM system_bank_papers ORDER BY id").fetchall()]
            target_label = f"全部 {len(paper_ids)} 张试卷"
        summary = workflow.run_completeness_scan(db, paper_ids)
        cn = summary.get("by_issue_cn", {})
        issue_str = "、".join(f"{label} {cnt} 处" for label, cnt in sorted(cn.items(), key=lambda x: -x[1])) or "无"
        flash(f"完整性扫描完成（{target_label}）："
              f"{summary['papers_incomplete']}/{summary['papers']} 张试卷有缺失，"
              f"{summary['mothers_incomplete']}/{summary['mothers_total']} 道母题不完整，"
              f"{summary['parts_incomplete']}/{summary['parts_total']} 个小问有缺失。"
              f"缺失项分布：{issue_str}")
        return render_template("system_bank_scan_result.html", summary=summary,
                               duplicate_report=summary["duplicates"], target_label=target_label,
                               target_pid=paper_ids[0] if pid_raw else None)

    @registry.route("/system-bank/papers/<oid:pid>/workflow.json")
    @role_required("admin", "teacher")
    def system_bank_workflow_status(pid):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        response = jsonify(workflow.status_data(get_db(), paper))
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @registry.route("/system-bank/papers/<oid:pid>/structure", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_structure_edit(pid):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        if paper["source_type"] != "pdf" or paper["generation_started"] or not paper["question_count"] or paper["workflow_status"] in workflow.BUSY:
            abort(409, description="仅在解构完成、首次生成之前的停留点编辑题目结构")
        text = request.form.get("structure_json") if request.method == "POST" else json.dumps(workflow.structure_data(get_db(), paper), ensure_ascii=False, indent=2)
        version = request.form.get("version", "") if request.method == "POST" else paper["content_hash"]
        error, status = "", 200
        if request.method == "POST":
            try:
                if request.form.get("structure_confirmed") != "1":
                    raise bank.PackageError("请确认本次结构调整可能新增或移除未生成的母题/小问")
                if len(text or "") > bank.MAX_MANIFEST_BYTES:
                    raise bank.PackageError("结构 JSON 过大")
                raw = json.loads(text or "", object_pairs_hook=bank._unique_json_pairs,
                                 parse_constant=bank._invalid_json_constant, parse_float=bank._json_float)
                workflow.save_structure(get_db(), pid, raw, g.user["id"], version)
            except bank.EditConflict as exc:
                error, status = str(exc), 409
            except (ValueError, RecursionError) as exc:
                error, status = str(exc) or "结构 JSON 无效", 400
            else:
                flash("解构结构已保存；保留同 key 母题索引，后续生成仍需手动选择")
                return redirect(url_for("system_bank_paper", pid=pid))
        return render_template("system_bank_structure_edit.html", paper=paper, text=text, version=version, error=error), status

    @registry.route("/system-bank/questions/<oid:qid>/adopt", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_adopt(qid):
        try:
            workflow.adopt_suggestions(get_db(), qid, g.user["id"], request.form.get("version", ""))
        except LookupError:
            abort(404)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except (bank.PackageError, ValueError) as exc:
            abort(400, description=str(exc))
        flash("已人工采用该母题的 AI 建议；AI 原信心保留，不提高为 100%")
        return redirect(url_for("system_bank_question", qid=qid))

    @registry.route("/system-bank/papers/<oid:pid>/material.zip")
    @role_required("admin", "teacher")
    def system_bank_material_export(pid):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        bundle = tempfile.TemporaryFile(dir=cfg.get("EXPORT_DIR"))
        try:
            workflow.export_material(get_db(), paper, cfg.get("STORAGE_DIR"), bundle)
        except (bank.PackageError, bank.EditConflict) as exc:
            bundle.close()
            abort(409, description=str(exc))
        except BaseException:
            bundle.close()
            raise
        name = re.sub(r"[\x00-\x1f/\\]", "_", paper["title"]) + "_当前题库资料.zip"
        response = send_file(bundle, mimetype="application/zip", as_attachment=True, download_name=name, max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        response.call_on_close(bundle.close)
        return response

    @registry.route("/system-bank/papers/<oid:pid>/delete", methods=["POST"])
    @role_required("admin")
    def system_bank_paper_delete(pid):
        try:
            cleaned = bank.delete_paper(get_db(), cfg.get("STORAGE_DIR"), pid,
                                        deleted_by=g.user["id"],
                                        confirmed_title=request.form.get("confirm_title", ""))
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except bank.PackageError as exc:
            abort(400, description=str(exc))
        except LookupError:
            abort(404)
        except (OSError, sqlite3.Error):
            log.exception("系统题库整卷删除失败 user=%s paper=%s", g.user["id"], pid)
            abort(500, description="删除失败，试卷记录与附件已尽可能保持原状；请联系管理员检查日志。")
        log.info("系统题库整卷删除 user=%s paper=%s", g.user["id"], pid)
        if cleaned:
            flash("整卷及其题目、学生题库收录和附件已删除")
        else:
            flash("试卷记录已删除，但隔离附件清理失败；请管理员检查服务日志")
        return redirect(url_for("system_bank"))

    @registry.route("/system-bank/papers/<oid:pid>")
    @role_required("admin", "teacher")
    def system_bank_paper(pid):
        return render_paper(pid)

    @registry.route("/system-bank/papers/<oid:pid>/ai-marks", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_paper_ai_marks(pid):
        """整卷手动附加/移除 AI 校验标记；一个模型对应一个标记。"""
        db = get_db()
        page = request.form.get("page", type=int) or 1
        try:
            db.execute("BEGIN IMMEDIATE")
            bank._require_editor(db, g.user["id"])
            paper = bank.get_paper(db, pid)
            if paper is None:
                abort(404)
            if request.form.get("version"):
                bank._check_edit_version(paper, request.form["version"])
            if paper["workflow_status"] in workflow.BUSY:
                raise bank.EditConflict("试卷正在处理，请等待任务结束后标记")
            if request.form.get("action") == "remove":
                marks, changed = ai_marks.remove(paper["own_ai_marks"], vendor=request.form.get("vendor", ""),
                                                  model=request.form.get("model", ""))
                message = "已移除整卷直接标记；子题仍有的同模型标记继续向上汇总" if changed else "整卷没有该直接标记；来自子题的标记请在子题维护"
            else:
                vendor, model = ai_marks.split_selection(request.form.get("mark", ""))
                if not ai_marks.is_catalog_model(vendor, model):
                    raise bank.PackageError("请从下拉菜单选择受支持的 AI 厂商与模型")
                marks, changed = ai_marks.add(paper["own_ai_marks"], vendor=vendor, model=model, by=g.user["username"])
                message = "已添加 AI 校验标记" if changed else "该模型已标记过这份试卷"
            if changed:
                version = bank.metadata_content_hash(db, dict(paper, own_ai_marks=marks))
                db.execute("UPDATE system_bank_papers SET ai_marks=?,content_hash=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                           (ai_marks.dump(marks), version, pid))
            db.commit()
        except bank.EditConflict as exc:
            db.rollback()
            abort(409, description=str(exc))
        except bank.PackageError as exc:
            db.rollback()
            abort(400, description=str(exc))
        except BaseException:
            db.rollback()
            raise
        flash(message)
        return redirect(url_for("system_bank_paper", pid=pid, page=page))

    def selected_ai_marks(pid, qid=None):
        payload = request.get_json(silent=True) if request.is_json else request.form
        if payload is None or not isinstance(payload, dict) and request.is_json:
            abort(400, description="标记请求必须是对象")
        selected = payload.get("selected", []) if request.is_json else payload.getlist("selected")
        vendor, model = ai_marks.split_selection(payload.get("mark", ""))
        try:
            result = bank.add_selected_ai_marks(get_db(), pid, selected, vendor=vendor, model=model,
                                                edited_by=g.user["id"], expected_version=payload.get("version", ""),
                                                question_id=qid)
        except LookupError:
            abort(404)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        except bank.PackageError as exc:
            abort(400, description=str(exc))
        log.info("题库批量 AI 标记 user=%s paper=%s model=%s changed=%s", g.user["id"], pid, model, result["added_parts"])
        if request.is_json:
            return jsonify(ok=True, **result)
        flash(f"已为选中范围添加 {model} 标记：{result['added_parts']} 个题目位置新增，重复标记未再次添加；父题与试卷自动去重汇总。不调用 AI。")
        if qid is not None:
            return redirect(url_for("system_bank_question", qid=qid))
        return redirect(url_for("system_bank_paper", pid=pid, page=request.form.get("page", 1, type=int) or 1))

    @registry.route("/system-bank/papers/<oid:pid>/questions/ai-marks", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_selected_ai_marks(pid):
        return selected_ai_marks(pid)

    @registry.route("/system-bank/questions/<oid:qid>/ai-marks", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_question_ai_marks(qid):
        question = bank.get_question(get_db(), qid)
        if question is None:
            abort(404)
        return selected_ai_marks(question["paper_id"], qid)

    @registry.route("/system-bank/papers/<oid:pid>/questions/delete", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_questions_delete(pid):
        """批量删除勾选的母题或小问；勾选母题即连同其全部小问一起删除。"""
        if request.is_json:
            payload = request.get_json(silent=True) or {}
            if not isinstance(payload, dict):
                abort(400, description="删除请求必须是对象")
            selected = payload.get("selected", [])
            version = payload.get("version", "")
        else:
            selected = request.form.getlist("selected")
            version = request.form.get("version", "")
        try:
            result = bank.delete_questions(get_db(), pid, selected,
                                           deleted_by=g.user["id"], expected_version=version)
        except LookupError:
            if request.is_json:
                return jsonify({"error": "试卷不存在"}), 404
            abort(404)
        except bank.EditConflict as exc:
            if request.is_json:
                return jsonify({"error": str(exc)}), 409
            abort(409, description=str(exc))
        except bank.PackageError as exc:
            if request.is_json:
                return jsonify({"error": str(exc)}), 400
            abort(400, description=str(exc))
        log.info("题库批量删除 user=%s paper=%s mothers=%s parts=%s",
                 g.user["id"], pid, result["deleted_mothers"], result["deleted_parts"])
        if request.is_json:
            return jsonify(ok=True, **result)
        flash(f"已删除 {result['deleted_mothers']} 道母题、{result['deleted_parts']} 个小问；"
              f"其余题目与学生个人收录保持可用。")
        return redirect(url_for("system_bank_paper", pid=pid,
                                page=request.form.get("page", 1, type=int) or 1))

    @registry.route("/system-bank/papers/<oid:pid>/edit", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_paper_edit(pid):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        try:
            bank.ensure_editable(paper)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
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
        paper = bank.get_paper(db, question["paper_id"])
        return render_template("system_bank_question.html", question=question,
                               paper=paper, can_edit=paper["workflow_status"] not in workflow.BUSY,
                               ai_vendors=ai_marks.AI_VENDORS,
                               paper_page=(question["ordinal"] - 1) // 20 + 1,
                               related=bank.related_questions(db, question))

    @registry.route("/system-bank/questions/<oid:qid>/edit", methods=["GET", "POST"])
    @role_required("admin", "teacher")
    def system_bank_question_edit(qid):
        question = bank.get_question(get_db(), qid)
        if question is None:
            abort(404)
        paper = bank.get_paper(get_db(), question["paper_id"])
        if paper is None:
            abort(404)
        try:
            bank.ensure_editable(paper)
        except bank.EditConflict as exc:
            abort(409, description=str(exc))
        version = request.form.get("version", "") if request.method == "POST" else paper["content_hash"]
        return_to = request.form.get("return_to", "")
        return_page = request.form.get("return_page", type=int) or (question["ordinal"] - 1) // 20 + 1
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
                if return_to == "paper":
                    return redirect(url_for("system_bank_paper", pid=paper["id"], page=return_page))
                return redirect(url_for("system_bank_question", qid=qid))
        parts = _editor_parts(question, request.form if request.method == "POST" else None)
        if request.method == "POST" and return_to == "paper":
            return render_paper(paper["id"], page=return_page, status=status, open_editor=question["id"],
                                edit_error=error, edit_error_parts=parts, edit_status=status)
        return render_template("system_bank_question_edit.html", paper=paper, question=question, version=version,
                               parts=parts, error=error, status=status, max_upload_mb=cfg.get("MAX_UPLOAD_MB"),
                               return_to=return_to, return_page=return_page), status

    @registry.route("/system-bank/questions/<oid:qid>/images/upload", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_question_image_upload(qid):
        """整卷页行内附图：截图/粘贴/上传后立即写入题库，返回稳定附件地址与新版本号。"""
        db = get_db()
        question = bank.get_question(db, qid)
        if question is None:
            abort(404)
        paper = bank.get_paper(db, question["paper_id"])
        if paper is None:
            abort(404)
        part_key = request.form.get("question_key", "").strip()
        field = request.form.get("field", "").strip()
        if not part_key or field not in ("stem_image", "answer_image"):
            return jsonify({"error": "参数错误"}), 400
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify({"error": "未选择图片"}), 400
        version = request.form.get("version", "")
        try:
            bank.edit_question(db, cfg.get("STORAGE_DIR"), qid, {part_key: {}},
                               uploads={part_key: {field + "s": [file]}},
                               edited_by=g.user["id"], expected_version=version)
        except bank.EditConflict as exc:
            return jsonify({"error": str(exc), "conflict": True}), 409
        except bank.PackageError as exc:
            return jsonify({"error": str(exc)}), 400
        except LookupError:
            abort(404)
        except (OSError, sqlite3.Error):
            log.exception("系统题库附图上传失败 user=%s question=%s", g.user["id"], qid)
            return jsonify({"error": "图片保存失败，请稍后重试"}), 500
        updated = bank.get_question(db, qid)
        paper = bank.get_paper(db, paper["id"])
        part = next((item for item in bank.walk_parts(updated["data"]) if item.get("key") == part_key), None)
        images = (part or {}).get(field + "s") or []
        if not images:
            return jsonify({"error": "图片未写入题库，请重试"}), 500
        name = images[-1]
        log.info("系统题库附图上传 user=%s question=%s part=%s field=%s", g.user["id"], qid, part_key, field)
        return jsonify({"ok": True, "name": name, "version": paper["content_hash"],
                        "url": url_for("system_bank_file", pid=paper["id"], filename=name)})

    @registry.route("/system-bank/questions/<oid:qid>/images/delete", methods=["POST"])
    @role_required("admin", "teacher")
    def system_bank_question_image_delete(qid):
        """删除整卷页行内的一张附图；保留同一字段的其余图片。"""
        db = get_db()
        question = bank.get_question(db, qid)
        if question is None:
            abort(404)
        paper = bank.get_paper(db, question["paper_id"])
        if paper is None:
            abort(404)
        data = request.get_json(silent=True) or {}
        part_key = str(data.get("question_key") or "").strip()
        field = str(data.get("field") or "").strip()
        path = str(data.get("path") or "").strip()
        version = str(data.get("version") or "").strip()
        if not part_key or field not in ("stem_image", "answer_image"):
            return jsonify({"error": "参数错误"}), 400
        part = next((item for item in bank.walk_parts(question["data"]) if item.get("key") == part_key), None)
        if part is None:
            return jsonify({"error": "未找到题目"}), 404
        images = part.get(field + "s") or []
        if path not in images:
            return jsonify({"error": "图片不存在或已被删除"}), 404
        remaining = [name for name in images if name != path]
        try:
            bank.edit_question(db, cfg.get("STORAGE_DIR"), qid, {part_key: {field + "s": remaining}},
                               edited_by=g.user["id"], expected_version=version)
        except bank.EditConflict as exc:
            return jsonify({"error": str(exc), "conflict": True}), 409
        except bank.PackageError as exc:
            return jsonify({"error": str(exc)}), 400
        except LookupError:
            abort(404)
        except (OSError, sqlite3.Error):
            log.exception("系统题库附图删除失败 user=%s question=%s", g.user["id"], qid)
            return jsonify({"error": "图片删除失败，请稍后重试"}), 500
        updated = bank.get_paper(db, paper["id"])
        log.info("系统题库附图删除 user=%s question=%s part=%s field=%s", g.user["id"], qid, part_key, field)
        return jsonify({"ok": True, "remaining": len(remaining), "version": updated["content_hash"]})

    @registry.route("/system-bank/papers/<oid:pid>/files/<filename>")
    @role_required("admin", "teacher")
    def system_bank_file(pid, filename):
        paper = bank.get_paper(get_db(), pid)
        if paper is None:
            abort(404)
        allowed = {asset["name"] for asset in json.loads(paper["assets_json"])}
        if filename not in allowed:
            abort(404)
        path = os.path.join(cfg.get("STORAGE_DIR"), "system_bank", paper["storage_key"], filename)
        if filename.lower().endswith(".pdf") and request.args.get("meta") == "1":
            response = jsonify(pages=pdf_page_count(path))
            response.headers["Cache-Control"] = "private, no-store"
            return response
        if filename.lower().endswith(".pdf") and "page" in request.args:
            page = request.args.get("page", type=int)
            if page is None or page < 1:
                abort(400)
            image = render_page_jpeg(path, page)
            if image is None:
                abort(404)
            return Response(image, mimetype="image/jpeg", headers={"Cache-Control": "private, no-store"})
        response = send_from_directory(
            os.path.join(cfg.get("STORAGE_DIR"), "system_bank", paper["storage_key"]),
            filename, as_attachment=False, download_name=filename, max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        return response
