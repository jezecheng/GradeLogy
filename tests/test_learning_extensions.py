"""Published-data analytics, review recommendations and private corrections."""
import io

import pytest
from PIL import Image

import app as a


def add_graph(database):
    database.execute("INSERT INTO knowledge_graphs(id,subject,name,created_by) VALUES(100,'物理','合成图谱',2)")
    database.executemany("INSERT INTO kg_nodes(id,graph_id,name,normalized) VALUES(?,100,?,?)",
                         [(200, "基础", "基础"), (201, "应用", "应用")])
    database.execute("INSERT INTO kg_edges(graph_id,src_id,dst_id,relation) VALUES(100,200,201,'prerequisite')")
    database.execute("INSERT INTO course_knowledge_graphs(course_id,graph_id) VALUES(10,100)")
    database.execute("INSERT INTO question_tags(lecture_id,question_no,tag) VALUES(20,'1','基础')")
    database.commit()


def test_trend_excludes_unpublished_results_and_preserves_student_gaps(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE submissions SET report_published=0 WHERE id=31")
        db.execute("UPDATE questions SET verdict='对' WHERE id=40")
        db.commit()
    response = client_for(2).get(route_url("course_trend", cid=10, student_id=4))
    assert response.status_code == 200
    assert response.json["class_avg"] == [1.0]
    assert response.json["student"] == [None]
    assert client_for(6).get(route_url("course_trend", cid=10)).status_code == 200
    assert client_for(3).get(route_url("course_trend", cid=10)).status_code == 403


@pytest.mark.parametrize("values,expected", [
    ([], "flat"), ([None, 0.5], "flat"), ([0.3, 0.5, 0.7], "up"),
    ([0.8, 0.6, 0.4], "down"), ([0.5, 0.51, 0.5], "flat"),
])
def test_trend_classification_handles_missing_data(values, expected):
    assert a._calculate_trend(values) == expected


def test_heatmap_uses_published_results_and_half_weight_for_partial(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        add_graph(a.get_db())
    response = client_for(2).get(route_url("knowledge_graph_heatmap_data", gid=100, course_id=10))
    stats = response.json["nodes"]["200"]
    assert stats["total_questions"] == 2
    assert stats["error_rate"] == 0.75
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE submissions SET report_published=0 WHERE id=31")
        db.commit()
    updated = client_for(2).get(route_url("knowledge_graph_heatmap_data", gid=100, course_id=10))
    assert updated.json["nodes"]["200"]["total_questions"] == 1


def test_review_order_prioritizes_weak_prerequisite_and_ignores_mastered_points():
    weak = [{"key": "b", "node_id": 201, "title": "应用", "status": "weak", "wrong_count": 2, "total_count": 2},
            {"key": "a", "node_id": 200, "title": "基础", "status": "weak", "wrong_count": 1, "total_count": 2},
            {"key": "c", "node_id": 202, "title": "已掌握", "status": "mastered"}]
    order = a._compute_review_order(weak, {}, [{"src_id": 200, "dst_id": 201, "relation": "prerequisite"}])
    assert [item["title"] for item in order] == ["基础", "应用"]
    assert order[1]["has_weak_prereqs"] is True
    assert len(a._compute_review_order(weak, {}, [], limit=1)) == 1


def test_review_order_terminates_even_with_legacy_prerequisite_cycle():
    weak = [{"key": "a", "node_id": 200, "status": "weak", "wrong_count": 1, "total_count": 1}]
    order = a._compute_review_order(weak, {}, [
        {"src_id": 200, "dst_id": 201, "relation": "prerequisite"},
        {"src_id": 201, "dst_id": 200, "relation": "prerequisite"},
    ])
    assert len(order) == 1


def test_student_can_add_text_correction_and_only_read_own_history(client_for):
    headers = {"X-Requested-With": "XMLHttpRequest"}
    response = client_for(3).post("/student/question/40/correction", headers=headers,
                                  data={"_csrf": "regression-token", "content": "合成订正说明"})
    assert response.status_code == 200
    assert response.json["ok"] is True
    history = client_for(3).get("/student/question/40/corrections")
    assert history.json["corrections"][0]["content"] == "合成订正说明"
    assert client_for(4).get("/student/question/40/corrections").status_code == 404
    assert client_for(2).get("/student/question/40/corrections").status_code == 403


def test_correction_image_is_private_and_non_image_upload_is_rejected(client_for):
    image = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(image, format="PNG")
    image.seek(0)
    headers = {"X-Requested-With": "XMLHttpRequest"}
    saved = client_for(3).post("/student/question/40/correction", headers=headers, data={
        "_csrf": "regression-token", "image": (image, "订正.png"),
    })
    assert saved.json["ok"] is True
    image_url = client_for(3).get("/student/question/40/corrections").json["corrections"][0]["image_url"]
    assert client_for(3).get(image_url).status_code == 200
    assert client_for(4).get(image_url).status_code == 403
    assert client_for(2).get(image_url).status_code == 403
    rejected = client_for(3).post("/student/question/40/correction", headers=headers, data={
        "_csrf": "regression-token", "image": (io.BytesIO(b"%PDF-1.4\n"), "订正.pdf"),
    })
    assert rejected.status_code == 400


def test_empty_correction_is_rejected_and_mastered_uses_mastered_state(teaching_app, client_for):
    headers = {"X-Requested-With": "XMLHttpRequest"}
    assert client_for(3).post("/student/question/40/correction", headers=headers,
                             data={"_csrf": "regression-token"}).status_code == 400
    saved = client_for(3).post("/student/question/40/mastered", headers=headers,
                               data={"_csrf": "regression-token"})
    assert saved.json["ok"] is True
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT status,mastered_at FROM student_question_reviews "
                                 "WHERE question_id=40 AND student_id=3").fetchone()
        assert row["status"] == "mastered" and row["mastered_at"]


@pytest.mark.audit_regression("AUD-08")
def test_global_teachers_can_read_heatmap_but_students_cannot(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        add_graph(a.get_db())
    assert client_for(6).get(route_url("knowledge_graph_graph_data", gid=100)).status_code == 200
    response = client_for(6).get(route_url("knowledge_graph_heatmap_data", gid=100, course_id=10))
    assert response.status_code == 200
    assert response.json["nodes"]["200"]["total_questions"] == 2
    assert client_for(3).get(route_url("knowledge_graph_heatmap_data", gid=100, course_id=10)).status_code == 403


def test_optional_isolation_mode_still_checks_heatmap_course_access(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        add_graph(a.get_db())
    teaching_app.config["GRADELOGY_SETTINGS"]["TEMPORARY_GLOBAL_TEACHER_ACCESS"] = False
    assert client_for(6).get(route_url("knowledge_graph_heatmap_data", gid=100, course_id=10)).status_code == 403


@pytest.mark.audit_regression("AUD-09")
def test_batch_review_cannot_update_question_ids_from_another_course(teaching_app, client_for, route_url):
    response = client_for(2).post(route_url("lecture_batch_review_update", hid=20),
                                  headers={"X-CSRF-Token": "regression-token"}, json={
                                      "question_no": "1", "verdict": "对", "question_ids": [42],
                                  })
    assert response.status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT verdict FROM questions WHERE id=42").fetchone()[0] == "错"


def test_global_teacher_can_review_other_course_when_target_lecture_matches(teaching_app, client_for, route_url):
    response = client_for(2).post(route_url("lecture_batch_review_update", hid=21),
                                  headers={"X-CSRF-Token": "regression-token"}, json={
                                      "question_no": "1", "verdict": "对", "question_ids": [42],
                                  })
    assert response.json["affected"] == 1
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT verdict FROM questions WHERE id=42").fetchone()[0] == "对"


@pytest.mark.parametrize("bad_id", [40.5, True, {}, "40junk"])
def test_batch_review_rejects_noninteger_ids_without_truncating(teaching_app, client_for, route_url, bad_id):
    response = client_for(2).post(route_url("lecture_batch_review_update", hid=20),
                                  headers={"X-CSRF-Token": "regression-token"}, json={
                                      "question_no": "1", "verdict": "对", "question_ids": [bad_id],
                                  })
    assert response.status_code == 400
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT verdict FROM questions WHERE id=40").fetchone()[0] == "错"


@pytest.mark.audit_regression("AUD-10")
def test_deleting_submission_cleans_correction_rows(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO question_corrections(question_id,student_id,content) VALUES(40,3,'合成订正')")
        a.deletion.delete_submissions(db, "id=?", (30,))
        assert db.execute("SELECT COUNT(*) FROM questions WHERE id=40").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM question_corrections WHERE question_id=40").fetchone()[0] == 0
