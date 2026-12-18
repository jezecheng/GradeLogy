"""Focused DOM and workflow contracts for the student Dialog home UI."""

from pathlib import Path

import app as a


ROOT = Path(__file__).resolve().parents[1]


def test_app_factory_propagates_environment_multi_image_controls_and_preserves_overrides(
        monkeypatch, tmp_path):
    monkeypatch.setattr(a.cfg, "STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED", True)
    monkeypatch.setattr(a.cfg, "STUDENT_IMAGE_SOLVE_RATE_LIMIT_PER_MINUTE", 4)
    monkeypatch.setattr(a.cfg, "STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED", True)
    monkeypatch.setattr(a.cfg, "STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS", 1024)

    from_settings = a.create_app({
        "DATA_DIR": str(tmp_path / "settings-defaults"),
        "SECRET_KEY": "isolated-config-test",
    })
    override = a.create_app({
        "DATA_DIR": str(tmp_path / "explicit-overrides"),
        "SECRET_KEY": "isolated-config-test",
        "STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED": False,
        "STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED": False,
    })

    assert from_settings.config["STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED"] is True
    assert from_settings.config["STUDENT_IMAGE_SOLVE_RATE_LIMIT_PER_MINUTE"] == 4
    assert from_settings.config["STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED"] is True
    assert from_settings.config["STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS"] == 1024
    assert override.config["STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED"] is False
    assert override.config["STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED"] is False


def test_dialog_home_page_mode_and_legacy_overview_contract(client_for):
    response = client_for(3).get("/student")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-student-assistant-home' in html
    assert 'data-task-sentinel-kind="none"' in html
    assert 'aria-label="任务哨兵"' in html
    assert 'id="student-homework"' in html
    assert html.count('id="assistant"') == 1
    assert 'data-mode="page"' in html
    assert 'id="assistant-panel"' in html
    assert 'href="/student/dashboard"' in html
    assert 'student_assistant_home.css' in html

    # Keep the legacy dashboard progress selectors/labels available inside the
    # compact disclosure for older activity and navigation consumers.
    assert html.count('class="student-overview-num"') == 4
    assert '待复习题目' in html
    assert '近 7 日新增错题' in html
    assert '自主练习与复习' in html
    assert '题库练习</a>' in html


def test_page_mode_has_one_picker_and_structured_composer_controls(client_for):
    html = client_for(3).get("/student").get_data(as_text=True)

    assert 'id="assistant-skill-toggle"' in html
    assert 'aria-label="打开可选学习提示"' in html
    assert 'id="assistant-skill-menu"' in html
    assert 'id="assistant-skill-search"' in html
    assert 'id="assistant-skill-listbox"' in html
    assert 'id="assistant-selected-skill"' in html
    assert 'id="assistant-skill-parameters"' in html
    assert 'id="assistant-home-attach"' in html
    assert 'id="assistant-image-options-toggle"' in html
    assert 'aria-label="添加题目图片并解题">＋' in html
    assert 'id="assistant-image-capture-option"' in html
    assert 'data-practice-options-url="/student/assistant/practice/options"' in html
    assert 'data-practice-answer-url-template="/student/assistant/practice/0/answer"' in html
    form = html[html.index('<form class="assistant-form"'):html.index('</form>', html.index('<form class="assistant-form"'))]
    assert 'id="assistant-image-composer"' in form
    assert 'role="combobox"' in html
    assert 'id="assistant-fab"' in html and 'id="assistant-resize-top-left"' not in html


def test_overdue_task_sentinel_is_visible_and_announced(monkeypatch, client_for, route_url):
    task = {"id": 20, "title": "合成逾期作业", "course_name": "物理课",
            "deadline_display": "昨天 18:00"}
    overview = {"pending": 0, "unreview": 0, "weak": 0, "new_wrong": 0}
    monkeypatch.setattr(a, "_student_home_context", lambda: {
        "overdue_tasks": [task], "due_soon_tasks": [],
        "task_sentinel": {"kind": "overdue", "task": task},
        "overview": overview, "course_groups": [],
    })

    response = client_for(3).get("/student")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert '<span class="student-task-sentinel-label">任务哨兵</span>' in html
    assert 'role="alert"' in html and 'aria-live="assertive"' in html
    assert "有 1 项作业逾期未交" in html and "合成逾期作业" in html
    assert f'href="{route_url("student_lecture_page", hid=20)}"' in html


