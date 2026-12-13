# -*- coding: utf-8 -*-
"""学生操作日志：页面访问、写操作与数字助手真实调用。"""
import datetime as dt
import json
from unittest import mock

import app as a


def _activity_rows(application):
    with application.app_context():
        return [dict(row) for row in a.get_db().execute(
            "SELECT * FROM student_activity_logs ORDER BY id").fetchall()]


def test_student_page_view_is_logged(teaching_app, client_for, route_url):
    client = client_for(3)
    resp = client.get(route_url("student_home"))
    assert resp.status_code == 200

    rows = _activity_rows(teaching_app)
    assert rows, "学生页面访问应写入操作日志"
    last = rows[-1]
    assert last["student_id"] == 3
    assert last["action"] == "student_home"
    assert last["action_label"] == "访问学生首页"
    assert last["method"] == "GET"
    assert last["success"] == 1


def test_student_write_action_logs_detail(teaching_app, client_for, route_url):
    client = client_for(3)
    resp = client.post(
        route_url("student_question_review"),
        data={"question_id": 40, "status": "reviewed", "verdict": "错"},
        headers={"X-CSRF-Token": "regression-token"})
    assert resp.status_code in (302, 303)

    last = _activity_rows(teaching_app)[-1]
    assert last["action"] == "student_question_review"
    detail = json.loads(last["detail_json"])
    assert detail["form"]["status"] == "reviewed"
    # 学生身份和题目归属由路由校验，日志同时保留对象的数字 ID。
    assert last["question_id"] == 40


def test_teacher_request_is_not_written_to_student_activity(teaching_app, client_for):
    before = len(_activity_rows(teaching_app))
    client = client_for(2)
    client.get("/teacher")
    assert len(_activity_rows(teaching_app)) == before


def test_student_login_is_logged(teaching_app):
    from werkzeug.security import generate_password_hash
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET password_hash=? WHERE id=3",
                   (generate_password_hash("regression-pass"),))
        db.commit()
    client = teaching_app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "regression-token"
    resp = client.post("/login", data={"username": "reg_student",
                                       "password": "regression-pass"},
                       headers={"X-CSRF-Token": "regression-token"})
    assert resp.status_code == 302

    last = _activity_rows(teaching_app)[-1]
    assert last["action"] == "login"
    assert last["student_id"] == 3
    detail = json.loads(last["detail_json"])
    assert detail["username"] == "reg_student"
    assert "regression-pass" not in last["detail_json"]


def _fake_chat_completion(seen_events):
    calls = {"n": 0}

    def fake(api_url, api_key, payload, **kwargs):
        calls["n"] += 1
        hook = kwargs.get("usage_hook")
        if hook:
            hook({"status": "running", "model": "test-model"})
            hook({"status": "success", "model": "test-model",
                  "prompt_tokens": 100 if calls["n"] == 1 else 50,
                  "completion_tokens": 20 if calls["n"] == 1 else 10,
                  "total_tokens": 120 if calls["n"] == 1 else 60,
                  "latency_ms": 30})
        seen_events.append(calls["n"])
        if calls["n"] == 1:
            return ({"content": "",
                     "tool_calls": [{"id": "call-1", "function": {
                         "name": "my_lectures", "arguments": "{}"}}]},
                    "tool_calls", "")
        return {"content": "你还有 1 份作业待提交。", "tool_calls": []}, "stop", ""
    return fake


