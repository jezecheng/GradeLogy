"""Static checks for saved-variant single-question Workbench handoff."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "templates/student_variant_bank.html").read_text(encoding="utf-8")
SCRIPT = (ROOT / "static/student_variant_workbench.js").read_text(encoding="utf-8")
STYLE = (ROOT / "static/student_variant_workbench.css").read_text(encoding="utf-8")


def test_saved_variant_has_an_independent_single_question_workbench_action():
    assert "data-variant-workbench-action" in TEMPLATE
    assert 'data-variant-id="{{ question.id }}"' in TEMPLATE
    assert "创建单题 Workbench 项目" in TEMPLATE
    assert "加入混合组卷题篮" in TEMPLATE
    assert "data-variant-workbench-basket-summary" in TEMPLATE
    assert "student_variant_workbench.js" in TEMPLATE
    assert "student_variant_workbench.css" in TEMPLATE


def test_handoff_sends_only_owner_scoped_variant_reference_with_csrf():
    assert "source_type: 'practice_variant', id: variantId" in SCRIPT
    assert "sessionStorage.setItem(storageKey" in SCRIPT
    assert "include_images: false" in SCRIPT
    assert "'X-CSRF-Token': csrfMeta.content" in SCRIPT
    assert "method: 'POST'" in SCRIPT
    assert "window.location.assign(destination.href)" in SCRIPT
    assert "answer:" not in SCRIPT
    assert "solution:" not in SCRIPT
    assert "stem:" not in SCRIPT
    assert "fetch('/student/tex-workbench/projects'" in SCRIPT
    assert not re.search(r"(?:https?:)?//(?:unpkg|cdnjs|jsdelivr|cdn\.)", SCRIPT)


def test_action_has_visible_focus_mobile_and_reduced_motion_support():
    assert ".variant-workbench-action button:focus-visible" in STYLE
    assert "@media (max-width: 640px)" in STYLE
    assert "@media (prefers-reduced-motion: reduce)" in STYLE
