"""公共 Anki 卡片查重：标准题干指纹、文本相似度和章节关键词交集。"""
import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher
from html.parser import HTMLParser

from db import get_db


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def normalize_front(value):
    parser = _TextParser()
    parser.feed(str(value or ""))
    parser.close()
    text = unicodedata.normalize("NFKC", "".join(parser.parts)).casefold()
    text = re.sub(r"^\s*(?:【[^】]*】\s*)+", "", text)
    # 所有 Unicode 标点（含中文）、分隔符与控制字符；保留公式符号。
    return "".join(c for c in text if not c.isspace() and unicodedata.category(c)[0] not in "PZC")


def front_fingerprint(value):
    text = normalize_front(value)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _keywords(card):
    raw = card.get("keywords", card.get("keywords_json", []))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = re.split(r"[,，\n]", raw)
    if not isinstance(raw, list):
        return set()
    return {text for text in (normalize_front(k) for k in raw) if text}


def _compare(incoming, existing, incoming_keywords=None):
    left, right = incoming["normalized_front_text"], existing["normalized_front_text"]
    if left and incoming["normalized_front_hash"] == existing["normalized_front_hash"]:
        return "exact", 1.0
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    # 长度上界先筛掉不可能达到阈值的题干，避免无用的二次方比较。
    similarity = matcher.ratio() if matcher.real_quick_ratio() >= 0.5 else 0.0
    if similarity >= 0.75:
        return "high", min(similarity, 0.99)
    if similarity >= 0.5:
        return "overlap", similarity
    if incoming.get("chapter_path") and incoming["chapter_path"] == existing.get("chapter_path"):
        a = incoming_keywords if incoming_keywords is not None else _keywords(incoming)
        b = existing["_keywords"] if "_keywords" in existing else _keywords(existing)
        # 交集 / 较小集合：同一考点的较短关键词列表也能被识别。
        ratio = len(a & b) / min(len(a), len(b)) if a and b else 0.0
        if ratio >= 0.6:
            return "overlap", similarity
    return "unique", similarity


def check_cards_duplicates(subject, grade_term, incoming_cards, target_deck_id=None, *, db=None):
    """检索同学科全部公共卡片；匹配中包含原卡内容与版本供人工确认。

    批次内重复同样可见（incoming_index），但只能跳过/新增，不能覆盖未入库卡。
    db 可注入离线连接；默认使用当前请求的数据库。
    """
    db = db if db is not None else get_db()
    existing = [dict(row) for row in db.execute(
        "SELECT c.*,d.title AS deck_title,d.grade_term FROM anki_cards c "
        "JOIN anki_decks d ON d.id=c.deck_id WHERE d.subject=?", (subject,))]
    by_id = {row["id"]: row for row in existing}
    for row in existing:
        row["_keywords"] = _keywords(row)
    result = []
    rank = {"unique": 0, "overlap": 1, "high": 2, "exact": 3}
    for index, raw in enumerate(incoming_cards):
        card = dict(raw)
        card["normalized_front_text"], card["normalized_front_hash"] = front_fingerprint(
            card.get("front_html", card.get("front", "")))
        incoming_keywords = _keywords(card)
        # 指纹查询使用 idx_anki_front_hash；相似度仍覆盖全部同学科资源。
        exact_ids = {row[0] for row in db.execute(
            "SELECT c.id FROM anki_cards c JOIN anki_decks d ON d.id=c.deck_id "
            "WHERE c.normalized_front_hash=? AND d.subject=?",
            (card["normalized_front_hash"], subject))}
        candidates = [by_id[cid] for cid in exact_ids]
        candidates.extend(row for row in existing if row["id"] not in exact_ids)
        candidates.extend(dict(row, id=None, incoming_index=i, deck_id=target_deck_id,
                               grade_term=grade_term, deck_title="本次待确认批次")
                          for i, row in enumerate(result))
        matches = []
        for other in candidates:
            status, similarity = _compare(card, other, incoming_keywords)
            if status == "unique":
                continue
            match = {key: other.get(key) for key in (
                "deck_id", "deck_title", "front_html", "back_html", "ai_provider", "ai_model",
                "keywords_json", "easy_mistake_tip", "updated_at", "incoming_index")}
            match.update(card_id=other["id"], similarity=similarity, duplicate_status=status)
            match["version"] = card_version(other) if other["id"] is not None else ""
            match["_priority"] = (other.get("deck_id") == target_deck_id and target_deck_id is not None,
                                   other.get("grade_term") == grade_term)
            matches.append(match)
        matches.sort(key=lambda m: (rank[m["duplicate_status"]], *m["_priority"], m["similarity"]), reverse=True)
        for match in matches:
            match.pop("_priority")
        card["duplicate_status"] = max((m["duplicate_status"] for m in matches), key=rank.get, default="unique")
        card["matches"] = matches
        result.append(card)
    return result


def card_version(card):
    """完整内容签名，避免 CURRENT_TIMESTAMP 秒级碰撞漏掉并发编辑。"""
    fields = ("id", "deck_id", "card_type", "chapter_path", "front_html", "back_html",
              "keywords_json", "easy_mistake_tip", "kg_node_id", "ai_provider", "ai_model",
              "tags", "sort_order", "updated_at")
    data = json.dumps({key: card.get(key) for key in fields}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
