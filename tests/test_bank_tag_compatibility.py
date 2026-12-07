"""Persisted legacy/AI tags must not break any role's question-bank entry points."""
import io
import json
import zipfile

import pytest

import app as a
from tests.test_system_bank import bank_app, import_zip, manifest, package, question_form  # noqa: F401
from utilities import assistant, student_bank as student, student_school_exams as school
from utilities import system_bank as bank, system_bank_workflow as flow


@pytest.fixture
def legacy_tags(bank_app, manifest):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        # Import validates/normalizes tags, so reproduce the actual persisted format
        # instead of passing the object tags through the importer again.
        rows = db.execute("SELECT id,question_json FROM system_bank_questions ORDER BY ordinal").fetchall()
        for row in rows:
            data = json.loads(row["question_json"])
            for part in bank.walk_parts(data):
                part["tags"] = [{"tag": tag, "category": "旧分类"} for tag in part["tags"]]
                part["method_tags"] = [{"name": "控制变量法"}]
            db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?",
                       (bank._json(data), row["id"]))
        bank.collect_for_review(db, 3, [row["id"] for row in rows])
        db.commit()
        return {"pid": result.paper_id, "qid": rows[1]["id"],
                "version": bank.get_paper(db, result.paper_id)["content_hash"]}


def snapshot(db):
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("system_bank_papers", "system_bank_questions", "system_bank_question_tags",
                          "student_bank_question_reviews", "ai_operations", "ai_usage_events")}


@pytest.mark.parametrize("uid", [1, 2, 6, 3, 4, 5, None], ids=["admin", "teacher", "other-teacher", "student", "other-student", "outsider", "anonymous"])
def test_legacy_tag_pages_role_matrix(bank_app, legacy_tags, client_for, route_url, uid):
    client = client_for(uid) if uid else bank_app.test_client()
    staff = uid in (1, 2, 6)
    pupil = uid in (3, 4, 5)
    with bank_app.app_context():
        before = snapshot(a.get_db())
    routes = [
        ("system_bank", {}, staff),
        ("system_bank_paper", {"pid": legacy_tags["pid"]}, staff),
        ("system_bank_paper_edit", {"pid": legacy_tags["pid"]}, staff),
        ("system_bank_question", {"qid": legacy_tags["qid"]}, staff),
        ("system_bank_question_edit", {"qid": legacy_tags["qid"]}, staff),
        ("system_bank_workflow_status", {"pid": legacy_tags["pid"]}, staff),
        ("system_bank_material_export", {"pid": legacy_tags["pid"]}, staff),
        ("student_bank", {}, pupil),
        ("student_bank", {"mode": "questions"}, pupil),
        ("student_bank_paper", {"pid": legacy_tags["pid"]}, pupil),
        ("student_bank_question", {"qid": legacy_tags["qid"]}, pupil),
        ("student_bank_question", {"qid": legacy_tags["qid"], "review": 1}, pupil),
        ("student_bank_notebook", {}, pupil),
    ]
    for endpoint, values, allowed in routes:
        response = client.get(route_url(endpoint, **values))
        expected = 200 if allowed else 403 if uid else 302
        assert response.status_code == expected, (uid, endpoint, response.get_data(as_text=True)[:200])
        if allowed and endpoint in ("system_bank_paper", "system_bank_question", "system_bank_question_edit",
                                    "student_bank_paper", "student_bank_question"):
            html = response.get_data(as_text=True)
            assert "欧姆定律" in html and "串联电路" in html
            assert "&#39;tag&#39;" not in html and "&#39;category&#39;" not in html
    with bank_app.app_context():
        assert snapshot(a.get_db()) == before  # no GET rewrites, reindexing or AI calls


@pytest.mark.parametrize("raw,expected", [
    (["力学", {"tag": " 电学 ", "category": "物理"}, {"name": "光学"}, "力学"], ["力学", "电学", "光学"]),
    ("欧姆定律", ["欧姆定律"]),
    ({"name": "欧姆定律"}, ["欧姆定律"]),
    (None, []), ([], []), (42, []),
    ([{}, None, True, 3, ["嵌套"], {"tag": ["坏标签"]}, "", "  ", "有效"], ["有效"]),
])
def test_read_tags_normalizes_every_part_without_mutating_storage(bank_app, legacy_tags, raw, expected):
    with bank_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT question_json FROM system_bank_questions WHERE id=?", (legacy_tags["qid"],)).fetchone()
        data = json.loads(row[0])
        for part in bank.walk_parts(data):
            part["tags"] = raw
            part["method_tags"] = raw
        stored = bank._json(data)
        db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?", (stored, legacy_tags["qid"]))
        db.commit()
        question = bank.get_question(db, legacy_tags["qid"])
        assert question["tags"] == sorted(expected)
        for part in bank.walk_parts(question["data"]):
            assert part["tags"] == expected and part["method_tags"] == expected
        assert db.execute("SELECT question_json FROM system_bank_questions WHERE id=?", (legacy_tags["qid"],)).fetchone()[0] == stored


