"""公共 Anki 使用合成数据和隔离 SQLite；不调用模型或真实教学数据。"""
import csv
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path

import pytest

import app as a
from model_catalog import normalize_ai_attribution
from utilities import anki
from utilities.anki_dedup import card_version, check_cards_duplicates, front_fingerprint
from utilities.card_library_migration import migrate_public_anki_to_flashcards

CSRF = {"_csrf": "regression-token"}


@pytest.fixture
def anki_app(teaching_app):
    teaching_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    teaching_app.config["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET must_change_password=0 WHERE id=1")
        db.execute("INSERT INTO knowledge_graphs(id,subject,name,created_by) VALUES(70,'道德与法治','道德与法治-CN-Math-Taxonomy',1)")
        db.execute("INSERT INTO kg_nodes(id,graph_id,name,normalized) VALUES(71,70,'党的主张和人民意志的统一','党的主张和人民意志的统一')")
        db.commit()
    return teaching_app


def payload(cards=None, **metadata):
    return {"title": "八下道法·公共宪法牌组", "subject": "道德与法治", "grade_term": "八年级下册",
            "ai_provider": "google", "ai_model": "Gemini",
            "cards": cards or [{"front": "我国宪法的基本原则是什么？", "answer_points": ["国家的一切权力属于人民。"],
                               "keywords": ["一切权力", "人民"], "easy_mistake_tip": "注意区分国家性质与根本制度",
                               "chapter_path": "第一单元::第一课::第1框_党的主张和人民意志的统一", "tags": "道法 宪法"}],
            **metadata}


def preview(client, data, **fields):
    response = client.post("/anki/preview", data={**CSRF, "content": json.dumps(data, ensure_ascii=False), **fields})
    assert response.status_code == 200, response.get_data(as_text=True)
    token = re.search(r'name="token" value="([a-f0-9]{64})"', response.get_data(as_text=True)).group(1)
    return token, response


def commit(client, token, actions, **fields):
    data = {**CSRF, "token": token, "confirmed": "1", "card_count": str(len(actions)), **fields}
    for i, action in enumerate(actions):
        if isinstance(action, tuple):
            data[f"card_{i}_action"], data[f"card_{i}_target_card_id"] = action
        else:
            data[f"card_{i}_action"] = action
    return client.post("/anki/commit", data=data)


def import_deck(client, data=None):
    token, _ = preview(client, data or payload())
    response = commit(client, token, ["insert"] * len((data or payload())["cards"]))
    assert response.status_code == 302, response.get_data(as_text=True)
    return response


def rows(application, table):
    with application.app_context():
        return [dict(r) for r in a.get_db().execute("SELECT * FROM " + table + " ORDER BY id")]


def test_fingerprint_ignores_html_punctuation_whitespace_and_chapter_prefix():
    a_text, a_hash = front_fingerprint("<b>【八下·宪法】我国 宪法</b>的基本原则是什么？！")
    b_text, b_hash = front_fingerprint("我国宪法的基本原则是什么?")
    assert (a_text, a_hash) == (b_text, b_hash)
    assert front_fingerprint("【第一单元】【第一课】<span>ABC，人民&nbsp;权利。</span>")[0] == "abc人民权利"


def test_exact_high_overlap_subject_scope_and_batch_duplicates(anki_app, client_for):
    teacher = client_for(2)
    import_deck(teacher)
    with anki_app.app_context():
        db = a.get_db()
        cards = [anki.normalize_card({"front": f, "back": "答案", "keywords": ["一切权力", "人民"],
                                     "chapter_path": payload()["cards"][0]["chapter_path"]}) for f in (
            "【八下】<b>我国宪法的基本原则是什么</b>?!", "我国宪法规定的基本原则是什么？", "苹果香蕉橘子", "苹果香蕉橘子！")]
        checked = check_cards_duplicates("道德与法治", "八年级下册", cards, 1, db=db)
        assert [c["duplicate_status"] for c in checked] == ["exact", "high", "overlap", "exact"]
        assert checked[0]["matches"][0]["similarity"] == 1.0
        assert 0.75 <= checked[1]["matches"][0]["similarity"] <= 0.99
        assert checked[3]["matches"][0]["incoming_index"] == 2
        match = checked[0]["matches"][0]
        assert {"card_id", "deck_title", "front_html", "back_html", "ai_provider", "ai_model", "similarity"} <= set(match)
        assert check_cards_duplicates("物理", "八年级下册", cards[:1], db=db)[0]["duplicate_status"] == "unique"
        plan = db.execute("EXPLAIN QUERY PLAN SELECT id FROM anki_cards WHERE normalized_front_hash=?", (cards[0]["normalized_front_hash"],)).fetchall()
        assert any("idx_anki_front_hash" in str(tuple(r)) for r in plan)


