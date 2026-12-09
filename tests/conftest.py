"""Offline guard and independent synthetic fixtures for new pytest regressions."""
import json
import socket
from unittest import mock

import pytest
from flask import url_for

from tests import _env_bootstrap  # noqa: F401
import app as a
from utilities.sessions import session_epoch


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """An unmocked model request must fail locally, never contact a provider."""
    def blocked(*args, **kwargs):
        raise AssertionError("Offline tests cannot open sockets; mock the transport")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)


@pytest.fixture
def isolated_app(tmp_path):
    application = a.create_app({
        "DATA_DIR": str(tmp_path), "ARCHIVE_DIR": str(tmp_path / "archives"),
        "SECRET_KEY": "independent-regression-secret", "TESTING": True,
        "AUTO_BACKUP": False, "AUTO_MODEL_SYNC": False, "AUTO_GRADE": False,
        "UNIFIED_CARD_LIBRARY_ENTRY": False,
        "TEMPORARY_GLOBAL_TEACHER_ACCESS": False,
    })
    # Most route tests do not need 11 full seed graphs. Seed tests exercise the
    # real importer separately; do not suppress it for the existing suite.
    with mock.patch.object(a.kg_seed, "seed_cn_taxonomy_graphs", return_value={"skipped": True}):
        a.initialize_app(application, start_workers=False)
    return application


@pytest.fixture
def teaching_app(isolated_app):
    # 当前教学策略：老师全局，学生按本人及选课范围授权。
    isolated_app.config["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = True
    isolated_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = True
    candidates = [{"key": "q0", "no": "1", "source_no": "1", "hint": "合成题",
                   "stem": "合成题干", "answer": "合成答案", "full_score": 2,
                   "tags": ["力学"], "subquestions": []}]
    with isolated_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO users(id,username,password_hash,display_name,role,student_no,active) "
            "VALUES(?,?, 'not-a-login-password',?,?,?,1)",
            [(2, "reg_teacher", "合成老师", "teacher", ""),
             (3, "reg_student", "合成学生甲", "student", "0003"),
             (4, "reg_student_b", "合成学生乙", "student", "0004"),
             (5, "reg_outsider", "外班学生", "student", "0005"),
             (6, "reg_other_teacher", "外班老师", "teacher", "")],
        )
        db.executemany("INSERT INTO courses(id,name,teacher_id) VALUES(?,?,?)",
                       [(10, "合成课程", 2), (11, "另一课程", 6)])
        db.executemany("INSERT INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
                       [(10, 2), (11, 6)])
        db.executemany("INSERT INTO enrollments(course_id,student_id) VALUES(?,?)",
                       [(10, 3), (10, 4), (11, 5)])
        db.executemany(
            "INSERT INTO lectures(id,course_id,title,scope_candidates,scope_selected) VALUES(?,?,?,?,?)",
            [(20, 10, "01_合成作业", json.dumps(candidates, ensure_ascii=False), '["q0"]'),
             (21, 11, "01_另一作业", json.dumps(candidates, ensure_ascii=False), '["q0"]')],
        )
        db.executemany(
            "INSERT INTO submissions(id,lecture_id,student_id,file_path,status,report_published) "
            "VALUES(?,?,?,?,'已批改',1)",
            [(30, 20, 3, "synthetic-a.png"), (31, 20, 4, "synthetic-b.png"),
             (32, 21, 5, "synthetic-other.png")],
        )
        db.executemany(
            "INSERT INTO questions(id,submission_id,no,ocr_text,verdict,reviewed,confidence) "
            "VALUES(?,?,'1','合成作答',?,1,0.95)",
            [(40, 30, "错"), (41, 31, "半对"), (42, 32, "错")],
        )
        db.execute(
            "INSERT INTO exams(id,course_id,title,full_score,scope_candidates,source_no_map) "
            "VALUES(50,10,'合成考试',2,?,?)",
            (json.dumps(candidates, ensure_ascii=False),
             json.dumps({1: {"key": "q0", "is_listening": False}})),
        )
        db.commit()
    return isolated_app


@pytest.fixture
def client_for(teaching_app):
    def create(user_id):
        client = teaching_app.test_client()
        with client.session_transaction() as session:
            session["uid"] = user_id
            session["auth_epoch"] = session_epoch(teaching_app.config["DATA_DIR"])
            session["_csrf"] = "regression-token"
        return client
    return create


@pytest.fixture
def route_url(teaching_app):
    def build(endpoint, **values):
        with teaching_app.test_request_context():
            return url_for(endpoint, **values)
    return build
