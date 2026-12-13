"""Offline contract checks for the saved-variant practice attempt UI."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_attempt_form_privacy_csrf_and_accessible_states():
    template = _source("templates/student_variant_bank.html")
    base = _source("templates/base.html")
    script = _source("static/student_variant_practice.js")

    assert "<meta name=\"csrf-token\" content=\"{{ csrf_token() }}\">" in base
    assert "url_for('student_variant_attempt_submit', variant_id=question.id)" in template
    assert 'method="post"' in template and 'data-variant-attempt-form' in template
    assert 'type="submit" class="variant-practice-submit" data-variant-submit disabled' in template
    assert "点击提交后，你的作答会发送给当前配置的 AI" in template
    assert "不会影响教师正式成绩" in template
    assert "querySelector('meta[name=\"csrf-token\"]')" in script
    assert "'X-CSRF-Token': csrfMeta.content" in script
    assert "aria-describedby=\"variant-privacy-{{ question.id }}\"" in template
    assert 'data-variant-status role="status" aria-live="polite"' in template
    assert 'data-variant-feedback aria-live="polite"' in template
    assert 'aria-expanded="false" aria-controls="variant-related-{{ question.id }}" hidden' in template


def test_practice_status_filter_and_pagination_context():
    template = _source("templates/student_variant_bank.html")

    assert '<select name="practice_status">' in template
    assert "for value, label in practice_status_options" in template
    assert "filters.practice_status == value" in template
    assert "practice_status=filters.practice_status" in template
    assert "filters.practice_status or filters.source_record_id" in template
    assert "没有符合当前筛选条件的变式题" in template
    assert "我的专属题库还没有保存的变式题" in template


def test_page_load_uses_server_attempt_summary_without_post_or_legacy_flags():
    template = _source("templates/student_variant_bank.html")
    script = _source("static/student_variant_practice.js")

    assert "data-latest-attempt='{{ question.latest_attempt|tojson" in template
    assert "student_practice_attempt_status" in template
    assert "sessionStorage" not in script
    assert "variant-practice:" not in script
    assert "form.addEventListener('submit'" in script
    assert "window.fetch(form.getAttribute('action')" in script
    assert "if (!retryingFailedAttempt) answer.value = '';" in script
    assert "作答已保留；可修改后重新提交" in script

    # Initial server-state rendering may reveal a finished result, but a saved
    # pending attempt only offers a user-triggered status query (never a POST or
    # an automatic poll on page load).
    initial_render = script.split("if (latest && ['pending'", 1)[1].split("\n    }", 1)[0]
    assert "renderAttempt(latest)" in initial_render
    assert "beginPolling(" not in initial_render
    pending_render = script.split("function renderAttempt(attempt)", 1)[1].split("function setAmbiguousSubmission", 1)[0]
    assert "beginPolling(" not in pending_render
    assert "query.addEventListener('click'" in script


def test_completed_feedback_uses_text_nodes_and_keeps_reference_gated():
    template = _source("templates/student_variant_bank.html")
    script = _source("static/student_variant_practice.js")

    assert 'data-variant-reference hidden' in template
    assert "data-reference-answer" in template and "data-reference-solution" in template
    assert "showReference();" in script
    assert "attempt.status === 'completed' || attempt.status === 'uncertain'" in script
    assert "textContent" in script
    assert "innerHTML" not in script
    assert "AI 练习参考分（非正式）" in script
    assert "AI 可能的错误点（建议由你确认）" in script
    assert "此前的练习记录会保留" in script