def test_preview_no_resource_writes_commit_links_graph_and_cleans_token(anki_app, client_for):
    teacher = client_for(2)
    token, response = preview(teacher, payload())
    assert not rows(anki_app, "anki_decks") and not rows(anki_app, "anki_cards")
    assert "gemini.svg" in response.get_data(as_text=True)
    assert "Google · Gemini" in response.get_data(as_text=True)
    assert teacher.post("/anki/commit", data={**CSRF, "token": token, "card_count": "1", "card_0_action": "insert"}).status_code == 400
    result = commit(teacher, token, ["insert"])
    assert result.status_code == 302
    deck, card = rows(anki_app, "anki_decks")[0], rows(anki_app, "anki_cards")[0]
    assert deck["kg_graph_id"] == 70 and card["kg_node_id"] == 71
    assert deck["created_by"] == 2 and deck["is_published"] == 1
    assert card["ai_provider"] == "google" and card["ai_model"] == "Gemini"
    assert not (Path(anki_app.config["DATA_DIR"]) / "anki_staging" / (token + ".json")).exists()
    assert commit(teacher, token, ["insert"]).status_code == 409
    assert not rows(anki_app, "ai_operations")
    assert teacher.get(result.location).status_code == 200


@pytest.mark.parametrize("card_type", list(anki.CARD_TYPES))
def test_supported_card_types_preview_commit_and_unified_sync(anki_app, client_for, card_type):
    teacher = client_for(2)
    with anki_app.app_context():
        db = a.get_db()
        migrate_public_anki_to_flashcards(db)
        db.commit()
    data = payload([{
        "card_id": "SYNTHETIC-01", "card_tier": "golden", "batch_id": "synthetic_batch",
        "card_type": card_type, "front": "合成历史题：如何分析文明交流？",
        "answer_points": ["结合时代背景。", r"陆路 $\rightarrow$ 海路。"],
        "chapter_path": "合成历史::文明交流", "keywords": ["时代背景", "文明交流"],
        "easy_mistake_tip": "结合材料分析。", "tags": "历史::合成 卡型::测试",
        "source_evidence": [{"exam": "合成试卷", "question_no": "1"}],
    }], subject="历史", grade_term="六至九年级（五·四学制六册全覆盖）",
       version_meta={"total_cards": 1})
    token, response = preview(teacher, data)
    assert anki.CARD_TYPES[card_type] in response.get_data(as_text=True)
    assert not rows(anki_app, "anki_cards")
    assert commit(teacher, token, ["insert"]).status_code == 302
    source = rows(anki_app, "anki_cards")[0]
    assert source["card_type"] == card_type
    assert source["back_html"] == r"<ol><li>结合时代背景。</li><li>陆路 $\rightarrow$ 海路。</li></ol>"
    assert source["ai_provider"] == "google" and source["ai_model"] == "Gemini"
    assert source["tags"] == data["cards"][0]["tags"]
    with anki_app.app_context():
        canonical = a.get_db().execute(
            "SELECT * FROM flashcards WHERE source_anki_card_id=?", (source["id"],)
        ).fetchone()
        assert canonical["card_type"] == card_type
        assert canonical["back_html"] == source["back_html"]


