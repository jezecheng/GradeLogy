# -*- coding: utf-8 -*-
"""数字助手新增工具的查询与授权测试。

运行：.venv/bin/python -m unittest discover -s tests -v
"""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from db import SCHEMA
from utilities import ai_marks
from utilities import assistant


class AiMarksTest(unittest.TestCase):
    def test_add_dedupe_remove_and_catalog(self):
        marks, changed = ai_marks.add([], vendor="google", model="Gemini 3 Pro")
        self.assertTrue(changed)
        self.assertEqual(marks[0]["logo"], "gemini.svg")
        again, changed = ai_marks.add(marks, model="gemini-3-pro")
        self.assertFalse(changed)
        self.assertEqual(len(again), 1)
        self.assertTrue(ai_marks.is_catalog_model("google", "Gemini 3 Pro"))
        self.assertFalse(ai_marks.is_catalog_model("google", "拼错的模型"))
        kept, removed = ai_marks.remove(again, vendor="google", model="Gemini 3 Pro")
        self.assertTrue(removed)
        self.assertEqual(kept, [])
        self.assertEqual(ai_marks.split_selection("openai|GPT-5"), ("openai", "GPT-5"))

    def test_normalize_accepts_legacy_string_list(self):
        marks = ai_marks.normalize('["gemini-3-flash", "unknown-model"]')
        self.assertEqual(marks[0]["vendor"], "google")
        self.assertEqual(marks[1]["vendor"], "other")
        self.assertEqual(marks[1]["logo"], "generic.svg")


class AssistantToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "test.sqlite")
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        con.executemany(
            "INSERT INTO users(id,username,password_hash,display_name,role) VALUES(?,?,?,?,?)",
            [(1, "teacher1", "x", "张老师", "teacher"),
             (2, "stu1", "x", "李一", "student"),
             (3, "stu2", "x", "王二", "student"),
             (4, "teacher2", "x", "别的老师", "teacher"),
             (5, "admin1", "x", "管理员", "admin")])
        con.executemany("INSERT INTO courses(id,name,teacher_id) VALUES(?,?,?)",
                        [(10, "线性代数", 1), (11, "别的课", 4)])
        con.executemany("INSERT INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
                        [(10, 1), (11, 4)])
        con.executemany("INSERT INTO enrollments(course_id,student_id) VALUES(?,?)",
                        [(10, 2), (10, 3)])
        con.executemany("INSERT INTO lectures(id,course_id,title,deadline) VALUES(?,?,?,?)",
                        [(20, 10, "第一讲", "2026-11-01"), (21, 10, "第二讲", "2026-11-08")])
        con.executemany(
            "INSERT INTO submissions(id,lecture_id,student_id,file_path,status,report_published)"
            " VALUES(?,?,?,?,?,?)",
            [(30, 20, 2, "a.pdf", "已批改", 1), (31, 20, 3, "b.pdf", "已提交", 0)])
        con.executemany(
            "INSERT INTO questions(submission_id,no,verdict,reviewed) VALUES(?,?,?,?)",
            [(30, "1", "对", 1), (30, "2", "错", 0)])
        con.execute("UPDATE questions SET ai_comment='符号错误，注意转置'"
                    " WHERE submission_id=30 AND no='2'")
        con.execute("UPDATE submissions SET report_md='本题计算失误较多，建议复习行列式性质。'"
                    " WHERE id=30")
        con.execute("UPDATE lectures SET answer_pdf='ans.pdf', answer_pages='2,3',"
                    " scope_selected='[\"k1\",\"k2\"]',"
                    " scope_candidates='[{\"key\":\"k1\",\"no\":\"1\",\"hint\":\"求行列式\"},"
                    "{\"key\":\"k2\",\"no\":\"2\",\"hint\":\"证明可逆\"}]' WHERE id=20")
        con.execute("INSERT INTO exams(id,course_id,title,exam_date,full_score)"
                    " VALUES(40,10,'期中考试','2026-11-05',100)")
        con.executemany(
            "INSERT INTO exam_scores(exam_id,student_id,score,status) VALUES(?,?,?,?)",
            [(40, 2, "85", "recorded"), (40, 3, "", "pending")])
        con.executemany(
            "INSERT INTO prompts(id,teacher_id,kind,name,content,is_default) VALUES(?,?,?,?,?,?)",
            [(50, 1, "grade", "我的批改提示词", "请严格按步骤评分", 0),
             (51, 0, "grade", "系统默认批改", "默认内容", 1),
             (52, 4, "grade", "别人的提示词", "不该看到", 0)])
        con.execute("INSERT INTO lesson_plans(course_id,title,content)"
                    " VALUES(10,'第一讲课案','行列式定义与性质')")
        con.executemany(
            "INSERT INTO system_bank_papers(id,title,subject,year,exam_type,description,"
            "exam_date,full_score,question_count,source_type,storage_key,assets_json,"
            "package_name,package_sha256,content_hash,imported_by)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(60, "2026 静安化学一模", "化学", 2026, "一模", "合成卷 A", "2026-01-10", 100,
              2, "zip", "paper_a", '[{"name":"exam.pdf","kind":"exam_pdf","sha256":"abc"}]',
              "a.zip", "a" * 64, "b" * 64, 1),
             (61, "2026 浦东化学二模", "化学", 2026, "二模", "合成卷 B", "2026-04-10", 100,
              1, "zip", "paper_b", "[]", "b.zip", "c" * 64, "d" * 64, 1)])
        con.executemany(
            "INSERT INTO system_bank_questions(id,paper_id,source_key,ordinal,question_no,"
            "stem,answer,question_json,difficulty,difficulty_source,search_text)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(70, 60, "q1", 1, "1", "配平氧化还原反应。", "2Fe3+ + 2I- = 2Fe2+ + I2",
              json.dumps({"key": "q1", "no": "1", "stem": "配平氧化还原反应。",
                          "answer": "2Fe3+ + 2I- = 2Fe2+ + I2",
                          "solution": "按化合价升降配平。", "tags": ["氧化还原"],
                          "difficulty": 3,
                          "subquestions": [{"key": "q1.1", "no": "(1)", "stem": "标出化合价。",
                                            "answer": "Fe:+3", "tags": ["氧化还原"]}]},
                         ensure_ascii=False),
              3, "package", "配平 氧化还原 化合价"),
             (71, 60, "q2", 2, "2", "判断化学平衡移动方向。", "向右移动",
              json.dumps({"key": "q2", "no": "2", "stem": "判断化学平衡移动方向。",
                          "answer": "向右移动", "tags": ["化学平衡"], "difficulty": 3},
                         ensure_ascii=False),
              3, "package", "化学平衡 移动方向"),
             (72, 61, "q1", 1, "1", "氧化还原反应中电子转移数目。", "2 mol",
              json.dumps({"key": "q1", "no": "1", "stem": "氧化还原反应中电子转移数目。",
                          "answer": "2 mol", "tags": ["氧化还原"], "difficulty": 4},
                         ensure_ascii=False),
              4, "package", "氧化还原 电子转移")])
        con.executemany(
            "INSERT INTO system_bank_question_tags(question_id,part_key,tag,category)"
            " VALUES(?,?,?,?)",
            [(70, "q1", "氧化还原", "化学"), (72, "q1", "氧化还原", "化学")])
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute("INSERT INTO ai_operations(teacher_id,operation_type,submission_id,"
                    "status,started_at) VALUES(1,'grade',31,'running',?)", (now,))
        con.execute("INSERT INTO ai_operations(teacher_id,operation_type,submission_id,"
                    "status,started_at,finished_at) VALUES(1,'grade',30,'success',?,?)",
                    (now, now))
        con.execute("INSERT INTO ai_usage_events(operation_id,attempt,total_tokens,"
                    "estimated_cost,status) VALUES"
                    "((SELECT MAX(id) FROM ai_operations),1,1000,0.12,'success')")
        con.commit()
        con.close()
        self._patch = mock.patch.object(assistant, "DB_PATH", path)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_help_search_uses_current_role_guides_only(self):
        teacher = assistant.ask_help("作业范围保存会自动生成标签吗", role="teacher")
        self.assertTrue(teacher["found"])
        teacher_excerpt = "\n".join(section["excerpt"] for section in teacher["sections"])
        self.assertTrue("不会调用 AI" in teacher_excerpt or
                        "不会自动生成标签" in teacher_excerpt)
        self.assertTrue(all(section["source"] in {
            "docs/teacher-workflows.md", "docs/teacher.md", "docs/knowledge_graph.md"
        } for section in teacher["sections"]))

        report_help = assistant.ask_help("人工复核之后怎么发布报告", role="teacher")
        report_excerpt = "\n".join(section["excerpt"] for section in report_help["sections"])
        self.assertIn("一键发布给学生", report_excerpt)
        self.assertTrue("复核完成只代表内部结果已完成" in report_excerpt or
                        "全部复核只完成内部审核" in report_excerpt)
        self.assertNotIn("完成复核并公开逐题结果", report_excerpt)

        student = assistant.ask_help("老师完成复核后为什么看不到批改", role="student")
        self.assertTrue(student["found"])
        self.assertTrue(all(section["source"] == "docs/student.md"
                            for section in student["sections"]))

        admin = assistant.ask_help("备份恢复", role="admin")
        self.assertTrue(admin["found"])
        self.assertTrue(all(section["source"] == "docs/admin.md"
                            for section in admin["sections"]))

    def test_help_answers_surface_workflow_prerequisites(self):
        manual = assistant.ask_help("手动 AI 批阅前需要什么", role="teacher")
        self.assertTrue(manual["found"])
        manual_text = "\n".join(section["excerpt"] for section in manual["sections"])
        self.assertIn("知识点标签", manual_text)
        self.assertIn("不是手动批阅的前置条件", manual_text)
        self.assertIn("教师版答案", manual_text)

        automatic = assistant.ask_help("自动批阅要满足什么条件", role="teacher")
        self.assertTrue(automatic["found"])
        automatic_text = "\n".join(section["excerpt"] for section in automatic["sections"])
        self.assertIn("已成功生成知识点标签", automatic_text)
        self.assertIn("前 3 次提交", automatic_text)

        report = assistant.ask_help("人工复核后怎么生成并发布报告", role="teacher")
        self.assertTrue(report["found"])
        report_text = "\n".join(section["excerpt"] for section in report["sections"])
        self.assertIn("报告已成功生成", report_text)
        self.assertIn("不会自动公开", report_text)
        self.assertIn("正常模式还需完整可用的 AI 配置", report_text)

        self.assertTrue(manual["answer_guidance"])
        self.assertTrue(any("手动与自动批阅" in rule
                            for rule in manual["answer_guidance"]))
        mcp_result = json.loads(assistant.call_tool(
            "ask_help", {"question": "自动批阅要满足什么条件"}, 1, "teacher"))
        self.assertTrue(mcp_result["found"])
        self.assertTrue(mcp_result["answer_guidance"])

    def test_assistant_rejects_open_chat_but_allows_platform_and_subject_questions(self):
        self.assertTrue(assistant.is_in_scope([
            {"role": "user", "content": "我还有什么作业没交？"}]))
        self.assertTrue(assistant.is_in_scope([
            {"role": "user", "content": "怎么求解二次方程？"}]))
        self.assertFalse(assistant.is_in_scope([
            {"role": "user", "content": "写一首关于月亮的诗"}]))
        with mock.patch.object(assistant.llm, "chat_completion") as chat:
            reply, trace, error = assistant.reply(
                [{"role": "user", "content": "讲个笑话"}], {}, 1)
        self.assertEqual(reply, "")
        self.assertEqual(trace, [])
        self.assertIn("仅回答本平台操作", error)
        chat.assert_not_called()
        history = assistant.scoped_messages([
            {"role": "user", "content": "我的作业批改结果是什么？"},
            {"role": "assistant", "content": "有一道题答错。"},
            {"role": "user", "content": "讲个笑话"},
            {"role": "assistant", "content": "从前……"},
            {"role": "user", "content": "这道错题怎么理解？"},
        ])
        self.assertEqual([message["role"] for message in history],
                         ["user", "assistant", "user"])
        self.assertTrue(all("笑话" not in message["content"] for message in history))

    def test_list_exams_counts_scored_and_missing(self):
        out = assistant.list_exams(1, "线性代数")
        self.assertEqual(out["course"], "线性代数")
        self.assertEqual(len(out["exams"]), 1)
        self.assertEqual(out["exams"][0]["scored"], 1)
        self.assertEqual(out["exams"][0]["missing"], 1)

    def test_exam_scores_statistics_ignore_blank(self):
        out = assistant.exam_scores(1, "线性代数", "期中")
        self.assertEqual(out["scored"], 1)
        self.assertEqual(out["average"], 85.0)
        self.assertEqual(len(out["students"]), 2)

    def test_teacher_assistant_lists_courses_outside_membership(self):
        courses = assistant.list_courses(1)["courses"]
        self.assertEqual({course["id"] for course in courses}, {10, 11})

    def test_course_overview_aggregates_progress(self):
        out = assistant.course_overview(1, "线性代数")
        self.assertEqual(out["enrolled"], 2)
        self.assertEqual(out["lecture_count"], 2)
        self.assertEqual(out["totals"]["submitted"], 2)
        self.assertEqual(out["totals"]["graded"], 1)
        self.assertEqual(out["totals"]["published"], 1)
        self.assertEqual(out["totals"]["pending_review"], 1)
        first = next(h for h in out["lectures"] if h["title"] == "第一讲")
        self.assertEqual(first["missing"], 0)

    def test_pending_work_splits_three_buckets(self):
        out = assistant.pending_work(1, "线性代数")
        self.assertEqual(out["counts"]["not_submitted"], 2)
        self.assertEqual(out["counts"]["not_graded"], 1)
        self.assertEqual(out["counts"]["pending_review"], 1)
        self.assertEqual(out["not_graded"][0]["submission_id"], 31)
        self.assertEqual(out["pending_review"][0]["unreviewed_questions"], 1)

    def test_pending_work_respects_limit(self):
        out = assistant.pending_work(1, "线性代数", limit=1)
        self.assertEqual(len(out["not_submitted"]), 1)
        self.assertEqual(out["counts"]["not_submitted"], 2)

    def test_pending_work_can_query_other_teachers_course(self):
        result = assistant.pending_work(1, "别的课")
        self.assertNotIn("error", result)
        self.assertEqual(result["counts"]["not_submitted"], 0)

    def test_grading_queue_lists_running_job(self):
        out = assistant.grading_queue(1)
        self.assertEqual(out["running"], 1)
        self.assertEqual(out["queued"], 0)
        self.assertEqual(out["active"][0]["student"], "王二")
        self.assertEqual(out["active"][0]["status_label"], "进行中")

    def test_grading_queue_is_scoped_to_teacher(self):
        out = assistant.grading_queue(4)
        self.assertEqual(out["active"], [])

    def test_search_reports_hits_report_and_comments(self):
        out = assistant.search_reports(1, "计算失误")
        self.assertEqual(out["matched"], 1)
        self.assertEqual(out["hits"][0]["field"], "批改报告")
        self.assertIn("计算失误", out["hits"][0]["snippet"])

        out = assistant.search_reports(1, "符号错误")
        self.assertEqual(out["hits"][0]["field"], "题目评语")
        self.assertEqual(out["hits"][0]["question"], "2")

    def test_search_reports_can_query_courses_outside_membership(self):
        self.assertEqual(assistant.search_reports(4, "计算失误")["matched"], 1)

    def test_search_reports_requires_two_characters(self):
        self.assertIn("error", assistant.search_reports(1, "计"))

    def test_ai_usage_aggregates_by_operation(self):
        out = assistant.ai_usage(1, 7)
        self.assertEqual(out["summary"]["operations"], 2)
        self.assertEqual(out["summary"]["requests"], 1)
        self.assertEqual(out["summary"]["total_tokens"], 1000)
        self.assertEqual(out["summary"]["estimated_cost"], 0.12)
        self.assertEqual(out["summary"]["active"], 1)
        self.assertEqual(out["by_type"][0]["operation_type"], "grade")

    def test_ai_usage_excludes_other_teachers(self):
        self.assertEqual(assistant.ai_usage(4, 7)["summary"]["operations"], 0)

    def test_list_prompts_hides_other_teachers(self):
        prompts = {p["id"]: p for p in assistant.list_prompts(1)["prompts"]}
        self.assertEqual(sorted(prompts), [50, 51])
        self.assertTrue(prompts[50]["editable"])
        self.assertFalse(prompts[51]["editable"])

    def test_get_prompt_respects_visibility(self):
        self.assertEqual(assistant.get_prompt(1, 50)["name"], "我的批改提示词")
        self.assertEqual(assistant.get_prompt(1, 51)["name"], "系统默认批改")
        self.assertIn("error", assistant.get_prompt(1, 52))

    def test_lesson_plan_reads_content(self):
        out = assistant.lesson_plan(1, "线性代数")
        self.assertEqual(out["plan_count"], 1)
        self.assertIn("行列式", out["plans"][0]["content"])

    def test_lecture_scope_parses_range_and_questions(self):
        out = assistant.lecture_scope(1, "线性代数", "第一讲")
        self.assertEqual(out["answer_pages"], [2, 3])
        self.assertEqual(out["scope_question_count"], 2)
        self.assertEqual(out["scope_questions"][0]["no"], "1")
        self.assertTrue(out["ready_for_grading"])

    def test_lecture_scope_can_query_other_teachers_course(self):
        result = assistant.lecture_scope(4, "线性代数", "第一讲")
        self.assertNotIn("error", result)
        self.assertTrue(result["ready_for_grading"])

    def test_student_tools_only_see_own_data(self):
        self.assertEqual([c["id"] for c in assistant.my_courses(2)["courses"]], [10])
        self.assertEqual(assistant.my_courses(3)["courses"][0]["not_submitted"], 1)

    def test_student_pending_and_lectures(self):
        pending = assistant.my_pending(2)
        self.assertEqual(pending["count"], 1)
        self.assertEqual(pending["pending"][0]["title"], "第二讲")
        lectures = {x["title"]: x for x in assistant.my_lectures(2)["lectures"]}
        self.assertEqual(lectures["第一讲"]["my_status"], "已批改")
        self.assertEqual(lectures["第一讲"]["accuracy"], "50%")
        self.assertEqual(lectures["第二讲"]["my_status"], "未提交")

    def test_student_report_hidden_until_published(self):
        shown = assistant.my_report(2, "线性代数", "第一讲")
        self.assertTrue(shown["published"])
        self.assertEqual(shown["questions"][0]["verdict"], "对")
        hidden = assistant.my_report(3, "线性代数", "第一讲")
        self.assertFalse(hidden["published"])
        self.assertNotIn("questions", hidden)

    def test_student_exam_scores(self):
        rows = {x["title"]: x for x in assistant.my_exam_scores(2)["exams"]}
        self.assertEqual(rows["期中考试"]["score"], "85")
        self.assertEqual(assistant.my_exam_scores(3)["exams"][0]["score"], "待录入")

    def test_exam_absence_is_separate_from_pending_and_zero_score(self):
        with sqlite3.connect(assistant.DB_PATH) as con:
            con.execute("UPDATE exam_scores SET status='absent' WHERE exam_id=40 AND student_id=3")
            con.execute("UPDATE exam_scores SET score='0' WHERE exam_id=40 AND student_id=2")
        overview = assistant.list_exams(1, "线性代数")["exams"][0]
        self.assertEqual(overview["scored"], 1)
        self.assertEqual(overview["absent"], 1)
        self.assertEqual(overview["pending"], 0)
        scores = assistant.exam_scores(1, "线性代数", "期中")
        self.assertEqual(scores["scored"], 1)
        self.assertEqual(scores["average"], 0.0)
        by_student = {row["student"]: row for row in scores["students"]}
        self.assertEqual(by_student["李一"]["status"], "已录入")
        self.assertEqual(by_student["王二"]["status"], "缺考")
        mine = assistant.my_exam_scores(3)["exams"][0]
        self.assertEqual(mine["status"], "缺考")
        self.assertEqual(mine["score"], "—")

    def test_comment_only_exam_entry_is_recorded_but_not_counted_as_scored(self):
        with sqlite3.connect(assistant.DB_PATH) as con:
            con.execute("UPDATE exam_scores SET status='recorded',comment='说明' "
                         "WHERE exam_id=40 AND student_id=3")
        overview = assistant.list_exams(1, "线性代数")["exams"][0]
        self.assertEqual(overview["recorded"], 2)
        self.assertEqual(overview["scored"], 1)
        self.assertEqual(overview["pending"], 0)
        score_data = assistant.exam_scores(1, "线性代数", "期中")
        self.assertEqual(score_data["recorded"], 2)
        self.assertEqual(score_data["scored"], 1)
        student_row = assistant.my_exam_scores(3)["exams"][0]
        self.assertEqual(student_row["status"], "已录入评语")
        self.assertEqual(student_row["score"], "已录入评语（暂无分数）")

    def test_student_cannot_read_other_course(self):
        self.assertIn("error", assistant.my_lectures(2, "别的课"))
        self.assertIn("error", assistant.my_report(2, "别的课"))
        self.assertIn("error", assistant.my_wrong_questions(2, "别的课"))

    def test_student_wrong_questions_cover_homework_exam_and_notebooks(self):
        with sqlite3.connect(assistant.DB_PATH) as con:
            con.execute("INSERT INTO question_tags(lecture_id,question_key,question_no,tag)"
                        " VALUES(20,'k2','2','行列式')")
            con.execute(
                "INSERT INTO exam_publications(id,exam_id,teacher_id,md_content,html_content,"
                "content_hash,visibility,include_answers,include_solutions,questions_json)"
                " VALUES(80,40,1,'# 期中','<h1>期中</h1>','hash','students',1,1,?)",
                (json.dumps([{"key": "q1", "no": "1", "stem": "求三阶行列式的值",
                              "tags": ["行列式"]}], ensure_ascii=False),))
            con.executemany(
                "INSERT INTO exam_tag_results(exam_id,student_id,course_id,question_no,"
                "question_key,tag,verdict) VALUES(?,?,?,?,?,?,?)",
                [(40, 2, 10, "1", "q1", "行列式", "错"),
                 (40, 2, 10, "1", "q1", "矩阵", "半对")])
            con.execute(
                "INSERT INTO student_exam_question_reviews(student_id,exam_id,publication_id,"
                "source_key,status) VALUES(2,40,80,'q1','reviewed')")
            con.execute(
                "INSERT INTO student_bank_question_reviews(student_id,question_id,status,"
                "selected_parts) VALUES(2,70,'open',?)", (json.dumps(["q1.1"]),))

        out = assistant.my_wrong_questions(2)
        summary = out["summary"]
        self.assertEqual((summary["total"], summary["homework"], summary["exam"],
                          summary["notebook"]), (3, 1, 1, 1))
        self.assertEqual((summary["wrong"], summary["partial"], summary["unreviewed"]),
                         (2, 0, 2))

        by_source = {}
        for item in out["questions"]:
            by_source.setdefault(item["source"], []).append(item)
        self.assertTrue(by_source["homework"][0]["url"].startswith(
            f"/student/lecture/{assistant._signed_id(20)}#question-"))
        exam = by_source["exam"][0]
        # 考试小分与校内错题本收录指向同一题：合并为一条，标签取并集
        self.assertEqual(exam["url"], f"/student/bank/school/papers/"
                                      f"{assistant._signed_id(80)}/question?key=q1")
        self.assertEqual(exam["sources"], ["考试批改", "错题本收录"])
        self.assertEqual(sorted(exam["tags"]), ["矩阵", "行列式"])
        self.assertTrue(exam["reviewed"])
        notebook = by_source["notebook_bank"][0]
        self.assertEqual(notebook["url"],
                         f"/student/bank/questions/{assistant._signed_id(70)}?review=1")
        self.assertEqual(notebook["tags"], ["氧化还原"])

        clusters = {item["tag"]: item for item in out["clusters"]}
        self.assertEqual(clusters["行列式"]["count"], 2)
        self.assertEqual(clusters["行列式"]["sources"], {"作业批改": 1, "考试批改": 1})
        self.assertTrue(out["analysis"])

        only_notebook = assistant.my_wrong_questions(2, source="notebook")
        self.assertEqual(only_notebook["summary"]["total"], 2)
        self.assertEqual({item["source"] for item in only_notebook["questions"]},
                         {"notebook_bank", "notebook_school"})

    def test_reply_appends_missing_question_links(self):
        trace = [{"tool": "my_wrong_questions", "result": json.dumps({
            "questions": [
                {"material": "杨浦化学一模", "no": "3",
                 "url": "/student/bank/questions/abc"},
                {"material": "杨浦化学一模", "no": "4",
                 "url": "/student/bank/questions/def"},
                {"material": "杨浦化学一模", "no": "4",
                 "url": "/student/bank/questions/def"},
            ]}, ensure_ascii=False)}]
        text = assistant._link_appendix(
            "错题 2 道。\n- [第三题](/student/bank/questions/abc)", trace)
        self.assertEqual(text.count("/student/bank/questions/abc"), 1)
        self.assertIn("[杨浦化学一模 4题](/student/bank/questions/def)", text)
        self.assertEqual(text.count("/student/bank/questions/def"), 1)

        untouched = assistant._link_appendix("没有工具结果", [{"tool": "my_report"}])
        self.assertEqual(untouched, "没有工具结果")

    def test_role_tools_are_scoped(self):
        student_names = {t["name"] for t in assistant.tools_for_role("student")}
        self.assertIn("my_report", student_names)
        self.assertNotIn("list_courses", student_names)
        self.assertNotIn("get_bank_question", student_names)
        admin_names = {t["name"] for t in assistant.tools_for_role("admin")}
        self.assertIn("admin_overview", admin_names)
        self.assertIn("get_bank_question", admin_names)
        self.assertNotIn("student_report", admin_names)
        self.assertIn("get_bank_question",
                      {t["name"] for t in assistant.tools_for_role("teacher")})

    def test_bank_tools_read_papers_questions_and_search(self):
        overview = assistant.bank_overview()
        self.assertEqual(overview["stats"], {"papers": 2, "subjects": 1, "questions": 3})
        self.assertEqual(overview["tree"][0]["name"], "化学")

        listed = assistant.list_bank_papers(subject="化学", year=2026)
        self.assertEqual(listed["total"], 2)
        self.assertEqual(listed["rows"][0]["title"], "2026 浦东化学二模")

        paper = assistant.get_bank_paper("静安", per_page=1)
        self.assertEqual(paper["id"], 60)
        self.assertEqual(paper["questions_total"], 2)
        self.assertEqual(paper["questions"][0]["index_code"], "SBQ-000070")
        self.assertEqual(paper["questions"][0]["part_count"], 2)
        self.assertTrue(paper["questions"][0]["has_solution"])
        self.assertEqual(paper["assets"][0]["name"], "exam.pdf")

        question = assistant.get_bank_question("SBQ-000070")
        self.assertEqual(question["paper"]["id"], 60)
        self.assertEqual(question["data"]["subquestions"][0]["answer"], "Fe:+3")
        self.assertEqual(question["tag_details"],
                         [{"part_key": "q1", "tag": "氧化还原", "category": "化学"}])
        self.assertEqual([item["id"] for item in question["related"]], [72])
        self.assertTrue(question["related"][0]["reasons"])

        found = assistant.search_bank_questions(tags="氧化还原")
        self.assertEqual(found["total"], 2)
        precise = assistant.search_bank_questions(
            keyword="配平", difficulty_min=3, difficulty_max=3)
        self.assertEqual([row["id"] for row in precise["rows"]], [70])

        text = assistant.call_tool("bank_overview", {}, 5, "admin")
        self.assertEqual(json.loads(text)["stats"]["papers"], 2)

    def test_bank_answer_review_records_and_applies_fix(self):
        first = assistant.review_bank_answer(
            "SBQ-000070", part_key="q1.1", verdict="wrong", answer="Fe:+2",
            note="价态判断错误", model="gemini-3-flash", reviewer_id=1)
        self.assertFalse(first["applied"])
        self.assertEqual(first["previous_answer"], "Fe:+3")
        self.assertEqual(first["ai_marks"][0]["vendor"], "google")
        self.assertEqual(first["ai_marks"][0]["source"], "review")

        applied = assistant.review_bank_answer(
            "70", part_key="q1.1", verdict="wrong", answer="Fe:+2",
            model="gemini-3-flash", apply=True, reviewer_id=1)
        self.assertTrue(applied["applied"])
        question = assistant.get_bank_question("SBQ-000070")
        self.assertEqual(question["data"]["subquestions"][0]["answer"], "Fe:+2")
        self.assertEqual(question["answers"][1]["part_key"], "q1.1")
        self.assertEqual(len(question["answer_reviews"]), 2)
        # 同一模型重复核对只保留一个标记；题目与整卷同时打标。
        self.assertEqual([mark["model"] for mark in question["ai_marks"]], ["gemini-3-flash"])
        paper = assistant.get_bank_paper("静安")
        self.assertEqual(len(paper["ai_marks"]), 1)
        self.assertEqual(paper["ai_marks"][0]["vendor"], "google")
        self.assertEqual(paper["questions"][0]["ai_marks"][0]["model"], "gemini-3-flash")

        listed = assistant.list_bank_answer_reviews(paper="静安")
        self.assertEqual(listed["total"], 2)
        self.assertEqual(listed["rows"][0]["reviewer"], "teacher1")
        self.assertEqual(len(assistant.list_bank_answer_reviews(verdict="correct")["rows"]), 0)

        missing = assistant.review_bank_answer(
            "71", verdict="missing", answer="向左移动", apply=True, reviewer_id=1)
        self.assertTrue(missing["applied"])
        self.assertEqual(assistant.get_bank_question(71)["answer"], "向左移动")

    def test_bank_answer_review_rejects_bad_input_and_students(self):
        bad_part = json.loads(assistant.call_tool(
            "review_bank_answer", {"question": 70, "part_key": "q9", "verdict": "wrong"}, 1))
        self.assertIn("error", bad_part)
        bad_verdict = json.loads(assistant.call_tool(
            "review_bank_answer", {"question": 70, "verdict": "maybe"}, 1))
        self.assertIn("error", bad_verdict)
        no_answer = json.loads(assistant.call_tool(
            "review_bank_answer", {"question": 70, "verdict": "wrong", "apply": True}, 1))
        self.assertIn("error", no_answer)
        denied = json.loads(assistant.call_tool(
            "review_bank_answer", {"question": 70, "verdict": "correct"}, 2, "student"))
        self.assertIn("error", denied)

    def test_bank_tool_errors_are_reported_without_raising(self):
        missing = json.loads(assistant.call_tool(
            "get_bank_paper", {"paper": 9999}, 1, "teacher"))
        self.assertIn("error", missing)
        bad_id = json.loads(assistant.call_tool(
            "get_bank_question", {"question": "not-an-id"}, 1, "teacher"))
        self.assertIn("error", bad_id)
        denied = json.loads(assistant.call_tool("bank_overview", {}, 2, "student"))
        self.assertIn("error", denied)

    def test_admin_tools(self):
        overview = assistant.admin_overview()
        self.assertEqual(overview["counts"]["courses"], 2)
        self.assertEqual(overview["counts"]["users"], 5)
        self.assertEqual(len(assistant.admin_list_users(role="teacher")["users"]), 2)
        courses = {c["name"]: c for c in assistant.admin_list_courses()["courses"]}
        self.assertEqual(courses["线性代数"]["students"], 2)
        self.assertEqual(assistant.admin_ai_usage(7)["summary"]["operations"], 2)

    def test_call_tool_routes_by_role(self):
        out = json.loads(assistant.call_tool("my_pending", {}, 2, "student"))
        self.assertEqual(out["count"], 1)
        # 学生不能调用老师/管理员工具
        self.assertIn("error", json.loads(assistant.call_tool("admin_overview", {}, 2, "student")))
        self.assertIn("error", json.loads(assistant.call_tool("list_courses", {}, 2, "student")))

    def test_call_tool_returns_json(self):
        text = assistant.call_tool("pending_work", {"course": "线性代数"}, 1)
        self.assertEqual(json.loads(text)["counts"]["not_graded"], 1)


class AssistantReplyTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "api_url": "https://tokenhub.tencentmaas.com/v1",
            "api_key": "test-key",
            "model": "deepseek-v4.1-flash",
        }
        self.messages = [{"role": "user", "content": "怎么查看平台成绩？"}]

    def test_deepseek_disables_thinking_for_all_roles(self):
        original_cfg = dict(self.cfg)
        for role in ("teacher", "student", "admin"):
            with self.subTest(role=role), mock.patch.object(
                    assistant.llm, "chat_completion",
                    return_value=({"content": "请打开成绩页面。"}, "stop", "")) as chat:
                result = assistant.reply(self.messages, self.cfg, 1, role=role)
                self.assertEqual(result, ("请打开成绩页面。", [], ""))
                payload = chat.call_args.args[2]
                self.assertEqual(payload["thinking"], {"type": "disabled"})
                self.assertEqual(payload["messages"][0]["content"],
                                 assistant.SYSTEM_PROMPTS[role])
                self.assertEqual(payload["tools"], assistant._openai_tools(role))
                self.assertEqual(payload["max_tokens"], 1200)
                self.assertEqual(payload["tool_choice"], "auto")
                self.assertNotIn("reasoning_effort", payload)
                self.assertEqual(chat.call_args.kwargs["stage"], "assistant.round.1")
                self.assertEqual(chat.call_args.kwargs["retries"], 1)
                self.assertEqual(chat.call_args.kwargs["timeout"], 90)
                self.assertFalse(chat.call_args.kwargs["log_events"])
        self.assertEqual(self.cfg, original_cfg)

    def test_thinking_stays_disabled_after_tool_calls(self):
        tool_call = {"id": "call-help", "type": "function", "function": {
            "name": "ask_help", "arguments": '{"question":"怎么查看成绩"}'}}
        with mock.patch.object(assistant.llm, "chat_completion", side_effect=[
                ({"content": "", "tool_calls": [tool_call]}, "tool_calls", ""),
                ({"content": "请打开成绩页面。"}, "stop", ""),
        ]) as chat, mock.patch.object(
                assistant, "call_tool", return_value='{"found":true}') as tool:
            reply, trace, error = assistant.reply(self.messages, self.cfg, 1)
        self.assertEqual(reply, "请打开成绩页面。")
        self.assertEqual(error, "")
        self.assertEqual(len(trace), 1)
        tool.assert_called_once_with("ask_help", {"question": "怎么查看成绩"},
                                     1, "teacher")
        self.assertEqual(chat.call_count, 2)
        for round_no, call in enumerate(chat.call_args_list, 1):
            self.assertEqual(call.args[2]["thinking"], {"type": "disabled"})
            self.assertEqual(call.kwargs["stage"], f"assistant.round.{round_no}")
        self.assertEqual(chat.call_args.args[2]["messages"][-1], {
            "role": "tool", "tool_call_id": "call-help", "content": '{"found":true}'})

    def test_disabled_thinking_is_sent_to_provider(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.headers = {}
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "正常"}, "finish_reason": "stop"}],
        }).encode()
        with mock.patch.object(assistant.llm.urllib.request, "urlopen",
                               return_value=response) as urlopen:
            result = assistant.reply(self.messages, self.cfg, 1)
        self.assertEqual(result, ("正常", [], ""))
        urlopen.assert_called_once()
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, self.cfg["api_url"] + "/chat/completions")
        self.assertEqual(json.loads(request.data)["thinking"], {"type": "disabled"})
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 90)

    def test_provider_error_does_not_fall_back_to_slow_thinking(self):
        with mock.patch.object(assistant.llm.urllib.request, "urlopen", side_effect=
                               assistant.llm.urllib.error.URLError("connection down")) as urlopen:
            reply, trace, error = assistant.reply(self.messages, self.cfg, 1)
        self.assertEqual(reply, "")
        self.assertEqual(trace, [])
        self.assertIn("connection down", error)
        urlopen.assert_called_once()
        self.assertEqual(json.loads(urlopen.call_args.args[0].data)["thinking"],
                         {"type": "disabled"})

    def test_tokenhub_deepseek_versions_and_sites_disable_thinking(self):
        cases = (
            ("https://tokenhub.tencentmaas.com/v1", "deepseek-v4.1-flash-1017"),
            ("https://tokenhub-intl.tencentmaas.com/v1", "deepseek/deepseek-flash"),
            ("https://tokenhub.tencentmaas.cn/v1", "deepseek-v4-pro-0813"),
            ("https://tokenhub-intl.tencentmaas.cn/v1", "deepseek/deepseek-v4-flash"),
        )
        for api_url, model in cases:
            with self.subTest(api_url=api_url, model=model), mock.patch.object(
                    assistant.llm, "chat_completion",
                    return_value=({"content": "正常"}, "stop", "")) as chat:
                cfg = dict(self.cfg, api_url=api_url, model=model)
                assistant.reply(self.messages, cfg, 1)
                self.assertEqual(chat.call_args.args[2]["thinking"], {"type": "disabled"})

    def test_other_models_and_providers_keep_existing_parameters(self):
        cases = (
            (self.cfg["api_url"], "glm-5.3-flash"),
            (self.cfg["api_url"], "minimax-m3.1-flash"),
            ("https://api.openai.com/v1", "gpt-4o"),
            ("https://dashscope.aliyuncs.com/compatible-mode/v1", "deepseek-v4.1-flash"),
            ("http://localhost:11434/v1", "deepseek-v4.1-flash"),
            ("https://tokenhub.tencentmaas.com.example/v1", "deepseek-v4.1-flash"),
        )
        for api_url, model in cases:
            with self.subTest(api_url=api_url, model=model), mock.patch.object(
                    assistant.llm, "chat_completion",
                    return_value=({"content": "正常"}, "stop", "")) as chat:
                cfg = dict(self.cfg, api_url=api_url, model=model)
                assistant.reply(self.messages, cfg, 1)
                self.assertEqual(set(chat.call_args.args[2]), {
                    "model", "messages", "max_tokens", "tools", "tool_choice"})

    def test_non_assistant_chat_keeps_provider_thinking_defaults(self):
        for stage in ("grading", "report", "kg_build"):
            with self.subTest(stage=stage), mock.patch.object(
                    assistant.llm, "chat_completion",
                    return_value=({"content": "{}"}, "stop", "")) as chat:
                assistant.llm.chat(
                    self.cfg["api_url"], self.cfg["api_key"], self.cfg["model"],
                    [{"type": "text", "text": "测试任务"}], stage=stage)
                self.assertEqual(set(chat.call_args.args[2]), {
                    "model", "messages", "max_tokens"})


