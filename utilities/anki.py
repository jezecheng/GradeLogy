"""公共 Anki 的导入校验、一次性暂存、事务写入与本地文件导出。

不调用 AI，不注册外部 API/MCP；所有写入均由 Web 的查重确认表单触发。
"""
import csv
import hashlib
import html
import io
import json
import logging
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path

import config as cfg
from model_catalog import normalize_ai_attribution
from utilities.anki_dedup import card_version, check_cards_duplicates, front_fingerprint, normalize_front
from utilities.card_library_migration import sync_public_anki_decks_to_flashcards
from utilities.flashcards import sanitize_html, plain_text
from utilities.time_utils import beijing_now_text

MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_CARDS = 500
STAGE_TTL = 2 * 3600
CARD_TYPES = {"concept_location": "概念定位", "dimension_list": "维度清单",
              "misconception_diff": "易错辨析", "material_mapping": "材料映射",
              "methodology_template": "方法论模板", "thematic_synthesis": "专题串联",
              "cross_coupling": "跨学科耦合"}
log = logging.getLogger("gradelogy.anki")


class AnkiError(ValueError):
    pass


class AnkiConflict(AnkiError):
    pass


def deck_version(deck):
    """Metadata content signature for optimistic locking in the deck edit form."""
    return hashlib.sha256(json.dumps(dict(deck), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _text(value, name, limit, *, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise AnkiError(f"{name}须为不含空字符、最多 {limit} 字的文本")
    value = value.strip()
    if required and not value:
        raise AnkiError(f"{name}不能为空")
    return value


def keywords_list(value):
    if isinstance(value, str):
        if value.strip().startswith("["):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise AnkiError("关键词 JSON 数组格式无效") from exc
        else:
            value = re.split(r"[,，\n]", value)
    if not isinstance(value, list) or len(value) > 80:
        raise AnkiError("关键词须为数组或逗号/换行分隔文本，最多 80 个")
    return list(dict.fromkeys(k for k in (_text(v, "关键词", 100) for v in value) if k))


def normalize_card(raw, defaults=None):
    if not isinstance(raw, dict):
        raise AnkiError("每张卡片须为 JSON 对象")
    defaults = defaults or {}
    card_type = raw.get("card_type") or "concept_location"
    if not isinstance(card_type, str) or card_type not in CARD_TYPES:
        raise AnkiError("不支持的卡片类型；card_type 须为：" + "、".join(CARD_TYPES))
    front = _text(raw.get("front_html", raw.get("front", "")), "正面", 4000, required=True)
    back = raw.get("back_html", raw.get("back"))
    if back is None:
        points = raw.get("answer_points", [])
        if not isinstance(points, list) or len(points) > 100:
            raise AnkiError("answer_points 须为答案文本数组，最多 100 条")
        values = [_text(p.get("text", p.get("point", "")) if isinstance(p, dict) else p,
                        "答案要点", 2000, required=True) for p in points]
        back = "<ol>" + "".join("<li>" + sanitize_html(p) + "</li>" for p in values) + "</ol>" if values else ""
    back = _text(back, "背面", 20000, required=True)
    front, back = sanitize_html(front), sanitize_html(back)
    _text(front, "清洗后的正面", 4000, required=True)
    _text(back, "清洗后的背面", 20000, required=True)
    text, fingerprint = front_fingerprint(front)
    if not text or not plain_text(back, 0):
        raise AnkiError("正反面必须包含有效文本")
    provider = raw.get("ai_provider", defaults.get("ai_provider", ""))
    model = raw.get("ai_model", defaults.get("ai_model", ""))
    if raw.get("ai_model") and "ai_provider" not in raw:
        provider = ""  # 单卡模型不同于批次时，按该模型自动识别。
    badge = normalize_ai_attribution(_text(provider, "AI 供应商", 80), _text(model, "AI 模型", 160))
    keywords = keywords_list(raw.get("keywords", raw.get("keywords_json", [])))
    return {"card_type": card_type,
            "chapter_path": _text(raw.get("chapter_path", defaults.get("chapter_path", "")), "章节路径", 500),
            "front_html": front, "back_html": back,
            "normalized_front_text": text, "normalized_front_hash": fingerprint,
            "keywords_json": json.dumps(keywords, ensure_ascii=False),
            "easy_mistake_tip": _text(raw.get("easy_mistake_tip", ""), "易错提示", 2000),
            "ai_provider": badge["provider"], "ai_model": badge["model"],
            "tags": " ".join(_text(raw.get("tags", ""), "标签", 300).split())}


def parse_input(text, fields, target_deck=None):
    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise AnkiError("单批输入最多 4MB")
    text = text.lstrip("\ufeff").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json|tsv|text)?\s*\n?", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    metadata = {}
    if text.startswith(("{", "[")):
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise AnkiError("JSON 格式无效，请核对括号与引号") from exc
        if isinstance(payload, dict):
            deck_data = payload.get("deck", {})
            if not isinstance(deck_data, dict):
                raise AnkiError("deck 须为对象")
            metadata = dict(payload, **deck_data)
            raw_cards = payload.get("cards")
        else:
            raw_cards = payload
    else:
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter="\t", strict=True))
        except csv.Error as exc:
            raise AnkiError("TSV 格式无效") from exc
        rows = [r for r in rows if any(v.strip() for v in r) and not
                r[0].startswith(("#separator:", "#html:", "#tags column:"))]
        header = rows[0] if rows else []
        has_header = len(header) >= 2 and header[0].strip().lower() in ("front", "front_html", "正面")
        names = {"正面": "front", "背面": "back", "标签": "tags", "关键词": "keywords",
                 "章节": "chapter_path", "易错提示": "easy_mistake_tip"}
        keys = [names.get(k.strip(), k.strip().lower()) for k in header] if has_header else ["front", "back", "tags"]
        raw_cards = []
        for row in rows[1:] if has_header else rows:
            if len(row) < 2 or len(row) > len(keys):
                raise AnkiError("TSV 每行须包含正面、背面，可选标签；扩展列请提供表头")
            raw_cards.append(dict(zip(keys, row)))
    if not isinstance(raw_cards, list) or not 1 <= len(raw_cards) <= MAX_CARDS:
        raise AnkiError("每批须包含 1～500 张卡片")
    deck = {}
    for key, limit in (("title", 200), ("subject", 40), ("grade_term", 80), ("chapter_path", 500)):
        value = (target_deck[key] if target_deck else fields.get(key) or metadata.get(key) or
                 ("道德与法治" if key == "subject" else ""))
        deck[key] = _text(value, key, limit, required=key in ("title", "subject"))
    provider = fields.get("ai_provider") or metadata.get("ai_provider") or (target_deck["ai_provider"] if target_deck else "")
    model = fields.get("ai_model") or metadata.get("ai_model") or (target_deck["ai_model"] if target_deck else "")
    if fields.get("ai_provider") == "manual" and not fields.get("ai_model"):
        model = ""
    badge = normalize_ai_attribution(_text(provider, "AI 供应商", 80), _text(model, "AI 模型", 160))
    deck.update(ai_provider=badge["provider"], ai_model=badge["model"])
    deck["is_published"] = target_deck["is_published"] if target_deck else (0 if fields.get("is_published") == "0" else 1)
    cards = []
    for raw in raw_cards:
        if not isinstance(raw, dict):
            raise AnkiError("每张卡片须为对象")
        raw = dict(raw)
        if fields.get("ai_provider"):
            raw["ai_provider"] = fields["ai_provider"]
        if fields.get("ai_model"):
            raw["ai_model"] = fields["ai_model"]
        elif fields.get("ai_provider") == "manual":
            raw["ai_model"] = ""
        cards.append(normalize_card(raw, deck))
    if not target_deck and not any(fields.get(k) or metadata.get(k) for k in ("ai_provider", "ai_model")):
        signatures = {(c["ai_provider"], c["ai_model"]) for c in cards}
        provider, model = next(iter(signatures)) if len(signatures) == 1 else ("other", "混合模型（详见单卡）")
        deck.update(ai_provider=provider, ai_model=model)
    # 仅使用系统已有图谱；导入卡片绝不创建或修改知识图谱。
    deck["kg_graph_id"] = target_deck["kg_graph_id"] if target_deck else None
    return deck, cards


