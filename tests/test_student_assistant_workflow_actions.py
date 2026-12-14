import json

from utilities.student_assistant_workflow_actions import (
    build_student_question_selections, build_student_workflow_actions,
)


def trace_step(tool, result):
    return {"tool": tool, "result": json.dumps(result, ensure_ascii=False)}


def test_homework_trace_url_becomes_supported_detail_route_with_context():
    trace = [trace_step("my_wrong_questions", {"questions": [{
        "source": "homework", "url": "/student/lecture/12.sig#question-34",
        "material": "第一讲", "no": "2", "subject": "物理", "tags": ["力学"],
    }]})]

    actions = build_student_workflow_actions(trace)

    assert actions == [{
        "type": "navigate",
        "href": "/student/wrong-question/homework/34",
        "label": "第一讲 · 第2题",
        "context": {
            "url": "/student/wrong-question/homework/34",
            "material": "第一讲", "no": "2", "subject": "物理", "tags": ["力学"],
        },
    }]


def test_bank_and_school_urls_allow_only_expected_query_parameters():
    trace = [trace_step("search_my_library_questions", {"questions": [
        {"url": "/student/bank/questions/abc.sig?part=q0.2&review=1",
         "material": "题库卷", "no": "3", "part_no": "(2)"},
        {"url": "/student/bank/school/papers/pub.sig/question?key=q0&review=1",
         "material": "校内卷", "no": "4"},
        {"url": "/student/bank/questions/abc.sig?part=q0&part=q1",
         "material": "重复参数", "no": "5"},
        {"url": "/student/bank/questions/abc.sig?admin=1",
         "material": "未知参数", "no": "6"},
        {"url": "https://example.test/student/bank/questions/abc.sig",
         "material": "外部地址", "no": "7"},
    ]})]

    actions = build_student_workflow_actions(trace)

    assert [action["href"] for action in actions] == [
        "/student/bank/questions/abc.sig?part=q0.2&review=1",
        "/student/bank/school/papers/pub.sig/question?key=q0&review=1",
    ]
    assert actions[0]["context"]["part_no"] == "(2)"


def test_library_read_result_can_navigate_but_other_trace_and_markdown_cannot():
    trace = [
        trace_step("my_library_question", {
            "url": "/student/wrong-question/manual/19?part=q0",
            "material": "自主录题", "no": "1", "tags": ["函数"],
        }),
        trace_step("teacher_private_tool", {"url": "/student/bank/questions/private.sig",
                                            "material": "不允许", "no": "2"}),
    ]

    actions = build_student_workflow_actions(trace)

    assert len(actions) == 1
    assert actions[0]["href"] == "/student/wrong-question/manual/19?part=q0"
    assert "private.sig" not in json.dumps(actions)
    # The builder consumes trace only; prose URLs are never an input source.
    assert build_student_workflow_actions([]) == []


def test_lecture_ids_are_signed_by_server_callback_and_have_no_question_context():
    seen_ids = []

    def signed_lecture_url(lecture_id):
        seen_ids.append(lecture_id)
        return "/student/lecture/40.signature"

    trace = [trace_step("my_lectures", {"lectures": [{
        "id": 40, "title": "力学作业", "course_name": "物理",
    }, {"id": "not-an-id", "title": "不应出现"}]})]

    actions = build_student_workflow_actions(trace, lecture_href=signed_lecture_url)

    assert seen_ids == [40]
    assert actions == [{"type": "navigate", "href": "/student/lecture/40.signature",
                        "label": "力学作业"}]
    assert "context" not in actions[0]


def test_my_pending_builds_signed_links_only_from_server_resolved_assignments():
    seen = []

    def pending_href(item):
        seen.append(item)
        if item["title"] == "合成作业":
            return "/student/lecture/40.signature"
        return "https://example.test/student/lecture/41.signature"

    trace = [trace_step("my_pending", {"pending": [
        {"course_name": "物理", "title": "合成作业", "deadline": "2026-12-20"},
        {"course_name": "物理", "title": "外部链接"},
        {"course_name": "\n", "title": "无效名称"},
    ]})]

    actions = build_student_workflow_actions(trace, pending_href=pending_href)

    assert actions == [{"type": "navigate", "href": "/student/lecture/40.signature",
                        "label": "物理 · 合成作业"}]
    assert seen == [{"course_name": "物理", "title": "合成作业"},
                    {"course_name": "物理", "title": "外部链接"}]


