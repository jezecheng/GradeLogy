"""我的卡片：TSV 解析、HTML 消毒与导入/复习路由。"""
import app as a
from utilities import flashcards


def test_parse_tsv_skips_header_and_keeps_tags():
    text = "正面\t背面\t标签\n问题1\t答案1\t化学 滴定\n\n问题2\t答案2\n"
    cards, errors = flashcards.parse_tsv(text)

    assert errors == []
    assert [card["front"] for card in cards] == ["问题1", "问题2"]
    assert cards[0]["tags"] == "化学 滴定"
    assert cards[1]["tags"] == ""


def test_parse_tsv_reports_bad_rows():
    text = "问题1\t答案1\n没有制表符的一行\n\t答案2\n问题3\t\n"
    cards, errors = flashcards.parse_tsv(text)

    assert [card["front"] for card in cards] == ["问题1"]
    assert any("第 2 行缺少制表符" in message for message in errors)
    assert any("第 3 行正面为空" in message for message in errors)
    assert any("第 4 行背面为空" in message for message in errors)


def test_parse_tsv_rejects_empty_input():
    cards, errors = flashcards.parse_tsv("   \n")
    assert cards == []
    assert errors == ["导入内容为空"]


def test_sanitize_html_keeps_formatting_and_drops_scripts():
    dirty = ('<b>加粗</b><br><script>alert(1)</script>'
             '<img src=x onerror="alert(1)">'
             '<a href="javascript:alert(1)">链接</a><sub>2</sub>')
    clean = flashcards.sanitize_html(dirty)

    assert "<b>加粗</b>" in clean
    assert "<br>" in clean
    assert "<sub>2</sub>" in clean
    assert "<script" not in clean
    assert "<img" not in clean
    assert "onerror" not in clean
    assert "<a" not in clean
    assert "javascript:" not in clean


def test_sanitize_html_closes_unclosed_tags():
    assert flashcards.sanitize_html("<b>未闭合") == "<b>未闭合</b>"


def test_sanitize_html_keeps_only_whitelisted_span_style():
    dirty = ('<span style="color:#c0392b;font-weight:700;background:url(x)">比</span>'
             '<span style="font-size:14px;position:fixed">出处</span>'
             '<b style="color:red">加粗</b>'
             '<span style="color:expression(alert(1))">x</span>')
    clean = flashcards.sanitize_html(dirty)

    assert '<span style="color:#c0392b;font-weight:700">比</span>' in clean
    assert '<span style="font-size:14px">出处</span>' in clean
    assert "<b>加粗</b>" in clean
    assert "url(" not in clean
    assert "position" not in clean
    assert "expression" not in clean


def _first_personal_card(db, student_id):
    return db.execute(
        "SELECT c.id, c.front_html, c.back_html, c.content_hash, n.tags, "
        " d.name AS deck_name, d.subject, d.scope, d.owner_id "
        "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
        "JOIN flashcard_decks d ON d.id=c.deck_id "
        "WHERE d.scope='personal' AND d.owner_id=? ORDER BY c.id LIMIT 1",
        (student_id,)).fetchone()


def _state_row(db, student_id, card_id):
    return db.execute(
        "SELECT * FROM student_flashcard_states WHERE student_id=? AND card_id=?",
        (student_id, card_id)).fetchone()


def test_card_import_and_review(client_for, teaching_app):
    client = client_for(3)
    response = client.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "subject": "分析化学",
        "content": "正面\t<b>背面</b>\t标签一 标签二\n",
    }, follow_redirects=True)
    assert response.status_code == 200

    with teaching_app.app_context():
        db = a.get_db()
        row = _first_personal_card(db, 3)
        # 内容与调度状态分离：复习前不存在状态行，按 new 处理
        assert _state_row(db, 3, row["id"]) is None
    assert row["front_html"] == "正面"
    assert row["back_html"] == "<b>背面</b>"
    assert row["subject"] == "分析化学"
    assert row["deck_name"] == "分析化学"
    assert row["tags"] == "标签一 标签二"

    response = client.post(f"/student/cards/{row['id']}/review",
                           data={"_csrf": "regression-token", "rating": "good"})
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        updated = _state_row(db, 3, row["id"])
        log = db.execute(
            "SELECT rating, prev_state, next_state, prev_interval_days, next_interval_days "
            "FROM student_flashcard_reviews WHERE card_id=?", (row["id"],)).fetchone()
    # 新卡选「良好」：进入学习中第 2 步，1 天后再见，不算毕业、不计失误
    assert updated["state"] == "learning"
    assert updated["step"] == 1
    assert updated["interval_days"] == 0
    assert updated["reps"] == 1
    assert updated["lapses"] == 0
    assert updated["due_at"] is not None
    assert log["rating"] == "good"
    assert log["prev_state"] == "new"
    assert log["next_state"] == "learning"


