"""Local documentation links and role help are part of the supported contract."""
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

import pytest

from utilities import assistant


ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")),
             ROOT / "deploy" / "README.md", ROOT / "planning" / "README.md"]


def heading_anchors(text):
    anchors, seen = set(), {}
    for heading in re.findall(r"^#{1,6}\s+(.+)$", text, re.M):
        heading = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", heading)
        heading = re.sub(r"<[^>]*>", "", heading).replace("`", "").replace("*", "")
        slug = re.sub(r"[^\w\-\s]", "", heading.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(f"{slug}-{count}" if count else slug)
    anchors.update(re.findall(r'\bid=["\']([^"\']+)["\']', text))
    return anchors


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_documentation_local_links_and_markdown_anchors_exist(path):
    text = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
    failures = []
    for target in re.findall(r"\]\(([^\s)]+)", text):
        parsed = urlsplit(target)
        if parsed.scheme or target.startswith("//"):
            continue
        destination = path.parent / unquote(parsed.path) if parsed.path else path
        if not destination.exists():
            failures.append(f"missing path: {target}")
        elif parsed.fragment and destination.suffix == ".md":
            if unquote(parsed.fragment) not in heading_anchors(destination.read_text()):
                failures.append(f"missing anchor: {target}")
    assert failures == [], f"{path.relative_to(ROOT)}: {failures}"


@pytest.mark.parametrize("question,expected", [
    ("考试答卷可以 AI 批改吗，需要准备什么", "退役"),
    ("小分表导入成绩怎么操作", "小分表"),
    ("内置知识图谱首次启动如何导入", "CN-Math-Taxonomy"),
])
def test_teacher_help_retrieves_updated_feature_boundaries(question, expected):
    result = assistant.ask_help(question, role="teacher")
    assert result["found"] is True
    assert expected in "\n".join(section["excerpt"] for section in result["sections"])
    assert all(Path(section["source"]).name in assistant.HELP_DOCS_BY_ROLE["teacher"]
               for section in result["sections"])


def test_student_help_explains_retired_scores_and_course_paper_selection():
    result = assistant.ask_help("考试成绩什么时候能看", role="student")
    excerpts = "\n".join(section["excerpt"] for section in result["sections"])
    assert "移除" in excerpts or "不再" in excerpts
    assert "自主" in excerpts
    assert all(section["source"] == "docs/student.md" for section in result["sections"])


def test_teacher_help_explains_exam_package_ai_provenance():
    result = assistant.ask_help("考试 ZIP 资料包导入后 AI 履历会重复记账吗", role="teacher")
    excerpts = "\n".join(section["excerpt"] for section in result["sections"])
    assert "履历" in excerpts
    assert "不重复" in excerpts or "不计入" in excerpts


def test_every_audit_regression_has_a_tracking_entry():
    audit = (ROOT / "docs" / "documentation-audit-2026-12-05.md").read_text()
    identifiers = set()
    for path in (ROOT / "tests").glob("test_*.py"):
        identifiers.update(re.findall(r"AUD-\d{2}", path.read_text()))
    assert identifiers
    assert all(identifier in audit for identifier in identifiers)


def test_audit_regressions_are_normal_tests_not_expected_failures(request):
    assert all(item.get_closest_marker("xfail") is None for item in request.session.items
               if item.get_closest_marker("audit_regression") is not None)