def test_mocked_assistant_call_is_logged(teaching_app, client_for):
    """Exercise non-demo logging with fake model/tool rounds, never a provider."""
    client = client_for(3)
    seen = []
    with mock.patch.object(a.llm, "resolve_config",
                           return_value={"api_url": "http://offline.test",
                                         "api_key": "test-key",
                                         "model": "test-model"}), \
            mock.patch.object(a.llm, "chat_completion",
                              side_effect=_fake_chat_completion(seen)):
        resp = client.post("/assistant/chat",
                           json={"messages": [{"role": "user",
                                               "content": "我还有什么作业没交？"}]},
                           headers={"X-CSRF-Token": "regression-token"})
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["reply"] == "你还有 1 份作业待提交。"
    assert len(payload["actions"]) == 1
    assert payload["actions"][0]["type"] == "navigate"
    assert payload["actions"][0]["href"].startswith("/student/lecture/")
    assert "01_合成作业" in payload["actions"][0]["label"]

    last = _activity_rows(teaching_app)[-1]
    assert last["action"] == "assistant_chat"
    assert last["student_id"] == 3
    assert last["model"] == "test-model"
    assert last["round_count"] == 2
    assert last["total_tokens"] == 180
    tool_calls = json.loads(last["tool_calls_json"])
    assert tool_calls[0]["tool"] == "my_lectures"
    assert "latency_ms" in tool_calls[0]
    detail = json.loads(last["detail_json"])
    assert "作业" in detail["question"]
    assert detail["reply_chars"] > 0