def test_card_actions_are_scoped_to_owner(client_for, teaching_app):
    owner = client_for(3)
    owner.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "content": "问题\t答案\n",
    })
    with teaching_app.app_context():
        db = a.get_db()
        card_id = _first_personal_card(db, 3)["id"]

    other = client_for(4)
    other.post(f"/student/cards/{card_id}/delete", data={"_csrf": "regression-token"})
    other.post(f"/student/cards/{card_id}/review",
               data={"_csrf": "regression-token", "rating": "again"})
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT 1 FROM flashcards WHERE id=?", (card_id,)).fetchone()
        assert _state_row(db, 4, card_id) is None
        assert db.execute("SELECT 1 FROM student_flashcard_reviews WHERE card_id=?", (card_id,)).fetchone() is None


def test_card_template_download(client_for):
    response = client_for(3).get("/student/cards/template.tsv")
    assert response.status_code == 200
    assert "text/tab-separated-values" in response.headers["Content-Type"]
    assert response.data.decode("utf-8").startswith("正面\t背面\t标签")


def test_default_template_contains_single_sample_card():
    cards, errors = flashcards.parse_tsv(flashcards.DEFAULT_TSV_TEMPLATE)
    assert errors == []
    assert len(cards) == 1
    assert cards[0]["front"] == flashcards.SAMPLE_CARD["front"]
    assert cards[0]["tags"] == flashcards.SAMPLE_CARD["tags"]


def test_sample_card_shown_and_downloadable(client_for):
    client = client_for(3)
    page = client.get("/student/cards")
    html = page.data.decode("utf-8")
    assert "data-demo-card" in html
    assert "下载这张示例卡片" in html

    import_page = client.get("/student/cards/import").data.decode("utf-8")
    assert "导入格式说明" in import_page
    assert "下载示例卡片（TSV）" in import_page

    response = client.get("/student/cards/sample.tsv")
    assert response.status_code == 200
    assert "text/tab-separated-values" in response.headers["Content-Type"]
    cards, errors = flashcards.parse_tsv(response.data.decode("utf-8"))
    assert errors == []
    assert len(cards) == 1
    assert cards[0]["front"] == flashcards.SAMPLE_CARD["front"]
    assert "$" in cards[0]["front"]


def test_sample_tsv_can_be_edited_and_imported(client_for, teaching_app):
    client = client_for(3)
    edited = flashcards.SAMPLE_TSV.replace("返滴定", "配位滴定")
    response = client.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "subject": "分析化学",
        "content": edited,
    }, follow_redirects=True)
    assert response.status_code == 200

    with teaching_app.app_context():
        row = _first_personal_card(a.get_db(), 3)
    assert "配位滴定" in row["front_html"]
    assert "<b>" in row["back_html"]
    assert row["subject"] == "分析化学"


# ---------- 调度器：状态机与四档评分 ----------
NOW = 1_700_000_000
DAY = 86400
MINUTE = 60


def _card(**overrides):
    card = {"state": "new", "step": 0, "interval_days": 0, "ease": 2.5,
            "due_at": None, "suspended": 0}
    card.update(overrides)
    return card


def test_new_card_ratings():
    again = flashcards.schedule(_card(), "again", NOW)
    assert again["state"] == "learning"
    assert again["step"] == 0
    assert again["due_at"] == NOW + 10 * MINUTE

    hard = flashcards.schedule(_card(), "hard", NOW)
    assert hard["state"] == "learning" and hard["step"] == 0
    assert hard["due_at"] == NOW + 10 * MINUTE

    good = flashcards.schedule(_card(), "good", NOW)
    assert good["state"] == "learning" and good["step"] == 1
    assert good["due_at"] == NOW + DAY

    easy = flashcards.schedule(_card(), "easy", NOW)
    assert easy["state"] == "review"
    assert easy["interval_days"] == 5.0
    assert easy["due_at"] == NOW + 5 * DAY