def test_legacy_tags_search_similarity_and_assistant(bank_app, legacy_tags):
    with bank_app.app_context():
        db = a.get_db()
        question = bank.get_question(db, legacy_tags["qid"])
        assert bank.search_questions(db, tags="串联电路")["rows"][0]["id"] == question["id"]
        assert bank.paper_questions(db, legacy_tags["pid"])["total"] == 2
        assert student.notebook(db, 3)["total"] == 2
        assert student.notebook(db, 4)["total"] == 0
        similar, _ = student.similar_questions(db, question, keys=["q1.2"])
        assert similar and "控制变量法" in " ".join(similar[0]["reasons"])
        assert bank.related_questions(db, question)
        assert assistant._tags_in_selection(question, ["q1.2"]) == ["串联电路", "欧姆定律"]


@pytest.mark.parametrize("uid", [1, 2, 6])
def test_legacy_tags_edit_and_export_preserve_categories_and_indices(bank_app, legacy_tags, client_for, route_url, uid):
    client = client_for(uid)
    data = question_form(bank_app, legacy_tags["qid"], {"q1.2": {"solution": "人工补充解析"}})
    response = client.post(route_url("system_bank_question_edit", qid=legacy_tags["qid"]), data=data)
    assert response.status_code == 302
    assert client.get(response.location).status_code == 200
    with bank_app.app_context():
        db = a.get_db()
        question = bank.get_question(db, legacy_tags["qid"])
        assert question["index_code"] == "SBQ-000002"
        assert question["data"]["subquestions"][1]["solution"] == "人工补充解析"
        assert db.execute("SELECT category FROM system_bank_question_tags WHERE question_id=? AND tag='串联电路'",
                          (question["id"],)).fetchone()[0] == "电学"
        assert student.notebook_counts(db, 3)["total"] == 2
    response = client.get(route_url("system_bank_material_export", pid=legacy_tags["pid"]))
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        exported = json.loads(archive.read("manifest.json"))
    assert exported["questions"][1]["subquestions"][1]["tags"] == ["欧姆定律", "串联电路"]


@pytest.mark.parametrize("objects", [False, True], ids=["string-tags", "object-tags"])
def test_completeness_scan_only_writes_completeness_fields(bank_app, manifest, objects):
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        if objects:
            rows = db.execute("SELECT id,question_json FROM system_bank_questions").fetchall()
            for row in rows:
                question = json.loads(row["question_json"])
                for part in bank.walk_parts(question):
                    part["tags"] = [{"tag": tag, "category": "历史分类"} for tag in part["tags"]]
                db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?",
                           (bank._json(question), row["id"]))
            db.commit()
        before = snapshot(db)
        original = {row["id"]: json.loads(row["question_json"]) for row in db.execute("SELECT * FROM system_bank_questions")}
        summary = flow.run_completeness_scan(db, [result.paper_id])
        assert summary["mothers_total"] == 2 and summary["parts_total"] == 3
        for row in db.execute("SELECT * FROM system_bank_questions"):
            after = json.loads(row["question_json"])
            for part in bank.walk_parts(after):
                part.pop("completeness_issues", None)
                part.pop("is_complete", None)
            assert after == original[row["id"]]
        current = snapshot(db)
        for table in before.keys() - {"system_bank_questions"}:
            assert current[table] == before[table]
        assert bank.paper_questions(db, result.paper_id)["total"] == 2


@pytest.mark.parametrize("raw,filled", [([{"tag": "知识点"}], True), ("知识点", True),
                                     ([{}, {"tag": []}, None], False), (12, False)])
def test_tag_completeness_and_fill_only_are_type_safe(raw, filled):
    mother = {"key": "q0", "tags": raw, "method_tags": raw, "answer": "答案", "solution": "解析", "difficulty": 2}
    missing = flow._check_part_completeness(mother)
    assert ("tags" not in missing) == filled
    assert ("method_tags" not in missing) == filled
    assert flow._field_already_filled(mother, "tags") == filled
    assert flow._field_already_filled(mother, "method_tags") == filled
    flow._apply_tags_only(mother, {"q0": {"tags": ["新知识点"], "method_tags": ["新方法"]}}, "test-model", fill_only=True)
    assert mother["tags"] == (raw if filled else ["新知识点"])


def test_school_publication_object_tags_remain_searchable_without_leaking_answers():
    raw = [{"key": "q0", "stem": "公开题干", "tags": [{"name": "力学"}],
            "method_tags": [{"tag": "控制变量法"}], "answer": "教师答案", "solution": "教师解析"}]
    hidden = school.publication_questions(raw, include_answers=False, include_solutions=False)[0]
    assert hidden["tags"] == ["力学"]
    assert hidden["answer"] == hidden["solution"] == "" and hidden["method_tags"] == []
    visible = school.publication_questions(raw, include_answers=True, include_solutions=True)[0]
    assert visible["method_tags"] == ["控制变量法"]