def test_structured_workflow_actions_are_only_returned_for_students(teaching_app, client_for):
    trace = [{"tool": "my_similar_questions", "args": {}, "round": 1,
              "result": json.dumps({"questions": [{
                  "material": "学生可见题库", "no": "2", "subject": "物理",
                  "url": "/student/bank/questions/abc.sig",
              }]}, ensure_ascii=False)}]
    for user_id, role in ((3, "student"), (2, "teacher")):
        with mock.patch.object(a.llm, "resolve_config",
                               return_value={"api_url": "http://offline.test",
                                             "api_key": "test-key", "model": "test-model"}), \
                mock.patch.object(a.assistant, "reply", return_value=("已查到", trace, "")):
            response = client_for(user_id).post(
                "/assistant/chat", json={"messages": [{"role": "user", "content": "找相似题"}]},
                headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 200
        payload = response.get_json()
        if role == "student":
            assert payload["actions"] == [{
                "type": "navigate", "href": "/student/bank/questions/abc.sig",
                "label": "学生可见题库 · 第2题",
                "context": {"url": "/student/bank/questions/abc.sig",
                            "material": "学生可见题库", "no": "2", "subject": "物理"},
            }]
        else:
            assert "actions" not in payload


def test_my_courses_workflow_action_is_student_scoped(teaching_app, client_for):
    trace = [{"tool": "my_courses", "args": {}, "round": 1,
              "result": json.dumps({"courses": [{"name": "合成课程"}]},
                                   ensure_ascii=False)}]
    for user_id, role in ((3, "student"), (2, "teacher")):
        with mock.patch.object(a.llm, "resolve_config",
                               return_value={"api_url": "http://offline.test",
                                             "api_key": "test-key", "model": "test-model"}), \
                mock.patch.object(a.assistant, "reply", return_value=("你有一门课程。", trace, "")):
            response = client_for(user_id).post(
                "/assistant/chat", json={"messages": [{"role": "user", "content": "我有哪些课程和作业？"}]},
                headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 200
        payload = response.get_json()
        if role == "student":
            assert payload["actions"] == [{
                "type": "navigate", "href": "/student#student-homework",
                "label": "查看我的课程与作业",
            }]
        else:
            assert "actions" not in payload


def test_student_assistant_shortcuts_include_weak_points(teaching_app, client_for, route_url):
    response = client_for(3).get(route_url("student_home"))

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert (f'class="ghost assistant-workflow-link" href="{route_url("student_weak_points")}">'
            "查看薄弱点</a>") in html
    assert client_for(3).get(route_url("student_weak_points")).status_code == 200


def test_student_pending_results_link_to_owned_unsubmitted_homework(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "INSERT INTO lectures(id,course_id,title,scope_candidates,scope_selected) "
            "VALUES(22,10,'合成未交作业','[]','[]')")
        db.commit()
        pending = db.execute(
            "SELECT c.name AS course_name,h.title FROM lectures h "
            "JOIN courses c ON c.id=h.course_id "
            "JOIN enrollments e ON e.course_id=c.id "
            "WHERE e.student_id=3 AND NOT EXISTS ("
            "SELECT 1 FROM submissions s WHERE s.lecture_id=h.id AND s.student_id=e.student_id) "
            "ORDER BY h.id LIMIT 1").fetchone()
        assert pending
        trace = [{"tool": "my_pending", "args": {}, "round": 1,
                  "result": json.dumps({"pending": [dict(pending)]}, ensure_ascii=False)}]

    with mock.patch.object(a.llm, "resolve_config",
                           return_value={"api_url": "http://offline.test",
                                         "api_key": "test-key", "model": "test-model"}), \
            mock.patch.object(a.assistant, "reply", return_value=("还有一份未交作业。", trace, "")):
        response = client_for(3).post(
            "/assistant/chat", json={"messages": [{"role": "user", "content": "我还有什么作业没交？"}]},
            headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    actions = response.get_json()["actions"]
    assert len(actions) == 1
    assert actions[0]["label"] == f"{pending['course_name']} · {pending['title']}"
    assert actions[0]["href"].startswith("/student/lecture/")
    assert client_for(3).get(actions[0]["href"]).status_code == 200


def test_student_pending_action_is_omitted_for_ambiguous_or_stale_results(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO lectures(id,course_id,title,scope_candidates,scope_selected) "
            "VALUES(?,10,?,'[]','[]')",
            [(22, "重复名称待交作业"), (23, "重复名称待交作业"), (24, "已提交作业")])
        db.execute(
            "INSERT INTO submissions(id,lecture_id,student_id,file_path,status) "
            "VALUES(33,24,3,'','已提交')")
        db.commit()
    trace = [{"tool": "my_pending", "args": {}, "round": 1,
              "result": json.dumps({"pending": [
                  {"course_name": "合成课程", "title": "重复名称待交作业"},
                  {"course_name": "合成课程", "title": "已提交作业"},
              ]}, ensure_ascii=False)}]

    with mock.patch.object(a.llm, "resolve_config",
                           return_value={"api_url": "http://offline.test",
                                         "api_key": "test-key", "model": "test-model"}), \
            mock.patch.object(a.assistant, "reply", return_value=("还有作业需要确认。", trace, "")):
        response = client_for(3).post(
            "/assistant/chat", json={"messages": [{"role": "user", "content": "我还有什么作业没交？"}]},
            headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    assert response.get_json()["actions"] == []


def test_student_published_report_result_links_back_to_owned_homework(teaching_app, client_for):
    trace = [{"tool": "my_report", "args": {}, "round": 1,
              "result": json.dumps({"course": "合成课程", "lecture": "01_合成作业",
                                    "published": True, "score": "2/2"},
                                   ensure_ascii=False)}]
    with mock.patch.object(a.llm, "resolve_config",
                           return_value={"api_url": "http://offline.test",
                                         "api_key": "test-key", "model": "test-model"}), \
            mock.patch.object(a.assistant, "reply", return_value=("作业已发布，得分 2/2。", trace, "")):
        response = client_for(3).post(
            "/assistant/chat", json={"messages": [{"role": "user", "content": "查看我的作业批改结果"}]},
            headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    actions = response.get_json()["actions"]
    assert len(actions) == 1
    assert actions[0]["type"] == "navigate"
    assert actions[0]["label"] == "查看已发布批改：合成课程 · 01_合成作业"
    assert actions[0]["href"].startswith("/student/lecture/")
    assert client_for(3).get(actions[0]["href"]).status_code == 200


def test_student_report_action_is_omitted_when_stale_or_ambiguous(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "INSERT INTO submissions(id,lecture_id,student_id,file_path,status,report_published) "
            "VALUES(33,20,3,'','已提交',0)")
        db.executemany(
            "INSERT INTO lectures(id,course_id,title,scope_candidates,scope_selected) "
            "VALUES(?,10,'同名已发布作业','[]','[]')", [(22,), (23,)])
        db.executemany(
            "INSERT INTO submissions(id,lecture_id,student_id,file_path,status,report_published) "
            "VALUES(?,?,3,'','已批改',1)", [(34, 22), (35, 23)])
        db.commit()
    trace = [
        {"tool": "my_report", "args": {}, "round": 1,
         "result": json.dumps({"course": "合成课程", "lecture": "01_合成作业",
                               "published": True, "score": "2/2"}, ensure_ascii=False)},
        {"tool": "my_report", "args": {}, "round": 1,
         "result": json.dumps({"course": "合成课程", "lecture": "同名已发布作业",
                               "published": True, "score": "2/2"}, ensure_ascii=False)},
    ]

    with mock.patch.object(a.llm, "resolve_config",
                           return_value={"api_url": "http://offline.test",
                                         "api_key": "test-key", "model": "test-model"}), \
            mock.patch.object(a.assistant, "reply", return_value=("批改记录需要核对。", trace, "")):
        response = client_for(3).post(
            "/assistant/chat", json={"messages": [{"role": "user", "content": "查看我的作业批改结果"}]},
            headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200
    assert response.get_json()["actions"] == []


def _parse_overview_numbers(html):
    """从首页 HTML 里解析四个 overview 数字卡片。"""
    import re
    nums = re.findall(
        r'<span class="student-overview-num">(\d+)</span>', html)
    assert len(nums) >= 4, f"首页应渲染四个数字卡片，实际 {len(nums)} 个：{nums!r}"
    labels = ("pending", "weak", "unreview", "new_wrong")
    return dict(zip(labels, [int(n) for n in nums[:4]]))


def test_student_home_overview_merges_all_wrong_sources(teaching_app, client_for, route_url):
    """首页的「待复习题目」「近 7 日新增错题」应合并三类题目来源。"""
    client = client_for(3)
    with teaching_app.app_context():
        db = a.get_db()

        # 先看一下初始值，后面做增量比对
        home_html = client.get(route_url("student_home")).get_data(as_text=True)
        assert "待复习题目" in home_html
        assert "错题未复习" not in home_html
        assert "近 7 日新增错题" in home_html
        assert "本周新增错题" not in home_html
        baseline = _parse_overview_numbers(home_html)

        # 在题库表里造一条最小 question，再给学生 3 插一条未复习的自选记录
        db.execute(
            "INSERT INTO system_bank_papers"
            "(title,subject,year,exam_type,description,exam_date,full_score,"
            "question_count,source_type,storage_key,package_name,package_sha256,"
            "content_hash,imported_by)"
            "VALUES('回归卷','物理',2024,'期末','','',100,1,'pdf',"
            "'regression-storage','regression.zip','' || randomblob(32),''"
            "|| randomblob(32),2)")
        paper_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            "INSERT INTO system_bank_questions"
            "(paper_id,source_key,ordinal,question_no,stem,answer,question_json)"
            "VALUES(?,?,1,'1','回归题','A','{}')",
            (paper_id, "q1"))
        bank_qid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        db.execute(
            "INSERT INTO student_bank_question_reviews"
            "(student_id,question_id,status,created_at,updated_at)"
            "VALUES(?,?, 'open', ?, ?)",
            (3, bank_qid, now_iso, now_iso))

        # 造一条校内真题自选（exam 50 + publication，学校考试 fixture 用的就是 50）
        pub_row = db.execute(
            "SELECT id FROM exam_publications WHERE exam_id=50"
            " LIMIT 1").fetchone()
        pub_id = pub_row["id"] if pub_row else None
        if pub_id is None:
            db.execute(
                "INSERT INTO exam_publications"
                "(exam_id,teacher_id,md_content,html_content,content_hash,"
                "visibility,include_answers,include_solutions,questions_json)"
                "VALUES(50, 2, '# x','<p/>','h','students',1,1,'[]')")
            pub_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            "INSERT INTO student_exam_question_reviews"
            "(student_id,exam_id,publication_id,source_key,selected_parts,"
            "status,created_at,updated_at)"
            "VALUES(3,50,?, 'src.q1','[]','open', ?, ?)",
            (pub_id, now_iso, now_iso))
        db.commit()

    home_html = client.get(route_url("student_home")).get_data(as_text=True)
    after = _parse_overview_numbers(home_html)
    # 自选的两条都是 open 状态，应计入「待复习题目」和滚动 7 日新增。
    assert after["unreview"] == baseline["unreview"] + 2, (
        f"题库自选+校内自选应都计入未复习：baseline={baseline} after={after}")
    assert after["new_wrong"] == baseline["new_wrong"] + 2, (
        f"题库自选+校内自选应都计入近 7 日新增：baseline={baseline} after={after}")
