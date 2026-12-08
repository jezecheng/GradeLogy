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

    response = client.post(f"/student/cards/{row['id']}/review",
                           data={"_csrf": "regression-token", "action": "mastered"})
    assert response.status_code == 302
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT mastery, reps FROM student_flashcards WHERE id=?", (row["id"],)).fetchone()
    assert row["mastery"] == 2
    assert row["reps"] == 1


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
               data={"_csrf": "regression-token", "action": "mastered"})
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT mastery FROM student_flashcards WHERE id=?", (card_id,)).fetchone()
    assert row is not None
    assert row["mastery"] == 0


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