def test_mobile_keyboard_layout_keeps_required_skill_controls_and_composer_visible():
    css = (ROOT / "static" / "student_assistant_home.css").read_text(encoding="utf-8")
    script = (ROOT / "static" / "student_assistant_home.js").read_text(encoding="utf-8")

    assert "student-assistant-home-page.student-assistant-focus .portal-bottom-nav" in css
    assert "student-assistant-focus .student-dialog-overview-row { display: none" in css
    assert "student-assistant-focus .assistant-skill-parameter:not(.is-required)" in css
    assert 'student-assistant-focus .assistant[data-mode="page"] .assistant-page-empty-state { display: none' in css
    assert "padding-bottom: 0 !important" in css
    # 顶部通栏高度实测后写回 CSS 变量，软键盘弹出与安全区不会把输入区顶出可视范围。
    assert "--student-assistant-chrome-top" in css
    assert "'--student-assistant-chrome-top'" in script
    assert "scroll-padding-block-end: 14px" in css
    # 移动端输入控件至少 16px，避免 iOS 聚焦时整页放大。
    assert '.assistant[data-mode="page"] .assistant-card-output textarea' in css
    assert '.assistant[data-mode="page"] .assistant-skill-parameter input' in css
    # 历史抽屉里的图标按钮放大到可触控尺寸。
    assert ".assistant-history-rename, .assistant-history-delete { width: 40px" in css


def test_wide_screen_layout_uses_available_width():
    css = (ROOT / "static" / "student_assistant_home.css").read_text(encoding="utf-8")

    assert "@media (min-width: 1320px)" in css
    assert "--assistant-page-content: 1040px" in css
    assert "@media (min-width: 1600px)" in css
    assert "--assistant-page-content: 1160px" in css
    # 头部、正文、输入区都按同一列宽变量对齐。
    assert "min(var(--assistant-page-content, 920px), 100%)" in css
    assert "padding: 0 max(4px, calc((100% - var(--assistant-page-content, 920px)) / 2)) 10px;" in css
    # 宽屏空态改为左文案 + 右示例两列。
    assert 'grid-template-areas: "mark examples"' in css
    # 平板宽度隐藏历史侧栏改用抽屉，避免对话列被挤窄。
    assert "@media (min-width: 768px) and (max-width: 1023px)" in css


def test_dialog_fills_full_height_when_task_sentinel_is_absent_or_dismissed():
    css = (ROOT / "static" / "student_assistant_home.css").read_text(encoding="utf-8")
    script = (ROOT / "static" / "student_assistant_home.js").read_text(encoding="utf-8")

    assert '.student-dialog-home[data-task-sentinel-kind="none"] { grid-template-rows: auto minmax(0, 1fr); }' in css
    assert "home.dataset.taskSentinelKind = 'none'" in script


def test_direct_workflow_skills_stay_out_of_assistant_chat():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    request_start = source.index("async function requestAssistantReply")
    request_end = source.index("async function sendTextMessage", request_start)
    request = source[request_start:request_end]
    send_start = source.index("async function send()")
    send_end = source.index("// ---------- 桌面端拖拽调整尺寸 ----------", send_start)
    send = source[send_start:send_end]

    assert "new FormData()" in source
    assert "bodyData.append('file', imageFile" in source
    assert "sameOriginPath(root.dataset.manualUploadUrl" in source
    assert "sameOriginPath(root.dataset.imageSolveUrl" in source
    assert "sameOriginPath(root.dataset.imageSolveSaveUrl" in source
    assert "async function analyzeImageQuestion" in source
    assert "async function saveImageSolveDraft" in source
    assert "confirm_ai" in source and "confirm_save" in source
    assert "panel.addEventListener('drop'" in source
    assert "selectedSkill.id === 'solve_image_question'" in send
    assert "selectedSkill.id === 'capture_wrong_question'" in send
    assert "selectedSkill.id === 'memory_card'" in send
    assert "await startCardSuggestionCheck()" in send
    assert "isChatToolSkill(skillSubmission.skill)" in request
    assert "payload.skill_id = skillSubmission.skill.id" in request
    assert "WORKFLOW_API_SKILL_IDS" in source
    assert "(hasDraft || (!!hasImageAttachment && !imageSolveDraft))" in source
    assert "historySkill: selectedSkill" in send
    assert "const analysisPrompt = hintPrefix" in source
    assert "function beginChatPracticeOptions" in source
    assert "function submitChatPracticeSelfJudge" in source
    assert "function advanceChatPractice" in source
    assert "AI 讲解（点击后调用）" in source
    assert "async function requestChatPracticeAiFeedback" in source
    assert "const practiceAnswer = messages.slice().reverse().find" in source


