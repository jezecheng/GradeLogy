"""学生题库 MVP：隔离数据、权限、母子题、两种状态、反馈闭环与规则配置。"""
import json
import re
from html.parser import HTMLParser

import pytest

import app as a
from utilities import student_bank as student
from utilities import system_bank as bank
from tests.test_system_bank import bank_app, import_zip, package  # noqa: F401


@pytest.fixture
def student_paper(bank_app):
    manifest = {
        "version": "1.0", "exam": {"title": "学生主动收录合成试卷", "subject": "物理", "year": 2026,
                                    "exam_type": "模拟考试", "full_score": 100},
        "files": {}, "images": [], "questions": [
            {"key": "q0", "no": "1", "stem": "母题公共条件：已知电压和电阻。", "subquestions": [
                {"key": "q0.1", "no": "(1)", "stem": "求电流。", "answer": "$I=U/R$", "tags": ["欧姆定律"], "difficulty": 2},
                {"key": "q0.2", "no": "(2)", "stem": "求功率。", "answer": "$P=UI$", "tags": ["电功率"], "difficulty": 4},
                {"key": "q0.3", "no": "(3)", "stem": "另一组公共条件。", "subquestions": [
                    {"key": "q0.3.1", "no": "(3a)", "stem": "计算电流。", "tags": ["欧姆定律"]},
                    {"key": "q0.3.2", "no": "(3b)", "stem": "计算功率。", "tags": ["电功率"]}]}]},
            {"key": "q1", "no": "2", "stem": "相似电流题。", "tags": ["欧姆定律"], "difficulty": 2},
            {"key": "q2", "no": "3", "stem": "相似功率题。", "tags": ["电功率"], "difficulty": 4},
        ],
    }
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        rows = bank.paper_questions(a.get_db(), result.paper_id)["rows"]
        return {"paper_id": result.paper_id, "question": rows[0], "others": rows[1:],
                "version": bank.get_paper(a.get_db(), result.paper_id)["content_hash"]}


def selection(client, route_url, paper, keys, revision=0, **extra):
    return client.post(route_url("student_bank_selection", qid=paper["question"]["id"]),
                       data={"_csrf": "regression-token", "part_key": keys, "revision": revision,
                             "version": paper["version"], **extra}, headers={"Accept": "application/json"})


def part_open(html, key):
    match = re.search(r'<details[^>]*data-part-key="' + re.escape(key) + r'"[^>]*>', html)
    assert match, key
    return " open" in match[0]


