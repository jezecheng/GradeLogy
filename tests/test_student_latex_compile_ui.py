"""Static safety and accessibility checks for the Phase 10D preview partial."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
PARTIAL = (ROOT / "templates/_student_latex_pdf_preview.html").read_text(encoding="utf-8")
SCRIPT = (ROOT / "static/student_latex_compile.js").read_text(encoding="utf-8")
STYLES = (ROOT / "static/student_latex_compile.css").read_text(encoding="utf-8")


def test_partial_is_bindable_and_has_accessible_compile_package_and_status_controls():
    assert 'data-project-id="{{ project.id }}"' in PARTIAL
    assert 'data-revision="{{ project.revision }}"' in PARTIAL
    assert "data-compile-url=" in PARTIAL
    assert "data-job-url-template=" in PARTIAL
    assert 'data-local-files-url="/student/tex-workbench/projects/{{ project.id }}/local-files"' in PARTIAL
    assert 'role="status" aria-live="polite"' in PARTIAL
    assert 'data-cancel disabled' in PARTIAL
    assert 'data-reload hidden' in PARTIAL
    assert 'data-engine' in PARTIAL and 'data-texlive' in PARTIAL
    assert 'data-profile' in PARTIAL and 'data-packages' in PARTIAL
    assert "管理员通过受信任镜像同步到缓存" in PARTIAL
    assert 'accept=".sty,.cls"' in PARTIAL
    assert 'data-local-list aria-label=' in PARTIAL
    assert 'aria-label="PDF 页面预览"' in PARTIAL
    assert "保存这些文件会提升源码修订号" in PARTIAL


def test_compile_payload_is_revision_aware_and_contains_exactly_the_frozen_fields():
    assert re.search(
        r"var requestBody = \{\s*revision: submittedRevision,\s*engine: .*?\s*"
        r"texlive_version: version,\s*package_profile: profile,\s*packages: packages\s*\};",
        SCRIPT,
        flags=re.DOTALL,
    )
    assert "request(compileUrl(), { method: 'POST', body: requestBody })" in SCRIPT
    assert "function syncRevision()" in SCRIPT
    assert "host.dataset.revision" in SCRIPT
    assert "var revision = positiveInteger(root.dataset.revision);" in SCRIPT
    assert "expected_revision: submittedRevision" in SCRIPT
    assert "body: { content: content, expected_revision: submittedRevision }" in SCRIPT
    assert "method: 'DELETE'" in SCRIPT
    assert "request(jobUrl(id))" in SCRIPT
    assert "sameOriginUrl(pdfUrl)" in SCRIPT
    assert "url.origin !== window.location.origin" in SCRIPT
    assert "credentials: 'same-origin'" in SCRIPT and "mode: 'same-origin'" in SCRIPT
    assert "X-CSRF-Token" in SCRIPT
    assert not re.search(r"tex_source|source_text|\.tex\s*:\s*", SCRIPT, flags=re.IGNORECASE)


def test_job_states_staleness_diagnostics_and_local_files_are_safe():
    for state in ("queued", "preparing", "running", "succeeded", "failed", "cancelled"):
        assert "'" + state + "'" in SCRIPT
    assert "setStale(hasPdf)" in SCRIPT
    assert "job.stale === true" in SCRIPT
    assert "revision !== submittedRevision" in SCRIPT
    assert "viewer.replaceChildren(canvas)" in SCRIPT
    assert "showDiagnostics(job.log_summary)" in SCRIPT
    assert "var entries = findDiagnostics(summary)" in SCRIPT
    assert "button.textContent = entry.file + ' · 第 ' + entry.line + ' 行'" in SCRIPT
    assert "textContent = job.log_summary" not in SCRIPT
    assert "student-latex:navigate-to-line" in SCRIPT
    assert "student-latex:revision-changed" in SCRIPT
    assert "data-local-files-url" in PARTIAL and "encodeURIComponent(fileName)" in SCRIPT
    assert "function normalizeLocalFileName" in SCRIPT
    assert "projectHasUnsavedChanges()" in SCRIPT
    assert "showReloadRequired()" in SCRIPT
    assert "window.location.reload()" in SCRIPT
    assert "fetch(url, { credentials: 'same-origin', mode: 'same-origin'" in SCRIPT


def test_service_unavailable_errors_distinguish_queue_from_package_environment():
    assert "compile_queue_unavailable" in SCRIPT
    assert "package_environment_unavailable" in SCRIPT
    assert "请管理员检查服务端任务队列和 worker" in SCRIPT
    assert "请管理员检查 TeX Live 版本索引、缓存目录权限和服务端日志" in SCRIPT


def test_ui_uses_only_local_pdfjs_assets_and_has_no_ai_or_external_dependency():
    ui = PARTIAL + SCRIPT + STYLES
    assert "vendor/pdfjs/pdf.min.mjs" in PARTIAL
    assert "vendor/pdfjs/pdf.worker.min.mjs" in PARTIAL
    assert "import(sameOriginUrl(root.dataset.pdfjsUrl || ''))" in SCRIPT
    assert not re.search(r"(?:src|href)=['\"]https?://", PARTIAL, flags=re.IGNORECASE)
    assert not re.search(r"(?:https?:)?//(?:unpkg|cdnjs|jsdelivr|cdn\.)", ui, flags=re.IGNORECASE)
    assert not re.search(r"\b(?:openai|anthropic|chatgpt|/ai/|ai_endpoint)\b", ui, flags=re.IGNORECASE)
    assert "prefers-reduced-motion: reduce" in STYLES
    assert "aria-live=\"polite\"" in PARTIAL
    assert (ROOT / "static/vendor/pdfjs/pdf.min.mjs").is_file()
    assert (ROOT / "static/vendor/pdfjs/pdf.worker.min.mjs").is_file()
    assert (ROOT / "static/vendor/pdfjs/LICENSE").is_file()


def test_pdf_preview_renders_one_bounded_canvas_with_accessible_page_navigation():
    assert 'data-page-controls role="group" aria-label="PDF 页面导航"' in PARTIAL
    assert "data-page-previous disabled" in PARTIAL
    assert "data-page-next disabled" in PARTIAL
    assert 'data-page-indicator role="status" aria-live="polite"' in PARTIAL
    assert 'data-viewer aria-label="PDF 页面预览" tabindex="0"' in PARTIAL
    assert "function renderPdfPage(pdf, token, pageNumber)" in SCRIPT
    assert "pdf.getPage(pageNumber)" in SCRIPT
    assert "MAX_CANVAS_PIXELS = 8000000" in SCRIPT
    assert "Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height))" in SCRIPT
    assert "viewer.querySelectorAll('canvas').forEach(function (oldCanvas)" in SCRIPT
    assert "oldCanvas.width = 0" in SCRIPT and "oldCanvas.height = 0" in SCRIPT
    assert "viewer.replaceChildren(canvas)" in SCRIPT
    assert "function navigateToPdfPage(pageNumber)" in SCRIPT
    assert "previousPageButton.addEventListener('click'" in SCRIPT
    assert "nextPageButton.addEventListener('click'" in SCRIPT
    assert "event.key === 'ArrowLeft' || event.key === 'PageUp'" in SCRIPT
    assert "event.key === 'ArrowRight' || event.key === 'PageDown'" in SCRIPT
    assert "pageRendering || !activePdfDocument" in SCRIPT
    assert not re.search(r"for\s*\(var pageNumber\s*=\s*1;\s*pageNumber\s*<=\s*pdf\.numPages", SCRIPT)
