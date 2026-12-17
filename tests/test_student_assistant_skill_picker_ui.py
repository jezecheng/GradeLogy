"""Static DOM/interaction contracts for the student @ skill picker."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSISTANT_TEMPLATE = (ROOT / "templates/_assistant.html").read_text(encoding="utf-8")
ASSISTANT_HOME_TEMPLATE = (ROOT / "templates/student_assistant_home.html").read_text(encoding="utf-8")
ASSISTANT_JS = (ROOT / "static/assistant.js").read_text(encoding="utf-8")
HOME_CSS = (ROOT / "static/student_assistant_home.css").read_text(encoding="utf-8")
WORKFLOW_CSS = (ROOT / "static/assistant_workflows.css").read_text(encoding="utf-8")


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
    assert "确定把这道题和 AI 生成的参考解答保存到你的个人错题本吗" in ASSISTANT_JS
    assert "imageSolveDraft" in ASSISTANT_JS
    assert "图片已更换，旧的分析结果不能再保存" in ASSISTANT_JS
    assert "imageSolveRetry" in ASSISTANT_JS and "重试分析" in ASSISTANT_JS
    assert "async function compressImageLocally" in ASSISTANT_JS
    assert "Math.max(sourceWidth, sourceHeight) > IMAGE_MAX_EDGE" in ASSISTANT_JS
    assert "bodyData.append('client_' + key" in ASSISTANT_JS
    assert "'source_width', 'source_height', 'prepared_width', 'prepared_height'" in ASSISTANT_JS
    assert "正在本机压缩" in ASSISTANT_JS
    assert "已在本机优化：" in ASSISTANT_JS
    assert "error.code = data.error_code || ''" in ASSISTANT_JS
    assert "error.retryable !== false && error.code !== 'output_too_long'" in ASSISTANT_JS
    assert "bodyData.append('stream', '1')" in ASSISTANT_JS
    assert "response.body.getReader()" in ASSISTANT_JS
    assert "text/event-stream" in ASSISTANT_JS
    assert "async function readAssistantReplyStream(response, onEvent)" in ASSISTANT_JS
    assert "if (abortController) payload.stream = true" in ASSISTANT_JS
    assert "queueAssistantStreamText(streamCard, event.text)" in ASSISTANT_JS
    assert "failAssistantStreamCard(streamCard, '已停止；部分内容未保存为完整答案。')" in ASSISTANT_JS
    assert "const abortController = batchManaged ? retryContext.batchController : new AbortController()" in ASSISTANT_JS
    assert "signal: abortController.signal" in ASSISTANT_JS
    assert "activeGenerationController.abort()" in ASSISTANT_JS
    assert "已停止生成；部分内容没有作为完整解答保存。" in ASSISTANT_JS
    assert "解题思路与步骤（AI 教学说明）" in ASSISTANT_JS
    assert "details.open = true" in ASSISTANT_JS
    assert "finalDetails.open = true" in ASSISTANT_JS
    assert "生成中实时展示，完成后保持展开" in ASSISTANT_JS
    assert "if (followOutput) body.scrollTop = body.scrollHeight;" in ASSISTANT_JS
    assert "if (historyNeedsSave && (saved || revision !== historySaveRevision))" in ASSISTANT_JS
    assert "historyNeedsSave = false;\n      return syncConversationHistory();" not in ASSISTANT_JS
    assert "function imageAnalysisContext(analysis)" in ASSISTANT_JS
    assert "imageAnalysisContext(message.image_solve_analysis)" in ASSISTANT_JS
    assert "assistant-image-solve-answer-box" in ASSISTANT_JS
    assert "assistant-image-solve-label-box" in ASSISTANT_JS
    assert "difficulty-stars assistant-image-solve-stars" in ASSISTANT_JS
    assert "function difficultyRating(value)" in ASSISTANT_JS
    assert "难度与学习标签（AI 参考）" in ASSISTANT_JS
    assert "appendImageDifficulty(box, '整体难度'" in ASSISTANT_JS
    assert "appendImageDifficulty(group, '难度参考', part.difficulty)" in ASSISTANT_JS
    assert ".assistant-image-solve-answer-box{" in WORKFLOW_CSS
    assert ".assistant-image-solve-label-box{" in WORKFLOW_CSS
    assert 'id="assistant-history-sidebar"' in ASSISTANT_HOME_TEMPLATE
    assert 'id="assistant-history-list"' in ASSISTANT_HOME_TEMPLATE
    assert 'id="assistant-new-conversation"' in ASSISTANT_HOME_TEMPLATE
    assert 'id="assistant-history-toggle"' in ASSISTANT_TEMPLATE
    assert 'id="assistant-task-categories"' not in ASSISTANT_TEMPLATE
    assert "assistant-history-sidebar.is-open" in HOME_CSS
    assert "function formatImageSolution(value, parts)" in ASSISTANT_JS
    assert "scheduleConversationSave();" in ASSISTANT_JS
    assert "loadConversationHistory()" in ASSISTANT_JS
    assert ".assistant-image-subquestion{" in WORKFLOW_CSS
    assert ".assistant-image-subquestion-tags" in WORKFLOW_CSS
    assert 'id="assistant-history-sidebar"' in ASSISTANT_HOME_TEMPLATE
    assert "data-conversations-url=" in ASSISTANT_TEMPLATE
    assert "data-conversation-url-template=" in ASSISTANT_TEMPLATE
    assert "scheduleConversationSave()" in ASSISTANT_JS
    assert "fetch(endpoint" in ASSISTANT_JS and "image_solve_analysis" in ASSISTANT_JS
    assert 'data-assistant-category=' not in ASSISTANT_TEMPLATE
    assert "imageSolveNeedsClarification" in ASSISTANT_JS
    image_set_start = ASSISTANT_JS.index("async function setAssistantImage")
    image_set_end = ASSISTANT_JS.index("function invalidateImageSolveDraft", image_set_start)
    image_set = ASSISTANT_JS[image_set_start:image_set_end]
    assert "analyzeImageQuestion(" not in image_set
    assert image_set.index("imagePreviewImg.src = imageObjectUrl") < image_set.index("compressImageLocally(file")
    assert "图片已就绪；点击“开始解题”后才会发送给 AI" in ASSISTANT_JS
    analyze_start = ASSISTANT_JS.index("async function analyzeImageQuestion")
    analyze_end = ASSISTANT_JS.index("async function saveImageSolveDraft", analyze_start)
    assert "window.confirm" not in ASSISTANT_JS[analyze_start:analyze_end]
    composer_start = ASSISTANT_JS.index("const solvePrompt = selectedSkill")
    assert "solvePrompt ? '发送并分析' : '开始解题'" in ASSISTANT_JS[composer_start:]
    assert 'id="assistant-image-options-toggle"' in ASSISTANT_TEMPLATE
    assert "bodyData.append('file', imageFile" in ASSISTANT_JS
    assert "data-manual-upload-url=" in ASSISTANT_TEMPLATE
    assert "md.innerHTML = renderMarkdown(text)" in ASSISTANT_JS
    assert "function escapeHtml(text)" in ASSISTANT_JS
    assert "function safeUrl(url)" in ASSISTANT_JS
    assert ".assistant-skill-option {" in HOME_CSS
    assert "min-height: 52px" in HOME_CSS


def test_model_bare_latex_is_wrapped_before_markdown_rendering():
    assert "function normalizeBareMath(source)" in ASSISTANT_JS
    assert "let text = normalizeBareMath(source);" in ASSISTANT_JS
    # 根号、上下标与代码块、已有公式的保护逻辑都要保留
    assert "BARE_ROOT" in ASSISTANT_JS
    assert "BARE_SCRIPT" in ASSISTANT_JS
    assert "代码块与已有公式不参与补全" in ASSISTANT_JS