def test_merged_28_card_batch_accepts_history_card_types(anki_app, client_for):
    baseline_types = [
        "methodology_template", "concept_location", "dimension_list", "concept_location",
        "dimension_list", "concept_location", "dimension_list", "dimension_list",
        "dimension_list", "dimension_list", "misconception_diff", "dimension_list",
        "dimension_list", "dimension_list", "concept_location", "concept_location",
    ]
    mock_types = [
        "methodology_template", "methodology_template", "thematic_synthesis", "thematic_synthesis",
        "thematic_synthesis", "thematic_synthesis", "thematic_synthesis", "thematic_synthesis",
        "methodology_template", "thematic_synthesis", "thematic_synthesis", "thematic_synthesis",
    ]
    data = payload([
        {"card_id": f"SYNTHETIC-{i:02d}", "card_type": card_type,
         "front": f"合成历史问题{i}：如何解释材料？", "answer_points": [f"合成答案{i}。"]}
        for i, card_type in enumerate(baseline_types + mock_types, 1)
    ], subject="历史", version_meta={"total_cards": 28, "baseline_seed_cards": 16})
    teacher = client_for(2)
    token, _ = preview(teacher, data)
    assert commit(teacher, token, ["insert"] * 28).status_code == 302
    cards = rows(anki_app, "anki_cards")
    assert len(cards) == 28
    assert [c["card_type"] for c in cards] == baseline_types + mock_types


def test_import_help_lists_supported_card_types(anki_app, client_for):
    page = client_for(2).get("/anki/import").get_data(as_text=True)
    for key, label in anki.CARD_TYPES.items():
        assert key in page and label in page
    assert r"\\rightarrow" in page


def test_public_anki_writes_sync_to_unified_catalog_after_cutover(
        anki_app, client_for, route_url):
    teacher = client_for(2)
    import_deck(teacher)
    source_deck, source_card = rows(anki_app, "anki_decks")[0], rows(anki_app, "anki_cards")[0]

    with anki_app.app_context():
        db = a.get_db()
        # Pre-cutover imports stay in the source catalog; no hidden duplicate shadow rows.
        assert db.execute(
            "SELECT 1 FROM flashcard_decks WHERE source_anki_deck_id=?", (source_deck["id"],)
        ).fetchone() is None
        migrate_public_anki_to_flashcards(db)
        db.commit()
        target_deck = db.execute(
            "SELECT id,version FROM flashcard_decks WHERE source_anki_deck_id=?",
            (source_deck["id"],),
        ).fetchone()
        target_card = db.execute(
            "SELECT id FROM flashcards WHERE source_anki_card_id=?", (source_card["id"],)
        ).fetchone()
        target_card_id = target_card["id"]
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,interval_days,reps) "
            "VALUES(3,?,'review',7,4)", (target_card_id,),
        )
        db.commit()

    update = payload([{
        "front": source_card["front_html"],
        "back": "更新后的合成答案",
        "keywords": ["人民权力"],
        "easy_mistake_tip": "迁移同步测试",
    }])
    token, _ = preview(teacher, update, target_deck_id=str(source_deck["id"]))
    assert commit(teacher, token, [("overwrite", source_card["id"])]).status_code == 302

    with anki_app.app_context():
        db = a.get_db()
        synced = db.execute(
            "SELECT id,back_html,easy_mistake_tip FROM flashcards WHERE source_anki_card_id=?",
            (source_card["id"],),
        ).fetchone()
        state = db.execute(
            "SELECT reps,interval_days FROM student_flashcard_states "
            "WHERE student_id=3 AND card_id=?", (target_card_id,),
        ).fetchone()
        version = db.execute(
            "SELECT version FROM flashcard_decks WHERE id=?", (target_deck["id"],)
        ).fetchone()[0]
    assert synced["id"] == target_card_id
    assert synced["back_html"] == "更新后的合成答案"
    assert synced["easy_mistake_tip"] == "迁移同步测试"
    assert tuple(state) == (4, 7)
    assert version == target_deck["version"] + 1

    unpublished = teacher.post(route_url("anki.publish", deck_id=source_deck["id"]),
                               data={**CSRF, "is_published": "0"})
    assert unpublished.status_code == 302
    with anki_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT status FROM flashcard_decks WHERE id=?", (target_deck["id"],)
        ).fetchone()[0] == "draft"
        assert db.execute(
            "SELECT reps FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (target_card_id,),
        ).fetchone()[0] == 4


