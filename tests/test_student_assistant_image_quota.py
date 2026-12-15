"""The per-student image-call quota is reserved atomically under concurrency."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import app as a


def test_concurrent_image_requests_cannot_exceed_reserved_quota(tmp_path):
    path = tmp_path / "image-quota.sqlite"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE student_manual_question_attempts(
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.commit()
    db.close()

    def reserve(_):
        connection = sqlite3.connect(path, timeout=10)
        try:
            return a._reserve_student_image_solve_attempt(connection, 73, 3)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(reserve, range(8)))

    assert sum(accepted) == 3
    db = sqlite3.connect(path)
    assert db.execute(
        "SELECT COUNT(*) FROM student_manual_question_attempts WHERE student_id=73"
    ).fetchone()[0] == 3
    db.close()
