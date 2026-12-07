"""外层元信息、逐级并集与无 AI 调用的批量标记。"""
import json
import io
import sqlite3
import zipfile

import pytest

import app as a
from tests.test_system_bank import bank_app, import_zip, manifest, package  # noqa: F401
from utilities import system_bank as bank, system_bank_workflow as flow


@pytest.fixture
def marked_paper(bank_app, manifest):
    children = manifest["questions"][1]["subquestions"]
    children[1]["subquestions"] = [
        {"key": "q1.2.1", "no": "(2a)", "stem": "嵌套小问甲", "tags": ["串联电路"],
         "ai_marks": [{"vendor": "google", "model": "gemini-3-pro"}]},
        {"key": "q1.2.2", "no": "(2b)", "stem": "嵌套小问乙", "tags": ["电功率"],
         "ai_marks": [{"vendor": "anthropic", "model": "Claude Opus 4.5"}]},
    ]
    children[0]["ai_marks"] = [{"vendor": "google", "model": "Gemini 3 Pro"}]
    manifest["questions"][0]["ai_marks"] = [{"vendor": "openai", "model": "GPT-5"}]
    for question in manifest["questions"]:
        for part in bank.walk_parts(question):
            if not part.get("subquestions"):
                part.update(answer="合成答案", solution="合成解析", method_tags=["控制变量法"], difficulty=2.5)
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        rows = db.execute("SELECT id FROM system_bank_questions ORDER BY ordinal").fetchall()
    return {"pid": result.paper_id, "qid": rows[1][0], "other_qid": rows[0][0], "manifest": manifest}


def current_version(application, pid):
    with application.app_context():
        return bank.get_paper(a.get_db(), pid)["content_hash"]


def post_marks(client, route_url, application, paper, selected, *, endpoint="system_bank_selected_ai_marks", **extra):
    params = {"qid": paper["qid"]} if endpoint == "system_bank_question_ai_marks" else {"pid": paper["pid"]}
    return client.post(route_url(endpoint, **params), headers={"X-CSRF-Token": "regression-token"},
                       json={"selected": selected, "mark": "google|Gemini 3.8 Flash",
                             "version": current_version(application, paper["pid"]), **extra})


def stored(application, pid):
    with application.app_context():
        db = a.get_db()
        return [tuple(row) for row in db.execute("SELECT id,question_json,ai_marks FROM system_bank_questions WHERE paper_id=? ORDER BY id", (pid,))]


def models(marks):
    return [m["model"] for m in marks]


def test_recursive_unions_and_completeness_are_read_only_and_not_paginated(bank_app, marked_paper):
    before = stored(bank_app, marked_paper["pid"])
    with bank_app.app_context():
        db = a.get_db()
        paper = bank.get_paper(db, marked_paper["pid"])
        question = bank.get_question(db, marked_paper["qid"])
        assert len(paper["ai_marks"]) == 3 and len(question["ai_marks"]) == 2
        assert question["own_ai_marks"] == []
        middle = question["data"]["subquestions"][1]
        assert len(middle["ai_marks"]) == 2 and middle["own_ai_marks"] == []
        assert middle["aggregate_tags"] == ["欧姆定律", "串联电路", "电功率"]
        assert paper["is_complete"] and question["is_complete"] and middle["is_complete"]
        assert paper["complete_questions"] == 2
        assert len(bank.list_papers(db, per_page=1)["rows"][0]["ai_marks"]) == 3
        assert bank.paper_questions(db, paper["id"], per_page=1)["total"] == 2
    assert stored(bank_app, marked_paper["pid"]) == before


