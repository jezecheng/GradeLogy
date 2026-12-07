"""扫描查重仅报告候选：不自动删除，跨分页比较，且不以元数据差异掩盖重卷。"""
import copy
import json
from pathlib import Path

import pytest

import app as a
from tests.test_system_bank import PNG, PDF, bank_app, import_zip, manifest, package  # noqa: F401
from utilities import system_bank as bank, system_bank_duplicates as dup, system_bank_workflow as flow


def add_paper(application, manifest, title, *, files=None, answer="合成答案"):
    data = copy.deepcopy(manifest)
    data["exam"]["title"] = title
    data["questions"][0]["answer"] = answer
    return import_zip(application, package(data, files)).paper_id


def report(application, target_ids=None):
    with application.app_context():
        return dup.find_duplicate_papers(a.get_db(), target_ids)


def evidence(result):
    return {match["kind"] for group in result["groups"] for match in group["matches"]}


def test_same_question_structure_ignores_title_answers_tags_keys_and_display_numbers(bank_app, manifest):
    first = add_paper(bank_app, manifest, "原始试卷")
    changed = copy.deepcopy(manifest)
    for index, question in enumerate(changed["questions"]):
        for part in bank.walk_parts(question):
            part.update(key=f"new-{part['key']}", no="新显示题号", source_no="新题号", tags=["人工新标签"],
                        solution="另一份人工解析", difficulty=5,
                        ai_marks=[{"vendor": "google", "model": "Gemini 3 Pro"}])
    second = add_paper(bank_app, changed, "不同标题的副本", answer="不同答案")
    result = report(bank_app)
    assert result["group_count"] == 1 and result["paper_count"] == 2
    assert [p["id"] for p in result["groups"][0]["papers"]] == [first, second]
    assert "questions" in evidence(result) and "title" not in evidence(result)


def test_same_pdf_detects_different_extractions_but_not_other_subjects(bank_app, manifest):
    manifest["files"] = {"exam_pdf": "paper.pdf"}
    first = add_paper(bank_app, manifest, "同源卷一", files={"paper.pdf": PDF})
    other = copy.deepcopy(manifest)
    other["questions"][0]["stem"] = "另一份识别结果，不再与原题干完全相同。"
    second = add_paper(bank_app, other, "同源卷二", files={"paper.pdf": PDF})
    other["exam"]["subject"] = "化学"
    third = add_paper(bank_app, other, "同一综合 PDF 的化学分卷", files={"paper.pdf": PDF})
    result = report(bank_app)
    assert "pdf" in evidence(result)
    assert {p["id"] for group in result["groups"] for p in group["papers"]} == {first, second}
    assert third not in {p["id"] for group in result["groups"] for p in group["papers"]}


def test_same_title_different_contents_are_explicitly_only_suspected(bank_app, manifest):
    add_paper(bank_app, manifest, "同名模拟卷")
    manifest["questions"][0]["stem"] = "完全不同的母题。"
    add_paper(bank_app, manifest, "同名模拟卷", answer="第二版答案")
    result = report(bank_app)
    assert result["groups"][0]["title_only"]
    assert evidence(result) == {"title"}


def test_weak_title_match_does_not_make_every_member_a_content_duplicate(bank_app, manifest):
    first = add_paper(bank_app, manifest, "原卷")
    second = add_paper(bank_app, manifest, "同名卷")
    manifest["questions"][0]["stem"] = "与前两张完全不同的题目。"
    third = add_paper(bank_app, manifest, "同名卷", answer="另一个版本")
    result = report(bank_app)
    assert result["group_count"] == 1
    papers = {p["id"]: p for p in result["groups"][0]["papers"]}
    assert not papers[first]["title_only_match"] and not papers[second]["title_only_match"]
    assert papers[third]["title_only_match"]


def test_overlapping_source_and_current_hash_matches_are_not_repeated(bank_app, manifest):
    first = add_paper(bank_app, manifest, "摘要卷一")
    manifest["questions"][0]["stem"] = "另一张的独立题干。"
    second = add_paper(bank_app, manifest, "摘要卷二")
    with bank_app.app_context():
        db = a.get_db()
        db.execute("UPDATE system_bank_papers SET source_content_hash='' WHERE id IN (?,?)", (first, second))
        db.execute("UPDATE system_bank_papers SET content_hash=?,source_content_hash=? WHERE id=?", ("1" * 64, "2" * 64, first))
        db.execute("UPDATE system_bank_papers SET content_hash=?,source_content_hash=? WHERE id=?", ("2" * 64, "1" * 64, second))
        db.commit()
    result = report(bank_app)
    assert result["group_count"] == 1
    assert len(result["groups"][0]["matches"]) == 1