def test_chat_practice_uses_server_owned_one_question_turns():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    template = (ROOT / "templates" / "_assistant.html").read_text(encoding="utf-8")
    assert 'data-practice-options-url="' in template
    assert 'data-practice-answer-url-template="' in template
    assert "function practiceQuestionText(item)" in source
    assert "function isPracticeIntent(text)" in source
    assert "practice_state: 'awaiting_self_judge'" in source
    assert "state === 'awaiting_self_judge' && message.role === 'user'" in source
    assert "practiceSessionUrl(practiceAnswerEndpointTemplate, sessionId, 'answer')" in source
    assert "reference_answer" in source


def test_conversation_history_exposes_versioned_rename_action():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "student_assistant_home.css").read_text(encoding="utf-8")

    assert "function renameSavedConversation" in source
    assert "重命名会话：" in source
    assert "JSON.stringify({title: title, version: version})" in source
    assert ".assistant-history-rename" in css


def test_student_workspace_has_only_one_bottom_composer_with_inline_attachment():
    html = (ROOT / "templates" / "_assistant.html").read_text(encoding="utf-8")
    form_start = html.index('<form class="assistant-form"')
    form_end = html.index('</form>', form_start)
    form = html[form_start:form_end]

    assert '<div class="assistant-input-shell">' in form
    assert form.index('id="assistant-image-composer"') < form.index('id="assistant-input"')
    assert 'id="assistant-task-categories"' not in form
    assert 'id="assistant-home-attach"' in form


def test_attaching_a_picture_never_auto_selects_a_required_skill():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    attach_start = source.index("function openImageSolve()")
    attach_end = source.index("function showImageStatus", attach_start)
    attach = source[attach_start:attach_end]
    preparation_start = source.index("async function setAssistantImage")
    preparation_end = source.index("function invalidateImageSolveDraft", preparation_start)
    preparation = source[preparation_start:preparation_end]

    assert "selectStudentSkill" not in attach
    assert "selectStudentSkill" not in preparation
    assert "const imageSolvePending = pageMode && hasImageAttachment" in source
    assert "if (imageFile && !(selectedSkill" in source


def test_multi_image_composer_is_opt_in_and_starts_with_provider_safe_ui(teaching_app, client_for):
    teaching_app.config["STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED"] = False
    default_html = client_for(3).get("/student").get_data(as_text=True)
    assert 'data-multi-image-enabled="0"' in default_html
    assert 'id="assistant-image-file"' in default_html
    assert 'id="assistant-image-file" accept="image/png,image/jpeg,image/webp" multiple' not in default_html

    teaching_app.config["STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED"] = True
    enabled_html = client_for(3).get("/student").get_data(as_text=True)
    assert 'data-multi-image-enabled="1"' in enabled_html
    assert 'id="assistant-image-file" accept="image/png,image/jpeg,image/webp" multiple' in enabled_html
    assert 'id="assistant-image-batch-preview"' in enabled_html
    assert '最多 10 张' in enabled_html


def test_multi_image_production_flag_is_explicit_in_compose_but_code_default_stays_off():
    config = (ROOT / "config.py").read_text(encoding="utf-8")
    production = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    branch = (ROOT / "docker-compose.branch.yml").read_text(encoding="utf-8")

    assert '"STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED", "0"' in config
    assert 'STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED: "1"' in production
    assert 'STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED: "1"' in branch
    assert 'STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED: "0"' in production
    assert 'STUDENT_IMAGE_SOLVE_TEST_THINKING_MODES_ENABLED: "0"' in branch
    assert 'STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS: "2048"' in production
    assert 'STUDENT_IMAGE_SOLVE_TEST_MAX_TOKENS: "2048"' in branch
    assert "DEBUG_DB_API: 1" not in branch
    branch_workflow = (ROOT / ".github" / "workflows" / "deploy-branch.yml").read_text(
        encoding="utf-8")
    assert "export DEBUG_DB_API=1" not in branch_workflow