def test_incomplete_leaf_propagates_to_each_ancestor_and_outer_card(bank_app, marked_paper, client_for, route_url):
    with bank_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT question_json FROM system_bank_questions WHERE id=?", (marked_paper["qid"],)).fetchone()
        question = json.loads(row[0])
        question["subquestions"][1]["subquestions"][1]["solution"] = ""
        db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?", (bank._json(question), marked_paper["qid"]))
        db.commit()
        view = bank.get_question(db, marked_paper["qid"])
        assert view["completeness_issues"] == ["解析"]
        assert view["data"]["subquestions"][0]["is_complete"]
        assert not view["data"]["subquestions"][1]["is_complete"]
        assert not bank.get_paper(db, marked_paper["pid"])["is_complete"]
    html = client_for(1).get(route_url("system_bank")).get_data(as_text=True)
    article = html.split('<article class="card bank-paper">')[1].split("</article>")[0]
    assert "内容不完整" in article and "Gemini 3 Pro" in article and "Claude Opus 4.5" in article
    assert "<details" not in article  # 标记不藏在折叠区域


def test_explicit_ai_provenance_is_visible_but_description_does_not_fabricate_marks(bank_app, marked_paper):
    with bank_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT question_json FROM system_bank_questions WHERE id=?", (marked_paper["qid"],)).fetchone()
        raw = json.loads(row[0])
        raw["subquestions"][1]["subquestions"][1]["generation_model"] = "hai-google/gemini-3.8-flash"
        db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?", (bank._json(raw), marked_paper["qid"]))
        db.execute("UPDATE system_bank_papers SET description='AI Qwen3-Max' WHERE id=?", (marked_paper["pid"],))
        db.commit()
        paper = bank.get_paper(db, marked_paper["pid"])
        generated = next(m for m in paper["ai_marks"] if m["model"] == "gemini-3.8-flash")
        assert generated["source"] == "generate" and generated["at"] == "来源记录未注明时间"
        assert "Qwen3-Max" not in models(paper["ai_marks"])


@pytest.mark.parametrize("uid", [1, 2, 6])
@pytest.mark.parametrize("endpoint", ["system_bank_selected_ai_marks", "system_bank_question_ai_marks"])
def test_staff_can_mark_selected_leaf_and_repeat_is_noop(bank_app, marked_paper, client_for, route_url, uid, endpoint):
    client = client_for(uid)
    before = stored(bank_app, marked_paper["pid"])
    old_version = current_version(bank_app, marked_paper["pid"])
    response = post_marks(client, route_url, bank_app, marked_paper, ["part:q1.2.1"], endpoint=endpoint)
    assert response.status_code == 200 and response.json["added_parts"] == 1
    assert response.json["version"] != old_version
    with bank_app.app_context():
        db = a.get_db()
        view = bank.get_question(db, marked_paper["qid"])
        assert "Gemini 3.8 Flash" in models(view["ai_marks"])
        assert "Gemini 3.8 Flash" in models(view["data"]["subquestions"][1]["ai_marks"])
        assert "Gemini 3.8 Flash" not in models(view["data"]["subquestions"][1]["subquestions"][1]["ai_marks"])
        assert "Gemini 3.8 Flash" in models(bank.get_paper(db, marked_paper["pid"])["ai_marks"])
        assert view["own_ai_marks"] == []  # 只存直接标记，父题不反复写入并集
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 0
    after = stored(bank_app, marked_paper["pid"])
    assert after[0] == before[0]
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.2.1"], endpoint=endpoint).json["added_parts"] == 0
    assert stored(bank_app, marked_paper["pid"]) == after


def test_overlapping_parent_and_child_selection_marks_each_position_once(bank_app, marked_paper, client_for, route_url):
    response = post_marks(client_for(2), route_url, bank_app, marked_paper,
                          [f"mother:{marked_paper['qid']}", "part:q1.2", "part:q1.2.1", "part:q1.2.1"])
    assert response.status_code == 200 and response.json["added_parts"] == 5
    with bank_app.app_context():
        question = bank.get_question(a.get_db(), marked_paper["qid"])
        for part in bank.walk_parts(question["data"]):
            assert models(part["ai_marks"]).count("Gemini 3.8 Flash") == 1