def link_graph(db, deck):
    if deck.get("kg_graph_id"):
        row = db.execute("SELECT id FROM knowledge_graphs WHERE id=? AND subject=?",
                         (deck["kg_graph_id"], deck["subject"])).fetchone()
        if row:
            return row[0]
    row = db.execute("SELECT id FROM knowledge_graphs WHERE subject=? AND name=? ORDER BY id LIMIT 1",
                     (deck["subject"], deck["subject"] + "-CN-Math-Taxonomy")).fetchone()
    return row[0] if row else None


def link_node(db, graph_id, card):
    if not graph_id:
        return None
    # 框题名称、完整章节路径和关键词的精确名称/别名匹配；歧义时不猜测。
    path = card["chapter_path"].split("::")[-1]
    path = re.sub(r"^第?\d+框[_·\s]*", "", path)
    names = [normalize_front(v) for v in [path, card["chapter_path"], *keywords_list(card["keywords_json"])]]
    nodes = db.execute("SELECT id,name,aliases FROM kg_nodes WHERE graph_id=?", (graph_id,)).fetchall()
    for name in names:
        if not name:
            continue
        ids = []
        for node in nodes:
            try:
                aliases = json.loads(node["aliases"] or "[]")
            except ValueError:
                aliases = re.split(r"[,，\n|]", node["aliases"] or "")
            if not isinstance(aliases, list):
                aliases = []
            if name in {normalize_front(v) for v in [node["name"], *aliases]}:
                ids.append(node["id"])
        if len(ids) == 1:
            return ids[0]
    return None


