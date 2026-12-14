"""Static UI contract checks for the student paper-to-Workbench handoff."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_workbench_launch_is_separate_from_the_unchanged_print_preview_form():
    template = (ROOT / "templates/student_paper_compose.html").read_text(encoding="utf-8")
    form_start = template.index('<form class="card paper-options"')
    form_end = template.index("</form>", form_start) + len("</form>")
    launch_start = template.index('class="paper-workbench-launch"')
    assert launch_start > form_end
    assert 'action="{{ url_for(\'student_paper_compose_preview\') }}"' in template
    assert '<input type="hidden" name="items" value="{{ items_json }}">' in template
    assert '<input type="text" name="title" maxlength="120" value="{{ default_title }}" required>' in template
    assert '<button type="submit" class="paper-generate-button">生成打印预览 →</button>' in template
    assert 'data-endpoint="/student/tex-workbench/projects"' in template
    assert 'data-workbench-launch' in template


def test_launch_posts_only_source_references_and_safe_title_with_csrf():
    script = (ROOT / "static/student_paper_workbench_launch.js").read_text(encoding="utf-8")
    template = (ROOT / "templates/student_paper_compose.html").read_text(encoding="utf-8")
    assert "input[name=\"items\"]" in script
    assert "input[name=\"title\"]" in script
    assert "parseSourceReferences" in script
    assert "{ source_type: item.source_type, id: item.id }" in script
    assert "'/student/tex-workbench/projects'" in script
    assert "method: 'POST'" in script
    assert "'X-CSRF-Token': csrf" in script
    assert "include_images: Boolean(imagesInput && imagesInput.checked)" in script
    assert 'data-workbench-images checked' in template
    assert "selectedVariantReferences()" in script
    assert "source_type: 'practice_variant'" in script
    assert "stem:" not in script
    assert "answer:" not in script
    assert "image_path" not in script


def test_launch_announces_progress_errors_and_success_and_checks_project_url():
    script = (ROOT / "static/student_paper_workbench_launch.js").read_text(encoding="utf-8")
    template = (ROOT / "templates/student_paper_compose.html").read_text(encoding="utf-8")
    assert 'role="status" aria-live="polite"' in template
    assert "正在创建私人 Workbench 项目" in script
    assert "showMessage(error.message" in script
    assert "已创建，正在打开" in script
    assert "window.location.assign(projectUrl.href)" in script
    assert "projectUrl.origin !== window.location.origin" in script


def test_launch_styles_have_keyboard_focus_mobile_layout_and_reduced_motion():
    css = (ROOT / "static/student_paper_workbench_launch.css").read_text(encoding="utf-8")
    assert ".paper-workbench-launch-button:focus-visible" in css
    assert "@media (max-width: 640px)" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "transition: none" in css
