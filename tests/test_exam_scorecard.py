"""Retirement contract: scorecard requests cannot read or mutate historical data.

Legacy parsing/generation acceptance tests have been replaced, not skipped:
course exams no longer accept scores or generate exam verdicts.
"""
import io

import pytest

import app as a


@pytest.mark.parametrize("actor", [1, 2, 3, 6])
@pytest.mark.parametrize("action", ["upload", "commit", "check"])
def test_scorecard_endpoints_are_absent_and_preserve_raw_data(teaching_app, client_for, actor, action):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,score,status,per_question_scores) "
                   "VALUES(50,3,'37.125','recorded','{\"1\":0}')")
        db.commit()
        before_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    client = client_for(actor)
    path = f"/exam/50/scorecard/{action}"
    headers = {"X-CSRF-Token": "regression-token"}
    if action == "check":
        response = client.get(path)
    elif action == "upload":
        response = client.post(path, data={"file": (io.BytesIO(b"synthetic scores"), "scores.csv")}, headers=headers)
    else:
        response = client.post(path, json={"rows": [{"name": "不应创建", "total_score": 99}],
                                           "include_rows": [0]}, headers=headers)
    assert response.status_code == 404
    assert "37.125" not in response.text
    with teaching_app.app_context():
        db = a.get_db()
        assert tuple(db.execute("SELECT score,status,per_question_scores FROM exam_scores "
                                "WHERE exam_id=50 AND student_id=3").fetchone()) == (
            "37.125", "recorded", '{"1":0}')
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == before_users
        assert db.execute("SELECT COUNT(*) FROM exam_tag_results").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_weak_points").fetchone()[0] == 0
