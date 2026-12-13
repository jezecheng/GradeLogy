"""Focused tests for the student wrong-question similar lookup API."""

import app as a
from tests.test_student_bank import student_paper
from tests.test_system_bank import bank_app  # noqa: F401
from utilities import student_wrong_question_similarity as similarity
from utilities import variant_service


def _select_bank_question(client, route_url, paper, keys):
    return client.post(
        route_url("student_bank_selection", qid=paper["question"]["id"]),
        data={"_csrf": "regression-token", "part_key": keys, "revision": 0,
              "version": paper["version"]},
        headers={"Accept": "application/json"})


def test_similarity_route_authorizes_source_and_returns_redacted_matches(
        student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    assert _select_bank_question(client, route_url, student_paper, ["q0.1"]).status_code == 200
    with bank_app.app_context():
        review_id = a.get_db().execute(
            "SELECT id FROM student_bank_question_reviews WHERE student_id=3 AND question_id=?",
            (student_paper["question"]["id"],)).fetchone()[0]

    response = client.get(route_url("student_wrong_question_similar",
                                    source_type="bank", record_id=review_id),
                          query_string={"stem": "伪造题干", "subject": "数学", "tags": "电功率"})
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert set(payload["policy"]) == {"version", "granularity"}
    assert payload["matches"]
    assert all(set(match) == {"question_no", "part_no", "granularity", "stem", "subject",
                              "material", "year", "exam_type", "reasons", "url"}
               for match in payload["matches"])
    assert all(not match["part_no"] for match in payload["matches"]
               if match["granularity"] == "question")
    assert all("answer" not in match and "solution" not in match for match in payload["matches"])
    assert any("欧姆定律" in " ".join(match["reasons"]) for match in payload["matches"])
    assert client_for(4).get(route_url("student_wrong_question_similar",
                                      source_type="bank", record_id=review_id)).status_code == 404


def test_non_bank_similarity_uses_only_target_leaf_tags(student_paper, bank_app):
    card = {
        "subject": "物理", "target_tags": ["欧姆定律"],
        "target_parts": [{"part_key": "leaf", "stem": "授权小问题干", "tags": ["欧姆定律"]}],
        "mother_context": {"stem": "母题条件", "tags": ["电功率"]},
        "tags": ["电功率"],
    }
    with bank_app.app_context():
        policy, matches = similarity.find_similar(
            a.get_db(), "homework", card,
            make_url=lambda question_id, part_key="": f"/student/bank/questions/{question_id}")
    assert policy["granularity"] == "part"
    assert matches
    assert any("欧姆定律" in " ".join(match["reasons"]) for match in matches)
    assert all("电功率" not in " ".join(match["reasons"]) for match in matches)
    assert all("answer" not in match and "solution" not in match for match in matches)


def test_variant_subject_gate_normalizes_english_course_aliases():
    assert variant_service.supports_subject("英语")
    assert variant_service.supports_subject("English")
    assert variant_service.supports_subject("高中英语")
    assert variant_service.supports_subject("初中英语")
    assert not variant_service.supports_subject("初中物理")