def test_incremental_insert_overwrite_skip_preserves_progress(anki_app, client_for, route_url):
    teacher, student = client_for(2), client_for(3)
    import_deck(teacher)
    original = rows(anki_app, "anki_cards")[0]
    student.post(route_url("anki.progress", card_id=original["id"]), data={**CSRF, "status": "mastered"})
    progress = rows(anki_app, "student_anki_progress")[0]
    update = payload([
        {"front": original["front_html"], "back": "国家的一切权力属于人民，更新答案", "ai_model": "DeepSeek-V4.1"},
        {"front": "国家根本制度是什么？", "back": "社会主义制度"},
        {"front": original["front_html"], "back": "应跳过的重复内容"}])
    token, response = preview(teacher, update, target_deck_id="1")
    assert "完全重复" in response.get_data(as_text=True)
    assert commit(teacher, token, [("overwrite", original["id"]), "insert", "skip"]).status_code == 302
    cards = rows(anki_app, "anki_cards")
    assert len(cards) == 2 and cards[0]["id"] == original["id"]
    assert cards[0]["ai_provider"] == "deepseek" and cards[0]["ai_model"] == "DeepSeek-V4.1"
    assert cards[0]["created_at"] == original["created_at"]
    assert rows(anki_app, "student_anki_progress")[0] == progress
    assert "应跳过" not in json.dumps(cards, ensure_ascii=False)
    assert len(rows(anki_app, "anki_decks")) == 1


