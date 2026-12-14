"""Static contract checks for the owner-facing TeX Workbench editor UI."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "templates/student_tex_workbench.html").read_text(encoding="utf-8")
EDITOR_JS = (ROOT / "static/student_tex_workbench_editor.js").read_text(encoding="utf-8")
EDITOR_CSS = (ROOT / "static/student_tex_workbench_editor.css").read_text(encoding="utf-8")


def test_page_has_accessible_file_tabs_editor_and_save_state():
    assert 'role="tablist"' in TEMPLATE
    assert 'role="tab"' in TEMPLATE
    assert 'data-tab-file="exam.tex"' in TEMPLATE
    assert 'data-tab-file="solutions.tex"' in TEMPLATE
    assert 'data-source-editor="exam.tex"' in TEMPLATE
    assert 'data-source-editor="solutions.tex"' in TEMPLATE
    assert 'data-save-state role="status" aria-live="polite"' in TEMPLATE
    assert 'data-save disabled' in TEMPLATE
    assert 'data-save-url-template="{{ save_file_url_template }}"' in TEMPLATE
    assert "project.files['exam.tex']" in TEMPLATE
    assert "project.files['solutions.tex']" in TEMPLATE


def test_save_is_csrf_protected_same_origin_revision_checked_put_only():
    assert "method: 'PUT'" in EDITOR_JS
    assert "credentials: 'same-origin'" in EDITOR_JS
    assert "mode: 'same-origin'" in EDITOR_JS
    assert "'X-CSRF-Token': csrfMeta.content" in EDITOR_JS
    assert "expected_revision: revision" in EDITOR_JS
    assert "content: submittedContent" in EDITOR_JS
    assert "parsed.origin !== window.location.origin" in EDITOR_JS
    assert "response.status === 409" in EDITOR_JS
    assert re.findall(r"method:\s*['\"]([A-Z]+)['\"]", EDITOR_JS) == ["PUT"]
    assert "fetch(" in EDITOR_JS
    assert "vendor/codemirror6/codemirror6.js" in TEMPLATE
    assert "GradeLogyTexEditor.create" in EDITOR_JS
    assert "student-latex:navigate-to-line" in EDITOR_JS


def test_manifest_package_and_phase_10_preview_are_visible_without_public_assets():
    assert "project.package_manifest" in TEMPLATE
    assert "project.source_manifest" in TEMPLATE
    assert "返回此题来源" in TEMPLATE
    assert "url_for('student_wrong_question_detail'" in TEMPLATE
    assert "_student_latex_pdf_preview.html" in TEMPLATE
    assert "student_latex_compile.js" in (ROOT / "templates/_student_latex_pdf_preview.html").read_text(encoding="utf-8")
    assert "assets/" not in TEMPLATE
    assert not re.search(r"(?:href|src)=['\"]https?://", TEMPLATE, flags=re.IGNORECASE)
    assert "prefers-reduced-motion: reduce" in EDITOR_CSS
    assert "@media (max-width: 680px)" in EDITOR_CSS


def test_editor_has_no_ai_requests_or_external_dependencies():
    all_ui = TEMPLATE + EDITOR_JS + EDITOR_CSS
    assert not re.search(r"\b(?:openai|anthropic|chatgpt|/ai/|ai_endpoint)\b", all_ui, flags=re.IGNORECASE)
    assert not re.search(r"(?:https?:)?//(?:unpkg|cdnjs|jsdelivr|cdn\.)", all_ui, flags=re.IGNORECASE)
    assert "new URL(url, window.location.href)" in EDITOR_JS
