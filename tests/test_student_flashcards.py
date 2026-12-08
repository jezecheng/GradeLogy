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


def test_card_import_and_review(client_for, teaching_app):
    client = client_for(3)
    response = client.post("/student/cards/import", data={
        "_csrf": "regression-token",
        "subject": "分析化学",
        "content": "正面\t<b>背面</b>\t标签一 标签二\n",
    }, follow_redirects=True)
    assert response.status_code == 200

    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT * FROM student_flashcards WHERE student_id=3").fetchone()
    assert row["front_html"] == "正面"
    assert row["back_html"] == "<b>背面</b>"
    assert row["subject"] == "分析化学"
    assert row["tags"] == "标签一 标签二"
    assert row["state"] == "new"
    assert row["step"] == 0
    assert row["due_at"] is None

    response = client.post(f"/student/cards/{row['id']}/review",
                           data={"_csrf": "regression-token", "rating": "good"})
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        updated = db.execute(
            "SELECT state, step, interval_days, ease, due_at, reps, lapses "
            "FROM student_flashcards WHERE id=?", (row["id"],)).fetchone()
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
        card_id = a.get_db().execute(
            "SELECT id FROM student_flashcards WHERE student_id=3").fetchone()["id"]

    other = client_for(4)
    other.post(f"/student/cards/{card_id}/delete", data={"_csrf": "regression-token"})
    other.post(f"/student/cards/{card_id}/review",
               data={"_csrf": "regression-token", "rating": "again"})
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT state, reps, due_at FROM student_flashcards WHERE id=?",
            (card_id,)).fetchone()
    assert row is not None
    assert row["state"] == "new"
    assert row["reps"] == 0
    assert row["due_at"] is None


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
    assert "导入格式说明" in html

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
        row = a.get_db().execute(
            "SELECT * FROM student_flashcards WHERE student_id=3").fetchone()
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
        card_id = a.get_db().execute(
            "SELECT id FROM student_flashcards WHERE student_id=3").fetchone()["id"]

    response = client.post(f"/student/cards/{card_id}/suspend",
                           data={"_csrf": "regression-token", "action": "suspend"})
    assert response.status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT suspended FROM student_flashcards WHERE id=?",
            (card_id,)).fetchone()["suspended"] == 1

    # 暂停的卡不进入今日队列
    html = client.get("/student/cards").data.decode("utf-8")
    assert "今日复习已完成" in html
    assert "已暂停" in html

    client.post(f"/student/cards/{card_id}/suspend",
                data={"_csrf": "regression-token", "action": "resume"})
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT suspended FROM student_flashcards WHERE id=?",
            (card_id,)).fetchone()["suspended"] == 0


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