class ExamDraftToolsTest(unittest.TestCase):
    """MCP 读取考试包草稿整卷并写回补全内容。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "draft.sqlite")
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        for ddl in ("scope_candidates TEXT DEFAULT ''", "parse_status TEXT DEFAULT ''",
                    "parse_error TEXT DEFAULT ''", "exam_pdf TEXT DEFAULT ''",
                    "answer_pdf TEXT DEFAULT ''"):
            con.execute(f"ALTER TABLE exams ADD COLUMN {ddl}")
        con.executemany(
            "INSERT INTO users(id,username,password_hash,display_name,role) VALUES(?,?,?,?,?)",
            [(1, "teacher1", "x", "张老师", "teacher"),
             (4, "teacher2", "x", "别的老师", "teacher")])
        con.executemany(
            "INSERT INTO courses(id,name,teacher_id,workspace_owner_id) VALUES(?,?,?,?)",
            [(10, "力学", 1, 0),
             (12, "考试包工作台 · 物理", 1, 1),
             (13, "考试包工作台 · 物理", 4, 4)])
        con.executemany("INSERT INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
                        [(10, 1), (12, 1), (13, 4)])
        self.questions = [{
            "key": "q0", "no": "1", "stem": "一辆汽车做匀速直线运动。",
            "answer": "", "analysis_status": "waiting",
            "subquestions": [
                {"key": "q0.1", "no": "(1)", "stem": "求汽车速度。", "answer": ""},
                {"key": "q0.2", "no": "(2)", "stem": "求 10 秒内路程。", "answer": ""},
            ],
        }]
        scope = json.dumps(self.questions, ensure_ascii=False)
        con.execute("INSERT INTO exams(id,course_id,title,scope_candidates,parse_status)"
                    " VALUES(40,10,'期末考试','[]','')")
        con.execute("INSERT INTO exams(id,course_id,title,scope_candidates,parse_status)"
                    " VALUES(41,12,'九年级物理月考',?,'done')", (scope,))
        con.execute("INSERT INTO exams(id,course_id,title,scope_candidates,parse_status)"
                    " VALUES(42,13,'别人的物理月考',?,'done')", (scope,))
        con.commit()
        con.close()
        self.path = path
        self._patch = mock.patch.object(assistant, "DB_PATH", path)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def stored_scope(self, exam_id):
        con = sqlite3.connect(self.path)
        try:
            row = con.execute("SELECT scope_candidates, ai_marks FROM exams WHERE id=?",
                              (exam_id,)).fetchone()
        finally:
            con.close()
        return json.loads(row[0]), json.loads(row[1] or "[]")

    def test_list_only_returns_own_workspace_drafts(self):
        out = assistant.list_exam_drafts(1)
        self.assertEqual([draft["id"] for draft in out["drafts"]], [41])
        self.assertEqual(out["drafts"][0]["subject"], "物理")
        self.assertEqual(out["drafts"][0]["question_count"], 2)
        self.assertEqual([course["id"] for course in assistant.list_courses(1)["courses"]],
                         [10])

    def test_get_exam_draft_returns_whole_paper(self):
        out = assistant.get_exam_draft(1, "41")
        self.assertEqual(out["title"], "九年级物理月考")
        self.assertEqual(len(out["questions"][0]["subquestions"]), 2)
        self.assertEqual(out["questions"][0]["subquestions"][1]["key"], "q0.2")

    def test_update_writes_back_enrichment_and_model_marks(self):
        out = json.loads(assistant.call_tool("update_exam_draft", {
            "draft": "41",
            "updates": [{
                "key": "q0.1", "answer": "20 m/s", "solution": "v=s/t",
                "difficulty": 3, "tags": ["运动学", "速度"],
            }],
            "ai_marks": [{"vendor": "openai", "model": "GPT-5"}],
        }, 1, surface="mcp"))
        self.assertNotIn("error", out)
        self.assertEqual(out["updated_question_count"], 1)
        scope, marks = self.stored_scope(41)
        child = scope[0]["subquestions"][0]
        self.assertEqual(child["answer"], "20 m/s")
        self.assertEqual(child["tags"], ["运动学", "速度"])
        self.assertEqual(child["difficulty"], 3)
        self.assertEqual(child["analysis_status"], "done")
        self.assertTrue(child["ai_generated"])
        self.assertTrue(child["analysis_input_signature"])
        self.assertEqual(scope[0]["subquestions"][1]["answer"], "")
        self.assertEqual(marks[0]["model"], "GPT-5")
        self.assertEqual(marks[0]["source"], "generate")

    def test_unknown_key_is_rejected_atomically(self):
        before, _ = self.stored_scope(41)
        out = json.loads(assistant.call_tool("update_exam_draft", {
            "draft": "41",
            "updates": [{"key": "q0.1", "answer": "20 m/s"},
                        {"key": "missing", "answer": "x"}],
        }, 1, surface="mcp"))
        self.assertIn("未找到题目 key", out["error"])
        after, _ = self.stored_scope(41)
        self.assertEqual(after, before)

    def test_other_teacher_cannot_access_draft(self):
        with self.assertRaises(LookupError):
            assistant.get_exam_draft(1, "42")
        out = json.loads(assistant.call_tool("get_exam_draft", {"draft": "42"}, 1,
                                             surface="mcp"))
        self.assertIn("未找到考试包草稿", out["error"])

    def test_new_tools_are_mcp_only(self):
        chat_names = {tool["name"] for tool in assistant.tools_for_role("teacher")}
        mcp_names = {tool["name"] for tool in
                     assistant.tools_for_role("teacher", surface="mcp")}
        names = {"list_exam_drafts", "get_exam_draft", "update_exam_draft"}
        self.assertFalse(names & chat_names)
        self.assertTrue(names <= mcp_names)
        denied = json.loads(assistant.call_tool("get_exam_draft", {"draft": "41"}, 1))
        self.assertIn("仅在 MCP 外部服务中可用", denied["error"])


if __name__ == "__main__":
    unittest.main()