def _stage_dir():
    root = Path(cfg.get("DATA_DIR")) / "anki_staging"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def save_stage(batch, user_id, session_id):
    root = _stage_dir()
    now = time.time()
    # 只清理过期待确认批次，不碰正在提交（.committing）的文件。
    for path in root.glob("*.json"):
        try:
            if now - path.stat().st_mtime > STAGE_TTL:
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    token = secrets.token_hex(32)
    batch = dict(batch, user_id=user_id, session_id=session_id, expires_at=now + STAGE_TTL)
    path = root / (token + ".json")
    with path.open("x", encoding="utf-8") as stream:
        os.chmod(path, 0o600)
        json.dump(batch, stream, ensure_ascii=False)
    return token


def load_stage(token, user_id, session_id):
    if not re.fullmatch(r"[a-f0-9]{64}", token or ""):
        raise AnkiError("暂存令牌无效")
    path = _stage_dir() / (token + ".json")
    try:
        batch = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError) as exc:
        raise AnkiConflict("批次已提交、正在提交或已失效，请重新预览") from exc
    if batch["user_id"] != user_id or batch["session_id"] != session_id:
        raise AnkiError("该批次不属于当前教师会话")
    if batch["expires_at"] <= time.time():
        path.unlink(missing_ok=True)
        raise AnkiConflict("预览已超过两小时，请重新查重")
    return batch


@contextmanager
def consume_stage(token, user_id, session_id):
    batch = load_stage(token, user_id, session_id)
    path = _stage_dir() / (token + ".json")
    claimed = path.with_suffix(".committing")
    # rename 是跨 worker 原子抢占；崩溃后 fail closed，不允许重放已提交批次。
    try:
        path.rename(claimed)
    except FileNotFoundError as exc:
        raise AnkiConflict("该批次已被另一个提交占用") from exc
    try:
        yield batch
    except BaseException:
        claimed.rename(path)
        raise
    else:
        try:
            claimed.unlink(missing_ok=True)
        except OSError:
            # 数据库已提交；.committing 令牌仍不可重放，清理失败不伪报事务回滚。
            log.warning("已提交 Anki 批次的临时文件清理失败 token=%s", token[:8], exc_info=True)


WRITE_FIELDS = ("card_type", "chapter_path", "front_html", "back_html", "normalized_front_hash",
                "normalized_front_text", "keywords_json", "easy_mistake_tip", "kg_node_id",
                "ai_provider", "ai_model", "tags")


