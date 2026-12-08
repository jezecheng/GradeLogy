"""学生追问指代、小问范围和英语专用相似题回归；不调用真实模型。"""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

import app as a
from utilities import assistant, student_bank as student, system_bank as bank
from tests.test_student_bank import selection, part_open, student_paper  # noqa: F401
from tests.test_student_review_assistant import assistant_db  # noqa: F401
from tests.test_student_school_exams import school_paper  # noqa: F401
from tests.test_system_bank import bank_app, import_zip, package  # noqa: F401


@pytest.fixture
def english_paper(bank_app):
    manifest = {"version": "1.0", "exam": {"title": "徐汇英语一模", "subject": "英语", "year": 2026, "exam_type": "一模"},
                "files": {}, "images": [], "questions": [
        {"key": "en", "no": "II", "stem": "Grammar & Vocabulary", "tags": ["语法", "词汇"], "subquestions": [
            {"key": "en.28", "no": "28", "stem": "SOURCE28 dress oneself", "tags": ["代词", "反身代词"], "answer": "herself"},
            {"key": "en.32", "no": "32", "stem": "SOURCE32 The novel was written ___ an author.", "tags": ["介词", "被动语态"], "answer": "by", "difficulty": 2},
            {"key": "en.33", "no": "33", "stem": "SOURCE33 only a preposition", "tags": ["介词"]}]},
        {"key": "next", "no": "III", "stem": "Another section", "subquestions": [
            {"key": "next.44", "no": "44", "stem": "SAME_PAPER44 was made ___ workers", "tags": ["介词", "被动语态"]}]}]}
    imported = import_zip(bank_app, package(manifest))
    other = {**manifest, "exam": {**manifest["exam"], "title": "普陀英语一模"}, "questions": [
        # 母题的标签组合是陷阱：两个子问并不同时考察该组合。
        {"key": "trap", "no": "II", "stem": "Grammar & Vocabulary", "tags": ["介词", "被动语态"], "subquestions": [
            {"key": "trap.30", "no": "30", "stem": "ONLY_PREPOSITION", "tags": ["介词"]},
            {"key": "trap.31", "no": "31", "stem": "ONLY_PASSIVE", "tags": ["被动语态"]}]},
        {"key": "exact", "no": "III", "stem": "Grammar & Vocabulary", "subquestions": [
            {"key": "exact.35", "no": "35", "stem": "EXACT35 was painted ___ the artist.", "tags": ["介词", "被动语态"], "difficulty": 2},
            {"key": "exact.37", "no": "37", "stem": "REFLEXIVE37 dress oneself", "tags": ["反身代词"]}]},
        {"key": "generic", "no": "IV", "stem": "GENERIC_ONLY", "tags": ["语法", "词汇"]}]}
    imported_other = import_zip(bank_app, package(other))
    with bank_app.app_context():
        db = a.get_db()
        rows = bank.paper_questions(db, imported.paper_id)["rows"]
        return {"paper_id": imported.paper_id, "question": rows[0], "others": rows[1:],
                "version": bank.get_paper(db, imported.paper_id)["content_hash"], "other_id": imported_other.paper_id}


def test_related_followups_are_not_rejected_or_dropped():
    for text in ("by和with的区别是什么？", "被动语态有哪些用法？"):
        assert assistant.is_in_scope([{"role": "user", "content": text}])
    for text in ("我想讨论这套卷子的第32小问", "这一步为什么要这样写，能再慢一点解释吗？", "这里为什么用by而不是with？"):
        assert assistant.is_in_scope([{"role": "user", "content": text}], has_library_context=True)
    history = [{"role": "user", "content": "讲一下二次方程的求解步骤"},
               {"role": "assistant", "content": "先把方程整理成标准形式。"},
               {"role": "user", "content": "你能把刚才那一步用另外一种方法解释一下吗？"}]
    assert assistant.is_in_scope(history)
    assert assistant.scoped_messages(history)[-1] == history[-1]
    assert not assistant.is_in_scope([{"role": "user", "content": "这道题先别讲，给我旅游攻略"}], has_library_context=True)


def test_context_targets_32_without_changing_collection(english_paper, assistant_db, client_for, route_url):
    selection(client_for(3), route_url, english_paper, ["en.28", "en.32"])
    path = route_url("student_bank_question", qid=english_paper["question"]["id"], review=1)
    result = assistant.prepare_student_discussion(3, path, "我想讨论这套卷子的第32小问")
    reference = result["reference"]
    assert reference["part_no"] == "32" and reference["no"] == "II"
    assert reference["selected_parts"] == ["en.32"]
    assert reference["collected_parts"] == ["en.28", "en.32"]
    assert "SOURCE32" in json.dumps(reference) and "SOURCE28" not in json.dumps(reference)
    assert parse_qs(urlsplit(reference["url"]).query)["part"] == ["en.32"]
    again = assistant.prepare_student_discussion(3, reference["url"], "这里为什么用by而不是with？")
    assert again["reference"]["part_no"] == "32"
    assert "SOURCE28" not in json.dumps(again)
    kept = assistant._preserve_discussion_part(reference["url"], path)
    assert parse_qs(urlsplit(kept).query)["part"] == ["en.32"]