def test_learning_card_graduates():
    # 学习最后一步选「良好」→ 用毕业间隔 3 天进入复习
    card = _card(state="learning", step=1)
    good = flashcards.schedule(card, "good", NOW)
    assert good["state"] == "review"
    assert good["interval_days"] == 3.0
    assert good["due_at"] == NOW + 3 * DAY

    easy = flashcards.schedule(card, "easy", NOW)
    assert easy["state"] == "review" and easy["interval_days"] == 5.0

    again = flashcards.schedule(card, "again", NOW)
    assert again["state"] == "learning" and again["step"] == 0


def test_review_card_intervals_and_ease():
    card = _card(state="review", interval_days=10, ease=2.5)

    good = flashcards.schedule(card, "good", NOW)
    assert good["interval_days"] == 25.0
    assert good["ease"] == 2.5

    hard = flashcards.schedule(card, "hard", NOW)
    assert hard["interval_days"] == 12.0
    assert hard["ease"] == 2.35

    easy = flashcards.schedule(card, "easy", NOW)
    assert easy["interval_days"] == 32.5
    assert easy["ease"] == 2.65

    again = flashcards.schedule(card, "again", NOW)
    assert again["state"] == "relearning"
    assert again["interval_days"] == 10  # 重学期间保留原间隔，毕业时再打折
    assert again["ease"] == 2.3
    assert again["due_at"] == NOW + 10 * MINUTE


def test_review_interval_clamped_and_ease_floor():
    card = _card(state="review", interval_days=180, ease=2.5)
    assert flashcards.schedule(card, "good", NOW)["interval_days"] == 180.0
    assert flashcards.schedule(_card(state="review", ease=1.3), "again", NOW)["ease"] == 1.3


def test_relearning_graduates_with_half_interval():
    card = _card(state="relearning", step=1, interval_days=10, ease=2.4)
    good = flashcards.schedule(card, "good", NOW)
    assert good["state"] == "review"
    assert good["interval_days"] == 5.0
    assert good["due_at"] == NOW + 5 * DAY


def test_schedule_rejects_unknown_rating():
    try:
        flashcards.schedule(_card(), "perfect", NOW)
    except ValueError as exc:
        assert "perfect" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("未知评分应抛出 ValueError")


def test_state_labels_and_classes():
    assert flashcards.state_label({"state": "new"}) == "新卡"
    assert flashcards.state_label({"state": "learning"}) == "学习中"
    assert flashcards.state_label({"state": "relearning"}) == "重学中"
    assert flashcards.state_label({"state": "review", "interval_days": 5}) == "复习中"
    assert flashcards.state_label({"state": "review", "interval_days": 21}) == "已熟练"
    assert flashcards.state_label({"state": "review", "suspended": 1}) == "已暂停"

    assert flashcards.state_class({"state": "new"}) == "is-new"
    assert flashcards.state_class({"state": "learning"}) == "is-learning"
    assert flashcards.state_class({"state": "relearning"}) == "is-relearning"
    assert flashcards.state_class({"state": "review", "interval_days": 5}) == "is-review"
    assert flashcards.state_class({"state": "review", "interval_days": 21}) == "is-mastered"
    assert flashcards.state_class({"state": "review", "suspended": 1}) == "is-suspended"


def test_due_text_and_preview_labels():
    assert flashcards.due_text(None, NOW) == "未安排"
    assert flashcards.due_text(NOW - 2 * DAY, NOW) == "逾期 2 天"
    assert flashcards.due_text(NOW + DAY, NOW) == "明天"

    labels = flashcards.preview_labels(_card(), NOW)
    assert labels == {"again": "10 分钟后", "hard": "10 分钟后",
                      "good": "明天", "easy": "5 天后"}


def test_is_due_rule():
    assert flashcards.is_due(_card(), NOW) is False  # 新卡不进到期队列
    assert flashcards.is_due(_card(state="review", suspended=1), NOW) is False
    assert flashcards.is_due(_card(state="learning", due_at=NOW - 1), NOW) is True
    assert flashcards.is_due(_card(state="review", due_at=NOW + 1), NOW) is False
    assert flashcards.is_due(_card(state="review", due_at=None), NOW) is True


