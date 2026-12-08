"""班级评价报告：第六章错题聚类渲染回归。"""
import unittest

from utilities.exam_report import build_report, render_report_markdown


def _report_inputs():
    candidates = [
        {"key": "q0.1", "stem": "题1", "analysis": {"tags": ["t1"], "method_tags": ["m1"], "difficulty": 3, "solution": "解析1"}},
        {"key": "q0.2", "stem": "题2", "analysis": {"tags": ["t2"], "method_tags": ["m2"], "difficulty": 3, "solution": "解析2"}},
    ]
    columns = [
        {"num": 1, "key": "q0.1", "no": "1", "full_score": 10,
         "class_stats": {"attempted": 6, "full_correct": 3, "partial": 0, "wrong": 3, "mean": 5.0, "std_dev": 5.0}},
        {"num": 2, "key": "q0.2", "no": "2", "full_score": 10,
         "class_stats": {"attempted": 6, "full_correct": 3, "partial": 0, "wrong": 3, "mean": 5.0, "std_dev": 5.0}},
    ]
    rows = []
    for i in range(1, 7):
        bad = i <= 3
        cells = {"1": {"score": 0.0 if bad else 10.0}, "2": {"score": 0.0 if bad else 10.0}}
        rows.append({"student_id": i, "display_name": f"学生{i}", "student_no": f"4123{i:04d}",
                     "total": 0.0 if bad else 20.0, "status": "recorded", "cells": cells})
    matrix = {"columns": columns, "rows": rows,
              "summary": {"students": 6, "columns": 2, "present_students": 6, "total_mean": 10.0,
                          "total_median": 10.0, "total_std": 10.0}}
    return {"title": "化学卷", "subject": "化学", "full_score": 100}, candidates, matrix


class ExamReportClusterTest(unittest.TestCase):
    def test_cluster_section_renders_latex(self):
        exam, candidates, matrix = _report_inputs()
        report = build_report(exam, candidates, matrix, exam_full_score=20)
        self.assertTrue(report["clusters"]["ok"])
        self.assertTrue(report["clusters"]["tag_pairs"])

        md = render_report_markdown(report)

        self.assertIn("六、错题关联性与学生群体", md)
        self.assertIn("J(A, B)", md)
        self.assertIn("\\text{学生}", md)


if __name__ == "__main__":
    unittest.main()
