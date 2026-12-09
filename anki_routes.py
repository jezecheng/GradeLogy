"""公共 Anki Web 边界：教师查重确认、学生订阅学习与导出。"""
import io
import hashlib
import json
import logging
import sqlite3
from datetime import datetime, timedelta

from flask import (Blueprint, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)

import config as cfg
from db import get_db
from utilities import anki
from utilities import flashcards as flashcard_utils
from utilities import card_decks
from utilities.ai_marks import AI_VENDORS
from utilities.anki_dedup import card_version, check_cards_duplicates
from utilities.card_library_migration import (
    MIGRATION_NAME,
    sync_public_anki_decks_to_flashcards,
)
from utilities.time_utils import BEIJING_TZ, beijing_now_text

log = logging.getLogger("gradelogy.anki")


def create_blueprint(role_required):
    bp = Blueprint("anki", __name__)

    @bp.before_request
    def web_forms_only():
        # 刻意不提供 application/json 写入协议，也不暴露任何 MCP 写入工具。
        if request.method == "POST" and request.mimetype not in (
                "application/x-www-form-urlencoded", "multipart/form-data"):
            abort(415, description="公共 Anki 写操作仅接受 Web 界面表单")

    def deck_or_404(deck_id):
        row = get_db().execute("SELECT * FROM anki_decks WHERE id=?", (deck_id,)).fetchone()
        if not row or (g.user["role"] == "student" and not row["is_published"]):
            abort(404)
        if g.user["role"] == "student":
            canonical_id = canonical_deck_id(deck_id)
            if canonical_id and not canonical_student_access(canonical_id):
                abort(404)
        return dict(row)

    def flashcard_deck_or_404(deck_id):
        row = get_db().execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)
        ).fetchone()
        if not row:
            abort(404)
        return dict(row)

    def canonical_deck_id(deck_id):
        if not get_db().execute(
                "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)
        ).fetchone():
            return None
        row = get_db().execute(
            "SELECT id FROM flashcard_decks WHERE source_anki_deck_id=? AND scope='system'",
            (deck_id,),
        ).fetchone()
        return row["id"] if row else None

    def canonical_student_access(deck_id):
        row = get_db().execute("SELECT status,course_id FROM flashcard_decks WHERE id=?", (deck_id,)).fetchone()
        return bool(row and row["status"] == "published" and (not row["course_id"] or get_db().execute(
            "SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
            (row["course_id"], g.user["id"])).fetchone()))

    def render_import(target=None, target_flashcard=None, error="", status=200):
        return render_template("anki_import.html", target=target,
                               target_flashcard=target_flashcard, error=error,
                               vendors=AI_VENDORS, fields=request.form,
                               card_types=anki.CARD_TYPES), status

    def render_confirmation(batch, token, error="", status=200):
        if error and request.endpoint == "anki.commit":
            batch = dict(batch, cards=[dict(c) for c in batch["cards"]])
            for i, card in enumerate(batch["cards"]):
                prefix = f"card_{i}_"
                for key in ("front_html", "back_html", "easy_mistake_tip", "chapter_path", "ai_provider", "ai_model", "tags"):
                    if prefix + key in request.form:
                        card[key] = request.form[prefix + key]
                card["keywords_text"] = request.form.get(prefix + "keywords", "，".join(anki.keywords_list(card["keywords_json"])))
                card["default_action"] = request.form.get(prefix + "action", "skip")
                card["default_target"] = request.form.get(prefix + "target_card_id", "")
                card["selected"] = request.form.get("selection_present") != "1" or request.form.get(prefix + "selected") == "1"
        return render_template("anki_confirm.html", batch=batch, token=token,
                               error=error, card_types=anki.CARD_TYPES), status

    def deletion_snapshot(db, deck):
        cards = [dict(row) for row in db.execute(
            "SELECT * FROM anki_cards WHERE deck_id=? ORDER BY sort_order,id", (deck["id"],))]
        subscribers = [tuple(row) for row in db.execute(
            "SELECT student_id,subscribed_at FROM student_anki_subscriptions "
            "WHERE deck_id=? ORDER BY student_id", (deck["id"],))]
        progress_rows = [tuple(row) for row in db.execute(
            "SELECT student_id,card_id,deck_id,status,review_count,last_reviewed_at,next_review_at "
            "FROM student_anki_progress WHERE deck_id=? OR card_id IN "
            "(SELECT id FROM anki_cards WHERE deck_id=?) ORDER BY student_id,card_id",
            (deck["id"], deck["id"]))]
        subscribers_hash = hashlib.sha256(json.dumps(
            subscribers, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        progress_hash = hashlib.sha256(json.dumps(
            progress_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        payload = {
            "deck_version": anki.deck_version(deck),
            "card_versions": [(card["id"], card_version(card)) for card in cards],
            "subscriber_hash": subscribers_hash,
            "progress_hash": progress_hash,
            "card_count": len(cards), "subscriber_count": len(subscribers),
            "progress_count": len(progress_rows),
        }
        snapshot = hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        return {"card_count": len(cards), "subscriber_count": len(subscribers),
                "progress_count": len(progress_rows), "snapshot": snapshot}

    def ensure_hard_delete_allowed(db, deck_id):
        if db.execute("SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)).fetchone():
            abort(409, description="统一卡片切换后保留来源表用于对账；请下架卡组，不允许物理删除")
        if db.execute("SELECT 1 FROM flashcard_decks WHERE source_anki_deck_id=?",
                      (deck_id,)).fetchone():
            abort(409, description="该 Anki 卡组已有统一目录映射，不能物理删除")

    def staged_batch(deck, cards, target=None, target_flashcard=None):
        target_id = target["id"] if target else (target_flashcard["id"] if target_flashcard else None)
        target_kind = "flashcard" if target_flashcard else "anki"
        checked = check_cards_duplicates(deck["subject"], deck["grade_term"], cards,
                                         target_id, target_deck_kind=target_kind,
                                         allow_flashcard_overwrite=bool(target_flashcard))
        batch = {"deck": deck, "cards": checked, "target_deck_id": target_id,
                 "target_deck_snapshot": target}
        if target_flashcard:
            from utilities.card_deck_import import deck_snapshot
            batch["target_flashcard_deck_id"] = target_flashcard["id"]
            batch["target_flashcard_snapshot"] = deck_snapshot(target_flashcard)
        return batch

    @bp.get("/anki")
    @role_required("admin", "teacher", "student")
    def index():
        db = get_db()
        student = g.user["role"] == "student"
        if (cfg.get("UNIFIED_CARD_LIBRARY_ENTRY", True)
                or db.execute("SELECT 1 FROM flashcard_migrations WHERE name=?",
                              (MIGRATION_NAME,)).fetchone()):
            # Once cut over, the unified learner / system-card screens are the
            # canonical homes. Keep this legacy URL as a role-aware redirect.
            return redirect(url_for("student_cards", source="system")
                            if student else url_for("admin_flashcards"))
        filters = {k: request.args.get(k, "").strip() for k in ("subject", "grade_term")}
        if any(len(v) > 80 or "\x00" in v for v in filters.values()):
            abort(400, description="筛选条件无效")
        where, values = (["d.is_published=1"] if student else []), []
        for key, value in filters.items():
            if value:
                where.append("d." + key + "=?")
                values.append(value)
        sql = """SELECT d.*,
            (SELECT COUNT(*) FROM anki_cards c WHERE c.deck_id=d.id) AS card_count,
            (SELECT COUNT(*) FROM student_anki_subscriptions s JOIN users u ON u.id=s.student_id
                WHERE s.deck_id=d.id AND u.active=1) AS subscriber_count,
            EXISTS(SELECT 1 FROM student_anki_subscriptions s WHERE s.deck_id=d.id AND s.student_id=?) AS subscribed,
            (SELECT COUNT(*) FROM student_anki_progress p JOIN anki_cards c ON c.id=p.card_id
                WHERE c.deck_id=d.id AND p.student_id=? AND p.status='mastered') AS mastered_count
            FROM anki_decks d"""
        rows = db.execute(sql + (" WHERE " + " AND ".join(where) if where else "") +
                          " ORDER BY d.subject,d.grade_term,d.id DESC",
                          [g.user["id"], g.user["id"], *values]).fetchall()
        decks = []
        for row in rows:
            deck = dict(row)
            canonical_id = canonical_deck_id(deck["id"])
            if student and canonical_id and not canonical_student_access(canonical_id):
                continue
            deck["canonical_deck_id"] = canonical_id
            if canonical_id is not None:
                deck["card_count"] = db.execute(
                    "SELECT COUNT(*) FROM flashcards WHERE deck_id=?", (canonical_id,)
                ).fetchone()[0]
                if student:
                    deck["subscribed"] = bool(db.execute(
                        "SELECT 1 FROM student_deck_subscriptions "
                        "WHERE student_id=? AND deck_id=?", (g.user["id"], canonical_id)
                    ).fetchone())
                    deck["progress_count"] = db.execute(
                        "SELECT COUNT(*) FROM student_flashcard_states s "
                        "JOIN flashcards c ON c.id=s.card_id WHERE s.student_id=? "
                        "AND c.deck_id=? AND s.state<>'new'",
                        (g.user["id"], canonical_id),
                    ).fetchone()[0]
                    deck["mastered_count"] = db.execute(
                        "SELECT COUNT(*) FROM student_flashcard_states s "
                        "JOIN flashcards c ON c.id=s.card_id WHERE s.student_id=? "
                        "AND c.deck_id=? AND s.state='review' AND s.interval_days>=?",
                        (g.user["id"], canonical_id,
                         flashcard_utils.MATURE_INTERVAL_DAYS),
                    ).fetchone()[0]
                else:
                    deck["subscriber_count"] = db.execute(
                        "SELECT COUNT(*) FROM student_deck_subscriptions WHERE deck_id=?",
                        (canonical_id,),
                    ).fetchone()[0]
            decks.append(deck)
        catalog = db.execute("SELECT id,subject,grade_term FROM anki_decks" +
                              (" WHERE is_published=1" if student else "")).fetchall()
        if student:
            catalog = [r for r in catalog if not (canonical_id := canonical_deck_id(r["id"])) or
                       canonical_student_access(canonical_id)]
        return render_template("anki.html", decks=decks, student=student, filters=filters,
                               subjects=sorted({r["subject"] for r in catalog}),
                               grade_terms=sorted({r["grade_term"] for r in catalog if r["grade_term"]}))

    @bp.get("/anki/import")
    @role_required("admin", "teacher")
    def import_deck():
        target_id = request.args.get("target_deck_id", type=int)
        flashcard_target_id = request.args.get("target_flashcard_deck_id", type=int)
        if target_id and flashcard_target_id:
            abort(400, description="只能指定一个目标卡组")
        if flashcard_target_id:
            if g.user["role"] != "admin":
                abort(403)
            target_flashcard = flashcard_deck_or_404(flashcard_target_id)
            if target_flashcard["source_anki_deck_id"]:
                return redirect(url_for(
                    "anki.import_deck", target_deck_id=target_flashcard["source_anki_deck_id"]))
            from utilities.card_deck_import import canonical_anki_deck
            return render_import(target_flashcard=canonical_anki_deck(target_flashcard))
        if not target_id and cfg.get("UNIFIED_CARD_LIBRARY_ENTRY", True):
            return redirect(url_for("admin_flashcards"))
        return render_import(deck_or_404(target_id) if target_id else None)

    @bp.post("/anki/preview")
    @role_required("admin", "teacher")
    def preview():
        target_id = request.form.get("target_deck_id", type=int)
        flashcard_target_id = request.form.get("target_flashcard_deck_id", type=int)
        if target_id and flashcard_target_id:
            abort(400, description="只能指定一个目标卡组")
        if not target_id and not flashcard_target_id and cfg.get("UNIFIED_CARD_LIBRARY_ENTRY", True):
            abort(410, description="公共 Anki 新建入口已并入系统卡组管理，请先在「系统卡片」中创建卡组")
        target_flashcard = None
        target = deck_or_404(target_id) if target_id else None
        if flashcard_target_id:
            if g.user["role"] != "admin":
                abort(403)
            target_flashcard = flashcard_deck_or_404(flashcard_target_id)
            if target_flashcard["status"] == "archived":
                abort(404)
            if target_flashcard["source_anki_deck_id"]:
                target_id = target_flashcard["source_anki_deck_id"]
                target = deck_or_404(target_id)
                target_flashcard = None
            else:
                from utilities.card_deck_import import canonical_anki_deck
                target = canonical_anki_deck(target_flashcard)
        try:
            if request.form.get("target_deck_id") and not target_id:
                raise anki.AnkiError("目标牌组无效")
            if request.form.get("target_flashcard_deck_id") and not flashcard_target_id:
                raise anki.AnkiError("系统卡组目标无效")
            uploaded = request.files.get("file")
            text = request.form.get("content", "")
            if uploaded and uploaded.filename:
                raw = uploaded.stream.read(anki.MAX_INPUT_BYTES + 1)
                if len(raw) > anki.MAX_INPUT_BYTES:
                    raise anki.AnkiError("输入文件最多 4MB")
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise anki.AnkiError("请上传 UTF-8 编码的 JSON/TSV 文件") from exc
            deck, cards = anki.parse_input(text, request.form, target)
            deck["kg_graph_id"] = anki.link_graph(get_db(), deck)
            batch = staged_batch(deck, cards,
                                 target if target_id else None,
                                 target_flashcard=target_flashcard)
            token = anki.save_stage(batch, g.user["id"], session["sid"])
            return render_confirmation(batch, token)
        except anki.AnkiError as exc:
            return render_import(target if target_id else None,
                                 target_flashcard=(target if flashcard_target_id else None),
                                 error=str(exc), status=400)

    @bp.post("/anki/commit")
    @role_required("admin", "teacher")
    def commit():
        token = request.form.get("token", "")
        batch = None
        try:
            batch = anki.load_stage(token, g.user["id"], session["sid"])
            if request.form.get("confirmed") != "1":
                raise anki.AnkiError("请勾选逐卡人工核对确认，未确认不会写入")
            if request.form.get("card_count", type=int) != len(batch["cards"]):
                raise anki.AnkiError("确认表单不完整")
            decisions = []
            for i, original in enumerate(batch["cards"]):
                prefix = f"card_{i}_"
                card = dict(original)
                for key in ("front_html", "back_html", "easy_mistake_tip", "chapter_path", "ai_provider", "ai_model", "tags"):
                    if prefix + key in request.form:
                        card[key] = request.form[prefix + key]
                if prefix + "keywords" in request.form:
                    card["keywords"] = request.form[prefix + "keywords"]
                action = request.form.get(prefix + "action")
                if request.form.get("selection_present") == "1" and request.form.get(prefix + "selected") != "1":
                    action = "skip"
                target_ref = request.form.get(prefix + "target_card_id", "")
                try:
                    target_id = int(target_ref) if target_ref.isdigit() else None
                except (AttributeError, ValueError):
                    target_id = None
                decisions.append({"action": action, "card": card,
                                  "target_card_id": target_id,
                                  "target_card_ref": target_ref or None})
            with anki.consume_stage(token, g.user["id"], session["sid"]) as claimed:
                if claimed.get("target_flashcard_deck_id"):
                    if g.user["role"] != "admin":
                        abort(403)
                    from utilities import card_deck_import
                    deck_id, counts = card_deck_import.commit_batch(
                        get_db(), claimed, decisions, g.user["id"])
                else:
                    deck_id, counts = anki.commit_batch(get_db(), claimed, decisions, g.user["id"])
        except anki.AnkiConflict as exc:
            # 保留教师本次编辑供复制；冲突必须重新预览，不能用旧令牌强制覆盖。
            return render_confirmation(batch, token, str(exc), 409) if batch else (str(exc), 409)
        except anki.AnkiError as exc:
            return render_confirmation(batch, token, str(exc), 400) if batch else (str(exc), 400)
        except (sqlite3.Error, OSError):
            log.exception("公共 Anki 提交失败 user=%s", g.user["id"])
            abort(500, description="卡片提交失败，本次事务未完成，请刷新后重试")
        flash(f"已新增 {counts['insert']} 张、覆盖 {counts['overwrite']} 张、跳过 {counts['skip']} 张；原卡复习记录保留")
        if batch and batch.get("target_flashcard_deck_id"):
            return redirect(url_for("admin_flashcards", deck=deck_id))
        return redirect(url_for("anki.detail", deck_id=deck_id) if deck_id else url_for("anki.index"))

    @bp.post("/anki/repreview")
    @role_required("admin", "teacher")
    def repreview():
        try:
            old = anki.load_stage(request.form.get("token", ""), g.user["id"], session["sid"])
            if request.form.get("card_count", type=int) != len(old["cards"]):
                raise anki.AnkiError("确认表单不完整")
            flashcard_target = None
            if old.get("target_flashcard_deck_id"):
                if g.user["role"] != "admin":
                    abort(403)
                flashcard_target = flashcard_deck_or_404(old["target_flashcard_deck_id"])
                from utilities.card_deck_import import canonical_anki_deck
                target = canonical_anki_deck(flashcard_target)
            else:
                target = deck_or_404(old["target_deck_id"]) if old["target_deck_id"] else None
            deck = dict(target or old["deck"])
            cards = []
            for i, original in enumerate(old["cards"]):
                prefix = f"card_{i}_"
                raw = dict(original)
                for key in ("front_html", "back_html", "keywords", "easy_mistake_tip", "chapter_path", "ai_provider", "ai_model", "tags"):
                    if prefix + key in request.form:
                        raw[key] = request.form[prefix + key]
                cards.append(anki.normalize_card(raw, deck))
            batch = staged_batch(deck, cards, target if old.get("target_deck_snapshot") else None,
                                 target_flashcard=flashcard_target)
            for i, card in enumerate(batch["cards"]):
                action = request.form.get(f"card_{i}_action", "skip")
                target_ref = request.form.get(f"card_{i}_target_card_id", "")
                card["selected"] = request.form.get("selection_present") != "1" or request.form.get(f"card_{i}_selected") == "1"
                if action in ("insert", "skip") or (action == "overwrite" and any(
                        (m.get("target_ref") if flashcard_target else str(m.get("card_id") or "")) == target_ref
                        and m.get("can_overwrite") for m in card["matches"])):
                    card["default_action"], card["default_target"] = action, target_ref
            token = anki.save_stage(batch, g.user["id"], session["sid"])
            # 成功刷新后使旧预览失效；新页面仍必须重新人工确认。
            with anki.consume_stage(request.form["token"], g.user["id"], session["sid"]):
                pass
            return render_confirmation(batch, token)
        except anki.AnkiConflict as exc:
            abort(409, description=str(exc))
        except anki.AnkiError as exc:
            abort(400, description=str(exc))

    @bp.get("/anki/deck/<oid:deck_id>")
    @role_required("admin", "teacher", "student")
    def detail(deck_id):
        deck = deck_or_404(deck_id)
        if g.user["role"] == "student":
            return redirect(url_for("anki.study", deck_id=deck_id))
        cards = [dict(r) for r in get_db().execute("SELECT * FROM anki_cards WHERE deck_id=? ORDER BY sort_order,id", (deck_id,))]
        for card in cards:
            card["version"] = card_version(card)
            card["answer_html"] = anki.answer_html(card)
        return render_template("anki_deck.html", deck=deck, deck_version=anki.deck_version(deck),
                               canonical_deck_id=canonical_deck_id(deck_id),
                               cards=cards, vendors=AI_VENDORS)

    @bp.post("/anki/deck/<oid:deck_id>/update")
    @role_required("admin", "teacher")
    def update_deck(deck_id):
        db = get_db()
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            deck = deck_or_404(deck_id)
            if not request.form.get("version"):
                abort(400, description="请从编辑表单提交牌组版本")
            if request.form["version"] != anki.deck_version(deck):
                abort(409, description="牌组已被修改，请刷新后重新编辑")
            values = card_decks.normalize_deck_metadata(db, request.form, deck, public=True)
            canonical_id = canonical_deck_id(deck_id)
            canonical = db.execute("SELECT status FROM flashcard_decks WHERE id=?", (canonical_id,)).fetchone() if canonical_id else None
            if canonical:
                # Metadata edits must not republish a deck archived through the
                # system catalog, even if an old source row still says published.
                values["is_published"] = int(canonical["status"] == "published")
            if any(deck[key] != value for key, value in values.items()):
                db.execute("UPDATE anki_decks SET " + ",".join(key + "=?" for key in values) +
                           ",updated_at=? WHERE id=?", [*values.values(), beijing_now_text(), deck_id])
                sync_public_anki_decks_to_flashcards(db, [deck_id])
                if canonical:
                    db.execute("UPDATE flashcard_decks SET status=? WHERE id=?", (canonical["status"], canonical_id))
            db.commit()
        except card_decks.DeckMetadataError as exc:
            db.rollback()
            abort(400, description=str(exc))
        except BaseException:
            db.rollback()
            raise
        flash("牌组主数据已保存，卡片与学生复习进度保留。")
        return redirect(url_for("anki.detail", deck_id=deck_id))

    @bp.post("/anki/deck/<oid:deck_id>/publish")
    @role_required("admin", "teacher")
    def publish(deck_id):
        deck_or_404(deck_id)
        value = request.form.get("is_published")
        if value not in ("0", "1"):
            abort(400, description="发布状态无效")
        db = get_db()
        db.execute("UPDATE anki_decks SET is_published=?,updated_at=? WHERE id=?",
                   (int(value), beijing_now_text(), deck_id))
        sync_public_anki_decks_to_flashcards(db, [deck_id])
        db.commit()
        flash("牌组已发布，全体启用中的学生可见" if value == "1" else "牌组已下架，学生不能学习或导出")
        return redirect(url_for("anki.index"))

    @bp.route("/anki/deck/<oid:deck_id>/delete", methods=["GET", "POST"])
    @role_required("admin")
    def delete_deck(deck_id):
        """Explicit hard-delete flow: unsubscribe first, remove progress, then delete source rows."""
        db = get_db()
        deck = deck_or_404(deck_id)
        ensure_hard_delete_allowed(db, deck_id)
        counts = deletion_snapshot(db, deck)
        if request.method == "GET":
            return render_template("anki_delete_confirm.html", deck=deck, counts=counts,
                                   error="", version=anki.deck_version(deck))
        typed_title = request.form.get("confirm_title", "")
        if (typed_title != deck["title"]
                or request.form.get("confirm_progress_loss") != "1"
                or request.form.get("confirm_unsubscribe") != "1"
                or request.form.get("confirm_text") != "DELETE"):
            return render_template(
                "anki_delete_confirm.html", deck=deck, counts=counts,
                error="请核对卡组名称，并确认取消全部订阅、删除全部 Anki 进度后再输入 DELETE。",
                version=anki.deck_version(deck)), 400

        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            current = db.execute("SELECT * FROM anki_decks WHERE id=?", (deck_id,)).fetchone()
            if not current:
                raise anki.AnkiConflict("牌组已不存在")
            current = dict(current)
            ensure_hard_delete_allowed(db, deck_id)
            current_counts = deletion_snapshot(db, current)
            if (request.form.get("version") != anki.deck_version(current)
                    or request.form.get("snapshot") != current_counts["snapshot"]):
                raise anki.AnkiConflict("牌组、订阅或进度在确认期间发生变化，请重新核对")
            now = beijing_now_text()
            db.execute(
                "INSERT INTO anki_deck_deletion_audit(source_deck_id,deck_title,subject,deleted_by,"
                "deleted_at,card_count,subscriber_count,progress_count,snapshot_sha256) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (deck_id, current["title"], current["subject"], g.user["id"], now,
                 current_counts["card_count"], current_counts["subscriber_count"],
                 current_counts["progress_count"], current_counts["snapshot"]),
            )
            db.execute("DELETE FROM student_anki_subscriptions WHERE deck_id=?", (deck_id,))
            db.execute(
                "DELETE FROM student_anki_progress WHERE deck_id=? OR card_id IN "
                "(SELECT id FROM anki_cards WHERE deck_id=?)", (deck_id, deck_id))
            db.execute("DELETE FROM anki_cards WHERE deck_id=?", (deck_id,))
            db.execute("DELETE FROM anki_decks WHERE id=?", (deck_id,))
            db.commit()
        except anki.AnkiConflict as exc:
            db.rollback()
            fresh = db.execute("SELECT * FROM anki_decks WHERE id=?", (deck_id,)).fetchone()
            if not fresh:
                abort(409, description=str(exc))
            fresh = dict(fresh)
            ensure_hard_delete_allowed(db, deck_id)
            return render_template(
                "anki_delete_confirm.html", deck=fresh,
                counts=deletion_snapshot(db, fresh), error=str(exc),
                version=anki.deck_version(fresh)), 409
        except BaseException:
            db.rollback()
            raise
        flash(f"已删除公共牌组「{current['title']}」及 {current_counts['card_count']} 张卡，"
              f"取消 {current_counts['subscriber_count']} 个订阅并清除 "
              f"{current_counts['progress_count']} 条旧 Anki 进度。重新导入不会恢复原学习进度。")
        return redirect(url_for("anki.index"))

    @bp.post("/anki/card/<oid:card_id>/update")
    @role_required("admin", "teacher")
    def update_card(card_id):
        row = get_db().execute("SELECT * FROM anki_cards WHERE id=?", (card_id,)).fetchone()
        if not row:
            abort(404)
        original = dict(row)
        deck = deck_or_404(original["deck_id"])
        try:
            if request.form.get("version") != card_version(original):
                raise anki.AnkiConflict("卡片已变化，请重新打开编辑页")
            raw = dict(original)
            for key in ("front_html", "back_html", "ai_provider", "ai_model", "easy_mistake_tip"):
                if key in request.form:
                    raw[key] = request.form[key]
            if "keywords" in request.form:
                raw["keywords"] = request.form["keywords"]
            card = anki.normalize_card(raw, deck)
            batch = staged_batch(deck, [card], deck)
            # 原卡自身不是查重警告，但覆盖仍需版本快照。
            matches = [m for m in batch["cards"][0]["matches"] if m["card_id"] != card_id]
            target = dict(original, card_id=card_id, version=card_version(original), deck_title=deck["title"],
                          similarity=1.0, duplicate_status="exact", incoming_index=None)
            batch["cards"][0]["matches"] = [target, *matches]
            batch["cards"][0]["default_action"] = "overwrite"
            batch["cards"][0]["default_target"] = card_id
            if matches:
                batch["cards"][0]["duplicate_status"] = matches[0]["duplicate_status"]
                token = anki.save_stage(batch, g.user["id"], session["sid"])
                return render_confirmation(batch, token, "检测到重复/考点重叠，请比对后确认保存", 409)
            anki.commit_batch(get_db(), batch, [{"action": "overwrite", "target_card_id": card_id, "card": card}], g.user["id"])
        except anki.AnkiConflict as exc:
            abort(409, description=str(exc))
        except anki.AnkiError as exc:
            abort(400, description=str(exc))
        flash("卡片已更新，学生复习记录保留")
        return redirect(url_for("anki.detail", deck_id=deck["id"]))

    @bp.post("/anki/deck/<oid:deck_id>/subscription")
    @role_required("student")
    def subscription(deck_id):
        deck_or_404(deck_id)
        action = request.form.get("action")
        db = get_db()
        canonical_id = canonical_deck_id(deck_id)
        if canonical_id is not None:
            if action == "subscribe":
                db.execute(
                    "INSERT OR IGNORE INTO student_deck_subscriptions(student_id,deck_id,added_at) "
                    "VALUES(?,?,?)", (g.user["id"], canonical_id, beijing_now_text()),
                )
                db.commit()
                flash("已加入「我的卡片」，个人学习进度会单独保存。")
                return redirect(url_for("student_cards", source="system", deck=canonical_id))
            if action == "unsubscribe":
                db.execute(
                    "DELETE FROM student_deck_subscriptions WHERE student_id=? AND deck_id=?",
                    (g.user["id"], canonical_id),
                )
                db.commit()
                flash("已从「我的卡片」移除，学习进度会保留。")
                return redirect(url_for("anki.index"))
            abort(400, description="订阅操作无效")
        if action == "subscribe":
            db.execute("INSERT OR IGNORE INTO student_anki_subscriptions(student_id,deck_id,subscribed_at) VALUES(?,?,?)",
                       (g.user["id"], deck_id, beijing_now_text()))
        elif action == "unsubscribe":
            db.execute("DELETE FROM student_anki_subscriptions WHERE student_id=? AND deck_id=?",
                       (g.user["id"], deck_id))
        else:
            abort(400, description="订阅操作无效")
        db.commit()
        return redirect(url_for("anki.index"))

    @bp.get("/anki/study/<oid:deck_id>")
    @role_required("student")
    def study(deck_id):
        deck = deck_or_404(deck_id)
        canonical_id = canonical_deck_id(deck_id)
        if canonical_id is not None:
            subscribed = get_db().execute(
                "SELECT 1 FROM student_deck_subscriptions WHERE student_id=? AND deck_id=?",
                (g.user["id"], canonical_id),
            ).fetchone()
            if not subscribed:
                flash("先把牌组加入「我的卡片」，再从统一复习队列开始学习。")
                return redirect(url_for("anki.index"))
            return redirect(url_for("student_cards", source="system", deck=canonical_id))
        cards = [dict(r) for r in get_db().execute(
            "SELECT c.*,COALESCE(p.status,'new') AS status,COALESCE(p.review_count,0) AS review_count "
            "FROM anki_cards c LEFT JOIN student_anki_progress p ON p.card_id=c.id AND p.student_id=? "
            "WHERE c.deck_id=? ORDER BY c.sort_order,c.id", (g.user["id"], deck_id))]
        for card in cards:
            card["answer_html"] = anki.answer_html(card)
        selected_id = request.args.get("card_id", type=int)
        current = next((i for i, c in enumerate(cards) if c["id"] == selected_id), 0)
        return render_template("anki_study.html", deck=deck, cards=cards, current=current,
                               mastered=sum(c["status"] == "mastered" for c in cards))

    @bp.post("/anki/card/<oid:card_id>/progress")
    @role_required("student")
    def progress(card_id):
        db = get_db()
        row = db.execute("SELECT deck_id FROM anki_cards WHERE id=?", (card_id,)).fetchone()
        if not row:
            abort(404)
        deck_id = row["deck_id"]
        deck_or_404(deck_id)
        canonical_card = db.execute(
            "SELECT c.id,c.deck_id FROM flashcards c "
            "WHERE c.source_anki_card_id=?", (card_id,),
        ).fetchone()
        if canonical_card and canonical_deck_id(deck_id) is not None:
            flash("该牌组已接入「我的卡片」；请在统一复习页评分，旧页面没有保存本次评分。")
            return redirect(url_for("student_cards", source="system", deck=canonical_card["deck_id"]))
        status = request.form.get("status")
        if status not in ("learning", "mastered"):
            abort(400, description="学习状态无效")
        now = beijing_now_text()
        next_at = (datetime.now(BEIJING_TZ) + timedelta(days=1 if status == "learning" else 7)).isoformat(timespec="seconds")
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count,last_reviewed_at,next_review_at) "
            "VALUES(?,?,?,?,1,?,?) ON CONFLICT(student_id,card_id) DO UPDATE SET "
            "status=excluded.status,review_count=student_anki_progress.review_count+1,"
            "last_reviewed_at=excluded.last_reviewed_at,next_review_at=excluded.next_review_at",
            (g.user["id"], card_id, deck_id, status, now, next_at))
        db.commit()
        next_card = request.form.get("next_card_id", type=int)
        return redirect(url_for("anki.study", deck_id=deck_id, **({"card_id": next_card} if next_card else {})))

    @bp.get("/anki/deck/<oid:deck_id>/export/<format>")
    @role_required("admin", "teacher", "student")
    def export(deck_id, format):
        deck = deck_or_404(deck_id)
        if format not in ("tsv", "apkg"):
            abort(404)
        cards = [dict(r) for r in get_db().execute("SELECT * FROM anki_cards WHERE deck_id=? ORDER BY sort_order,id", (deck_id,))]
        content = anki.export_tsv(deck, cards) if format == "tsv" else anki.export_apkg(deck, cards)
        return send_file(io.BytesIO(content), as_attachment=True, download_name=f"anki-{deck_id}.{format}",
                         mimetype="text/tab-separated-values; charset=utf-8" if format == "tsv" else "application/octet-stream",
                         max_age=0)

    return bp