def test_multi_image_preparation_stays_local_and_does_not_enable_single_image_send():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    start = source.index("async function setAssistantImageFiles")
    end = source.index("async function setAssistantImage(file)", start)
    batch = source[start:end]

    assert "compressImageLocally(item.file, perImageTarget)" in batch
    assert "URL.createObjectURL" in batch
    assert "fetch(" not in batch
    assert "if (selectedFiles.length === 1)" in batch
    assert "if (!multiImageEnabled)" in batch
    assert "isImagePreparing = false;\n      renderImageBatchAttachments();" in batch
    assert "isImagePreparing = false;\n    renderImageBatchAttachments();" in batch
    assert "function moveImageBatchItem(from, to)" in source
    assert "Alt+ArrowUp Alt+ArrowDown" in source
    assert "const multiBatchPending = multiImageEnabled && imageBatchFiles.length > 1" in source
    assert "? (multiBatchPending ? !isImagePreparing : (!imageSolveDraft || hasDraft))" in source
    assert "if (selectedFiles.length > 10)" in batch
    assert "const perImageTarget = Math.min(900 * 1024, Math.floor(maxBytes * 0.82))" in batch
    assert "const batchTarget = Math.min(30 * 1024 * 1024, maxBytes * 3)" in batch
    assert "if (prepared.size > maxBytes)" in batch
    assert "if (totalPreparedBytes > batchTarget)" in batch
    assert "批次图片总量超过当前上限" in batch


def test_multi_image_batch_uses_quota_and_two_workers_without_persisting_image_bytes():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    start = source.index("async function sendAssistantImageBatch")
    end = source.index("async function send()", start)
    batch = source[start:end]

    assert "loadStudentWorkspace(true)" in batch
    assert "items = allItems.slice(0, remaining)" in batch
    assert "Array.from({length: Math.min(2, total)}, worker)" in batch
    assert "item.abortController = new AbortController()" in batch
    assert "batchController.signal.addEventListener('abort'" in batch
    assert "item.abortController.abort()" in source
    assert "item.state = 'cancelled'" in source
    assert "await analyzeImageQuestion(item.prompt, submission" in batch
    assert "while (!batchController.signal.aborted && nextIndex < items.length)" in batch
    assert "image_batch_total: total" in batch
    assert "appendTransientImageStrip(userNode, items)" in batch
    assert "imageBatchFiles = allItems.filter(function (item) { return keep.has(item); })" in batch
    assert "imageBatchFiles.length > 1" in batch
    assert "imageBatchFiles.length === 1" in batch
    assert "assistantMessage.image_batch_position = batchItem.index" in source
    assert "body.insertBefore(streamCard.node.parentNode, batchItem.pendingRow)" in source
    assert "const publicError = batchItem" in source
    assert "if (!batchItem && !retry && text && input && !input.value)" in source
    assert "retrySelectionIsCurrent = state && state.batchItem" in source
    assert "if (batchItem && batchItem.file && button._imageSolveRetryState.imageFile === batchItem.file) return" in source
    assert "batchItem.state = error && error.name === 'AbortError' ? 'cancelled' : 'error'" in source
    assert "localStorage" not in batch and "sessionStorage" not in batch


def test_image_analysis_keeps_visible_wait_status_until_public_stream_content_arrives():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "student_assistant_home.css").read_text(encoding="utf-8")
    start = source.index("async function analyzeImageQuestion")
    end = source.index("async function saveImageSolveDraft", start)
    image_flow = source[start:end]

    assert "pending('正在分析这张题目图片…', pendingMessage)" in image_flow
    assert "pendingMessage = batchItem" in image_flow
    assert "'正在连接图片分析服务…'" in image_flow
    assert "updatePendingStatus(dot, event.message || '正在分析图片并准备公开解答…')" in image_flow
    assert "模型仍在分析题目，已等待 ' + elapsedSeconds" in image_flow
    assert "updatePendingStatus(dot, message)" in image_flow
    assert ".assistant-pending-message" in css


