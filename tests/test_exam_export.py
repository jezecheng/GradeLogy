"""Tests for exam export to Markdown and HTML."""
import json
import tempfile
import unittest
from pathlib import Path

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

from utilities import exam_export


class ExamExportTest(unittest.TestCase):
    def setUp(self):
        self.exam = {
            "id": 1,
            "title": "2024年期中考试",
            "exam_date": "2024-10-15",
            "full_score": 100,
        }
        self.questions = [
            {
                "key": "q0",
                "no": "1",
                "source_no": "1",
                "stem": "一个质量为2kg的物体，受到水平向右的力F=10N，求加速度。",
                "answer": "5m/s²",
                "stem_confidence": 95,
                "answer_confidence": 96,
                "difficulty": 2,
                "tags": ["牛顿第二定律", "力的分析"],
                "method_tags": ["公式应用"],
                "method": "直接应用 F=ma 求解",
                "solution": "1. 根据牛顿第二定律 F=ma\n2. 代入 a=F/m=10/2=5m/s²",
                "scoring_points": [
                    {"point": "正确写出公式", "score": 2, "keywords": ["F=ma"]},
                    {"point": "正确计算结果", "score": 3, "keywords": ["5m/s²", "5"]}
                ],
                "grading_rules": {
                    "partial_credit": "公式正确但计算错误扣2分",
                    "common_errors": ["单位写错扣1分"],
                    "equivalent_answers": ["5m/s²", "5米每秒的平方"]
                }
            },
            {
                "key": "q1",
                "no": "2",
                "source_no": "2",
                "stem": "如图所示的电路中，求通过R的电流。",
                "stem_image": "course_1/exams/exam_1/stem_q1.png",
                "subquestions": [
                    {
                        "key": "q1.1",
                        "no": "(1)",
                        "source_no": "(1)",
                        "stem": "写出欧姆定律公式",
                        "answer": "I=U/R",
                        "difficulty": 1,
                        "tags": ["欧姆定律"],
                        "method_tags": ["公式记忆"],
                        "solution": "欧姆定律公式：I=U/R",
                    },
                    {
                        "key": "q1.2",
                        "no": "(2)",
                        "source_no": "(2)",
                        "stem": "计算电流值（U=4V, R=2Ω）",
                        "answer": "2A",
                        "answer_image": "course_1/exams/exam_1/ans_q1_2.png",
                        "difficulty": 3,
                        "tags": ["欧姆定律", "串联电路"],
                        "method_tags": ["代入计算"],
                        "solution": "1. 根据 I=U/R\n2. I=4/2=2A",
                    }
                ]
            }
        ]

    def test_question_completeness_check(self):
        """Test checking if a question has all required fields."""
        complete_q = self.questions[0]
        is_complete, missing, warnings = exam_export.question_completeness(complete_q)
        self.assertTrue(is_complete)
        self.assertEqual(missing, [])
        
        incomplete_q = {"key": "q", "stem": "题干", "answer": ""}
        is_complete, missing, warnings = exam_export.question_completeness(incomplete_q)
        self.assertFalse(is_complete)
        self.assertIn("答案", missing)

    def test_exam_completeness_counts_subquestions(self):
        """Test that exam completeness counts subquestions correctly."""
        is_complete, complete_count, total_count, missing = exam_export.exam_completeness(self.questions)
        # q0 + q1.1 + q1.2 = 3 items
        self.assertEqual(total_count, 3)
        self.assertEqual(complete_count, 3)
        self.assertTrue(is_complete)

    def test_generate_markdown_includes_title_and_date(self):
        """Test that generated Markdown includes exam title and date."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions)
        self.assertIn("2024年期中考试", md)
        self.assertIn("2024-10-15", md)
        self.assertIn("满分：100分", md)
        self.assertIn("生成日期", md)

    def test_generate_markdown_includes_questions_and_answers(self):
        """Test that generated Markdown includes question stems and answers."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions)
        self.assertIn("一个质量为2kg的物体", md)
        self.assertIn("5m/s²", md)
        self.assertIn("牛顿第二定律", md)
        self.assertIn("答案", md)  # Default subject uses "答案"

    def test_generate_markdown_without_answers(self):
        """Test generating Markdown without answer section."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions, include_answers=False)
        self.assertIn("一个质量为2kg的物体", md)
        self.assertNotIn("解答", md)
        self.assertNotIn("1. 根据牛顿第二定律", md)

    def test_generate_markdown_includes_images(self):
        """Test that images are included as Markdown links."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions, base_url="http://localhost:5000")
        self.assertIn("![附图](http://localhost:5000/files/course_1/exams/exam_1/stem_q1.png)", md)

    def test_generate_markdown_with_scoring_info(self):
        """Test including scoring information in Markdown."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions, include_scoring=True)
        self.assertIn("评分标准", md)
        self.assertIn("正确写出公式", md)
        self.assertIn("常见错误", md)

    def test_generate_html_produces_valid_structure(self):
        """Test that generated HTML has proper structure."""
        html = exam_export.generate_exam_html(self.exam, self.questions)
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("<html", html)
        self.assertIn("</html>", html)
        self.assertIn("2024年期中考试", html)
        self.assertIn("5m/s²", html)

    def test_subject_specific_formatting(self):
        """Test that different subjects use appropriate labels."""
        # Physics
        fmt = exam_export.get_subject_format("物理")
        self.assertEqual(fmt["answer_label"], "解答")
        
        # Math
        fmt = exam_export.get_subject_format("数学")
        self.assertEqual(fmt["answer_label"], "解")
        
        # Chinese
        fmt = exam_export.get_subject_format("语文")
        self.assertEqual(fmt["answer_label"], "参考答案")
        
        # Cross-disciplinary
        fmt = exam_export.get_subject_format("跨学科")
        self.assertEqual(fmt["answer_label"], "参考答案")
        self.assertEqual(fmt["solution_label"], "分析过程")

        # Unknown subject falls back to default
        fmt = exam_export.get_subject_format("未知学科")
        self.assertEqual(fmt["answer_label"], "答案")

    def test_difficulty_labels_are_formatted(self):
        """Test that difficulty is displayed with stars."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions)
        self.assertIn("★★☆☆☆", md)  # difficulty 2

    def test_subquestions_are_indented(self):
        """Test that subquestions are properly formatted."""
        md = exam_export.generate_exam_markdown(self.exam, self.questions)
        self.assertIn("(1)", md)
        self.assertIn("(2)", md)
        self.assertIn("欧姆定律", md)


if __name__ == "__main__":
    unittest.main()