# ---------- 路由：暂停/恢复、今日队列与统计 ----------
def _import_one(client):
    client.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "subject": "分析化学",
        "content": "问题\t答案\t滴定\n",
    })


def test_suspend_and_resume_card(client_for, teaching_app):
    client = client_for(3)
    _import_one(client)
    with teaching_app.app_context():
        card_id = _first_personal_card(a.get_db(), 3)["id"]

    response = client.post(f"/student/cards/{card_id}/suspend",
                           data={"_csrf": "regression-token", "action": "suspend"})
    assert response.status_code == 302
    with teaching_app.app_context():
        assert _state_row(a.get_db(), 3, card_id)["suspended"] == 1

    # 暂停的卡不进入今日队列（默认聚焦单卡组，所以显示「本组今日复习完成」）
    html = client.get("/student/cards").data.decode("utf-8")
    assert "复习完成" in html
    assert "已暂停" in html

    client.post(f"/student/cards/{card_id}/suspend",
                data={"_csrf": "regression-token", "action": "resume"})
    with teaching_app.app_context():
        assert _state_row(a.get_db(), 3, card_id)["suspended"] == 0


def test_page_shows_queue_stats_and_rating_buttons(client_for):
    client = client_for(3)
    _import_one(client)
    html = client.get("/student/cards").data.decode("utf-8")

    assert "今日队列" in html
    assert "今日待复习" in html
    assert "今日正确率" in html
    for rating in ("again", "hard", "good", "easy"):
        assert f'name="rating" value="{rating}"' in html
    assert "data-preview-good" in html
    assert "滴定" in html


def test_manual_create_edit_and_keep_progress(client_for, teaching_app):
    client = client_for(3)
    response = client.post("/student/cards/new", data={
        "_csrf": "regression-token",
        "new_deck_name": "物理错题",
        "subject": "物理",
        "stage": "高中",
        "front": "牛顿第二定律的表达式？",
        "back": "$F=ma$",
        "tags": "力学 公式",
    }, follow_redirects=True)
    assert response.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        card = _first_personal_card(db, 3)
        assert card["deck_name"] == "物理错题"
        assert card["subject"] == "物理"
        assert card["tags"] == "力学 公式"
    assert "牛顿第二定律" in client.get(
        f"/student/cards/{card['id']}/edit").data.decode("utf-8")

    # 先复习一次，再改内容，调度状态不应被重置
    client.post(f"/student/cards/{card['id']}/review",
                data={"_csrf": "regression-token", "rating": "good"})
    client.post(f"/student/cards/{card['id']}/edit", data={
        "_csrf": "regression-token",
        "front": "牛顿第二定律写成什么？",
        "back": "$F=ma$，方向与合外力相同",
        "tags": "力学 公式 已修订",
    })
    with teaching_app.app_context():
        db = a.get_db()
        card = _first_personal_card(db, 3)
        state = _state_row(db, 3, card["id"])
    assert "牛顿第二定律写成什么" in card["front_html"]
    assert "方向与合外力相同" in card["back_html"]
    assert card["tags"] == "力学 公式 已修订"
    assert state["reps"] == 1
    assert state["state"] == "learning"


def test_import_deduplicates_within_a_deck(client_for, teaching_app):
    client = client_for(3)
    content = "同一个问题\t同一个答案\t标签\n"
    response = client.post("/student/cards/import", data={
        "_csrf": "regression-token", "new_deck_name": "去重测试", "content": content,
    }, follow_redirects=True)
    assert response.status_code == 200
    client.post("/student/cards/import", data={
        "_csrf": "regression-token", "deck_id": "", "new_deck_name": "去重测试",
        "content": content,
    })
    with teaching_app.app_context():
        db = a.get_db()
        deck = db.execute(
            "SELECT id FROM flashcard_decks WHERE scope='personal' AND owner_id=3 "
            "AND name='去重测试'").fetchone()
        count = db.execute("SELECT COUNT(*) FROM flashcards WHERE deck_id=?",
                           (deck["id"],)).fetchone()[0]
    assert count == 1