@pytest.mark.parametrize("change", ["year", "subject", "exam_type", "formula_case", "operator", "hierarchy", "superscript"])
def test_no_false_content_matches_across_classifications_or_core_math(bank_app, manifest, change):
    manifest["questions"][0]["stem"] = r"求 $\Gamma+x$ 的值。"
    if change == "superscript": manifest["questions"][0]["stem"] = "求 $x²$ 的值。"
    add_paper(bank_app, manifest, "第一张卷")
    if change == "year": manifest["exam"]["year"] += 1
    elif change == "subject": manifest["exam"]["subject"] = "数学"
    elif change == "exam_type": manifest["exam"]["exam_type"] = "期末考试"
    elif change == "formula_case": manifest["questions"][0]["stem"] = r"求 $\gamma+x$ 的值。"
    elif change == "operator": manifest["questions"][0]["stem"] = r"求 $\Gamma-x$ 的值。"
    elif change == "superscript": manifest["questions"][0]["stem"] = "求 $x2$ 的值。"
    else: manifest["questions"][1]["subquestions"].reverse()
    add_paper(bank_app, manifest, "第二张卷", answer="第二版答案")
    assert report(bank_app)["groups"] == []


@pytest.mark.parametrize("same_image", [True, False])
def test_images_are_compared_by_content_not_rewritten_names(bank_app, manifest, same_image):
    manifest["questions"][0]["stem_images"] = ["images/a.png"]
    add_paper(bank_app, manifest, "有图卷一", files={"images/a.png": PNG})
    manifest["questions"][0]["stem_images"] = ["images/b.png"]
    add_paper(bank_app, manifest, "有图卷二", files={"images/b.png": PNG if same_image else PNG + b"other-image"})
    assert ("questions" in evidence(report(bank_app))) == same_image


def test_unreadable_json_missing_digests_and_empty_papers_do_not_create_false_matches(bank_app, manifest):
    first = add_paper(bank_app, manifest, "缺图卷一")
    second = add_paper(bank_app, manifest, "缺图卷二")
    with bank_app.app_context():
        db = a.get_db()
        rows = db.execute("SELECT id,question_json FROM system_bank_questions").fetchall()
        for row in rows:
            data = json.loads(row["question_json"])
            data["stem_images"] = ["same-name.png"]
            db.execute("UPDATE system_bank_questions SET question_json=? WHERE id=?", (bank._json(data), row["id"]))
        db.commit()
    result = report(bank_app)
    assert result["groups"] == [] and len(result["warnings"]) == 2
    with bank_app.app_context():
        db = a.get_db()
        db.execute("UPDATE system_bank_questions SET question_json='not JSON' WHERE paper_id=?", (first,))
        db.execute("DELETE FROM system_bank_questions WHERE paper_id=?", (second,))
        db.execute("UPDATE system_bank_papers SET question_count=0,source_type='pdf' WHERE id=?", (second,))
        db.commit()
    result = report(bank_app)
    assert result["groups"] == [] and result["warnings"]


def test_placeholder_stems_are_not_treated_as_identical_real_questions(bank_app, manifest):
    for question in manifest["questions"]:
        for part in bank.walk_parts(question):
            part["stem"] = "（未提取到题干）"
    add_paper(bank_app, manifest, "未识别卷一")
    add_paper(bank_app, manifest, "未识别卷二", answer="另一份答案")
    assert report(bank_app)["groups"] == []


def test_targeted_comparison_uses_whole_bank_and_reports_only_related_groups(bank_app, manifest):
    first = add_paper(bank_app, manifest, "甲原卷")
    second = add_paper(bank_app, manifest, "甲副本")
    changed = copy.deepcopy(manifest)
    changed["questions"][0]["stem"] = "另一张卷的独有题干。"
    add_paper(bank_app, changed, "乙原卷")
    add_paper(bank_app, changed, "乙副本")
    result = report(bank_app, [first])
    assert result["compared_papers"] == 4 and result["group_count"] == 1
    assert {p["id"] for p in result["groups"][0]["papers"]} == {first, second}
    assert report(bank_app, [])["groups"] == []