@pytest.mark.parametrize("selected", [[], "part:q1", 42, [None], [{"key": "q1"}], ["part:foreign"], ["part:q1.2.1", "mother:99999"], ["part:q1"] * 101])
def test_bad_or_foreign_selections_are_atomic_400_not_500(bank_app, marked_paper, client_for, route_url, selected):
    before = stored(bank_app, marked_paper["pid"])
    version = current_version(bank_app, marked_paper["pid"])
    assert post_marks(client_for(2), route_url, bank_app, marked_paper, selected).status_code == 400
    assert stored(bank_app, marked_paper["pid"]) == before
    assert current_version(bank_app, marked_paper["pid"]) == version


def test_single_question_scope_rejects_other_mother_and_stale_versions(bank_app, marked_paper, client_for, route_url):
    client = client_for(2)
    assert post_marks(client, route_url, bank_app, marked_paper, [f"mother:{marked_paper['other_qid']}"],
                      endpoint="system_bank_question_ai_marks").status_code == 400
    old = current_version(bank_app, marked_paper["pid"])
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.1"]).status_code == 200
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.2"], version=old).status_code == 409
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.2"], mark="google|拼错模型").status_code == 400


@pytest.mark.parametrize("status", sorted(bank.BUSY_WORKFLOW_STATES))
def test_busy_workflows_reject_bulk_marks(bank_app, marked_paper, client_for, route_url, status):
    with bank_app.app_context():
        db = a.get_db()
        db.execute("UPDATE system_bank_papers SET workflow_status=? WHERE id=?", (status, marked_paper["pid"]))
        db.commit()
    assert post_marks(client_for(2), route_url, bank_app, marked_paper, ["part:q1.1"]).status_code == 409


@pytest.mark.parametrize("uid,expected", [(3, 403), (4, 403), (5, 403), (None, 401)])
def test_bulk_marks_keep_role_boundaries(bank_app, marked_paper, client_for, route_url, uid, expected):
    client = client_for(uid) if uid else bank_app.test_client()
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.1"]).status_code == expected


def test_bulk_marks_roll_back_all_rows_on_database_failure(bank_app, marked_paper):
    before = stored(bank_app, marked_paper["pid"])
    with bank_app.app_context():
        db = a.get_db()
        db.execute("CREATE TRIGGER reject_mark_update BEFORE UPDATE ON system_bank_papers BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            bank.add_selected_ai_marks(db, marked_paper["pid"], ["part:q0", "part:q1.1"],
                                       vendor="google", model="Gemini 3.8 Flash", edited_by=2,
                                       expected_version=bank.get_paper(db, marked_paper["pid"])["content_hash"])
    assert stored(bank_app, marked_paper["pid"]) == before


def test_missing_csrf_and_non_object_json_do_not_change_data(bank_app, marked_paper, client_for, route_url):
    client = client_for(2)
    url = route_url("system_bank_selected_ai_marks", pid=marked_paper["pid"])
    before = stored(bank_app, marked_paper["pid"])
    assert client.post(url, json={"selected": ["part:q1.1"]}).status_code == 401
    assert client.post(url, json=["part:q1.1"], headers={"X-CSRF-Token": "regression-token"}).status_code == 400
    assert stored(bank_app, marked_paper["pid"]) == before


def test_export_keeps_direct_marks_without_materializing_parent_unions(bank_app, marked_paper, client_for, route_url):
    client = client_for(2)
    assert post_marks(client, route_url, bank_app, marked_paper, ["part:q1.2.1"]).status_code == 200
    response = client.get(route_url("system_bank_material_export", pid=marked_paper["pid"]))
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        exported = json.loads(archive.read("manifest.json"))
    assert exported["exam"]["ai_marks"] == []
    assert not exported["questions"][1].get("ai_marks")
    leaf = exported["questions"][1]["subquestions"][1]["subquestions"][0]
    assert "Gemini 3.8 Flash" in models(leaf["ai_marks"])
    new = import_zip(bank_app, package(exported))
    with bank_app.app_context():
        view = bank.get_paper(a.get_db(), new.paper_id)
        assert "Gemini 3.8 Flash" in models(view["ai_marks"])


