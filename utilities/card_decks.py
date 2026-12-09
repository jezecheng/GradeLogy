"""Validated deck metadata edits; card content and student schedules stay intact."""
from model_catalog import normalize_ai_attribution
from utilities.card_library_migration import migrate_public_anki_to_flashcards
from utilities.flashcards import STAGES
from utilities.time_utils import beijing_now_text


class DeckMetadataError(ValueError):
    pass


class DeckMetadataConflict(DeckMetadataError):
    pass


def _text(value, label, limit, required=False):
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise DeckMetadataError(f"{label}须为不含空字符、最多 {limit} 字的文本")
    value = value.strip()
    if required and not value:
        raise DeckMetadataError(f"{label}不能为空")
    return value


def normalize_deck_metadata(db, fields, original, *, public=False):
    """Only editable business fields are accepted; IDs, scope and versions are not."""
    title = "title" if public else "name"
    limits = {title: ("卡组名称", 200), "subject": ("学科", 40),
              "grade_term": ("年级册次", 80), "chapter_path": ("章节路径", 500),
              "ai_provider": ("AI 供应商", 80), "ai_model": ("AI 模型", 160)}
    if not public:
        limits.update(description=("说明", 200), stage=("学段", 20))
    values = {key: _text(fields.get(key, original[key]), label, limit,
                         required=key == title or (key == "subject" and
                                                   (public or original["source_anki_deck_id"])))
              for key, (label, limit) in limits.items()}
    badge = normalize_ai_attribution(values["ai_provider"], values["ai_model"])
    values.update(ai_provider=badge["provider"], ai_model=badge["model"])
    if not public:
        if values["stage"] and values["stage"] not in STAGES and values["stage"] != original["stage"]:
            raise DeckMetadataError("学段无效")
        values["course_id"] = original["course_id"]
        if "course_id" in fields:
            raw = _text(fields["course_id"], "课程", 20)
            if raw and (not raw.isascii() or not raw.isdigit() or int(raw) <= 0):
                raise DeckMetadataError("课程无效")
            values["course_id"] = int(raw) if raw else None
            if values["course_id"] and not db.execute(
                    "SELECT 1 FROM courses WHERE id=?", (values["course_id"],)).fetchone():
                raise DeckMetadataError("课程不存在")
        if values["name"] != original["name"] and db.execute(
                "SELECT 1 FROM flashcard_decks WHERE scope='system' AND name=? AND id<>?",
                (values["name"], original["id"])).fetchone():
            raise DeckMetadataError("已有同名系统卡组")
    return values


def update_system_deck_metadata(db, deck_id, fields, version):
    """Caller owns the transaction. Keep Anki-origin metadata in sync at both ends."""
    row = db.execute("SELECT * FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)).fetchone()
    if not row:
        raise DeckMetadataError("系统卡组不存在")
    original = dict(row)
    if version != original["version"]:
        raise DeckMetadataConflict("卡组已被修改，请刷新后重新编辑")
    values = normalize_deck_metadata(db, fields, original)
    if all(original[key] == value for key, value in values.items()):
        return
    now = beijing_now_text()
    db.execute("SAVEPOINT system_deck_metadata")
    try:
        source_id = original["source_anki_deck_id"]
        if source_id:
            source = db.execute("SELECT * FROM anki_decks WHERE id=?", (source_id,)).fetchone()
            if not source:
                raise DeckMetadataError("公共 Anki 来源卡组不存在，请先核对来源")
            shared = {"title": values["name"], "is_published": int(original["status"] == "published"),
                      **{key: values[key] for key in (
                "subject", "grade_term", "chapter_path", "ai_provider", "ai_model")}}
            if any(source[key] != value for key, value in shared.items()):
                db.execute("UPDATE anki_decks SET " + ",".join(key + "=?" for key in shared) +
                           ",updated_at=? WHERE id=?", [*shared.values(), now, source_id])
                # Update the source snapshot as well, so later imports do not
                # undo this edit. Stable card/state identities are preserved.
                migrate_public_anki_to_flashcards(db, source_deck_ids=[source_id])
        db.execute("UPDATE flashcard_decks SET " + ",".join(key + "=?" for key in values) +
                   ",status=?,version=?,updated_at=? WHERE id=? AND scope='system'",
                   [*values.values(), original["status"], original["version"] + 1, now, deck_id])
        db.execute("RELEASE system_deck_metadata")
    except BaseException:
        db.execute("ROLLBACK TO system_deck_metadata")
        db.execute("RELEASE system_deck_metadata")
        raise