def commit_batch(db, batch, decisions, user_id):
    if len(decisions) != len(batch["cards"]):
        raise AnkiError("确认表单不完整")
    counts = {"insert": 0, "overwrite": 0, "skip": 0}
    # 请求钩子可能已更新 auth_sessions，先完成这类无关写入再开始卡片原子事务。
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        deck = dict(batch["deck"])
        deck_id = batch.get("target_deck_id")
        if deck_id:
            current = db.execute("SELECT * FROM anki_decks WHERE id=?", (deck_id,)).fetchone()
            if not current or dict(current) != batch["target_deck_snapshot"]:
                raise AnkiConflict("牌组已被修改，请重新打开导入并查重")
        validated, overwritten = [], set()
        for original, decision in zip(batch["cards"], decisions):
            action = decision.get("action")
            if action not in counts:
                raise AnkiError("请逐卡选择新增、覆盖或跳过")
            counts[action] += 1
            if action == "skip":
                validated.append(None)
                continue
            card = normalize_card(decision.get("card", original), deck)
            target = None
            if action == "overwrite":
                cid = decision.get("target_card_id")
                if not isinstance(cid, int) or cid <= 0:
                    raise AnkiError("覆盖前请选择现有目标卡片")
                if cid in overwritten:
                    raise AnkiError("同一个目标卡片不能在一批中覆盖两次")
                match = next((m for m in original["matches"] if m["card_id"] == cid), None)
                if not match:
                    raise AnkiError("覆盖目标必须是预览中人工比对过的现有卡片")
                row = db.execute("SELECT c.*,d.subject,d.kg_graph_id FROM anki_cards c "
                                 "JOIN anki_decks d ON d.id=c.deck_id WHERE c.id=?", (cid,)).fetchone()
                if not row or row["subject"] != deck["subject"] or card_version(dict(row)) != match["version"]:
                    raise AnkiConflict("覆盖目标已变化，请重新查重并确认")
                target = dict(row)
                overwritten.add(cid)
            validated.append((card, target))
        # 编辑导致的新重复、以及预览后他人新增的重复都必须重新人工比对。
        active = [(i, v) for i, v in enumerate(validated) if v is not None]
        if not active:
            db.rollback()
            return deck_id, counts
        fresh = check_cards_duplicates(deck["subject"], deck["grade_term"],
                                       [v[0] for _, v in active], deck_id, db=db)
        for (index, (_, target)), checked in zip(active, fresh):
            known = {m.get("target_ref") or f"anki:{m['card_id']}": m["version"]
                     for m in batch["cards"][index]["matches"] if m.get("card_id")}
            original_indices = {m["incoming_index"] for m in batch["cards"][index]["matches"] if m["card_id"] is None}
            for match in checked["matches"]:
                ref = match.get("target_ref") or (
                    f"anki:{match['card_id']}" if match.get("card_id") else "")
                if target and ref == f"anki:{target['id']}":
                    continue
                if ref and known.get(ref) != match["version"]:
                    raise AnkiConflict("编辑后出现新的或已变化的重复卡片，请重新预览")
                if not ref and active[match["incoming_index"]][0] not in original_indices:
                    raise AnkiConflict("编辑后出现新的批次内重复，请重新预览")
        now = beijing_now_text()
        if not deck_id and not counts["insert"]:
            # 全部覆盖已有卡片时，不额外创建一个空的新牌组。
            deck_id = active[0][1][1]["deck_id"]
        if not deck_id:
            deck["kg_graph_id"] = link_graph(db, deck)
            fields = ("title", "subject", "grade_term", "chapter_path", "kg_graph_id", "ai_provider", "ai_model", "is_published")
            deck_id = db.execute("INSERT INTO anki_decks(" + ",".join(fields) + ",created_by,created_at,updated_at) "
                                 "VALUES(" + ",".join("?" for _ in range(len(fields) + 3)) + ")",
                                 [deck[k] for k in fields] + [user_id, now, now]).lastrowid
        order = db.execute("SELECT COALESCE(MAX(sort_order),-1)+1 FROM anki_cards WHERE deck_id=?", (deck_id,)).fetchone()[0]
        touched = {deck_id}
        for item in validated:
            if item is None:
                continue
            card, target = item
            graph_id = target["kg_graph_id"] if target else deck.get("kg_graph_id")
            card["kg_node_id"] = link_node(db, graph_id, card)
            values = [card[k] for k in WRITE_FIELDS]
            if target:
                db.execute("UPDATE anki_cards SET " + ",".join(k + "=?" for k in WRITE_FIELDS) +
                           ",updated_at=? WHERE id=?", values + [now, target["id"]])
                touched.add(target["deck_id"])
            else:
                db.execute("INSERT INTO anki_cards(deck_id," + ",".join(WRITE_FIELDS) + ",sort_order,created_at,updated_at) "
                           "VALUES(" + ",".join("?" for _ in range(len(WRITE_FIELDS) + 4)) + ")",
                           [deck_id] + values + [order, now, now])
                order += 1
        for did in touched:
            db.execute("UPDATE anki_decks SET updated_at=? WHERE id=?", (now, did))
        # Keep the unified My Cards catalog in the same transaction as the
        # public Anki write. The old source tables remain available for rollback.
        sync_public_anki_decks_to_flashcards(db, touched)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return deck_id, counts


