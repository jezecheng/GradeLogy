"""Offline/static contract checks for personal practice-error review UI."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_summary_is_personal_confirmed_only_and_masks_small_samples():
    template = _source("templates/student_variant_bank.html")

    assert "个人练习统计" in template
    assert "仅统计你已确认的练习错因" in template
    assert "{% if not error_summary.data_sufficient %}" in template
    insufficient = template.split("{% if not error_summary.data_sufficient %}", 1)[1].split(
        "{% else %}", 1)[0]
    assert "error_summary.sample_count" in insufficient
    assert "error_summary.pending_count" in insufficient
    assert "数据不足" in insufficient
    assert "category_counts" not in insufficient
    assert "concept_counts" not in insufficient

    sufficient = template.split("{% else %}", 1)[1].split("    {% endif %}", 1)[0]
    assert "error_summary.category_counts" in sufficient
    assert "error_summary.concept_counts" in sufficient
    assert "practice_error_category=item.label" in sufficient
    assert "practice_error_concept=item.label" in sufficient


def test_error_review_has_explicit_accessible_confirm_and_dismiss_controls():
    template = _source("templates/student_variant_bank.html")
    script = _source("static/student_variant_practice.js")

    assert "AI 错因候选（待你确认）" in template
    assert 'data-error-review-form' in template
    assert 'name="category" data-error-category required' in template
    assert '<option value="">请选择类别</option>' in template
    assert 'value != \'unclassified\'' not in template
    assert 'name="student_text" data-error-student-text' in template
    assert 'type="button" data-error-confirm>确认错因' in template
    assert 'type="button" data-error-dismiss>驳回候选' in template
    assert 'role="status" aria-live="polite"' in template
    assert "confirmButton.addEventListener('click'" in script
    assert "dismissButton.addEventListener('click'" in script
    assert "payload.action = action" not in script  # action is explicit in the JSON object
    assert "option.selected && !option.disabled && option.value !== ''" in script
    assert "!item.querySelector('.variant-error-candidate-text')" in script
    assert "studentText.value.trim()" in script
    assert "var payload = { action: action }" in script
    assert "payload.category = category.value" in script
    assert "payload.student_text = studentText ? studentText.value.trim() : ''" in script
    assert "eventData.status !== 'confirmed'" in script
    assert "eventData.status !== 'dismissed'" in script
    assert "此候选不再作为活跃错因显示" in script
    assert "innerHTML" not in script


def test_confirmed_and_dismissed_states_and_error_retry_are_safe():
    template = _source("templates/student_variant_bank.html")
    script = _source("static/student_variant_practice.js")

    assert "question.latest_attempt.error_event.status == 'confirmed'" in template
    assert "你确认的错因" in template
    assert "question.latest_attempt.error_event.status == 'pending'" in template
    assert "data-error-event-id=" in template
    assert "text.textContent = category +" in script
    assert "confirmed.appendChild(text)" in script
    assert "内容仍保留，可以重试" in script
    assert "button.disabled = false" in script
    assert "latest_attempt.error_event.status == 'dismissed'" not in template


def test_page_load_does_not_start_error_review_or_ai_calls():
    template = _source("templates/student_variant_bank.html")
    script = _source("static/student_variant_practice.js")
    review_setup = script.split("library.querySelectorAll('form[data-error-review-form]')", 1)[1]
    review_setup = review_setup.split("var verdictLabels", 1)[0]

    assert "data-error-review-form" in template
    assert "data-review-url" in template
    assert "submitErrorReview(form, 'confirm')" in review_setup
    assert "submitErrorReview(form, 'dismiss')" in review_setup
    assert "form.addEventListener('submit'" not in review_setup
    assert "fetch(" not in review_setup
    assert "create_candidate" not in script
    assert "teacher_score" not in script
    assert "beginPolling(" not in review_setup
