"""学生自主录题、知识图谱匹配与薄弱点联动。"""
import io
import json
from unittest import mock

import app as a
from utilities import assistant, student_manual_questions as manual, variant_service


def _graph(db):
    db.execute("INSERT INTO knowledge_graphs(id,subject,name,created_by) VALUES(90,'物理','自主录题测试图',2)")
    db.execute("INSERT INTO course_knowledge_graphs(course_id,graph_id) VALUES(10,90)")
    db.executemany(
        "INSERT INTO kg_nodes(id,graph_id,name,normalized,category,definition,aliases) VALUES(?,?,?,?,?,?,?)",
        [(901, 90, "家庭电路与安全用电", "家庭电路与安全用电", "电学/家庭电路",
          "家庭电路的组成与安全用电规范", '["家庭电路"]'),
         (902, 90, "牛顿第二定律", "牛顿第二定律", "力学/运动",
          "物体加速度与合外力、质量的关系", '[]')],
    )


def test_kg_node_auto_association_matches_question_phrase(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        _graph(db)
        db.commit()
        matches = manual.match_knowledge_nodes(
            db, student_id=3, course_id=10, subject="物理",
            stem="关于家庭电路与安全用电，下列说法正确的是（ ）")
    assert matches and matches[0]["node_id"] == 901
    assert matches[0]["score"] >= 0.8


def test_variant_service_mock_generation_returns_three_validated_questions(monkeypatch):
    response = {"variants": [
        {"title": f"变式{i}", "question_type": question_type,
         "tested_concepts": ["现在完成时"], "stem": f"题干{i}",
         "answer": f"答案{i}", "solution": f"解析{i}"}
        for i, question_type in enumerate(("grammar", "reading", "zh_to_en"), 1)]}
    monkeypatch.setattr(manual.llm, "chat", lambda *args, **kwargs: (json.dumps(response), "stop", ""))
    variants, error = variant_service.generate_variant_questions(
        "She has lived here since 2020. Choose the correct tense.", ["现在完成时"], "英语",
        "https://offline.example/v1", "not-a-real-key", "test-model")
    assert not error and len(variants) == 3
    assert variants[0]["stem"] == "题干1" and variants[2]["solution"] == "解析3"
    assert [item["question_type"] for item in variants] == ["grammar", "reading", "zh_to_en"]
    assert all(item["tested_concepts"] == ["现在完成时"] for item in variants)


def test_variant_service_rejects_unknown_type_or_unselected_concept(monkeypatch):
    response = {"variants": [
        {"title": f"变式{i}", "question_type": "grammar",
         "tested_concepts": ["现在完成时"], "stem": f"题干{i}",
         "answer": f"答案{i}", "solution": f"解析{i}"}
        for i in range(1, 4)]}
    monkeypatch.setattr(variant_service.llm, "chat", lambda *args, **kwargs: (
        json.dumps(response), "stop", ""))
    response["variants"][1]["tested_concepts"] = ["母题汇总标签"]
    variants, error = variant_service.generate_variant_questions(
        "原题", ["现在完成时"], "英语", "https://offline.example/v1", "key", "model")
    assert not variants and "超出本次选中的标签范围" in error

    response["variants"][1]["tested_concepts"] = ["现在完成时"]
    response["variants"][2]["question_type"] = "essay"
    variants, error = variant_service.generate_variant_questions(
        "原题", ["现在完成时"], "英语", "https://offline.example/v1", "key", "model")
    assert not variants and "有效的英语题型标记" in error


def test_variant_endpoint_rate_limit_blocks_extra_generation(teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        cursor = db.execute(
            "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,stem) "
            "VALUES(3,10,'英语','She has lived here since 2020.')")
        question_id = cursor.lastrowid
        db.executemany("INSERT INTO student_variant_requests(student_id,source_type,record_id,created_at) "
                       "VALUES(3,'manual',?,CURRENT_TIMESTAMP)", [(question_id,)] * 3)
        db.commit()
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "vision-model"), "")), \
            mock.patch.object(variant_service, "generate_variant_questions") as generate:
        response = client_for(3).post(
            f"/student/wrong-question/manual/{question_id}/variants", json={},
            headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 429
    generate.assert_not_called()


def test_student_upload_image_saves_question_and_syncs_graph_and_weak_points(
        teaching_app, client_for, route_url, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        _graph(db)
        db.commit()
    client = client_for(3)
    image = (io.BytesIO(b"\x89PNG\r\n\x1a\nmanual-question-image"), "question.png")
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "vision-model"), "")), \
            mock.patch.object(manual, "extract_single_question", return_value=(
                {"stem": "关于家庭电路与安全用电，下列说法正确的是（ ）", "source_no": "1"}, "")), \
            mock.patch.object(manual, "generate_solution", return_value=(
                {"answer": "B", "solution": "先检查保护接地，再判断用电器连接。"}, "")):
        response = client.post(
            "/student/manual-wrong-question/upload",
            data={"_csrf": "regression-token", "course_id": "10", "file": image},
            headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
            content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.json["ok"] is True
    question = response.json["question"]
    assert question["source_type"] == "manual" and question["tags"] == ["家庭电路与安全用电"]
    all_questions = client.get("/student/wrong-questions").get_data(as_text=True)
    assert 'id="student-manual-upload-open"' in all_questions
    assert 'id="student-upload-modal"' in all_questions
    assert 'id="student-upload-canvas"' in all_questions and 'id="student-upload-crop"' in all_questions
    assert 'data-source-type="manual"' in all_questions and "安全用电" in all_questions
    assert "student_upload.js" in all_questions
    assert client.get(question["image_url"]).status_code == 200
    assert client_for(4).get(question["image_url"]).status_code in (403, 404)
    detail_url = route_url("student_wrong_question_detail", source_type="manual", record_id=question["id"])
    detail_html = client.get(detail_url).get_data(as_text=True)
    assert f'data-assistant-question="{detail_url}"' in detail_html
    assert detail_html.count('data-assistant-question=') == 4
    assert detail_html.count('data-assistant-variants-url=""') == 4
    assert 'variant-disabled-panel' in detail_html
    assert 'data-variant-question-type' not in detail_html
    assert 'data-question-subject="物理"' in detail_html
    assert "家庭电路与安全用电" in detail_html
    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])
    reference = assistant.my_library_question(3, detail_url)
    assert reference["question_id"] == question["id"]
    assert reference["tags"] == ["家庭电路与安全用电"]

    # Variant generation is intentionally unavailable on non-English subjects.
    with mock.patch.object(a, "_student_manual_ai_teacher") as config, \
            mock.patch.object(variant_service, "generate_variant_questions") as generate:
        result = client.post(f"/student/wrong-question/manual/{question['id']}/variants", json={},
                             headers={"X-CSRF-Token": "regression-token"})
    assert result.status_code == 403
    config.assert_not_called()
    generate.assert_not_called()

    with teaching_app.app_context():
        db = a.get_db()
        saved = db.execute("SELECT status,answer,solution,image_path FROM student_manual_wrong_questions "
                           "WHERE id=? AND student_id=3", (question["id"],)).fetchone()
        assert tuple(saved[:3]) == ("open", "B", "先检查保护接地，再判断用电器连接。")
        assert db.execute("SELECT node_id FROM student_manual_question_nodes WHERE question_id=?",
                          (question["id"],)).fetchone()[0] == 901
        row = db.execute("SELECT status,node_id FROM student_weak_points "
                         "WHERE student_id=3 AND course_id=10 AND graph_id=90").fetchone()
        assert tuple(row) == ("weak", 901)

    answered = client.post("/student/wrong-questions/answer", json={
        "source_type": "manual", "record_id": question["id"],
        "student_answer": "B", "recall_status": "remembered",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert answered.status_code == 200
    mastered = client.post("/student/wrong-questions/status", json={
        "source_type": "manual", "record_id": question["id"], "status": "mastered",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert mastered.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT status FROM student_weak_points WHERE student_id=3 AND node_id=901")\
            .fetchone()[0] == "mastered"
    galaxy = client.get("/student/weak-points/galaxy.json").json
    node = next(node for course in galaxy["courses"] for node in course["nodes"] if node["id"] == 901)
    assert node["weak"] is False and node["status"] == "mastered"


def test_english_variant_generation_can_be_saved_to_personal_practice_bank(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = db.execute(
            "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,stem,answer,solution) "
            "VALUES(3,10,'英语','She has lived here since 2020.','present perfect','since 表示持续至今')").lastrowid
        db.commit()
    client = client_for(3)
    detail_url = f"/student/wrong-question/manual/{question_id}"
    detail_html = client.get(detail_url).get_data(as_text=True)
    assert detail_html.count('data-assistant-question=') == 4
    assert detail_html.count(
        f'data-assistant-variants-url="/student/wrong-question/manual/{question_id}/variants"') == 4
    assert detail_html.count('data-assistant-save-url-template="/student/practice-questions/0/save"') == 4
    assert all(name in detail_html for name in (
        'data-variant-question-type', 'data-variant-difficulty', 'data-variant-count'))
    assert all(f'value="{value}"' in detail_html
               for value in ("mixed", "grammar", "word_bank", "cloze", "reading", "zh_to_en",
                             "easier", "similar", "harder", "1", "5"))
    variants = [{"title": f"英语变式{i}", "question_type": "grammar",
                 "tested_concepts": ["现在完成时"], "stem": f"English question {i}",
                 "answer": "has worked", "solution": "since 表示持续到现在。"}
                for i in range(1, 4)]
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "vision-model"), "")), \
            mock.patch.object(variant_service, "generate_variant_questions", return_value=(variants, "")):
        result = client.post(f"/student/wrong-question/manual/{question_id}/variants", json={},
                             headers={"X-CSRF-Token": "regression-token"})
    assert result.status_code == 200 and len(result.json["variants"]) == 3
    saved_variant = result.json["variants"][0]
    assert saved_variant["model"] == "vision-model" and saved_variant["generated_at"]
    saved = client.post(f"/student/practice-questions/{saved_variant['id']}/save", json={},
                        headers={"X-CSRF-Token": "regression-token"})
    assert saved.status_code == 200 and saved.json["ok"]
    page = client.get("/student/practice-questions")
    assert page.status_code == 200 and "English question 1" in page.text
    assert "vision-model" in page.text and "present perfect" not in page.text
    assert "语法辨析" in page.text and "现在完成时" in page.text
    assert f'href="/student/wrong-question/manual/{question_id}"' in page.text
    assert f'自主录题记录 #{question_id}' in page.text
    assert 'data-variant-practice-library data-student-id="3"' in page.text
    assert f'data-variant-practice-card data-variant-id="{saved_variant["id"]}"' in page.text
    assert 'textarea id="variant-answer-' in page.text and 'data-variant-answer' in page.text
    assert 'data-variant-submit' in page.text and 'data-variant-retry hidden' in page.text
    assert 'details class="variant-practice-reference" data-variant-reference hidden' in page.text



def test_student_upload_rejects_non_enrolled_course_before_ai_call(client_for):
    image = (io.BytesIO(b"\x89PNG\r\n\ninvalid"), "question.png")
    response = client_for(3).post(
        "/student/manual-wrong-question/upload",
        data={"_csrf": "regression-token", "course_id": "11", "file": image},
        headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
        content_type="multipart/form-data")
    assert response.status_code == 403
    assert "课程" in response.json["error"]


def test_manual_question_keeps_mother_and_parts_and_marks_are_toggleable(
        teaching_app, client_for, route_url):
    """一题多小问按母题保存，详情页逐问标记有问题/没问题/已掌握。"""
    with teaching_app.app_context():
        db = a.get_db()
        _graph(db)
        db.commit()
    client = client_for(3)
    image = (io.BytesIO(b"\x89PNG\r\n\x1a\nmulti-part-question"), "question.png")
    parsed = {
        "stem": "如图，家庭电路电压 220V。\n（1）求通过灯泡的电流；\n（2）求保险丝的额定电流。",
        "source_no": "2",
        "subquestions": [
            {"label": "（1）", "question": "求通过灯泡的电流"},
            {"label": "（2）", "question": "求保险丝的额定电流"},
        ],
    }
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "vision-model"), "")), \
            mock.patch.object(manual, "extract_single_question", return_value=(parsed, "")), \
            mock.patch.object(manual, "generate_solution", return_value=(
                {"answer": "（1）0.5A；（2）5A", "solution": "逐问代入 I=U/R。"}, "")):
        response = client.post(
            "/student/manual-wrong-question/upload",
            data={"_csrf": "regression-token", "course_id": "10", "file": image},
            headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
            content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    question_id = response.json["question"]["id"]
    with teaching_app.app_context():
        stored = a.get_db().execute(
            "SELECT subquestions_json FROM student_manual_wrong_questions WHERE id=?",
            (question_id,)).fetchone()[0]
    parts = json.loads(stored)
    assert [part["key"] for part in parts] == ["p1", "p2"]
    assert [part["label"] for part in parts] == ["（1）", "（2）"]
    assert all(part["flag"] == "" for part in parts)

    detail_url = route_url("student_wrong_question_detail", source_type="manual",
                           record_id=question_id)
    detail_html = client.get(detail_url).get_data(as_text=True)
    assert 'id="wq-parts"' in detail_html and "母题与小问" in detail_html
    assert "求保险丝的额定电流" in detail_html and "共 2 问" in detail_html

    def flag(part_key, value):
        return client.post(f"/student/wrong-question/manual/{question_id}/parts/flag",
                           data={"_csrf": "regression-token", "part_key": part_key,
                                 "flag": value},
                           headers={"X-CSRF-Token": "regression-token"})

    def stored_flags():
        with teaching_app.app_context():
            raw = a.get_db().execute(
                "SELECT subquestions_json FROM student_manual_wrong_questions WHERE id=?",
                (question_id,)).fetchone()[0]
        return [part["flag"] for part in json.loads(raw)]

    marked = flag("p2", "wrong")
    assert marked.status_code == 302 and marked.headers["Location"].endswith("#wq-parts")
    assert stored_flags() == ["", "wrong"]
    after = client.get(detail_url).get_data(as_text=True)
    assert 'class="wq-part is-wrong"' in after and 'aria-pressed="true"' in after
    listing = client.get("/student/wrong-questions").get_data(as_text=True)
    assert "1 问有问题" in listing

    assert flag("p2", "wrong").status_code == 302
    assert stored_flags() == ["", ""]

    assert flag("p1", "mastered").status_code == 302
    assert stored_flags() == ["mastered", ""]

    # 其他学生不能改别人的母题小问标记。
    assert client_for(4).post(
        f"/student/wrong-question/manual/{question_id}/parts/flag",
        data={"_csrf": "regression-token", "part_key": "p1", "flag": "ok"},
        headers={"X-CSRF-Token": "regression-token"}).status_code == 404
    assert stored_flags() == ["mastered", ""]
