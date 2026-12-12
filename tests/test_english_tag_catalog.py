"""The English tag directory is versioned, type-separated, and preview-only."""
import json
import sqlite3

import pytest

from scripts import english_tag_migration_preview as preview_cli
from utilities import english_tag_catalog as catalog_service


def _preview_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY,title TEXT,year INTEGER,exam_type TEXT,
            subject TEXT,workflow_status TEXT);
        CREATE TABLE system_bank_questions(
            id INTEGER PRIMARY KEY,paper_id INTEGER,source_key TEXT,ordinal INTEGER,
            question_json TEXT);
        CREATE TABLE system_bank_question_tags(
            question_id INTEGER,part_key TEXT,tag TEXT,category TEXT);
        INSERT INTO system_bank_papers VALUES
            (10,'英语综合测试',2025,'中考模拟','英语','ready'),
            (11,'非英语题卷',2025,'练习','数学','ready'),
            (12,'未发布英语题卷',2025,'练习','英语','generation_failed');
    """)
    tree = {
        "key": "q1", "no": "IV", "source_no": "IV",
        "stem": "Complete the sentences with the given words in suitable forms.",
        "tags": ["词性转换"], "subquestions": [
            {"key": "q1.1", "no": "41", "source_no": "41",
             "stem": "The proofs are clear.", "answer": "proofs", "tags": ["词形转换"],
             "subquestions": []},
            {"key": "q1.2", "no": "42", "source_no": "42",
             "stem": "They enjoyed the trip by ___.", "answer": "themselves",
             "tags": ["名词复数"], "subquestions": []},
        ],
    }
    db.execute("INSERT INTO system_bank_questions VALUES(20,10,'q1',1,?)",
               (json.dumps(tree, ensure_ascii=False),))
    db.execute("INSERT INTO system_bank_questions VALUES(21,11,'q2',1,?)",
               (json.dumps({"key": "q2", "stem": "math", "tags": [], "subquestions": []}),))
    db.execute("INSERT INTO system_bank_questions VALUES(22,12,'q3',1,?)",
               (json.dumps({"key": "q3", "stem": "not published", "tags": [], "subquestions": []}),))
    db.executemany("INSERT INTO system_bank_question_tags VALUES(?,?,?,?)", [
        (20, "q1", "词性转换", ""),
        (20, "q1.1", "词形转换", ""),
        (20, "q1.2", "名词复数", "knowledge"),
        (20, "q1.missing", "词形转换", ""),
        (21, "q2", "词形转换", ""),
        (22, "q3", "词形转换", ""),
    ])
    db.commit()
    return db


def _table_snapshot(db):
    return {
        table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in ("system_bank_papers", "system_bank_questions", "system_bank_question_tags")
    }


def test_catalog_is_well_formed_and_keeps_format_method_out_of_lift():
    catalog = catalog_service.load_catalog()
    assert catalog["version"] == "en-tag-catalog-v1"
    assert catalog["dimensions"]["question_format"]["lift_eligible"] is False
    assert catalog["dimensions"]["method"]["lift_eligible"] is False
    concepts = {item["id"]: item for item in catalog["dimensions"]["concept"]["items"]}
    assert concepts["en.concept.morphology.noun_plural"]["score_eligible"] is True
    assert concepts["en.concept.morphology"]["score_eligible"] is False
    assert catalog["aliases"] == []
    assert all(not item["auto_assign"] for item in catalog["ambiguous_raw_labels"])


def test_catalog_validator_rejects_unreviewed_auto_migration():
    catalog = catalog_service.load_catalog()
    catalog["migration_policy"]["write_assignments"] = True
    with pytest.raises(ValueError, match="不得写库"):
        catalog_service.validate_catalog(catalog)

    catalog = catalog_service.load_catalog()
    catalog["aliases"].append({
        "alias": "词形转换", "target_id": "en.concept.morphology.noun_plural",
        "dimension": "concept"})
    with pytest.raises(ValueError, match="歧义原始标签不能注册"):
        catalog_service.validate_catalog(catalog)


def test_preview_keeps_ambiguous_labels_pending_and_never_changes_source_rows():
    db = _preview_db()
    before = _table_snapshot(db)
    report = catalog_service.build_migration_preview(db)
    after = _table_snapshot(db)

    assert report["read_only"] is True and report["auto_assignment_count"] == 0
    assert report["total_assignments"] == 4
    assert report["distinct_raw_labels"] == 3
    by_key = {(item["raw_tag"], item["part_key"]): item for item in report["occurrences"]}
    format_parent = by_key[("词性转换", "q1")]
    broad_leaf = by_key[("词形转换", "q1.1")]
    exact_leaf = by_key[("名词复数", "q1.2")]
    assert format_parent["part_kind"] == "parent"
    assert format_parent["status"] == "needs_human_review"
    assert {target["dimension"] for target in format_parent["candidate_targets"]} == {
        "question_format", "concept"}
    assert broad_leaf["part_kind"] == "leaf"
    assert broad_leaf["ancestor_context"][0]["stem"].startswith("Complete the sentences")
    assert broad_leaf["status"] == "needs_human_review"
    assert "en.concept.morphology" in {
        target["id"] for target in broad_leaf["candidate_targets"]}
    missing = by_key[("词形转换", "q1.missing")]
    assert missing["source_part_found"] is False
    assert missing["status"] == "source_part_missing"
    assert exact_leaf["status"] == "exact_label_review"
    assert exact_leaf["candidate_targets"] == [{
        "dimension": "concept", "id": "en.concept.morphology.noun_plural"}]
    assert before == after


def test_preview_csv_flattens_candidates_without_losing_source_part_provenance():
    report = catalog_service.build_migration_preview(_preview_db())
    row = catalog_service.occurrence_csv_row(report["occurrences"][0])
    assert row["raw_tag"]
    assert row["source_key"] == "q1"
    assert row["part_key"]
    assert json.loads(row["candidate_targets_json"]) == report["occurrences"][0]["candidate_targets"]
    assert json.loads(row["ancestor_context"]) == report["occurrences"][0]["ancestor_context"]
    assert row["reviewer_1_decision"] == row["reviewer_2_decision"] == ""


def test_preview_cli_refuses_current_data_tree(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "app.sqlite"
    db_path.touch()
    with pytest.raises(ValueError, match="拒绝读取应用当前数据目录"):
        preview_cli.isolated_database_path(
            db_path, configured_db=tmp_path / "elsewhere.sqlite", data_dir=data_dir)


def test_preview_cli_accepts_only_existing_isolated_copy(tmp_path):
    isolated = tmp_path / "sanitized.sqlite"
    isolated.touch()
    assert preview_cli.isolated_database_path(
        isolated, configured_db=tmp_path / "live.sqlite", data_dir=tmp_path / "data") == isolated


def test_preview_cli_writes_a_new_read_only_report_for_sanitized_copy(tmp_path, capsys):
    source = _preview_db()
    isolated = tmp_path / "sanitized.sqlite"
    target = sqlite3.connect(isolated)
    source.backup(target)
    before = _table_snapshot(target)
    target.close()
    source.close()
    output = tmp_path / "migration-preview.json"

    result = preview_cli.main([
        "--sanitized-copy", str(isolated), "--confirm-isolated-copy",
        "--json-out", str(output),
    ])

    report = json.loads(output.read_text(encoding="utf-8"))
    assert result == 0
    assert report["auto_assignment_count"] == 0
    assert report["total_assignments"] == 4
    assert "未写入数据库" in capsys.readouterr().out
    check = sqlite3.connect(f"file:{isolated}?mode=ro", uri=True)
    check.row_factory = sqlite3.Row
    assert _table_snapshot(check) == before
    check.close()