def test_same_paper_lookup_and_missing_part_do_not_guess(english_paper, assistant_db, route_url):
    path = route_url("student_bank_question", qid=english_paper["question"]["id"])
    moved = assistant.prepare_student_discussion(3, path, "这套卷子的第44小问")
    assert moved["reference"]["material"] == "徐汇英语一模"
    assert moved["reference"]["part_no"] == "44"
    missing = assistant.prepare_student_discussion(3, path, "这套卷子的第99小问")
    assert "未找到" in missing["clarification"] and missing["reference"]["url"] == path
    multiple = assistant.prepare_student_discussion(3, path, "第28小问和第32小问")
    assert "clarification" in multiple
    another = assistant.prepare_student_discussion(3, path, "普陀英语一模第32小问")
    assert "另一份试卷" in another["clarification"]
    assert another["reference"]["url"] == path


def test_english_similarity_matches_leaf_combination_not_mother(english_paper, assistant_db, client_for, route_url):
    path = route_url("student_bank_question", qid=english_paper["question"]["id"], part="en.32")
    result = assistant.my_similar_questions(3, path, limit=5)
    assert result["policy"]["granularity"] == "part"
    assert all(q["granularity"] == "part" for q in result["questions"])
    # 完整“介词＋被动”组合优先，不能把母题聚合标签当子问标签。
    assert result["questions"][0]["no"] in ("35", "44")
    first = result["questions"][0]
    assert "考点组合匹配" in "".join(first["reasons"])
    assert "介词" in "".join(first["reasons"]) and "被动语态" in "".join(first["reasons"])
    assert "GENERIC_ONLY" not in json.dumps(result) and "SOURCE32" not in json.dumps(result["questions"])
    partial = [q for q in result["questions"] if q["no"] in ("30", "31", "33")]
    assert partial and all("部分考点匹配" in "".join(q["reasons"]) for q in partial)
    part_key = parse_qs(urlsplit(first["url"]).query)["part"][0]
    html = client_for(3).get(first["url"]).get_data(as_text=True)
    assert part_open(html, part_key)
    assert 'data-focused="true"' in html
    assert "SOURCE28" not in html.split("<aside", 1)[1]
    selection(client_for(3), route_url, english_paper, ["en.28", "en.32"])
    focused_html = client_for(3).get(path).get_data(as_text=True)
    assert "REFLEXIVE37" not in focused_html.split("<aside", 1)[1]


def test_english_generic_tags_do_not_produce_fake_recommendations(english_paper, assistant_db, bank_app):
    with bank_app.app_context():
        db = a.get_db()
        q = english_paper["question"]
        data = q["data"]
        data["subquestions"][1]["tags"] = ["语法", "词汇", "Grammar & Vocabulary"]
        db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?", (json.dumps(data), q["id"]))
        db.commit()
        current = bank.get_question(db, q["id"])
        similar, policy = student.similar_questions(db, current, keys=["en.32"])
        assert similar == [] and policy["granularity"] == "part"


def test_non_english_similarity_remains_mother_based(student_paper, bank_app):
    with bank_app.app_context():
        similar, policy = student.similar_questions(a.get_db(), student_paper["question"], keys=["q0.1"])
    assert policy["version"] == "rules-v1"
    assert [q["question_no"] for q in similar] == ["2"]
    assert all("part_key" not in q for q in similar)


def test_reply_allows_general_subject_and_checks_latest_turn(monkeypatch):
    called = []
    def chat(*args, **kwargs):
        called.append(args[2])
        return {"content": "可以用配方法求解二次方程。"}, "stop", ""
    monkeypatch.setattr(assistant.llm, "chat_completion", chat)
    cfg = {"api_url": "https://offline.example", "api_key": "offline", "model": "test-model"}
    message = {"role": "user", "content": "怎么求解二次方程？"}
    text, _, err = assistant.reply([message], cfg, 3, role="student")
    assert "配方法" in text and not err
    called.clear()
    text, _, err = assistant.reply([message, {"role": "user", "content": "给我旅游攻略"}], cfg, 3, role="student")
    assert not text and err and called == []


def test_chat_uses_verified_small_question_and_marks_ai(english_paper, assistant_db, client_for, route_url, monkeypatch):
    from utilities import llm
    observed = []
    monkeypatch.setattr(llm, "resolve_config", lambda *_: {"api_url": "https://offline.example", "api_key": "offline", "model": "test-model"})
    def chat(*args, **kwargs):
        observed.append(args[2])
        return {"content": "这里by引出动作的施事，可核对被动语态的结构。"}, "stop", ""
    monkeypatch.setattr(llm, "chat_completion", chat)
    path = route_url("student_bank_question", qid=english_paper["question"]["id"])
    data = {"question_url": path, "messages": [{"role": "user", "content": "我想讨论这套卷子的第32小问"}]}
    response = client_for(3).post(route_url("assistant_chat"), json=data, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200 and response.json["generated_by"] == "ai"
    assert response.json["reference"]["part_no"] == "32"
    payload = json.dumps(observed[0]["messages"])
    assert "SOURCE32" in payload and "SOURCE28" not in payload
    observed.clear()
    data["messages"][0]["content"] = "这套卷子的第99小问"
    response = client_for(3).post(route_url("assistant_chat"), json=data, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200 and response.json["generated_by"] == "system"
    assert "未找到" in response.json["reply"] and not observed


def test_school_context_still_requires_enrollment(school_paper, assistant_db, route_url):
    path = route_url("student_school_question", pid=school_paper["pid"], key="q0")
    result = assistant.prepare_student_discussion(3, path, "这道题的第1小问")
    assert result["reference"]["selected_parts"] == ["q0.1"]
    assert "PRIVATE_ANSWER" not in json.dumps(result)
    assert "error" in assistant.prepare_student_discussion(5, path, "这道题的第1小问")
