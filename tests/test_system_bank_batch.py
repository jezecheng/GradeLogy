"""集合导入离线回归：合成包、隔离数据库，不接触教学数据或 AI。"""
import copy
import hashlib
import io
import json
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

import app as a
from scripts.build_exam_batch import build_batch, main as build_main
from utilities import system_bank as bank
from tests.test_system_bank import (PNG, PDF, bank_app, manifest, package, import_zip,
                                    assert_empty, folders, edit_paper, paper_state)


def batch(papers, *, change=None, extra=None):
    entries = [{"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
               for path, data in papers.items()]
    value = {"format": bank.BATCH_FORMAT, "version": "1.0", "papers": entries}
    if change:
        change(value)
    return package(value, dict(papers, **(extra or {})), compression=zipfile.ZIP_STORED)


def import_batch(application, data, **options):
    with application.app_context():
        return bank.import_zip_package(a.get_db(), application.config["STORAGE_DIR"], data,
            package_name="batch.zip", imported_by=options.pop("imported_by", 1), **options)


@pytest.mark.parametrize("count", [1, 2])
def test_batch_independent_classification_assets_and_raw_source(bank_app, manifest, count):
    manifest["questions"][0]["stem_images"] = ["images/same.png"]
    manifest["questions"][0]["grading_rules"] = {"score": 3, "reason": "合成评分字段"}
    papers = {}
    for i in range(count):
        m = copy.deepcopy(manifest)
        m["version"] = "1.0" if i == 0 else "1.1"
        m["exam"].update(subject="数学" if i == 0 else "物理", year=2024 + i, title=f"合成卷 {i}")
        papers[f"papers/{i}.zip"] = package(m, {"images/same.png": PNG + bytes([i]),
                                                "ai_payloads/private.json": b'{}'})
    result = import_batch(bank_app, batch(papers), metadata={"subject": "英语", "year": "2026"})
    assert result.mode == "batch" and result.total == result.imported == count
    assert result.failed == result.duplicates == 0 and result.question_count == count * 2
    with bank_app.app_context():
        db = a.get_db()
        for i, item in enumerate(result.items):
            paper = bank.get_paper(db, item.paper_id)
            assert paper["subject"] == ("数学" if i == 0 else "物理")
            assert paper["year"] == 2024 + i
            directory = Path(bank_app.config["STORAGE_DIR"]) / "system_bank" / paper["storage_key"]
            assert (directory / "source.zip").read_bytes() == papers[item.source_path]
            q = bank.paper_questions(db, item.paper_id)["rows"][0]["data"]
            assert q["grading_rules"]["score"] == 3
            assert (directory / q["stem_images"][0]).read_bytes() == PNG + bytes([i])
        for table in ("ai_operations", "ai_usage_events", "student_bank_question_reviews"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM exams").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3


def test_single_dispatch_and_batch_dedup_preserve_edits_owner_reviews(bank_app, manifest):
    data = package(manifest)
    first = import_zip(bank_app, data, imported_by=2)
    paper, questions = paper_state(bank_app, first.paper_id)
    edit_paper(bank_app, first.paper_id, {"title": "最新教师编辑"})
    with bank_app.app_context():
        db = a.get_db()
        bank.collect_for_review(db, 3, [questions[0]["id"]])
        db.execute("UPDATE student_bank_question_reviews SET status='reviewed'")
        db.commit()
    result = import_batch(bank_app, batch({"papers/a.zip": data, "papers/b.zip": data}), imported_by=6)
    assert result.duplicates == 2 and result.imported == result.question_count == 0
    assert all(item.paper_id == first.paper_id for item in result.items)
    current, after = paper_state(bank_app, first.paper_id)
    assert current["title"] == "最新教师编辑" and current["imported_by"] == 2
    assert [q["id"] for q in after] == [q["id"] for q in questions]
    assert import_batch(bank_app, data).mode == "single"
    with bank_app.app_context():
        assert a.get_db().execute("SELECT status FROM student_bank_question_reviews").fetchone()[0] == "reviewed"
    assert len(folders(bank_app)) == 1


def test_batch_first_then_direct_and_batch_repeat(bank_app, manifest):
    data = package(manifest)
    outer = batch({"papers/a.zip": data, "papers/b.zip": data})
    first = import_batch(bank_app, outer)
    assert first.imported == first.duplicates == 1
    assert import_zip(bank_app, data).paper_id == first.items[0].paper_id
    assert import_batch(bank_app, outer).duplicates == 2


@pytest.mark.parametrize("bad", ["subject", "year", "stem", "missing-image"])
def test_business_failures_do_not_block_valid_papers(bank_app, manifest, bad):
    broken = copy.deepcopy(manifest)
    if bad in ("subject", "year"):
        broken["exam"][bad] = ""
        broken["exam"].pop("exam_date")
    elif bad == "stem":
        broken["questions"][0]["stem"] = ""
    else:
        broken["questions"][0]["stem_images"] = ["missing.png"]
    result = import_batch(bank_app, batch({"papers/bad.zip": package(broken), "papers/good.zip": package(manifest)}))
    assert (result.imported, result.failed, result.duplicates, result.question_count) == (1, 1, 0, 2)
    assert result.items[0].error_code == "invalid_paper"
    assert len(folders(bank_app)) == 1


def test_global_metadata_requires_explicit_opt_in(bank_app, manifest):
    result = import_batch(bank_app, batch({"papers/a.zip": package(manifest)}),
        metadata={"subject": "英语", "year": "2026"}, override_batch_metadata=True)
    assert (result.items[0].subject, result.items[0].year) == ("英语", 2026)


@pytest.mark.parametrize("change", [
    lambda m: m.update(format="unknown-batch"),
    lambda m: m.update(version="9.0"),
    lambda m: m.update(papers=[]),
    lambda m: m["papers"].append(m["papers"][0]),
    lambda m: m["papers"][0].update(path="../evil.zip"),
    lambda m: m["papers"][0].update(path="https://example.com/evil.zip"),
    lambda m: m["papers"][0].update(path="papers/missing.zip"),
    lambda m: m["papers"][0].update(sha256="0" * 64),
    lambda m: m["papers"][0].update(size_bytes=True),
    lambda m: m["papers"][0].update(size_bytes=0),
])
def test_invalid_outer_manifest_rejects_entire_batch(bank_app, manifest, change):
    with pytest.raises(bank.PackageSafetyError):
        import_batch(bank_app, batch({"papers/a.zip": package(manifest)}, change=change))
    assert_empty(bank_app)


@pytest.mark.parametrize("bad", ["path", "control", "nested", "json", "nan", "magic", "crc", "symlink", "compression", "encrypted", "duplicate", "bomb"])
def test_last_unsafe_paper_rejects_batch_before_any_write(bank_app, manifest, bad):
    good = package(manifest)
    if bad in ("path", "control", "magic", "compression", "bomb"):
        files = {"../escape": b"x"} if bad == "path" else {"unreferenced\tfile": b"x"}
        if bad == "magic":
            files = {"private/not-real.png": b"not an image"}
        elif bad == "bomb":
            files = {"huge.txt": b"x" * (2 * 1024 * 1024)}
        broken = package(manifest, files, compression=zipfile.ZIP_BZIP2 if bad == "compression" else zipfile.ZIP_DEFLATED)
    elif bad == "nested":
        broken = batch({"papers/deep.zip": good})
    elif bad in ("json", "nan"):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("manifest.json", '{"version":"1.0","version":"1.1"}' if bad == "json" else '{"version":"1.0","extra":NaN}')
        broken = output.getvalue()
    elif bad == "crc":
        broken = bytearray(package(manifest, {"unreferenced.txt": b"unique-crc-sentinel"}, compression=zipfile.ZIP_STORED))
        broken[broken.index(b"unique-crc-sentinel")] ^= 1
        broken = bytes(broken)
    elif bad == "encrypted":
        broken = bytearray(good)
        offset = broken.index(b"PK\x01\x02")
        broken[offset + 8] |= 1
        broken = bytes(broken)
    else:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            if bad == "symlink":
                info = zipfile.ZipInfo("private/link")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "outside")
            else:
                with pytest.warns(UserWarning):
                    archive.writestr("manifest.json", "{}")
        broken = output.getvalue()
    with pytest.raises(bank.PackageSafetyError):
        import_batch(bank_app, batch({"papers/good.zip": good, "papers/bad.zip": broken}))
    assert_empty(bank_app)


def test_bad_metadata_cannot_hide_unsafe_reference(bank_app, manifest):
    manifest["exam"]["subject"] = ""
    manifest["questions"][0].update(stem="", stem_images=["../escape.png"])
    with pytest.raises(bank.PackageSafetyError):
        import_batch(bank_app, batch({"papers/a.zip": package(manifest)}))
    assert_empty(bank_app)


@pytest.mark.parametrize("limit", ["bytes", "members", "mothers", "parts", "papers"])
def test_shared_budget_not_per_child(bank_app, manifest, monkeypatch, limit):
    data = package(manifest)
    outer = batch({"papers/a.zip": data, "papers/b.zip": data})
    options = {}
    if limit == "bytes":
        with zipfile.ZipFile(io.BytesIO(outer)) as archive:
            outer_size = sum(i.file_size for i in archive.infolist())
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            child_size = sum(i.file_size for i in archive.infolist())
        options["max_extract_bytes"] = outer_size + child_size
    elif limit == "papers":
        options["max_batch_papers"] = 1
    else:
        monkeypatch.setattr(bank, {"members": "MAX_MEMBERS", "mothers": "MAX_MOTHERS", "parts": "MAX_PARTS"}[limit],
                            {"members": 4, "mothers": 3, "parts": 7}[limit])
    with pytest.raises(bank.PackageSafetyError):
        import_batch(bank_app, outer, **options)
    assert_empty(bank_app)


def test_runtime_failure_rolls_back_only_that_paper(bank_app, manifest):
    bad = copy.deepcopy(manifest)
    bad["exam"]["title"] = "提交失败"
    later = copy.deepcopy(manifest)
    later["exam"]["title"] = "继续成功"
    sentinel = Path(bank_app.config["STORAGE_DIR"]) / "unrelated.txt"
    sentinel.write_text("keep")
    with bank_app.app_context():
        db = a.get_db()
        db.execute("CREATE TRIGGER fail_batch BEFORE INSERT ON system_bank_papers WHEN NEW.title='提交失败' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        db.commit()
    result = import_batch(bank_app, batch({"papers/good.zip": package(manifest), "papers/bad.zip": package(bad), "papers/later.zip": package(later)}))
    assert result.imported == 2 and result.failed == 1
    assert result.items[1].error_code == "storage_error"
    assert len(folders(bank_app)) == 2 and sentinel.read_text() == "keep"


def test_existing_transaction_and_student_rejected(bank_app, manifest):
    data = batch({"papers/a.zip": package(manifest)})
    with pytest.raises(bank.PackageError):
        import_batch(bank_app, data, imported_by=3)
    with bank_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO settings(teacher_id,key,value) VALUES(2,'uncommitted','keep')")
        with pytest.raises(RuntimeError):
            bank.import_batch_package(db, bank_app.config["STORAGE_DIR"], data, package_name="x.zip", imported_by=1)
        assert db.in_transaction
        db.rollback()
    assert_empty(bank_app)


def test_http_results_escaped_source_privacy_csrf_and_example(bank_app, manifest, client_for, route_url):
    data = package(manifest)
    bad = copy.deepcopy(manifest)
    bad["exam"].update(title="<script>alert(1)</script>", subject="")
    outer = batch({"papers/a.zip": data, "papers/bad.zip": package(bad)})
    url = route_url("system_bank_import")
    assert client_for(3).post(url, data={"_csrf": "regression-token", "package": (io.BytesIO(outer), "x.zip")}).status_code == 403
    assert client_for(2).post(url, data={"package": (io.BytesIO(outer), "x.zip")}).status_code == 302
    response = client_for(2).post(url, data={"_csrf": "regression-token", "package": (io.BytesIO(outer), "x.zip")})
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "新增 1、重复 0、失败 1" in html
    assert "&lt;script&gt;" in html and "<script>alert(1)</script>" not in html
    with bank_app.app_context():
        pid = a.get_db().execute("SELECT id FROM system_bank_papers").fetchone()[0]
    source = route_url("system_bank_file", pid=pid, filename="source.zip")
    assert client_for(2).get(source).data == data
    assert client_for(6).get(source).status_code == 403
    assert client_for(1).get(source).data == data
    example = route_url("system_bank_batch_template")
    assert client_for(3).get(example).status_code == 403
    assert import_batch(bank_app, client_for(2).get(example).data).imported == 2


def test_builder_roundtrip_same_names_token_summary_and_no_overwrite(bank_app, manifest, tmp_path):
    inputs = []
    for i in range(2):
        directory = tmp_path / str(i)
        directory.mkdir()
        path = directory / "same.zip"
        m = copy.deepcopy(manifest)
        m["exam"]["title"] = f"卷 {i}"
        path.write_bytes(package(m))
        inputs.append(path)
    summary = tmp_path / "tokens.csv"
    summary.write_text("model,total_tokens\nunknown,\n")
    output = build_batch(tmp_path / "batch.zip", inputs, token_summary=summary)
    with zipfile.ZipFile(output) as archive:
        m = json.loads(archive.read("manifest.json"))
        assert len({entry["path"] for entry in m["papers"]}) == 2
        for source, entry in zip(inputs, m["papers"]):
            assert archive.read(entry["path"]) == source.read_bytes()
        assert archive.read("token-summary.csv") == summary.read_bytes()
    assert import_batch(bank_app, output.read_bytes()).imported == 2
    original = output.read_bytes()
    with pytest.raises(FileExistsError):
        build_batch(output, inputs)
    assert output.read_bytes() == original
    assert not list(tmp_path.glob(".import_*"))


def test_commit_failure_after_move_preserves_other_successes(bank_app, manifest):
    class FailSecondCommit:
        def __init__(self, db):
            self.db = db
            self.count = 0

        def __getattr__(self, name):
            return getattr(self.db, name)

        def commit(self):
            self.count += 1
            if self.count == 2:
                raise sqlite3.OperationalError("synthetic commit failure")
            self.db.commit()

    papers = {}
    for i in range(3):
        m = copy.deepcopy(manifest)
        m["exam"]["title"] = f"commit {i}"
        papers[f"papers/{i}.zip"] = package(m)
    with bank_app.app_context():
        db = a.get_db()
        result = bank.import_batch_package(FailSecondCommit(db), bank_app.config["STORAGE_DIR"],
            batch(papers), package_name="x.zip", imported_by=1)
        assert result.imported == 2 and result.failed == 1
        assert [row[0] for row in db.execute("SELECT title FROM system_bank_papers ORDER BY id")] == ["commit 0", "commit 2"]
        assert not db.in_transaction
    assert len(folders(bank_app)) == 2


@pytest.mark.parametrize("extra", [{"../outside": b"x"}, {"unreferenced.txt": b"outer-crc-sentinel"}])
def test_outer_unreferenced_members_scanned(bank_app, manifest, extra):
    data = batch({"papers/a.zip": package(manifest)}, extra=extra)
    if "unreferenced.txt" in extra:
        data = bytearray(data)
        data[data.index(b"outer-crc-sentinel")] ^= 1
        data = bytes(data)
    with pytest.raises(bank.PackageSafetyError):
        import_batch(bank_app, data)
    assert_empty(bank_app)


def test_actual_stream_counts_do_not_trust_declared_size():
    class FakeArchive:
        def open(self, info):
            return io.BytesIO(b"too many actual bytes")

    info = zipfile.ZipInfo("file.txt")
    info.file_size = 1
    with pytest.raises(bank.PackageSafetyError):
        bank._scan_archive(FakeArchive(), {info.filename: info}, bank._BatchBudget(100))


def test_format_not_guessed_and_optional_checksums(bank_app, manifest):
    data = package(manifest)
    with pytest.raises(bank.PackageError):
        import_batch(bank_app, package({"version": "1.0"}, {"papers/a.zip": data}))
    def remove_checks(m):
        m["papers"] = [{"path": entry["path"]} for entry in m["papers"]]
    result = import_batch(bank_app, batch({"papers/a.zip": data}, change=remove_checks))
    assert result.mode == "batch" and result.imported == 1


def test_builder_cli_and_invalid_input_clean_output(manifest, tmp_path, capsys):
    source = tmp_path / "paper.zip"
    source.write_bytes(package(manifest))
    output = tmp_path / "out.zip"
    assert build_main(["--output", str(output), str(source)]) == 0
    assert "已生成集合" in capsys.readouterr().out
    manifest["exam"]["subject"] = ""
    source.write_bytes(package(manifest))
    with pytest.raises(bank.PackageError):
        build_batch(tmp_path / "invalid.zip", [source])
    assert not (tmp_path / "invalid.zip").exists()
    assert not list(tmp_path.glob(".import_*"))