class SelectionHeaders(HTMLParser):
    """确认收录框属于行标题区，且位于自己的折叠区域之外。"""
    def __init__(self, html):
        super().__init__()
        self.stack = []
        self.inputs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "part_key":
            self.inputs.append({"attrs": attrs, "parents": list(self.stack)})
        if tag not in ("input", "img", "meta", "link", "br", "hr"):
            self.stack.append((tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


@pytest.mark.parametrize("endpoint", ["student_bank_paper", "student_bank_question"])
def test_collection_checkboxes_lead_independently_collapsible_rows(student_paper, client_for, route_url, endpoint):
    params = {"pid": student_paper["paper_id"]} if endpoint == "student_bank_paper" else {"qid": student_paper["question"]["id"]}
    html = client_for(3).get(route_url(endpoint, **params)).get_data(as_text=True)
    headers = SelectionHeaders(html)
    expected = {"q0", "q0.1", "q0.2", "q0.3", "q0.3.1", "q0.3.2"}
    inputs = {item["attrs"]["value"]: item for item in headers.inputs}
    assert expected <= inputs.keys()
    for key in expected:
        item = inputs[key]
        assert item["attrs"]["aria-label"].startswith("收录第 1 题")
        assert "sb-row-select" in item["parents"][-1][1].get("class", "").split()
        assert "sb-select-row" in item["parents"][-2][1].get("class", "").split()
        assert not any(tag == "summary" for tag, _ in item["parents"])
        assert not any(attrs.get("data-part-key", attrs.get("data-mother-key")) == key for _, attrs in item["parents"])
        assert any("data-bank-selection" in attrs for tag, attrs in item["parents"] if tag == "form")
    assert '<details class="sb-mother" data-mother-key="q0" open>' in html
    assert all(not part_open(html, key) for key in expected - {"q0"})
    # 标题区收录框和 details 是兄弟元素，收起小问后仍能勾选。
    assert re.search(r'value="q0\.1"[^>]*>\s*</label>\s*<details[^>]*data-part-key="q0\.1"', html)


def test_header_selection_preserves_review_defaults(student_paper, client_for, route_url):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.3.1"])
    html = client.get(route_url("student_bank_question", qid=student_paper["question"]["id"])).get_data(as_text=True)
    assert part_open(html, "q0.3") and part_open(html, "q0.3.1")
    assert not part_open(html, "q0.3.2") and not part_open(html, "q0.1")
    selection(client, route_url, student_paper, ["q0"], revision=1)
    html = client.get(route_url("student_bank_question", qid=student_paper["question"]["id"], review=1)).get_data(as_text=True)
    assert all(part_open(html, key) for key in ("q0.1", "q0.2", "q0.3", "q0.3.1", "q0.3.2"))
    assert not SelectionHeaders(html).inputs


def test_student_entries_render_and_staff_boundaries_stay_private(student_paper, client_for, route_url):
    client = client_for(3)
    for endpoint, kwargs in [("student_bank", {}), ("student_bank", {"mode": "questions"}),
                             ("student_bank_paper", {"pid": student_paper["paper_id"]}),
                             ("student_bank_question", {"qid": student_paper["question"]["id"]}),
                             ("student_bank_notebook", {}), ("student_bank_feedbacks", {})]:
        response = client.get(route_url(endpoint, **kwargs))
        assert response.status_code == 200, response.get_data(as_text=True)
    home = client.get(route_url("student_home")).get_data(as_text=True)
    assert "自主练习与复习" in home and route_url("student_bank") in home
    assert "作业错题" in client.get(route_url("student_wrong_questions")).get_data(as_text=True)
    assert client.get(route_url("system_bank")).status_code == 403
    assert client.get(route_url("system_bank_question", qid=student_paper["question"]["id"])).status_code == 403
    assert client.get(route_url("system_bank_feedbacks")).status_code == 403
    assert client_for(2).get(route_url("student_bank")).status_code == 403


def test_select_child_auto_links_parent_and_collapses_only_unselected(student_paper, client_for, route_url, bank_app):
    client, qid = client_for(3), student_paper["question"]["id"]
    response = selection(client, route_url, student_paper, ["q0.1"])
    assert response.status_code == 200
    assert response.json["keys"] == ["q0.1"] and response.json["status"] == "open"
    html = client.get(route_url("student_bank_notebook")).get_data(as_text=True)
    assert 'class="wq-grid"' in html and 'data-source-type="bank"' in html
    assert "母题公共条件" in html and "求电流" in html
    detail = client.get(route_url("student_bank_question", qid=qid, review=1)).get_data(as_text=True)
    assert part_open(detail, "q0.1") and not part_open(detail, "q0.2") and not part_open(detail, "q0.3")
    # 未收录小问仍可从完整母题详情展开。
    assert "求功率" in detail
    assert "母题公共条件" not in client_for(4).get(route_url("student_bank_notebook")).get_data(as_text=True)
    with bank_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews WHERE question_id=?", (qid,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3
        # 主动勾选题库错题后，题目的知识点标签会同步到薄弱点（新功能）
        wp_tags = {r["tag"] for r in db.execute(
            "SELECT tag FROM student_weak_points WHERE student_id=?", (3,)).fetchall()}
        assert wp_tags == {"欧姆定律", "电功率"}


def test_nested_selection_expands_ancestors_but_not_siblings(student_paper, client_for, route_url):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.3.1"])
    html = client.get(route_url("student_bank_question", qid=student_paper["question"]["id"], review=1)).get_data(as_text=True)
    assert part_open(html, "q0.3") and part_open(html, "q0.3.1")
    assert not part_open(html, "q0.3.2") and not part_open(html, "q0.1")


def test_two_statuses_repeat_selection_and_new_child(student_paper, client_for, route_url, bank_app):
    client, qid = client_for(3), student_paper["question"]["id"]
    selection(client, route_url, student_paper, ["q0.1"])
    response = client.post(route_url("student_bank_review", qid=qid), data={"_csrf": "regression-token", "status": "reviewed", "revision": 1})
    assert response.status_code == 302
    response = selection(client, route_url, student_paper, ["q0.1"], revision=2)
    assert response.json["status"] == "reviewed"
    html = client.get(route_url("student_bank_notebook", review="open")).get_data(as_text=True)
    assert "母题公共条件" not in html
    assert "母题公共条件" in client.get(route_url("student_bank_notebook", review="reviewed")).get_data(as_text=True)
    response = selection(client, route_url, student_paper, ["q0.1", "q0.2"], revision=3)
    assert response.json["status"] == "open"
    mastered = client.post(route_url("student_bank_review", qid=qid), data={"_csrf": "regression-token", "status": "mastered", "revision": 4})
    assert mastered.status_code == 302
    with bank_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT status FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0] == "mastered"
    assert client_for(4).post(route_url("student_bank_review", qid=qid), data={"_csrf": "regression-token", "status": "reviewed", "revision": 4}).status_code == 404


def test_whole_question_and_remove_last_selection(student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    response = selection(client, route_url, student_paper, ["q0", "q0.1"])
    assert response.json["keys"] == ["q0"]
    html = client.get(route_url("student_bank_notebook")).get_data(as_text=True)
    assert 'class="wq-grid"' in html and 'data-source-type="bank"' in html
    assert all(text in html for text in ("母题公共条件", "求电流", "求功率", "计算电流", "计算功率"))
    detail = client.get(route_url("student_bank_question", qid=student_paper["question"]["id"], review=1)).get_data(as_text=True)
    assert all(part_open(detail, key) for key in ("q0.1", "q0.2", "q0.3", "q0.3.1", "q0.3.2"))
    response = selection(client, route_url, student_paper, [], revision=1)
    assert response.json["keys"] == []
    with bank_app.app_context():
        assert student.notebook_counts(a.get_db(), 3)["total"] == 0


def test_narrowing_reviewed_whole_question_keeps_review_state(student_paper, client_for, route_url):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0"])
    client.post(route_url("student_bank_review", qid=student_paper["question"]["id"]),
                data={"_csrf": "regression-token", "status": "reviewed", "revision": 1})
    response = selection(client, route_url, student_paper, ["q0.1"], revision=2)
    assert response.json["status"] == "reviewed"


def test_selection_validation_csrf_and_conflicts(student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    assert selection(client, route_url, student_paper, ["not-a-part"]).status_code == 400
    assert selection(client, route_url, student_paper, ["q0.1"], version="old-version").status_code == 409
    assert selection(client, route_url, student_paper, ["q0.1"], _csrf="wrong-token").status_code == 401
    assert selection(client, route_url, student_paper, ["q0.1"], student_id=4).status_code == 200
    assert selection(client, route_url, student_paper, ["q0.2"], revision=0).status_code == 409
    with bank_app.app_context():
        assert student.notebook_counts(a.get_db(), 4)["total"] == 0
        assert student.review_for(a.get_db(), 3, student_paper["question"])["keys"] == ["q0.1"]


def test_similar_questions_use_selected_tags_and_show_paper_source(student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.1"])
    html = client.get(route_url("student_bank_question", qid=student_paper["question"]["id"], review=1)).get_data(as_text=True)
    assert "试卷出处" in html and "rules-v1" in html and "相似电流题" in html
    assert "相似功率题" not in html
    with bank_app.app_context():
        db = a.get_db()
        matches, policy = student.similar_questions(db, student_paper["question"], keys=["q0.1"])
        assert [item["question_no"] for item in matches] == ["2"]
        assert policy == student.DEFAULT_SIMILARITY_POLICY
        db.execute("UPDATE settings SET value=? WHERE teacher_id=0 AND key=?",
                   (json.dumps({"version": "custom-v2", "tag_weight": 7, "limit": 1, "difficulty_weight": -1}), student.SIMILARITY_SETTING))
        db.commit()
        policy = student.similarity_policy(db)
        assert policy["version"] == "custom-v2" and policy["tag_weight"] == 7 and policy["limit"] == 1
        assert policy["difficulty_weight"] == 1


def test_legacy_whole_collection_is_preserved(student_paper, bank_app, client_for, route_url):
    with bank_app.app_context():
        db = a.get_db()
        bank.collect_for_review(db, 3, [student_paper["question"]["id"]])
        db.execute("UPDATE student_bank_question_reviews SET status='mastered' WHERE student_id=3")
        db.commit()
    html = client_for(3).get(route_url("student_bank_notebook", review="mastered")).get_data(as_text=True)
    assert 'class="wq-grid"' in html and 'state-mastered' in html
    assert "已收录整道母题" in html and "求功率" in html


def test_similarity_selected_parent_includes_descendant_signals(student_paper, bank_app):
    with bank_app.app_context():
        matches, _ = student.similar_questions(a.get_db(), student_paper["question"], keys=["q0.3"])
        assert {item["question_no"] for item in matches} == {"2", "3"}


def test_similarity_empty_and_untagged_fallback(student_paper, bank_app):
    with bank_app.app_context():
        db = a.get_db()
        question = dict(student_paper["question"])
        question["data"] = {"key": "q0", "stem": "独立知识点", "tags": ["不存在的标签"]}
        assert student.similar_questions(db, question)[0] == []
        question["data"]["tags"] = []
        assert student.similar_questions(db, question)[0]
        db.execute("UPDATE settings SET value=? WHERE teacher_id=0 AND key=?",
                   (json.dumps({"fallback_without_tags": False}), student.SIMILARITY_SETTING))
        assert student.similar_questions(db, question)[0] == []


def feedback(client, route_url, paper, **extra):
    return client.post(route_url("student_bank_feedback", qid=paper["question"]["id"]), data={
        "_csrf": "regression-token", "version": paper["version"], "part_key": "q0.1",
        "kind": "answer", "content": "参考答案缺少单位，请核实调整。", **extra})


def test_feedback_privacy_staff_review_and_no_direct_answer_change(student_paper, bank_app, client_for, route_url):
    client = client_for(3)
    assert feedback(client, route_url, student_paper, student_id=4).status_code == 302
    assert feedback(client, route_url, student_paper).status_code == 302
    with bank_app.app_context():
        db = a.get_db()
        records = student.feedback_list(db)["rows"]
        assert len(records) == 1 and records[0]["student_id"] == 3
        fid = records[0]["id"]
        assert records[0]["source"]["part_no"] == "(1)"
        assert bank.get_question(db, student_paper["question"]["id"])["data"]["subquestions"][0]["answer"] == "$I=U/R$"
    assert "参考答案缺少单位" in client.get(route_url("student_bank_feedbacks")).get_data(as_text=True)
    assert "参考答案缺少单位" not in client_for(4).get(route_url("student_bank_feedbacks")).get_data(as_text=True)
    staff = client_for(2)
    assert "参考答案缺少单位" in staff.get(route_url("system_bank_feedbacks")).get_data(as_text=True)
    assert "参考答案缺少单位" in client_for(1).get(route_url("system_bank_feedbacks")).get_data(as_text=True)
    action = route_url("system_bank_feedback_resolve", fid=fid)
    assert client.post(action, data={"_csrf": "regression-token", "status": "resolved", "resolution": "不允许", "revision": 0}).status_code == 403
    assert staff.post(action, data={"_csrf": "regression-token", "status": "resolved", "resolution": "", "revision": 0}).status_code == 400
    assert staff.post(action, data={"_csrf": "regression-token", "status": "resolved", "resolution": "已核实，答案无需修改，单位见母题。", "revision": 0}).status_code == 302
    assert "已核实，答案无需修改" in client.get(route_url("student_bank_feedbacks")).get_data(as_text=True)
    assert staff.post(action, data={"_csrf": "regression-token", "status": "checking", "revision": 0}).status_code == 409


@pytest.mark.parametrize("changes", [{"content": "短"}, {"content": "x" * 2001}, {"kind": "bad"}, {"part_key": "foreign"}, {"version": "stale"}])
def test_invalid_feedback_retains_draft(student_paper, client_for, route_url, changes):
    response = feedback(client_for(3), route_url, student_paper, **changes)
    assert response.status_code in (400, 409)
    assert "标注试题 / 答案问题" in response.get_data(as_text=True)


def test_feedback_snapshot_and_deletion_triggers(student_paper, bank_app, client_for, route_url):
    feedback(client_for(3), route_url, student_paper)
    with bank_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_bank_questions WHERE id=?", (student_paper["question"]["id"],))
        db.execute("DELETE FROM users WHERE id=3")
        db.commit()
        row = student.feedback_list(db)["rows"][0]
        assert row["question_id"] is None and row["student_id"] is None
        assert row["source"]["paper_title"] == "学生主动收录合成试卷"


def test_student_file_only_allows_public_referenced_assets(bank_app, client_for, route_url):
    from tests.test_system_bank import PNG, PDF
    manifest = {"version": "1.0", "exam": {"title": "公开题目附图测试", "subject": "物理", "year": 2026, "exam_type": "模拟考试"},
                "files": {"exam_pdf": "exam.pdf"}, "images": ["figure.png"],
                "questions": [{"key": "q0", "no": "1", "stem": "看图回答。", "stem_images": ["figure.png"]}]}
    result = import_zip(bank_app, package(manifest, {"exam.pdf": PDF, "figure.png": PNG, "ai_payloads/private.json": b'{}'}))
    with bank_app.app_context():
        db = a.get_db()
        image = bank.paper_questions(db, result.paper_id)["rows"][0]["data"]["stem_images"][0]
    client = client_for(3)
    assert client.get(route_url("student_bank_file", pid=result.paper_id, filename=image)).status_code == 200
    assert client.get(route_url("student_bank_file", pid=result.paper_id, filename="exam.pdf")).status_code == 200
    assert client.get(route_url("student_bank_file", pid=result.paper_id, filename="source.zip")).status_code == 404
    assert client.get(route_url("system_bank_file", pid=result.paper_id, filename=image)).status_code == 403


def test_migration_preserves_legacy_review_and_policy(student_paper, bank_app):
    with bank_app.app_context():
        db = a.get_db()
        bank.collect_for_review(db, 3, [student_paper["question"]["id"]])
        db.execute("UPDATE student_bank_question_reviews SET status='reviewed'")
        db.execute("ALTER TABLE student_bank_question_reviews DROP COLUMN selected_parts")
        db.execute("ALTER TABLE student_bank_question_reviews DROP COLUMN revision")
        db.execute("UPDATE settings SET value=? WHERE teacher_id=0 AND key=?", ('{"version":"keep-custom"}', student.SIMILARITY_SETTING))
        db.commit()
        a.database.init_db()
        a.database.init_db()
        review = student.review_for(db, 3, student_paper["question"])
        assert review["keys"] == ["q0"] and review["status"] == "reviewed" and review["revision"] == 0
        assert student.similarity_policy(db)["version"] == "keep-custom"