def test_workspace_csp_allows_blob_image_preview_without_weakening_other_sources(client_for):
    response = client_for(3).get("/student")
    policy = response.headers.get("Content-Security-Policy", "")

    assert response.status_code == 200
    assert "img-src 'self' data: blob:" in policy
    assert "script-src 'self'" in policy
    assert "object-src 'none'" in policy


def test_chat_practice_natural_skip_advances_without_another_command():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")

    assert "if (revealed && activeChatPractice" in source
    assert "await advanceChatPractice(sessionId)" in source
    assert "(isPracticeNextIntent(content) || isPracticeSkipIntent(content))" in source


def test_teacher_and_admin_assistants_do_not_render_student_picker(client_for):
    pages = (
        client_for(2).get("/teacher", follow_redirects=True),
        client_for(1).get("/admin/users"),
    )

    for response in pages:
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="assistant"' in html
        assert 'data-mode="floating"' in html
        assert 'id="assistant-skill-toggle"' not in html
        assert 'id="assistant-skill-menu"' not in html
        assert 'id="assistant-home-attach"' not in html
        assert 'data-student-assistant-home' not in html


def test_student_chat_revises_and_saves_active_image_draft_contract():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")

    # 学生每条消息都带上当前题图草稿 token，并在回答结束后应用修订/保存动作
    assert "payload.draft_token = imageSolveDraft.token" in source
    assert "applyImageSolveChatResult(data.image_solve)" in source
    assert "function applyImageSolveChatResult" in source
    assert "imageSolveDraft.message.image_solve_analysis = result.analysis" in source
    assert "pendingImageSolveSave = true" in source
    assert "saveImageSolveDraft(imageSolveDraft.token, null, null)" in source
    # 保存按钮改用最新签名，避免对话修订后仍用旧 token
    assert "saveImageSolveDraft(currentDraft.token, button, batchItem)" in source


def test_image_solve_card_shows_self_check_and_revision_marks():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")

    # 自检结论与「AI 修订·未核验」都要出现在题卡摘要里，保存前学生能看到
    assert "'**AI 自检：** '" in source
    assert "'**AI 修订 · 未核验：**" in source
    assert "修订内容没有重新核验" in source
    assert "analysis.self_check" in source


def test_copy_converts_rendered_katex_back_to_tex_source():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")

    # 直接复制 KaTeX 的 DOM 会带出 MathML 和排版节点，复制时换回 $...$ 源码
    assert 'annotation[encoding="application/x-tex"]' in base
    assert "event.clipboardData.setData('text/plain', text)" in base
    assert "if (!holder.querySelector('.katex')) return;" in base


def test_image_solve_stream_shows_reasoning_progress_and_deep_mode_badge():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")

    # 题干放大到 2048 长边，质地下限抬高，给上下标和分数线留出余量
    assert "const IMAGE_MAX_EDGE = 2048;" in source
    assert "const qualities = [IMAGE_JPEG_QUALITY, 0.76, 0.72];" in source
    # 推理阶段没有正文，必须单独提示，否则学生看到的是长时间静默
    assert "} else if (event.type === 'thinking') {" in source
    assert "模型正在推理，已思考 " in source
    assert "scheduleVisibleWaitNotice(1200);" in source
    assert "综合题 · 深度推理（已让模型先推理再作答，耗时更长）" in source
    # 普通对话流也要处理推理阶段：先出一个带秒数的提示，避免看起来卡住
    assert "function scheduleChatWaitNotice(delay) {" in source
    assert "if (abortController) scheduleChatWaitNotice();" in source
    assert "scheduleChatWaitNotice(1200);" in source


def test_image_solve_cross_check_renders_latex_and_token_usage():
    source = (ROOT / "static" / "assistant.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "assistant_workflows.css").read_text(encoding="utf-8")

    # 终审回文按 Markdown + KaTeX 渲染，并兼容 \(...\)、\[...\] 定界符
    assert "reason.innerHTML = renderMarkdown(normalizeDelimitedLatex(String(review.reason)))" in source
    assert "function normalizeDelimitedLatex(text) {" in source
    # 两路解答与终审各带一行 token 消耗小字，没有数字时不显示
    assert "function imageSolveUsageText(usage) {" in source
    assert "summary.appendChild(usage);" in source
    assert "imageSolveUsageLine(review.usage)" in source
    assert ".assistant-image-solve-cross-usage{" in styles
