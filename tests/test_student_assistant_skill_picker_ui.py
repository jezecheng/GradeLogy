"""Static DOM/interaction contracts for the student @ skill picker."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSISTANT_TEMPLATE = (ROOT / "templates/_assistant.html").read_text(encoding="utf-8")
ASSISTANT_JS = (ROOT / "static/assistant.js").read_text(encoding="utf-8")
HOME_CSS = (ROOT / "static/student_assistant_home.css").read_text(encoding="utf-8")


def test_picker_has_one_searchable_listbox_for_at_and_button_entry():
    for element_id in (
        "assistant-skill-toggle", "assistant-skill-menu", "assistant-skill-search",
        "assistant-skill-listbox", "assistant-selected-skill", "assistant-skill-parameters",
        "assistant-skill-remove", "assistant-skill-change", "assistant-skill-feedback",
    ):
        assert f'id="{element_id}"' in ASSISTANT_TEMPLATE
    assert 'role="listbox"' in ASSISTANT_TEMPLATE
    assert 'role="combobox"' in ASSISTANT_TEMPLATE
    assert 'aria-controls="assistant-skill-listbox"' in ASSISTANT_TEMPLATE
    assert "setAttribute('role', 'option')" in ASSISTANT_JS
    assert "setAttribute('aria-selected'" in ASSISTANT_JS
    assert "preferredSkillAlias" in ASSISTANT_JS
    assert "function insertSkillAlias" in ASSISTANT_JS
    assert "setSelectionRange" in ASSISTANT_JS


def test_picker_preserves_ime_candidate_keys_and_supports_keyboard_controls():
    assert "compositionstart" in ASSISTANT_JS
    assert "compositionend" in ASSISTANT_JS
    assert "event.isComposing" in ASSISTANT_JS
    assert "e.isComposing" in ASSISTANT_JS
    assert "e.keyCode === 229" in ASSISTANT_JS
    assert "/[@＠]" in ASSISTANT_JS
    assert "event.key === 'ArrowDown'" in ASSISTANT_JS
    assert "event.key === 'ArrowUp'" in ASSISTANT_JS
    assert "event.key === 'Escape'" in ASSISTANT_JS
    assert "event.key === 'Tab'" in ASSISTANT_JS
    assert "if (isComposing || e.isComposing) return;" in ASSISTANT_JS


def test_skill_args_are_context_sourced_and_sent_only_with_selected_student_skill():
    assert "data-student-skills-url=\"/student/assistant/skills\"" in ASSISTANT_TEMPLATE
    assert "data-student-context-url=" in ASSISTANT_TEMPLATE
    assert "studentWorkspace.subjects.map" in ASSISTANT_JS
    assert "studentWorkspace.courses.map" in ASSISTANT_JS
    assert "function validateSelectedSkill" in ASSISTANT_JS
    assert "skill.id === 'subject_weakness'" in ASSISTANT_JS
    assert "skill.id === 'capture_wrong_question'" in ASSISTANT_JS
    assert "skillNeedsQuestion(skill)" in ASSISTANT_JS
    assert "payload.skill_id = skillSubmission.skill.id" in ASSISTANT_JS
    assert "payload.skill_args = skillSubmission.skillArgs" in ASSISTANT_JS
    assert "isChatToolSkill(skillSubmission.skill)" in ASSISTANT_JS
    assert "allowed_tools" not in ASSISTANT_JS


def test_selection_is_a_draft_and_skill_metadata_stays_in_local_transcript():
    assert "selectStudentSkill(item.skill" in ASSISTANT_JS
    assert "messages.push(userMessage)" in ASSISTANT_JS
    assert "userMessage.skill_id = historySkill.id" in ASSISTANT_JS
    assert "userMessage.skill_label = historyAlias || historySkill.label" in ASSISTANT_JS
    assert "removeSelectedSkill();" in ASSISTANT_JS
    assert "fetch('/assistant/chat'" in ASSISTANT_JS
    # Registry reads and selection do not call the model endpoint.
    assert "fetch(endpoint, {cache: 'no-store', credentials: 'same-origin'" in ASSISTANT_JS


def test_image_capture_uses_existing_confirmed_upload_and_results_are_safe():
    assert "window.confirm('将使用平台 AI 识别这张错题图片" in ASSISTANT_JS
    assert "将把这张题目图片和补充说明发送给平台 AI 做一次分析" in ASSISTANT_JS
    assert "确定把这道题和 AI 生成的参考解答保存到你的个人错题本吗" in ASSISTANT_JS
    assert "imageSolveDraft" in ASSISTANT_JS
    assert "图片已更换，旧的分析结果不能再保存" in ASSISTANT_JS
    assert "async function compressImageLocally" in ASSISTANT_JS
    assert "正在本机压缩" in ASSISTANT_JS
    assert "图片较大，已在本机压缩：" in ASSISTANT_JS
    assert "const currentPrompt = selectedSkill ? composerTextWithoutSkillToken()" in ASSISTANT_JS
    assert "if (autoAnalyze && aiConsentGranted && !captureMode && !currentPrompt" in ASSISTANT_JS
    assert "未填写文字，确认后会立即把这张题目图片发送给平台 AI 分析" in ASSISTANT_JS
    assert "}, {confirmed: true});" in ASSISTANT_JS
    assert 'id="assistant-home-solve-image"' in ASSISTANT_TEMPLATE
    assert "bodyData.append('file', imageFile" in ASSISTANT_JS
    assert "data-manual-upload-url=" in ASSISTANT_TEMPLATE
    assert "md.innerHTML = renderMarkdown(text)" in ASSISTANT_JS
    assert "function escapeHtml(text)" in ASSISTANT_JS
    assert "function safeUrl(url)" in ASSISTANT_JS
    assert ".assistant-skill-option {" in HOME_CSS
    assert "min-height: 52px" in HOME_CSS
