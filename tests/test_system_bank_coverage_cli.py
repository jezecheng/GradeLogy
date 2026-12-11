"""Offline safety and input-validation tests for the read-only coverage CLI."""

import hashlib
import runpy
import sqlite3
from pathlib import Path

import pytest

from tools import check_system_bank_coverage as coverage
from scripts.measure_exam_package import measure


def test_retired_vlm_probe_entrypoint_is_disabled():
    probe = Path(__file__).resolve().parents[1] / "test_exam_grading_vlm.py"
    main = runpy.run_path(str(probe))["main"]
    with pytest.raises(SystemExit, match="已停用"):
        main()


def test_exam_package_measurement_uses_only_synthetic_data():
    result = measure(request_count=1, image_kib=1)
    assert result["real_model_requests"] == 0
    assert result["private_payload_round_trip"] == "passed"


def _create_coverage_db(path, *, question_json='[]'):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY,title TEXT,subject TEXT,year TEXT,exam_type TEXT,
            question_count INTEGER,created_at TEXT);
        CREATE TABLE system_bank_questions(
            id INTEGER PRIMARY KEY,paper_id INTEGER,question_no TEXT,source_key TEXT,
            question_json TEXT,answer TEXT,difficulty REAL,ai_marks TEXT,search_text TEXT);
        INSERT INTO system_bank_papers VALUES(1,'<script>paper</script>','物理','2025',
            '月考',1,'today');
    """)
    db.execute(
        "INSERT INTO system_bank_questions VALUES(1,1,?,?,?,?,?,?,?)",
        ('<img src=x>', '&source', question_json, '', None, '[]', ''))
    db.commit()
    db.close()


def test_coverage_cli_reads_database_read_only_and_escapes_report_data(tmp_path):
    database = tmp_path / "bank.sqlite"
    output = tmp_path / "reports" / "coverage.html"
    output.parent.mkdir()
    _create_coverage_db(database)
    before = hashlib.sha256(database.read_bytes()).digest()

    result = coverage.audit(database)
    assert result["total"] == 1
    report = coverage.render_report(result, str(database))
    assert "&lt;script&gt;paper&lt;/script&gt;" in report
    assert "&lt;img src=x&gt;" in report
    assert "<script>paper</script>" not in report

    assert coverage.main(["--db", str(database), "--out", str(output)]) == 0
    assert output.is_file() and "&lt;script&gt;paper&lt;/script&gt;" in output.read_text()
    assert hashlib.sha256(database.read_bytes()).digest() == before


def test_coverage_audit_reports_missing_or_incompatible_inputs(tmp_path):
    assert "不存在" in coverage.audit(tmp_path / "missing.sqlite")["error"]

    database = tmp_path / "not-a-bank.sqlite"
    db = sqlite3.connect(database)
    db.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
    db.commit()
    db.close()
    assert "缺少题库表" in coverage.audit(database)["error"]

    db = sqlite3.connect(database)
    db.execute("CREATE TABLE system_bank_papers(id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE system_bank_questions(id INTEGER PRIMARY KEY)")
    db.commit()
    db.close()
    assert "缺少所需列" in coverage.audit(database)["error"]

    invalid = tmp_path / "invalid.sqlite"
    invalid.write_text("not a sqlite database")
    assert "无法读取 SQLite" in coverage.audit(invalid)["error"]


def test_coverage_cli_refuses_to_overwrite_database(tmp_path):
    database = tmp_path / "bank.sqlite"
    _create_coverage_db(database)
    before = database.read_bytes()
    with pytest.raises(SystemExit) as exc:
        coverage.main(["--db", str(database), "--out", str(database)])
    assert exc.value.code == 2
    assert database.read_bytes() == before