def test_transaction_rolls_back_overwrite_when_later_insert_fails(anki_app, client_for):
    teacher = client_for(2)
    import_deck(teacher)
    before = rows(anki_app, "anki_cards")
    token, _ = preview(teacher, payload([{"front": before[0]["front_html"], "back": "改写"},
                                       {"front": "完全不同新卡", "back": "故意失败"}]), target_deck_id="1")
    with anki_app.app_context():
        db = a.get_db()
        db.execute("CREATE TRIGGER fail_anki_insert BEFORE INSERT ON anki_cards BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        db.commit()
    assert commit(teacher, token, [("overwrite", before[0]["id"]), "insert"]).status_code == 500
    assert rows(anki_app, "anki_cards") == before
    with anki_app.app_context():
        a.get_db().execute("DROP TRIGGER fail_anki_insert")
        a.get_db().commit()
    assert commit(teacher, token, [("overwrite", before[0]["id"]), "insert"]).status_code == 302


def test_invalid_target_rolls_back_and_cross_session_tokens_are_rejected(anki_app, client_for):
    teacher = client_for(2)
    token, _ = preview(teacher, payload([{"front": "新增卡", "back": "答案"}, {"front": "另一卡", "back": "答案"}]))
    assert commit(client_for(6), token, ["insert", "insert"]).status_code == 400
    assert commit(client_for(2), token, ["insert", "insert"]).status_code == 400
    assert commit(teacher, token, ["insert", ("overwrite", 999)]).status_code == 400
    assert not rows(anki_app, "anki_decks") and not rows(anki_app, "anki_cards")
    assert commit(teacher, token, ["insert", "skip"]).status_code == 302


def test_stale_snapshot_and_new_duplicates_require_repreview(anki_app, client_for):
    teacher, other = client_for(2), client_for(6)
    import_deck(teacher)
    original = rows(anki_app, "anki_cards")[0]
    token, _ = preview(teacher, payload(), target_deck_id="1")
    with anki_app.app_context():
        db = a.get_db()
        # 不改 updated_at，内容签名仍应检测到冲突。
        db.execute("UPDATE anki_cards SET back_html='并发教师改动' WHERE id=1")
        db.commit()
    assert commit(teacher, token, [("overwrite", original["id"])]).status_code == 409
    assert rows(anki_app, "anki_cards")[0]["back_html"] == "并发教师改动"
    fresh_token, _ = preview(teacher, payload([{"front": "国家根本制度是什么？", "back": "社会主义制度"}]), target_deck_id="1")
    import_deck(other, payload([{"front": "国家根本制度是什么？", "back": "社会主义制度"}], title="其他公共牌组"))
    response = commit(teacher, fresh_token, ["insert"])
    assert response.status_code == 409 and "新的" in response.get_data(as_text=True)
    rechecked = teacher.post("/anki/repreview", data={**CSRF, "token": fresh_token, "card_count": "1", "card_0_action": "skip"})
    assert rechecked.status_code == 200 and "完全重复" in rechecked.get_data(as_text=True)
    assert commit(teacher, fresh_token, ["insert"]).status_code == 409


def test_edited_front_creates_new_duplicate_and_cannot_bypass_preview(anki_app, client_for):
    teacher = client_for(2)
    import_deck(teacher)
    token, _ = preview(teacher, payload([{"front": "完全不同独立题干", "back": "答案"}]))
    response = commit(teacher, token, ["insert"], card_0_front_html=payload()["cards"][0]["front"])
    assert response.status_code == 409
    assert len(rows(anki_app, "anki_decks")) == len(rows(anki_app, "anki_cards")) == 1


def test_stage_expiration_and_atomic_claim(anki_app, client_for):
    teacher = client_for(2)
    token, _ = preview(teacher, payload())
    path = Path(anki_app.config["DATA_DIR"]) / "anki_staging" / (token + ".json")
    data = json.loads(path.read_text())
    with anki_app.app_context():
        with anki.consume_stage(token, data["user_id"], data["session_id"]):
            with pytest.raises(anki.AnkiConflict):
                anki.load_stage(token, data["user_id"], data["session_id"])
    token, _ = preview(teacher, payload())
    path = path.parent / (token + ".json")
    data = json.loads(path.read_text())
    data["expires_at"] = 0
    path.write_text(json.dumps(data))
    assert commit(teacher, token, ["insert"]).status_code == 409
    assert not path.exists()


@pytest.mark.parametrize("provider,model,expected,logo", [
    ("google", "Gemini", "Google · Gemini", "gemini.svg"),
    ("proxy", "gEmInI-3-Pro", "Google · gEmInI-3-Pro", "gemini.svg"),
    ("deepseek", "DeepSeek-V4.1", "DeepSeek · DeepSeek-V4.1", "deepseek.svg"),
    ("", "GPT-5", "OpenAI · GPT-5", "openai.svg"),
    ("", "Claude Sonnet", "Anthropic · Claude Sonnet", "claude.svg"),
    ("qwen", "Qwen3", "阿里云通义 · Qwen3", "qwen.svg"),
    ("glm", "GLM-5", "智谱 AI · GLM-5", "zhipu.svg"),
    ("kimi", "Kimi K3", "月之暗面 Kimi · Kimi K3", "kimi.svg"),
    ("manual", "", "教师手工录入", "generic.svg"),
])
def test_shared_badge_normalization_and_rendering(anki_app, provider, model, expected, logo):
    assert normalize_ai_attribution(provider, model)["label"] == expected
    with anki_app.test_request_context():
        template = anki_app.jinja_env.from_string("{% from '_ai_marks.html' import render_ai_badge %}{{ render_ai_badge(provider, model) }}")
        rendered = template.render(provider=provider, model=model)
        assert expected in rendered and logo in rendered


def test_public_visibility_subscription_isolation_progress_and_unpublish(anki_app, client_for, route_url):
    teacher = client_for(2)
    import_deck(teacher)
    card = rows(anki_app, "anki_cards")[0]
    for uid in (3, 4, 5):
        student = client_for(uid)
        assert "公共宪法牌组" in student.get("/anki").get_data(as_text=True)
        assert student.get(route_url("anki.study", deck_id=1)).status_code == 200
        for _ in range(2):
            assert student.post(route_url("anki.subscription", deck_id=1), data={**CSRF, "action": "subscribe"}).status_code == 302
    assert len(rows(anki_app, "student_anki_subscriptions")) == 3
    student = client_for(3)
    student.post(route_url("anki.progress", card_id=card["id"]), data={**CSRF, "status": "learning"})
    student.post(route_url("anki.progress", card_id=card["id"]), data={**CSRF, "status": "mastered", "student_id": "5"})
    progress = rows(anki_app, "student_anki_progress")
    assert len(progress) == 1 and progress[0]["student_id"] == 3 and progress[0]["review_count"] == 2
    assert progress[0]["last_reviewed_at"] and progress[0]["next_review_at"]
    student.post(route_url("anki.subscription", deck_id=1), data={**CSRF, "action": "unsubscribe"})
    assert len(rows(anki_app, "student_anki_subscriptions")) == 2
    assert rows(anki_app, "student_anki_progress") == progress
    page = student.get(route_url("anki.study", deck_id=1)).get_data(as_text=True)
    assert "anki-keyword" in page and "易错提示" in page and "Google · Gemini" in page
    assert "已掌握 1 / 1" in student.get("/anki").get_data(as_text=True)
    assert "已掌握 0 / 1" in client_for(5).get("/anki").get_data(as_text=True)
    teacher.post(route_url("anki.publish", deck_id=1), data={**CSRF, "is_published": "0"})
    assert "公共宪法牌组" not in student.get("/anki").get_data(as_text=True)
    for endpoint, values in (("anki.study", {"deck_id": 1}), ("anki.export", {"deck_id": 1, "format": "tsv"})):
        assert student.get(route_url(endpoint, **values)).status_code == 404
    assert student.post(route_url("anki.progress", card_id=card["id"]), data={**CSRF, "status": "mastered"}).status_code == 404
    assert teacher.get(route_url("anki.export", deck_id=1, format="tsv")).status_code == 200
    with anki_app.app_context():
        for table in ("anki_decks", "anki_cards"):
            assert "student_id" not in {r[1] for r in a.get_db().execute(f"PRAGMA table_info({table})")}
        a.get_db().execute("UPDATE users SET active=0 WHERE id=5")
        a.get_db().commit()
    assert client_for(5).get("/anki").status_code == 302


def test_unified_card_entry_redirects_legacy_catalog_and_blocks_parallel_new_decks(
        anki_app, client_for):
    anki_app.config["UNIFIED_CARD_LIBRARY_ENTRY"] = True
    anki_app.config["GRADELOGY_SETTINGS"]["UNIFIED_CARD_LIBRARY_ENTRY"] = True
    teacher = client_for(2)
    student = client_for(3)
    old_teacher_index = teacher.get("/anki")
    assert old_teacher_index.status_code == 302
    assert old_teacher_index.headers["Location"].startswith("/admin/flashcards")
    old_student_index = student.get("/anki")
    assert old_student_index.status_code == 302
    assert old_student_index.headers["Location"].startswith("/student/cards")
    assert teacher.get("/anki/import").headers["Location"].startswith("/admin/flashcards")
    assert teacher.post("/anki/preview", data={
        **CSRF, "title": "不得新建的平行 Anki 组", "content": json.dumps(payload()),
    }).status_code == 410
    manager = teacher.get("/admin/flashcards").get_data(as_text=True)
    assert "公共 Anki 卡片库" not in manager
    assert not rows(anki_app, "anki_decks")
    with anki_app.app_context():
        assert not a.get_db().execute(
            "SELECT 1 FROM flashcard_migrations WHERE name=?",
            ("public_anki_to_flashcards_v1",),
        ).fetchone()


def test_tsv_and_apkg_keep_attribution_and_stable_guid(anki_app, client_for, route_url, tmp_path):
    teacher, student = client_for(2), client_for(5)
    import_deck(teacher)
    response = student.get(route_url("anki.export", deck_id=1, format="tsv"))
    assert response.status_code == 200 and "attachment" in response.headers["Content-Disposition"]
    text = response.data.decode("utf-8")
    assert "#html:true" in text and "[AI 生成: Google · Gemini]" in text
    tsv_rows = list(csv.reader(io.StringIO(text), delimiter="\t"))[3:]
    assert len(tsv_rows) == 1 and len(tsv_rows[0]) == 3 and tsv_rows[0][2] == "道法 宪法"
    assert "八年级下册" in tsv_rows[0][0] and "易错提示" in tsv_rows[0][1]
    guids = []
    for _ in range(2):
        response = student.get(route_url("anki.export", deck_id=1, format="apkg"))
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            assert {"collection.anki2", "media"} <= set(archive.namelist())
            assert json.loads(archive.read("media")) == {}
            path = tmp_path / "collection.anki2"
            path.write_bytes(archive.read("collection.anki2"))
        with sqlite3.connect(path) as db:
            note = db.execute("SELECT guid,flds,tags FROM notes").fetchone()
            assert "[AI 生成: Google · Gemini]" in note[1]
            assert len(note[1].split("\x1f")) == 2 and "道法" in note[2]
            assert db.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 1
            guids.append(note[0])
    assert guids[0] == guids[1]
    # 导出的标准 Anki TSV 也能重新进入人工查重工作台。
    response = teacher.post("/anki/preview", data={**CSRF, "target_deck_id": "1", "content": text})
    assert response.status_code == 200 and "完全重复" in response.get_data(as_text=True)


def test_upload_json_tsv_override_and_html_safety(anki_app, client_for):
    teacher = client_for(2)
    response = teacher.post("/anki/preview", data={**CSRF, "title": "TSV 导入", "ai_provider": "google", "ai_model": "Gemini",
        "file": (io.BytesIO('正面\t背面\t标签\n<b onclick="bad()">测试</b><script>bad()</script>\t答案\t道法\n'.encode()), "cards.tsv")})
    assert response.status_code == 200
    token = re.search(r'name="token" value="([a-f0-9]{64})"', response.get_data(as_text=True)).group(1)
    assert commit(teacher, token, ["insert"]).status_code == 302
    card = rows(anki_app, "anki_cards")[0]
    assert "<script" not in card["front_html"] and "onclick=" not in card["front_html"]
    assert (card["ai_provider"], card["ai_model"]) == ("google", "Gemini")
    response = teacher.post("/anki/preview", data={**CSRF, "ai_provider": "manual",
        "file": (io.BytesIO(json.dumps(payload(), ensure_ascii=False).encode()), "cards.json")})
    assert response.status_code == 200 and "教师手工录入" in response.get_data(as_text=True)
    for data in ("{broken", "question without tabs", "[]"):
        assert teacher.post("/anki/preview", data={**CSRF, "content": data}).status_code == 400


def test_single_card_edit_duplicate_confirmation_and_stable_progress(anki_app, client_for, route_url):
    teacher = client_for(2)
    import_deck(teacher, payload([{"front": "我国宪法的基本原则是什么？", "back": "人民"},
                                 {"front": "国家根本制度是什么？", "back": "社会主义制度"}]))
    first, second = rows(anki_app, "anki_cards")
    with anki_app.app_context():
        version = card_version(first)
    response = teacher.post(route_url("anki.update_card", card_id=first["id"]), data={**CSRF, "version": version,
        "front_html": second["front_html"], "back_html": "编辑后的新答案", "ai_provider": "google", "ai_model": "Gemini 3 Pro"})
    assert response.status_code == 409
    assert rows(anki_app, "anki_cards")[0] == first
    token = re.search(r'name="token" value="([a-f0-9]{64})"', response.get_data(as_text=True)).group(1)
    assert commit(teacher, token, [("overwrite", first["id"])]).status_code == 302
    updated = rows(anki_app, "anki_cards")[0]
    assert updated["id"] == first["id"] and updated["ai_model"] == "Gemini 3 Pro"
    assert teacher.post(route_url("anki.update_card", card_id=first["id"]), data={**CSRF, "version": version, "back_html": "过期修改"}).status_code == 409


def test_roles_csrf_and_no_json_write_api(anki_app, client_for, route_url):
    teacher, student = client_for(2), client_for(3)
    assert student.post("/anki/preview", data={**CSRF, "content": json.dumps(payload())}).status_code == 403
    assert student.post("/anki/commit", data={**CSRF, "token": "f" * 64}).status_code == 403
    assert teacher.post("/anki/preview", json=payload(), headers={"X-CSRF-Token": "regression-token"}).status_code == 415
    assert teacher.post("/anki/preview", data={"content": json.dumps(payload())}).status_code == 302
    assert not rows(anki_app, "anki_cards")
    import_deck(client_for(1))
    assert student.post(route_url("anki.publish", deck_id=1), data={**CSRF, "is_published": "0"}).status_code == 403
    assert student.post(route_url("anki.update_card", card_id=1), data={**CSRF}).status_code == 403
    assert teacher.post(route_url("anki.subscription", deck_id=1), data={**CSRF, "action": "subscribe"}).status_code == 403
    assert teacher.post(route_url("anki.progress", card_id=1), data={**CSRF, "status": "mastered"}).status_code == 403
    assert student.post(route_url("anki.progress", card_id=1), data={**CSRF, "status": "invalid"}).status_code == 400
    assert student.get("/anki?subject=物理").status_code == 200
    assert "公共宪法牌组" not in student.get("/anki?subject=物理").get_data(as_text=True)
    assert all(str(r).startswith("/anki") for r in anki_app.url_map.iter_rules() if r.endpoint.startswith("anki."))


def test_schema_idempotent_and_delete_cascades_without_foreign_keys(anki_app, client_for, route_url):
    teacher, student = client_for(2), client_for(3)
    import_deck(teacher)
    student.post(route_url("anki.subscription", deck_id=1), data={**CSRF, "action": "subscribe"})
    student.post(route_url("anki.progress", card_id=1), data={**CSRF, "status": "learning"})
    with anki_app.app_context():
        db = a.get_db()
        from db import SCHEMA
        db.executescript(SCHEMA)
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.execute("DELETE FROM anki_decks WHERE id=1")
        db.commit()
    assert not rows(anki_app, "anki_cards")
    assert not rows(anki_app, "student_anki_progress")
    assert not rows(anki_app, "student_anki_subscriptions")


def test_all_skipped_does_not_create_empty_deck(anki_app, client_for):
    teacher = client_for(2)
    token, _ = preview(teacher, payload())
    result = commit(teacher, token, ["skip"])
    assert result.status_code == 302 and result.location.endswith("/anki")
    assert not rows(anki_app, "anki_decks") and not rows(anki_app, "anki_cards")


def test_single_unique_micro_edit_and_edited_insert_keep_latest_ai(anki_app, client_for, route_url):
    teacher, student = client_for(2), client_for(3)
    import_deck(teacher)
    original = rows(anki_app, "anki_cards")[0]
    student.post(route_url("anki.progress", card_id=1), data={**CSRF, "status": "learning"})
    before_progress = rows(anki_app, "student_anki_progress")
    response = teacher.post(route_url("anki.update_card", card_id=1), data={**CSRF,
        "version": card_version(original), "back_html": "新的人工核对答案", "keywords": "新的,答案",
        "ai_provider": "deepseek", "ai_model": "DeepSeek-V4.1"})
    assert response.status_code == 302
    updated = rows(anki_app, "anki_cards")[0]
    assert updated["id"] == original["id"] and updated["ai_provider"] == "deepseek"
    assert json.loads(updated["keywords_json"]) == ["新的", "答案"]
    assert rows(anki_app, "student_anki_progress") == before_progress
    token, _ = preview(teacher, payload([{"front": "完全不同的新卡设问", "back": "新答案"}]), target_deck_id="1")
    assert commit(teacher, token, ["insert"], card_0_back_html="教师修改后的新答案",
                  card_0_keywords="修改,答案", card_0_ai_provider="google", card_0_ai_model="Gemini 3 Pro").status_code == 302
    assert rows(anki_app, "anki_cards")[-1]["back_html"] == "教师修改后的新答案"


@pytest.mark.parametrize("invalid", [
    {"card_type": ["concept_location"]}, {"card_type": "unknown_type"},
    {"front": 42}, {"back": {"invalid": True}},
    {"keywords": [42]}, {"keywords": "[broken"}, {"answer_points": "not-an-array", "back": None},
    {"ai_provider": ["google"]}, {"front": "【第一单元】？"}, {"back": "<br>"},
])
def test_malformed_card_data_is_rejected_without_writes(anki_app, client_for, invalid):
    teacher = client_for(2)
    card = {"front": "有效问题", "back": "有效答案", **invalid}
    response = teacher.post("/anki/preview", data={**CSRF, "content": json.dumps(payload([card]))})
    assert response.status_code == 400
    assert not rows(anki_app, "anki_cards")


def test_single_card_only_ai_metadata_is_reflected_in_deck_badge(anki_app, client_for):
    teacher = client_for(2)
    data = {"title": "单卡署名牌组", "cards": [{"front": "测试问题", "back": "答案", "ai_model": "Gemini 3 Pro"}]}
    import_deck(teacher, data)
    deck = rows(anki_app, "anki_decks")[0]
    assert (deck["ai_provider"], deck["ai_model"]) == ("google", "Gemini 3 Pro")


def test_unselected_cards_stay_unselected_when_confirmation_has_errors(anki_app, client_for):
    teacher = client_for(2)
    token, _ = preview(teacher, payload([{"front": "第一张独立测试题", "back": "答案"},
                                       {"front": "第二张独立测试题", "back": "答案"}]))
    data = {**CSRF, "token": token, "confirmed": "1", "card_count": "2", "selection_present": "1",
            "card_0_action": "insert", "card_1_selected": "1", "card_1_action": "overwrite"}
    response = teacher.post("/anki/commit", data=data)
    assert response.status_code == 400
    checkbox = re.search(r'<input type="checkbox" name="card_0_selected"[^>]*>', response.get_data(as_text=True)).group()
    assert "checked" not in checkbox
    assert not rows(anki_app, "anki_cards")
    data["card_1_action"] = "insert"
    assert teacher.post("/anki/commit", data=data).status_code == 302
    assert len(rows(anki_app, "anki_cards")) == 1
