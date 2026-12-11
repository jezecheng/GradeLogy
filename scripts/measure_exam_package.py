#!/usr/bin/env python3
"""Measure exam ZIP overhead using isolated synthetic data, without any AI calls."""
import argparse
import base64
import io
import json
import random
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utilities import ai_debug, exam_package  # noqa: E402
from utilities.exam_ai_history import json_bytes  # noqa: E402


def measure(request_count=100, image_kib=128):
    """High-entropy bytes approximate already-compressed images, not real papers."""
    with tempfile.TemporaryDirectory(prefix="exam-package-measure-") as temporary:
        root = Path(temporary)
        uploads = root / "uploads"
        uploads.mkdir()
        application = Flask("isolated-exam-package-measurement")
        application.config["GRADELOGY_SETTINGS"] = {"AI_DEBUG_DIR": str(root / "ai_debug")}
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        try:
            db.executescript("""
                CREATE TABLE courses(id INTEGER PRIMARY KEY,teacher_id INTEGER);
                CREATE TABLE exams(id INTEGER PRIMARY KEY AUTOINCREMENT,course_id INTEGER,
                    title TEXT,description TEXT,exam_date TEXT,full_score REAL,exam_pdf TEXT,
                    answer_pdf TEXT,scope_candidates TEXT,scope_selected TEXT,parse_status TEXT,
                    ai_history TEXT DEFAULT '',ai_marks TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE ai_operations(id INTEGER PRIMARY KEY,teacher_id INTEGER,exam_id INTEGER,
                    resource_key TEXT,operation_type TEXT,model TEXT,status TEXT,started_at TEXT,
                    finished_at TEXT,error TEXT);
                CREATE TABLE ai_usage_events(id INTEGER PRIMARY KEY,operation_id INTEGER,
                    attempt INTEGER,call_index INTEGER,model TEXT,status TEXT,prompt_tokens INTEGER,
                    completion_tokens INTEGER,total_tokens INTEGER,request_path TEXT,response_path TEXT,
                    request_size INTEGER,response_size INTEGER,request_sha256 TEXT,response_sha256 TEXT);
                INSERT INTO courses VALUES(1,2);
                INSERT INTO ai_operations VALUES(1,2,1,'exam:1','exam_scope','configured-model',
                    'success','2026-12-05 00:00:00','2026-12-05 00:00:01','');
            """)
            image = random.Random(42).randbytes(image_kib * 1024)
            (uploads / "synthetic.png").write_bytes(image)
            questions = [{"key": "q0", "no": "1", "stem": "合成压缩率样本",
                          "stem_image": "synthetic.png"}]
            db.execute("INSERT INTO exams(id,course_id,title,description,exam_date,full_score,"
                       "scope_candidates,parse_status) VALUES(1,1,?,'','',2,?,'done')",
                       ("合成压缩率样本", json.dumps(questions)))
            request = json_bytes({"model": "configured-model", "image": base64.b64encode(image).decode()})
            response = json_bytes({"model": "response-model", "answer": "合成答案"})
            with application.app_context():
                for index in range(1, request_count + 1):
                    req = ai_debug.save_payload(1, index, "request", request)
                    res = ai_debug.save_payload(1, index, "response", response)
                    db.execute("INSERT INTO ai_usage_events VALUES(?,?,1,?, ?,?,100,25,125,?,?,?,?,?,?)",
                               (index, 1, index, "response-model", "success", req["path"], res["path"],
                                req["size"], res["size"], req["sha256"], res["sha256"]))
                db.commit()
                exam = db.execute("SELECT * FROM exams WHERE id=1").fetchone()
                lite = exam_package.export_exam_package(exam, questions, str(uploads), db=db, teacher_id=2)
                full = exam_package.export_exam_package(exam, questions, str(uploads), db=db, teacher_id=2,
                                                        include_ai_payloads=True)
                for package in (lite, full):
                    valid, error = exam_package.validate_exam_package(package)
                    assert valid, error
                baseline = io.BytesIO()
                with zipfile.ZipFile(io.BytesIO(lite)) as source, zipfile.ZipFile(
                        baseline, "w", zipfile.ZIP_DEFLATED) as legacy:
                    manifest = json.loads(source.read("manifest.json"))
                    for field in ("ai_history", "ai_summary", "ai_payloads_included"):
                        manifest.pop(field, None)
                    manifest["version"] = "1.0"
                    legacy.writestr("manifest.json", json_bytes(manifest))
                    for name in source.namelist():
                        if name not in ("manifest.json", "ai_history.json"):
                            legacy.writestr(name, source.read(name))
                    metadata = source.getinfo("ai_history.json")
                    metadata_raw, metadata_zip = metadata.file_size, metadata.compress_size
                imported_id, error = exam_package.import_exam_package(full, str(uploads), 1, db, teacher_id=2)
                assert error is None, error
                assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 1
                assert db.execute("SELECT COUNT(*) FROM ai_usage_events").fetchone()[0] == request_count
                imported = db.execute("SELECT * FROM exams WHERE id=?", (imported_id,)).fetchone()
                stored = json.loads(imported["ai_history"])
                assert stored["summary"]["request_count"] == request_count
                again = exam_package.export_exam_package(imported, json.loads(imported["scope_candidates"]),
                                                         str(uploads), db=db, teacher_id=2, include_ai_payloads=True)
                with zipfile.ZipFile(io.BytesIO(again)) as bundle:
                    history = json.loads(bundle.read("ai_history.json"))
                    payload = history["operations"][0]["events"][0]["files"]["request"]["path"]
                    assert bundle.read(payload) == request
                return {
                    "scenario": f"合成样本：{request_count} 次请求，每次携带 {image_kib} KiB 高熵图片模拟数据",
                    "baseline_zip_bytes": len(baseline.getvalue()),
                    "metadata_only_zip_bytes": len(lite),
                    "metadata_only_increase_bytes": len(lite) - len(baseline.getvalue()),
                    "history_json_bytes": metadata_raw,
                    "history_json_compressed_bytes": metadata_zip,
                    "with_payloads_zip_bytes": len(full),
                    "with_payloads_increase_bytes": len(full) - len(baseline.getvalue()),
                    "private_payload_round_trip": "passed", "local_usage_not_rebilled": "passed",
                    "real_model_requests": 0,
                }
        finally:
            db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--image-kib", type=int, default=128)
    args = parser.parse_args()
    if not 1 <= args.requests <= 1000 or not 1 <= args.image_kib <= 1024:
        parser.error("requests must be 1–1000 and image-kib must be 1–1024")
    print(json.dumps(measure(args.requests, args.image_kib), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