def test_system_deck_publish_join_and_protection(client_for, teaching_app):
    admin = client_for(1)
    with teaching_app.app_context():
        a.get_db().execute("UPDATE users SET must_change_password=0 WHERE id=1")
        a.get_db().commit()
    admin.post("/admin/flashcards/decks", data={
        "_csrf": "regression-token", "name": "力学系统卡组",
        "stage": "高中", "subject": "物理",
    })
    with teaching_app.app_context():
        deck_id = a.get_db().execute(
            "SELECT id FROM flashcard_decks WHERE scope='system' AND name='力学系统卡组'"
        ).fetchone()["id"]
    admin.post(f"/admin/flashcards/decks/{deck_id}/import", data={
        "_csrf": "regression-token", "content": "系统问题\t系统答案\t力学\n",
    })

    student = client_for(3)
    # 草稿状态对学生不可见
    assert "力学系统卡组" not in student.get("/student/cards").data.decode("utf-8")
    admin.post(f"/admin/flashcards/decks/{deck_id}/publish",
               data={"_csrf": "regression-token"})
    html = student.get("/student/cards?source=system").data.decode("utf-8")
    assert "力学系统卡组" in html
    assert "加入卡组" in html
    assert "系统问题" not in html

    student.post(f"/student/cards/decks/{deck_id}/join",
                 data={"_csrf": "regression-token", "action": "join"})
    html = student.get(f"/student/cards?deck={deck_id}").data.decode("utf-8")
    assert "系统问题" in html
    with teaching_app.app_context():
        card_id = a.get_db().execute(
            "SELECT id FROM flashcards WHERE deck_id=?", (deck_id,)).fetchone()["id"]
    student.post(f"/student/cards/{card_id}/review",
                 data={"_csrf": "regression-token", "rating": "good"})
    student.post(f"/student/cards/{card_id}/delete",
                 data={"_csrf": "regression-token"})
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT 1 FROM flashcards WHERE id=?", (card_id,)).fetchone()
        assert _state_row(db, 3, card_id)["reps"] == 1


def test_course_deck_is_auto_subscribed(client_for, teaching_app):
    admin = client_for(1)
    with teaching_app.app_context():
        a.get_db().execute("UPDATE users SET must_change_password=0 WHERE id=1")
        a.get_db().commit()
    admin.post("/admin/flashcards/decks", data={
        "_csrf": "regression-token", "name": "课程绑定卡组",
        "subject": "物理", "course_id": "10",
    })
    with teaching_app.app_context():
        deck_id = a.get_db().execute(
            "SELECT id FROM flashcard_decks WHERE name='课程绑定卡组'").fetchone()["id"]
    admin.post(f"/admin/flashcards/decks/{deck_id}/import", data={
        "_csrf": "regression-token", "content": "课程问题\t课程答案\n",
    })
    admin.post(f"/admin/flashcards/decks/{deck_id}/publish",
               data={"_csrf": "regression-token"})

    enrolled = client_for(3).get("/student/cards").data.decode("utf-8")
    assert "课程问题" in enrolled
    assert "课程自动加入" in enrolled

    outsider = client_for(5)
    not_enrolled = outsider.get("/student/cards").data.decode("utf-8")
    # 课程卡组只对已选课学生可见，未选课学生连卡组名都看不到
    assert "课程绑定卡组" not in not_enrolled

    # 直接 POST 也不能绕过选课校验
    outsider.post(f"/student/cards/decks/{deck_id}/join",
                  data={"_csrf": "regression-token", "action": "join"})
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT 1 FROM student_deck_subscriptions WHERE student_id=5 AND deck_id=?",
            (deck_id,)).fetchone() is None
        card_id = db.execute("SELECT id FROM flashcards WHERE deck_id=?",
                             (deck_id,)).fetchone()["id"]
    outsider.post(f"/student/cards/{card_id}/review",
                  data={"_csrf": "regression-token", "rating": "good"})
    with teaching_app.app_context():
        assert _state_row(a.get_db(), 5, card_id) is None


def _create_published_course_deck(admin, teaching_app, name="统计卡组"):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET must_change_password=0 WHERE id=1")
        db.commit()
    admin.post("/admin/flashcards/decks", data={
        "_csrf": "regression-token", "name": name, "subject": "物理", "course_id": "10",
    })
    with teaching_app.app_context():
        deck_id = a.get_db().execute(
            "SELECT id FROM flashcard_decks WHERE name=?", (name,)).fetchone()["id"]
    admin.post(f"/admin/flashcards/decks/{deck_id}/import", data={
        "_csrf": "regression-token", "content": "统计问题\t统计答案\n",
    })
    admin.post(f"/admin/flashcards/decks/{deck_id}/publish",
               data={"_csrf": "regression-token"})
    with teaching_app.app_context():
        card_id = a.get_db().execute(
            "SELECT id FROM flashcards WHERE deck_id=?", (deck_id,)).fetchone()["id"]
    return deck_id, card_id


