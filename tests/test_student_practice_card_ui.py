"""Static contract checks for the explicit practice-error card workflow."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_confirmed_error_has_reusable_explicit_adoption_controls():
    bank = (ROOT / "templates/student_variant_bank.html").read_text(encoding="utf-8")
    partial = (ROOT / "templates/_student_practice_card_tools.html").read_text(encoding="utf-8")
    script = (ROOT / "static/student_practice_card_suggestions.js").read_text(encoding="utf-8")
    assert "confirmed_error_events" in bank
    assert "_student_practice_card_tools.html" in bank
    assert "从已确认错因创建个人知识卡" in partial
    assert "确认采纳到我的专属卡片" in partial
    assert "data-error-card-category" in partial
    assert "data-error-card-deck" in partial
    assert "data-error-card-generate" in partial
    assert "data-error-card-adopt" in partial or "data-adopt-url" in partial
    assert "data-adopt-url" in script
    assert "textContent" in script  # AI text is inserted as text, never trusted HTML.
    assert "X-CSRF-Token" in script


def test_personal_cards_page_exposes_category_filter_and_source_return_link():
    template = (ROOT / "templates/student_cards.html").read_text(encoding="utf-8")
    assert 'name="card_category"' in template
    assert "card_category_options" in template
    assert "lineage_source_type == 'practice_error'" in template
    assert "student_practice_questions" in template
    assert "variant_id=c.source_variant_id" in template
