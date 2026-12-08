"""错题复习勾选与助手相似题：隔离数据库、真实签名链接和学生资料边界。"""
import json

import pytest

import app as a
from utilities import assistant, student_bank as student, system_bank as bank
from tests.test_student_bank import student_paper, selection  # noqa: F401
from tests.test_system_bank import bank_app  # noqa: F401
from tests.test_student_school_exams import school_paper, collect  # noqa: F401


@pytest.fixture
def assistant_db(teaching_app, monkeypatch):
    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])
    monkeypatch.setattr(assistant, "_signed_id_ready", True)
    monkeypatch.setattr(assistant, "_signed_id_signer", teaching_app.url_map.gradelogy_signer)


def test_similarity_uses_own_selection_and_returns_openable_links(student_paper, assistant_db,
                                                                  client_for, route_url, bank_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.1"])
    path = route_url("student_bank_question", qid=student_paper["question"]["id"], review=1)
    out = assistant.my_similar_questions(3, path)
    assert out["reference"]["selected_parts"] == ["q0.1"]
    assert len(out["questions"]) == 1
    item = out["questions"][0]
    assert item["no"] == "2" and "欧姆定律" in "".join(item["reasons"])
    assert item["material"] == "学生主动收录合成试卷" and item["year"] == 2026
    assert client.get(item["url"]).status_code == 200
    assert client.get(item["paper_url"]).status_code == 200
    assert not item["in_my_notebook"]
    # 查相似题不执行写操作；其他学生收录不改变本人的选题范围。
    selection(client_for(4), route_url, student_paper, ["q0.2"])
    assert assistant.my_similar_questions(3)["questions"][0]["no"] == "2"
    assert assistant.my_similar_questions(4)["questions"][0]["no"] == "3"
    with bank_app.app_context():
        assert student.notebook_counts(a.get_db(), 3)["total"] == 1
        assert student.notebook_counts(a.get_db(), 3)["reviewed"] == 0
    text = assistant._link_appendix("找到了相似练习。", [{"tool": "my_similar_questions", "result": json.dumps(out)}])
    assert item["url"] in text
    assert "my_similar_questions" in {t["name"] for t in assistant.tools_for_role("student")}
    assert "my_similar_questions" not in {t["name"] for t in assistant.tools_for_role("teacher")}


def test_similarity_validates_link_part_and_empty_results(student_paper, assistant_db, route_url, bank_app):
    path = route_url("student_bank_question", qid=student_paper["question"]["id"])
    assert "error" in assistant.my_similar_questions(3)
    for url in ("https://example.org" + path, "/system-bank/questions/1", "/student/bank/questions/tampered", path + "?part=foreign"):
        assert "error" in assistant.my_similar_questions(3, url)
    out = assistant.my_similar_questions(3, path + "?part=q0.2", limit=1)
    assert out["questions"][0]["no"] == "3"
    with bank_app.app_context():
        db = a.get_db()
        db.execute("DELETE FROM system_bank_questions WHERE id<>?", (student_paper["question"]["id"],))
        db.commit()
    assert assistant.my_similar_questions(3, path)["questions"] == []


def test_similarity_school_snapshot_permissions(school_paper, assistant_db, client_for, route_url):
    path = route_url("student_school_question", pid=school_paper["pid"], key="q0")
    collect(client_for(3), route_url, school_paper, ["q0.1"])
    out = assistant.my_similar_questions(3, path)
    assert out["reference"]["selected_parts"] == ["q0.1"]
    assert "PRIVATE_ANSWER" not in json.dumps(out)
    assert "PRIVATE_SOLUTION" not in json.dumps(out)
    assert "error" in assistant.my_similar_questions(5, path)
    for pid in (school_paper["outside"], school_paper["teacher_only"]):
        assert "error" in assistant.my_similar_questions(3, route_url("student_school_question", pid=pid, key="q0"))


def test_unified_detail_page_binds_bank_and_school_assistant_context(
        student_paper, school_paper, assistant_db, client_for, route_url, bank_app, teaching_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.1"])
    with bank_app.app_context():
        bank_review_id = a.get_db().execute(
            "SELECT id FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
    bank_url = route_url("student_wrong_question_detail", source_type="bank", record_id=bank_review_id)
    bank_html = client.get(bank_url).get_data(as_text=True)
    assert f'data-assistant-question="{bank_url}"' in bank_html
    assert assistant.my_library_question(3, bank_url)["subject"] == "物理"

    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        school_review_id = a.get_db().execute(
            "SELECT id FROM student_exam_question_reviews WHERE student_id=3").fetchone()[0]
    school_url = route_url("student_wrong_question_detail", source_type="school", record_id=school_review_id)
    school_html = client.get(school_url).get_data(as_text=True)
    assert f'data-assistant-question="{school_url}"' in school_html
    reference = assistant.my_library_question(3, school_url)
    assert reference["subject"] == "物理" and "PRIVATE_ANSWER" not in json.dumps(reference)


def test_unified_wrong_question_detail_links_bind_all_source_contexts(
        student_paper, school_paper, assistant_db, client_for, route_url, teaching_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0.1"])
    with teaching_app.app_context():
        db = a.get_db()
        bank_review_id = db.execute(
            "SELECT id FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
    bank_url = route_url("student_wrong_question_detail", source_type="bank", record_id=bank_review_id)
    bank_reference = assistant.my_library_question(3, bank_url)
    assert bank_reference["subject"] == "物理" and "selected_parts" in bank_reference

    collect(client, route_url, school_paper, ["q0.1"])
    with teaching_app.app_context():
        exam_review_id = a.get_db().execute(
            "SELECT id FROM student_exam_question_reviews WHERE student_id=3").fetchone()[0]
    school_url = route_url("student_wrong_question_detail", source_type="school", record_id=exam_review_id)
    school_reference = assistant.my_library_question(3, school_url)
    assert school_reference["subject"] == "物理"
    assert "PRIVATE_ANSWER" not in json.dumps(school_reference)

    homework_url = route_url("student_wrong_question_detail", source_type="homework", record_id=40)
    homework_reference = assistant.my_library_question(3, homework_url)
    assert homework_reference["question_id"] == 40
    assert homework_reference["subject"] == "物理"
    assert homework_reference["student_answer"] == "合成作答"


def test_review_checkbox_saves_and_unchecks_with_conflict_protection(student_paper, client_for, route_url):
    client, qid = client_for(3), student_paper["question"]["id"]
    selection(client, route_url, student_paper, ["q0.1"])
    html = client.get(route_url("student_bank_question", qid=qid, review=1)).get_data(as_text=True)
    assert 'name="reviewed"' in html and 'data-assistant-question=' in html
    url = route_url("student_bank_review", qid=qid)
    data = {"_csrf": "regression-token", "review_checkbox": "1", "reviewed": "1", "revision": 1}
    assert client.post(url, data=data).status_code == 302
    assert client.post(url, data=data).status_code == 409
    html = client.get(route_url("student_bank_question", qid=qid, review=1)).get_data(as_text=True)
    assert 'aria-label="第 1 题已复习" checked' in html
    data.pop("reviewed")
    data["revision"] = 2
    assert client.post(url, data=data).status_code == 302
    assert client_for(4).post(url, data=data).status_code == 404


def test_school_review_checkbox_and_subject_alias(school_paper, student_paper, assistant_db,
                                                 client_for, route_url, teaching_app):
    client = client_for(3)
    collect(client, route_url, school_paper, ["q0.1"])
    path = route_url("student_school_question", pid=school_paper["pid"], key="q0")
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='初中物理' WHERE id=10")
        db.commit()
    assert assistant.my_similar_questions(3, path)["questions"][0]["no"] == "2"
    url = route_url("student_school_review", pid=school_paper["pid"], key="q0")
    data = {"_csrf": "regression-token", "review_checkbox": "1", "reviewed": "1", "revision": 1}
    assert client.post(url, data=data).status_code == 302
    data.pop("reviewed")
    data["revision"] = 2
    assert client.post(url, data=data).status_code == 302


def test_narrative_lookup_reads_only_library_and_visible_school(student_paper, school_paper,
                                                               assistant_db, route_url):
    result = assistant.search_my_library_questions(3, "电压", source="school")
    assert result["questions"] and result["questions"][0]["material"] == "本班期中真题"
    assert assistant.search_my_library_questions(5, "电压", source="school")["questions"][0]["material"] == "OUTSIDE_COURSE_EXAM"
    found = assistant.search_my_library_questions(3, "公共条件", subject="物理", source="bank")
    assert len(found["questions"]) == 1
    path = found["questions"][0]["url"] + "?part=q0.1"
    source = assistant.my_library_question(3, path)
    assert source["parts"][1]["answer"] == "$I=U/R$"
    assert all(p["key"] != "q0.2" for p in source["parts"])
    school = assistant.my_library_question(3, result["questions"][0]["url"])
    assert "PRIVATE_ANSWER" not in json.dumps(school)
    assert "PRIVATE_SOLUTION" not in json.dumps(school)
    assert "error" in assistant.search_my_library_questions(3, "a" * 201)


def test_model_metadata_and_text_only_chat(client_for, monkeypatch, route_url):
    from utilities import llm
    monkeypatch.setattr(llm, "resolve_config", lambda *_: {"model": "configured-model", "api_url": "https://private.example", "api_key": "private-key"})
    def reply(*args, usage_hook=None, **kwargs):
        usage_hook({"status": "success", "model": "response-model"})
        return "复习建议", [], ""
    monkeypatch.setattr(assistant, "reply", reply)
    client = client_for(3)
    conf = client.get(route_url("assistant_config"))
    assert conf.json == {"model": "configured-model", "configured": True}
    assert "private" not in conf.get_data(as_text=True)
    response = client.post(route_url("assistant_chat"), json={"messages": [{"role": "user", "content": "查询我的错题"}]}, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    assert response.json["configured_model"] == "configured-model"
    assert response.json["answer_model"] == "response-model"
    for payload in ({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": "data:..."}]}]},
                    {"messages": [], "attachments": ["test.png"]}):
        assert client.post(route_url("assistant_chat"), json=payload, headers={"X-CSRF-Token": "regression-token"}).status_code == 400


def test_discussion_requires_library_evidence(student_paper, assistant_db, route_url, monkeypatch):
    monkeypatch.setattr(assistant.llm, "chat_completion", lambda *args, **kwargs: ({"content": "按P=UI计算。"}, "stop", ""))
    cfg = {"model": "test-model", "api_url": "https://example.org", "api_key": "offline"}
    messages = [{"role": "user", "content": "这道题的解法是什么？"}]
    text, trace, err = assistant.reply(messages, cfg, 3, role="student")
    assert "定位库内题" in text and not trace and not err
    path = route_url("student_bank_question", qid=student_paper["question"]["id"], part="q0.1")
    text, trace, err = assistant.reply(messages, cfg, 3, role="student", question_url=path)
    assert text == "按P=UI计算。" and trace[0]["tool"] == "my_library_question" and not err
    assert assistant.search_my_library_questions(3, "学生主动收录 欧姆定律")["questions"]