def test_admin_sees_multi_student_aggregate(client_for, teaching_app):
    admin = client_for(1)
    deck_id, card_id = _create_published_course_deck(admin, teaching_app)

    for student_id in (3, 4):
        student = client_for(student_id)
        student.get("/student/cards")  # 触发课程卡组自动订阅
        student.post(f"/student/cards/{card_id}/review",
                     data={"_csrf": "regression-token", "rating": "good"})
    client_for(3).post(f"/student/cards/{card_id}/review",
                       data={"_csrf": "regression-token", "rating": "again"})

    html = admin.get(f"/admin/flashcards?deck={deck_id}").data.decode("utf-8")
    assert "多人学习记录" in html
    assert "<b>2</b>参与学生" in html
    assert "<b>3</b>累计复习" in html
    assert "忘记率" in html


def test_legacy_flashcards_migrate_once(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM flashcard_migrations WHERE name='legacy_v1'")
        db.execute(
            "INSERT INTO student_flashcards(id,student_id,subject,front_html,back_html,tags,"
            "state,step,interval_days,ease,due_at,reps,lapses,suspended) "
            "VALUES(9901,3,'旧学科','旧正面','旧背面','旧标签','review',0,7.0,2.5,0,3,1,0)")
        db.commit()
        a.database._migrate_flashcards_to_decks(db)
        db.commit()
        card = db.execute("SELECT * FROM flashcards WHERE id=9901").fetchone()
        state = _state_row(db, 3, 9901)
        deck = db.execute("SELECT * FROM flashcard_decks WHERE id=?",
                          (card["deck_id"],)).fetchone()
        a.database._migrate_flashcards_to_decks(db)
        db.commit()
        count = db.execute("SELECT COUNT(*) FROM flashcards WHERE id=9901").fetchone()[0]
    assert card["front_html"] == "旧正面"
    assert deck["scope"] == "personal"
    assert deck["name"] == "旧学科"
    assert state["state"] == "review"
    assert state["reps"] == 3
    assert count == 1


def test_cards_list_renders_front_html_for_math(client_for, teaching_app):
    client = client_for(3)
    client.post("/student/cards/new", data={
        "_csrf": "regression-token", "new_deck_name": "渲染测试卡组", "subject": "物理",
        "front": "已知 $v=\\frac{s}{t}$，求路程 $s$", "back": "$$s=vt$$",
    }, follow_redirects=True)

    html = client.get("/student/cards?source=personal").get_data(as_text=True)
    # 列表正面列与复习区共用 .fc-content，交由 base.html 的 KaTeX 自动渲染。
    assert '<td class="fc-cell-front"><div class="fc-content">' in html
    assert "已知 $v=\\frac{s}{t}$" in html
    assert "$$s=vt$$" in html


def test_personal_deck_delete_removes_cards_and_blocks_outsiders(client_for, teaching_app):
    student = client_for(3)
    student.post("/student/cards/decks", data={
        "_csrf": "regression-token", "name": "待删除卡组"}, follow_redirects=True)
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = db.execute(
            "SELECT id FROM flashcard_decks WHERE scope='personal' AND owner_id=3 AND name=?",
            ("待删除卡组",)).fetchone()["id"]
    student.post("/student/cards/new", data={
        "_csrf": "regression-token", "deck_id": deck_id,
        "front": "关于反身代词，下列说法正确的是？", "back": "与主语人称和数一致。",
    }, follow_redirects=True)
    with teaching_app.app_context():
        db = a.get_db()
        card_id = db.execute("SELECT id FROM flashcards WHERE deck_id=?",
                             (deck_id,)).fetchone()["id"]
        db.execute("INSERT INTO student_flashcard_states(student_id,card_id) VALUES(3,?)",
                   (card_id,))
        db.commit()

    # 非本人不能删除
    client_for(5).post(f"/student/cards/decks/{deck_id}/delete",
                       data={"_csrf": "regression-token"})
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT 1 FROM flashcard_decks WHERE id=?",
                                  (deck_id,)).fetchone()

    response = student.post(f"/student/cards/decks/{deck_id}/delete",
                            data={"_csrf": "regression-token"}, follow_redirects=True)
    assert response.status_code == 200
    assert "已删除卡组" in response.get_data(as_text=True)
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT 1 FROM flashcard_decks WHERE id=?",
                          (deck_id,)).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcards WHERE deck_id=?",
                          (deck_id,)).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcard_notes WHERE deck_id=?",
                          (deck_id,)).fetchone() is None
        assert db.execute("SELECT 1 FROM student_flashcard_states WHERE card_id=?",
                          (card_id,)).fetchone() is None