class _Highlighter(HTMLParser):
    def __init__(self, keywords):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.pattern = re.compile("|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True))) if keywords else None

    def handle_starttag(self, tag, attrs):
        self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.pattern:
            self.parts.append(html.escape(data))
            return
        start = 0
        for match in self.pattern.finditer(data):
            self.parts.extend([html.escape(data[start:match.start()]),
                               '<b class="anki-keyword">' + html.escape(match.group()) + "</b>"])
            start = match.end()
        self.parts.append(html.escape(data[start:]))


def answer_html(card):
    parser = _Highlighter(keywords_list(card["keywords_json"]))
    parser.feed(sanitize_html(card["back_html"]))
    parser.close()
    return "".join(parser.parts)


def export_fields(deck, card):
    location = " · ".join(v for v in (deck["grade_term"], card["chapter_path"] or deck["chapter_path"]) if v)
    front = ('<div>【' + html.escape(location) + '】</div>' if location else '') + sanitize_html(card["front_html"])
    back = answer_html(card)
    if card["easy_mistake_tip"]:
        back += "<hr><div>易错提示：" + html.escape(card["easy_mistake_tip"]) + "</div>"
    badge = normalize_ai_attribution(card["ai_provider"], card["ai_model"])
    label = ("教师录入: " if badge["provider"] == "manual" else "AI 生成: ") + badge["label"]
    back += "<hr><small>[" + html.escape(label) + "]</small>"
    return front, back, card["tags"]


def export_tsv(deck, cards):
    stream = io.StringIO(newline="")
    stream.write("#separator:tab\n#html:true\n#tags column:3\n")
    writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
    for card in cards:
        writer.writerow(export_fields(deck, card))
    return stream.getvalue().encode("utf-8")


def export_apkg(deck, cards):
    import genanki
    model = genanki.Model(1985100029, "GradeLogy 公共知识卡",
                         fields=[{"name": "Front"}, {"name": "Back"}],
                         templates=[{"name": "知识卡", "qfmt": "{{Front}}",
                                     "afmt": "{{FrontSide}}<hr id=answer>{{Back}}"}],
                         css=".card{font-family:Arial;text-align:left;font-size:20px}.anki-keyword{color:#b45309;background:#fef3c7}")
    package_deck = genanki.Deck(2000000000 + deck["id"], "GradeLogy::" + deck["title"])
    for card in cards:
        front, back, tags = export_fields(deck, card)
        package_deck.add_note(genanki.Note(model=model, fields=[front, back], tags=tags.split(),
                                          guid=genanki.guid_for("gradelogy-public-anki", deck["id"], card["id"])))
    with tempfile.TemporaryDirectory(prefix="anki-export-", dir=cfg.get("EXPORT_DIR")) as scratch:
        path = Path(scratch) / "deck.apkg"
        genanki.Package(package_deck).write_to_file(str(path))
        return path.read_bytes()