def test_removing_paper_direct_mark_keeps_child_union(bank_app, marked_paper, client_for, route_url):
    client = client_for(1)
    url = route_url("system_bank_paper_ai_marks", pid=marked_paper["pid"])
    before = stored(bank_app, marked_paper["pid"])
    added = client.post(url, data={"_csrf": "regression-token", "mark": "google|Gemini 3 Pro",
                                   "version": current_version(bank_app, marked_paper["pid"])})
    assert added.status_code == 302
    removed = client.post(url, data={"_csrf": "regression-token", "action": "remove", "vendor": "google",
                                     "model": "Gemini 3 Pro", "version": current_version(bank_app, marked_paper["pid"])})
    assert removed.status_code == 302
    with bank_app.app_context():
        paper = bank.get_paper(a.get_db(), marked_paper["pid"])
        assert paper["own_ai_marks"] == []
        assert "Gemini 3 Pro" in models(paper["inherited_ai_marks"])
    assert stored(bank_app, marked_paper["pid"]) == before


def test_native_form_can_batch_multiple_subquestions(bank_app, marked_paper, client_for, route_url):
    client = client_for(6)
    response = client.post(route_url("system_bank_question_ai_marks", qid=marked_paper["qid"]),
                           data={"_csrf": "regression-token", "mark": "openai|GPT-4o",
                                 "version": current_version(bank_app, marked_paper["pid"]),
                                 "selected": ["part:q1.2.1", "part:q1.2.2"]})
    assert response.status_code == 302 and client.get(response.location).status_code == 200
    with bank_app.app_context():
        question = bank.get_question(a.get_db(), marked_paper["qid"])
        assert models(question["ai_marks"]).count("GPT-4o") == 1
        assert "GPT-4o" not in models(question["data"]["subquestions"][0]["ai_marks"])


def test_completeness_scan_rolls_back_one_paper_and_preserves_new_marks(bank_app, marked_paper, client_for, route_url):
    assert post_marks(client_for(2), route_url, bank_app, marked_paper, ["part:q1.2.1"]).status_code == 200
    before = stored(bank_app, marked_paper["pid"])
    with bank_app.app_context():
        db = a.get_db()
        db.execute(f"CREATE TRIGGER reject_second_scan BEFORE UPDATE ON system_bank_questions WHEN NEW.id={marked_paper['qid']} "
                   "BEGIN SELECT RAISE(ABORT,'synthetic scan failure'); END")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            flow.run_completeness_scan(db, [marked_paper["pid"]])
        assert not db.in_transaction
    assert stored(bank_app, marked_paper["pid"]) == before


def test_paper_and_question_offer_bulk_picker_and_all_roles_see_outer_badges(bank_app, marked_paper, client_for, route_url):
    for uid in (1, 2, 6):
        for endpoint, values in [("system_bank_paper", {"pid": marked_paper["pid"]}),
                                 ("system_bank_question", {"qid": marked_paper["qid"]})]:
            response = client_for(uid).get(route_url(endpoint, **values))
            assert response.status_code == 200
            html = response.get_data(as_text=True)
            assert "给选中项添加 AI 标记" in html and 'id="bank-marks-form"' in html
            assert 'data-bank-mark-value="part:q1.2' in html
            assert "内容完整" in html and "Gemini 3 Pro" in html
    for mode in ("papers", "questions"):
        html = client_for(3).get(route_url("student_bank", mode=mode)).get_data(as_text=True)
        assert "内容完整" in html and "Claude Opus 4.5" in html
        assert "bank-marks-form" not in html