def _import_deck(client, teaching_app, name, subject, rows):
    content = "".join(f"{front}\t{back}\t\n" for front, back in rows)
    client.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "new_deck_name": name,
        "subject": subject,
        "content": content,
    })
    with teaching_app.app_context():
        db = a.get_db()
        return db.execute(
            "SELECT id FROM flashcard_decks "
            "WHERE scope='personal' AND owner_id=3 AND name=?",
            (name,)).fetchone()["id"]


def test_default_focuses_single_recommended_deck(client_for, teaching_app):
    client = client_for(3)
    deck_a = _import_deck(client, teaching_app, "A组", "物理",
                          [("A卡一", "答案"), ("A卡二", "答案")])
    deck_b = _import_deck(client, teaching_app, "B组", "化学", [("B卡一", "答案")])

    html = client.get("/student/cards").data.decode("utf-8")
    assert "正在学习" in html
    assert "A组" in html
    assert "A卡一" in html
    assert "B卡一" not in html
    assert html.count("data-review-url=") == 2

    html_b = client.get(f"/student/cards?deck={deck_b}").data.decode("utf-8")
    assert "正在学习" in html_b
    assert "B卡一" in html_b
    assert "A卡一" not in html_b
    assert html_b.count("data-review-url=") == 1

    html_mixed = client.get("/student/cards?mode=mixed").data.decode("utf-8")
    assert "混合复习" in html_mixed
    assert "跨卡组混合" in html_mixed
    assert "回到单卡组" in html_mixed
    assert "A卡一" in html_mixed and "B卡一" in html_mixed
    assert html_mixed.count("data-review-url=") == 3


def test_review_redirect_preserves_deck_and_mixed_mode(client_for, teaching_app):
    client = client_for(3)
    deck_id = _import_deck(client, teaching_app, "跳转组", "物理", [("跳转卡", "答案")])
    with teaching_app.app_context():
        card_id = a.get_db().execute(
            "SELECT id FROM flashcards WHERE deck_id=? LIMIT 1", (deck_id,)).fetchone()["id"]

    response = client.post(f"/student/cards/{card_id}/review", data={
        "_csrf": "regression-token", "rating": "good",
        "deck": deck_id, "mode": "mixed",
    })
    assert response.status_code == 302
    location = response.headers["Location"]
    assert f"deck={deck_id}" in location
    assert "mode=mixed" in location


def test_new_card_limit_is_per_deck(client_for, teaching_app, monkeypatch):
    monkeypatch.setattr(flashcards, "DAILY_NEW_LIMIT", 1)
    client = client_for(3)
    deck_a = _import_deck(client, teaching_app, "限额 A", "物理",
                          [("限额A一", "答案"), ("限额A二", "答案")])
    deck_b = _import_deck(client, teaching_app, "限额 B", "化学", [("限额B一", "答案")])

    html_a = client.get(f"/student/cards?deck={deck_a}").data.decode("utf-8")
    assert html_a.count("data-review-url=") == 1

    with teaching_app.app_context():
        card_id = a.get_db().execute(
            "SELECT id FROM flashcards WHERE deck_id=? AND front_html=?",
            (deck_a, "限额A一")).fetchone()["id"]
    client.post(f"/student/cards/{card_id}/review", data={
        "_csrf": "regression-token", "rating": "good", "deck": deck_a})

    after_a = client.get(f"/student/cards?deck={deck_a}").data.decode("utf-8")
    assert "本组今日复习完成" in after_a
    assert 'id="fc-progress"' not in after_a

    after_b = client.get(f"/student/cards?deck={deck_b}").data.decode("utf-8")
    assert "限额B一" in after_b
    assert after_b.count("data-review-url=") == 1
