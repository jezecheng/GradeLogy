"""Retired exam grading cannot enqueue a model, expose reports or alter history."""
import io
from unittest import mock

import pytest

import app as a
from utilities import llm


@pytest.mark.parametrize("actor", [1, 2, 3, 6])
@pytest.mark.parametrize("action", ["grade", "upload-answer", "grading-report"])
def test_exam_grading_endpoints_are_absent(teaching_app, client_for, actor, action):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,score,status,grading_report,answer_sheet) "
                   "VALUES(50,3,'37.125','recorded','legacy-only-report','legacy-answer.pdf')")
        db.commit()
        before = db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]
    client = client_for(actor)
    path = f"/exam/50/student/3/{action}"
    with mock.patch.object(llm, "chat_completion") as transport:
        if action == "grading-report":
            response = client.get(path)
        else:
            response = client.post(path, data={"answer_sheet": (io.BytesIO(b"synthetic"), "answer.pdf")},
                                   headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 404
    transport.assert_not_called()
    assert "legacy-only-report" not in response.text
    with teaching_app.app_context():
        db = a.get_db()
        assert tuple(db.execute("SELECT score,grading_report,answer_sheet FROM exam_scores "
                                "WHERE exam_id=50 AND student_id=3").fetchone()) == (
            "37.125", "legacy-only-report", "legacy-answer.pdf")
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == before
