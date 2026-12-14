"""Golden and safety tests for deterministic student paper TeX generation."""

import copy
import re

from utilities.student_paper_tex import render_paper_project


def question(kind, order, *, source_id, parts, **overrides):
    item = {
        "source_type": "bank",
        "source_id": source_id,
        "source_revision": "rev-1",
        "subject": "英语",
        "title": "来源标题",
        "context": "阅读材料",
        "question_no": str(order),
        "question_type": kind,
        "original_order": order,
        "parent_stem": f"父题 {source_id}",
        "parts": parts,
    }
    item.update(overrides)
    return item


def part(key, source_no, stem, *, answer="", solution="", options=None, asset_paths=None):
    return {
        "part_key": key,
        "source_no": source_no,
        "question_type": "grammar",
        "stem": stem,
        "options": options or [],
        "answer": answer,
        "solution": solution,
        "tags": [],
        "asset_paths": asset_paths or [],
    }


def test_groups_in_contract_order_stable_with_global_numbers_and_source_subparts():
    questions = [
        question("other", 0, source_id=30, parts=[part("o", "iv", "other")]),
        question("grammar", 8, source_id=11, parts=[part("g8", "b", "later")]),
        question("reading", 1, source_id=20, parts=[part("r", "(2)", "read")]),
        question("grammar", 3, source_id=10, parts=[part("g3a", "a", "first"),
                                                      part("g3b", "c", "second")]),
    ]
    project = render_paper_project(questions, "Practice", "English")
    exam = project["exam_tex"]

    assert project["group_order"] == ["grammar", "reading", "other"]
    assert exam.index("语法选择") < exam.index("阅读理解") < exam.index("其他题型")
    assert exam.index("Q1.") < exam.index("Q2.") < exam.index("Q3.") < exam.index("Q4.")
    assert exam.index("父题 10") < exam.index("父题 11")
    assert "a" in exam and "c" in exam and "b" in exam and "(2)" in exam
    assert project["source_manifest"] == [
        {"source_type": "bank", "source_id": 10, "source_revision": "rev-1",
         "included_part_keys": ["g3a", "g3b"], "generated_question_numbers": ["1"]},
        {"source_type": "bank", "source_id": 11, "source_revision": "rev-1",
         "included_part_keys": ["g8"], "generated_question_numbers": ["2"]},
        {"source_type": "bank", "source_id": 20, "source_revision": "rev-1",
         "included_part_keys": ["r"], "generated_question_numbers": ["3"]},
        {"source_type": "bank", "source_id": 30, "source_revision": "rev-1",
         "included_part_keys": ["o"], "generated_question_numbers": ["4"]},
    ]


def test_answers_solutions_are_separate_and_ids_match_exam():
    questions = [question(
        "grammar", 1, source_id=1,
        parts=[part("p1", "a", "first stem", answer="A", solution="Because A."),
               part("p2", "b", "second stem", answer="B", solution="Because B."),
               part("p3", "c", "third stem")],
    )]
    project = render_paper_project(questions, "Exam", "English")

    assert "答案：" not in project["exam_tex"]
    assert "Because A." not in project["exam_tex"]
    assert r"答案：}A" in project["solutions_tex"]
    assert r"解析：}Because A." in project["solutions_tex"]
    assert r"答案：}B" in project["solutions_tex"]
    assert "Q1." in project["exam_tex"] and "Q1." in project["solutions_tex"]
    assert project["solutions_tex"].count("Q1.") == project["exam_tex"].count("Q1.") == 1
    assert "【缺少答案】" in project["solutions_tex"]
    assert "【缺少解析】" in project["solutions_tex"]


def test_tex_text_escaping_math_allowlist_and_non_mutation():
    hostile = r"Text _ {x} & # % $ \\input{secret} <script>alert(1)</script>"
    item = question("grammar", 1, source_id=4, parts=[part(
        "p", "1", hostile + r" $\frac{1}{2}+\alpha$ and \(x_i^2\)",
        answer=r"\write18{bad} <b>no</b>",
    )])
    original = copy.deepcopy(item)
    project = render_paper_project([item], "T_#", "S&", engine="xelatex")
    exam = project["exam_tex"]
    solutions = project["solutions_tex"]

    assert item == original
    assert r"Text \_ \{x\} \& \# \% \$" in exam
    assert r"\textbackslash{}\textbackslash{}input\{secret\}" in exam
    assert r"$\frac{1}{2}+\alpha$" in exam
    assert r"\(x_i^2\)" in exam
    assert "<script>" not in exam and "<b>" not in solutions
    assert "\\write18" not in solutions
    assert r"\textbackslash{}write18" in solutions
    assert r"T\_\#" in exam and r"S\&" in exam


def test_only_existing_safe_relative_image_assets_are_referenced():
    questions = [question("reading", 1, source_id=7, parts=[part(
        "p", "1", "look", asset_paths=[
            "images/diagram-1.png", "../escape.png", "/absolute.png",
            "https://example.test/image.png", "missing.png", "images\\bad.png",
        ],
    )])]
    assets = [
        {"path": "images/diagram-1.png", "mime_type": "image/png",
         "content_hash": "abc", "content": b"png"},
        {"path": "../escape.png", "mime_type": "image/png", "content_hash": "x", "content": b"x"},
        {"path": "notes.txt", "mime_type": "text/plain", "content_hash": "y", "content": b"y"},
    ]
    project = render_paper_project(questions, "Images", "Art", assets=assets)

    assert r"\includegraphics" in project["exam_tex"]
    assert "images/diagram-1.png" in project["exam_tex"]
    assert r"\includegraphics[width=0.8\linewidth]{images/diagram-1.png}" in project["exam_tex"]
    assert "escape.png" not in project["exam_tex"]
    assert "absolute.png" not in project["exam_tex"]
    assert "example.test" not in project["exam_tex"]
    refs = re.findall(r"\\includegraphics[^\n]*", project["exam_tex"])
    assert len(refs) == 1
    assert [asset["path"] for asset in project["assets"]] == ["images/diagram-1.png"]
    for tex in (project["exam_tex"], project["solutions_tex"]):
        assert r"\input" not in tex
        assert r"\write18" not in tex