def test_my_report_action_requires_published_result_and_safe_server_url():
    seen = []

    def report_href(item):
        seen.append(item)
        return "/student/lecture/40.signature"

    trace = [trace_step("my_report", {
        "course": " 合成课程 ", "lecture": "合成作业", "published": True,
        "score": "2/2",
    })]
    actions = build_student_workflow_actions(trace, report_href=report_href)

    assert actions == [{"type": "navigate", "href": "/student/lecture/40.signature",
                        "label": "查看已发布批改：合成课程 · 合成作业"}]
    assert seen == [{"course": "合成课程", "lecture": "合成作业"}]
    assert build_student_workflow_actions([
        trace_step("my_report", {"course": "合成课程", "lecture": "合成作业",
                                  "published": False})], report_href=report_href) == []
    assert build_student_workflow_actions([
        trace_step("my_report", {"course": "合成课程", "lecture": "合成作业",
                                  "published": True})],
        report_href=lambda item: "https://example.test/student/lecture/40.signature") == []


def test_my_courses_only_adds_a_fixed_student_coursework_landing_action():
    trace = [trace_step("my_courses", {"courses": [
        {"name": "合成物理课", "lectures": 2},
        {"name": "合成英语课", "lectures": 1},
    ]})]

    assert build_student_workflow_actions(trace) == [{
        "type": "navigate", "href": "/student#student-homework",
        "label": "查看我的课程与作业",
    }]
    assert build_student_workflow_actions([
        trace_step("my_courses", {"courses": []})]) == []
    assert build_student_workflow_actions([
        trace_step("my_courses", {"error": "无课程", "courses": []})]) == []


def test_my_course_papers_builds_only_safe_course_list_actions():
    trace = [trace_step("my_course_papers", {"papers": [
        {"url": "/student/bank/school?course=12", "course_name": "  物理  "},
        {"url": "https://example.test/student/bank/school?course=13",
         "course_name": "外部课程"},
        {"url": "/student/bank/school?course=14&course=15",
         "course_name": "重复参数"},
        {"url": "/student/bank/school?course=abc", "course_name": "非数字课程"},
        {"url": "/student/bank/school?course=16&admin=1", "course_name": "未知参数"},
        {"url": "/student/bank/school?course=17#papers", "course_name": "带 fragment"},
    ]})]

    actions = build_student_workflow_actions(trace)

    assert actions == [{"type": "navigate", "href": "/student/bank/school?course=12",
                        "label": "物理"}]
    assert "context" not in actions[0]


def test_action_limit_deduplicates_by_href_and_rejects_bad_urls_and_text():
    questions = [
        {"url": "/student/bank/questions/a.sig", "material": "有效", "no": "1"},
        {"url": "/student/bank/questions/a.sig", "material": "重复", "no": "2"},
        {"url": "/student/bank/questions/b.sig?part=x&review=1&extra=y",
         "material": "未知", "no": "3"},
        {"url": "/student/bank/questions/c.sig", "material": "含\n控制符", "no": "4"},
        {"url": "/student/bank/questions/" + "x" * 2050,
         "material": "超长", "no": "5"},
        {"url": "/student/bank/questions/d.sig?part=%0A",
         "material": "查询控制符", "no": "6"},
        {"url": "//evil.test/student/bank/questions/e.sig",
         "material": "网络地址", "no": "7"},
    ]
    for index in range(8):
        questions.append({"url": f"/student/bank/questions/q{index}.sig",
                          "material": f"题目{index}", "no": str(index)})
    trace = [trace_step("my_similar_questions", {"questions": questions})]

    actions = build_student_workflow_actions(trace)

    assert len(actions) == 6
    assert len({action["href"] for action in actions}) == 6
    assert actions[0]["href"] == "/student/bank/questions/a.sig"


def test_wrong_question_trace_exposes_only_safe_checkbox_references():
    trace = [trace_step("my_wrong_questions", {"questions": [
        {"source_type": "manual", "record_id": 17, "source": "manual",
         "material": "自主录题", "no": "17", "subject": "物理",
         "verdict": "", "reviewed": False, "tags": ["电路"], "url": "https://evil.test"},
        {"source_type": "bank", "record_id": 29, "source": "notebook_bank",
         "material": "公开题库卷", "no": "3", "subject": "物理",
         "verdict": "自主收录", "reviewed": True, "tags": ["欧姆定律"],
         "url": "/student/bank/questions/signed.sig?review=1"},
        {"source_type": "homework", "record_id": "bad", "source": "homework",
         "material": "伪造", "no": "1", "subject": "物理"},
    ]})]

    result = build_student_question_selections(trace, limit=1)

    assert len(result["items"]) == 1
    assert result["items"][0]["source_type"] == "manual"
    assert result["items"][0]["record_id"] == 17
    assert result["items"][0]["context"]["url"] == "/student/wrong-question/manual/17"
    assert result["truncated"] == 1


def test_wrong_question_context_builder_must_match_source_and_record_id():
    trace = [trace_step("my_wrong_questions", {"questions": [{
        "source_type": "manual", "record_id": 17, "material": "自主录题",
        "no": "17", "subject": "物理", "url": "/student/wrong-question/manual/17",
    }]})]

    result = build_student_question_selections(
        trace, context_builder=lambda *_: {"url": "/student/wrong-question/manual/18"})

    assert result == {"items": [], "truncated": 1}