def test_read_only_report_keeps_versions_indices_reviews_and_files(bank_app, manifest):
    first = add_paper(bank_app, manifest, "保留卷")
    second = add_paper(bank_app, manifest, "待核对卷")
    with bank_app.app_context():
        db = a.get_db()
        qid = db.execute("SELECT id FROM system_bank_questions WHERE paper_id=? LIMIT 1", (first,)).fetchone()[0]
        bank.collect_for_review(db, 3, [qid])
        db.commit()
        tables = ("system_bank_papers", "system_bank_questions", "system_bank_question_tags", "student_bank_question_reviews", "ai_operations")
        before = {name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")] for name in tables}
        files = sorted(str(p.relative_to(bank_app.config["STORAGE_DIR"])) for p in Path(bank_app.config["STORAGE_DIR"]).rglob("*"))
        result = dup.find_duplicate_papers(db)
        after = {name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")] for name in tables}
        assert before == after and not db.in_transaction
        papers = {p["id"]: p for p in result["groups"][0]["papers"]}
        assert papers[first]["review_count"] == papers[first]["student_count"] == 1
        assert papers[second]["review_count"] == 0
    assert sorted(str(p.relative_to(bank_app.config["STORAGE_DIR"])) for p in Path(bank_app.config["STORAGE_DIR"]).rglob("*")) == files


def test_scan_returns_an_auto_open_report_without_automatic_deletion(bank_app, manifest, client_for, route_url):
    first = add_paper(bank_app, manifest, "原卷")
    second = add_paper(bank_app, manifest, "副本")
    response = client_for(1).post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token"})
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="bank-duplicate-dialog"' in html and "dialog.showModal()" in html
    assert "原卷" in html and "副本" in html and "不会自动删除" in html
    assert "#paper-delete" in html and "前往删除确认" in html
    assert "题干、小问结构" in html
    with bank_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_papers WHERE id IN (?,?)", (first, second)).fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM system_bank_questions").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 0


def test_scan_reports_unreadable_rows_without_overwriting_or_500(bank_app, manifest, client_for, route_url):
    first = add_paper(bank_app, manifest, "正常原卷")
    add_paper(bank_app, manifest, "正常副本")
    manifest["questions"][0]["stem"] = "异常卷自己的题干。"
    broken = add_paper(bank_app, manifest, "异常卷")
    with bank_app.app_context():
        db = a.get_db()
        qid = db.execute("SELECT id FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal LIMIT 1", (broken,)).fetchone()[0]
        db.execute("UPDATE system_bank_questions SET question_json='not JSON' WHERE id=?", (qid,))
        db.commit()
    response = client_for(1).post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token"})
    assert response.status_code == 200
    assert "1 道母题无法解析" in response.get_data(as_text=True)
    assert "正常原卷" in response.get_data(as_text=True) and "正常副本" in response.get_data(as_text=True)
    with bank_app.app_context():
        assert a.get_db().execute("SELECT question_json FROM system_bank_questions WHERE id=?", (qid,)).fetchone()[0] == "not JSON"


def test_no_duplicates_does_not_open_an_empty_modal(bank_app, manifest, client_for, route_url):
    add_paper(bank_app, manifest, "唯一卷")
    response = client_for(1).post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token"})
    assert response.status_code == 200
    assert "未发现重复试卷候选" in response.get_data(as_text=True)
    assert 'id="bank-duplicate-dialog"' not in response.get_data(as_text=True)


def test_read_only_duplicates_page_does_not_run_completeness_writes(bank_app, manifest, client_for, route_url):
    add_paper(bank_app, manifest, "只读原卷")
    add_paper(bank_app, manifest, "只读副本")
    with bank_app.app_context():
        before = [tuple(row) for row in a.get_db().execute("SELECT * FROM system_bank_questions ORDER BY id")]
    response = client_for(1).get(route_url("system_bank_duplicates"))
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "只读查重（未运行完整性写回）" in html and 'id="bank-duplicate-dialog"' in html
    assert "完整性结果" not in html
    with bank_app.app_context():
        assert [tuple(row) for row in a.get_db().execute("SELECT * FROM system_bank_questions ORDER BY id")] == before


@pytest.mark.parametrize("uid,expected", [(2, 403), (3, 403), (None, 302)])
def test_scan_report_remains_admin_only(bank_app, manifest, client_for, route_url, uid, expected):
    add_paper(bank_app, manifest, "独立卷")
    client = client_for(uid) if uid else bank_app.test_client()
    assert client.post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token"}).status_code == expected
    assert client.get(route_url("system_bank_duplicates")).status_code == expected


@pytest.mark.parametrize("pid", ["0", "-1", "not-an-id", "9" * 30])
def test_invalid_target_is_400_not_500(bank_app, client_for, route_url, pid):
    assert client_for(1).post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token", "pid": pid}).status_code == 400


def test_report_is_not_stored_in_cookie_and_title_is_escaped(bank_app, manifest, client_for, route_url):
    for index in range(22):
        add_paper(bank_app, manifest, '<script>unsafe</script> 同名卷', answer=f"不同版本答案 {index}")
    response = client_for(1).post(route_url("system_bank_completeness_scan"), data={"_csrf": "regression-token"})
    assert response.status_code == 200 and '&lt;script&gt;unsafe&lt;/script&gt;' in response.get_data(as_text=True)
    assert '<script>unsafe</script>' not in response.get_data(as_text=True)
    assert all(len(header) < 4000 for header in response.headers.getlist("Set-Cookie"))
    assert response.get_data(as_text=True).count('data-duplicate-group') == 1
