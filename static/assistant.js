// 右下角数字助手（管理员/老师/学生共用）：保持当前标签页内的对话上下文（sessionStorage）
// 桌面端支持拖拽左上/左下角调整尺寸；提供 15/18 两档字号；回答按 Markdown + LaTeX 渲染。
(function () {
  const root = document.getElementById('assistant');
  if (!root) return;

  const fab = document.getElementById('assistant-fab');
  const panel = document.getElementById('assistant-panel');
  const body = document.getElementById('assistant-body');
  const form = document.getElementById('assistant-form');
  const input = document.getElementById('assistant-input');
  const sendBtn = document.getElementById('assistant-send');
  const pageMode = root.dataset.mode === 'page' && root.dataset.role === 'student';
  const multiImageEnabled = pageMode && root.dataset.multiImageEnabled === '1';
  const resetBtn = document.getElementById('assistant-reset');
  const closeBtn = document.getElementById('assistant-close');
  const fontButtons = Array.from(document.querySelectorAll('.assistant-font-choice'));
  const resizeHandles = Array.from(document.querySelectorAll('.assistant-resize[data-anchor]'));
  const callout = document.getElementById('assistant-callout');
  const csrf = document.querySelector('meta[name="csrf-token"]');
  const user = root.dataset.user || 'me';
  const key = 'gradelogy.assistant.' + user;
  const seenKey = 'gradelogy.assistant.seen.' + user;
  const sizeKey = 'gradelogy.assistant.size.' + user;
  const fontKey = 'gradelogy.assistant.font.' + user;
  const hintText = root.dataset.hint || '可以问我系统怎么用，或查询你的数据。';
  const modelLabel = document.getElementById('assistant-model');
  const contextLabel = document.getElementById('assistant-question-label');
  const contextClear = document.getElementById('assistant-question-clear');
  const memoryCardsBtn = document.getElementById('assistant-memory-cards');
  const subjectSelect = document.getElementById('assistant-subject-select');
  const analyzeSubjectBtn = document.getElementById('assistant-analyze-subject');
  const generateVariantsBtn = document.getElementById('assistant-generate-variants');
  const variantSettings = document.getElementById('assistant-variant-settings');
  const variantQuestionType = document.getElementById('assistant-variant-question-type');
  const variantDifficulty = document.getElementById('assistant-variant-difficulty');
  const variantCount = document.getElementById('assistant-variant-count');
  const openQuestionBtn = document.getElementById('assistant-open-question');
  const variantsUnavailable = document.getElementById('assistant-variant-unavailable');
  const imageFileInput = document.getElementById('assistant-image-file');
  const imageComposer = document.getElementById('assistant-image-composer');
  const imageDrop = document.getElementById('assistant-image-drop');
  const imageChooseBtn = document.getElementById('assistant-image-choose');
  const imagePreview = document.getElementById('assistant-image-preview');
  const imageBatchPreview = document.getElementById('assistant-image-batch-preview');
  const imageBatchCount = document.getElementById('assistant-image-batch-count');
  const imagePreviewImg = document.getElementById('assistant-image-preview-img');
  const imageName = document.getElementById('assistant-image-name');
  const imageRemoveBtn = document.getElementById('assistant-image-remove');
  const imageCourseWrap = document.getElementById('assistant-image-course-wrap');
  const imageCourseSelect = document.getElementById('assistant-image-course');
  const imageNote = document.getElementById('assistant-image-note');
  const imageStatus = document.getElementById('assistant-image-status');
  const pageAttachButton = document.getElementById('assistant-home-attach');
  const imageOptionsToggle = document.getElementById('assistant-image-options-toggle');
  const imageCaptureMenu = document.getElementById('assistant-image-capture-menu');
  const imageCaptureOption = document.getElementById('assistant-image-capture-option');
  const assistantTaskCategories = document.getElementById('assistant-task-categories');
  const assistantTaskCategoryButtons = Array.from(document.querySelectorAll('[data-assistant-category]'));
  const conversationSidebar = document.getElementById('assistant-history-sidebar');
  const conversationList = document.getElementById('assistant-history-list');
  const conversationNewButton = document.getElementById('assistant-new-conversation');
  const conversationToggleButton = document.getElementById('assistant-history-toggle');
  const skillToggle = document.getElementById('assistant-skill-toggle');
  const skillMenu = document.getElementById('assistant-skill-menu');
  const skillSearch = document.getElementById('assistant-skill-search');
  const skillListbox = document.getElementById('assistant-skill-listbox');
  const skillMenuStatus = document.getElementById('assistant-skill-menu-status');
  const selectedSkillBox = document.getElementById('assistant-selected-skill');
  const selectedSkillLabel = document.getElementById('assistant-selected-skill-label');
  const skillChangeButton = document.getElementById('assistant-skill-change');
  const skillRemoveButton = document.getElementById('assistant-skill-remove');
  const skillParametersBox = document.getElementById('assistant-skill-parameters');
  const skillFeedback = document.getElementById('assistant-skill-feedback');
  let studentSkills = [];
  let selectedSkill = null;
  let selectedSkillAlias = '';
  let selectedSkillTokenText = '';
  let selectedSkillTokenStart = -1;
  let selectedSkillValues = {};
  let skillRegistryLoading = null;
  let skillRegistryLoaded = false;
  let skillPickerOpen = false;
  let skillPickerFromMention = false;
  let skillPickerRange = null;
  let skillPickerQuery = '';
  let filteredSkillIndexes = [];
  let activeSkillIndex = -1;
  let isComposing = false;
  let isAssistantBusy = false;
  let activeGenerationController = null;
  let pendingSkillWorkflowSubmission = null;
  const CHAT_TOOL_SKILL_IDS = new Set([
    'wrong_question_review', 'subject_weakness', 'similar_questions',
    'homework_tasks', 'library_lookup'
  ]);
  const WORKFLOW_API_SKILL_IDS = new Set([
    'capture_wrong_question', 'solve_image_question', 'memory_card'
  ]);
  const IMAGE_WORKFLOW_SKILL_IDS = new Set(['capture_wrong_question', 'solve_image_question']);
  function isChatToolSkill(skill) {
    return !!(skill && CHAT_TOOL_SKILL_IDS.has(skill.id) && !WORKFLOW_API_SKILL_IDS.has(skill.id));
  }
  function fitAssistantInput() {
    if (!input || root.dataset.role !== 'student') return;
    const maxHeight = 180;
    input.style.height = 'auto';
    const height = Math.min(maxHeight, input.scrollHeight || maxHeight);
    input.style.height = height + 'px';
    input.style.overflowY = input.scrollHeight > maxHeight ? 'auto' : 'hidden';
  }
  const contextKey = key + '.question';
  const conversationKey = key + '.conversation_id';
  const conversationVersionKey = key + '.conversation_version';
  const conversationsEndpoint = root.dataset.conversationsUrl || '';
  const conversationEndpointTemplate = root.dataset.conversationUrlTemplate || '';
  const practiceOptionsEndpoint = root.dataset.practiceOptionsUrl || '';
  const practiceStartEndpoint = root.dataset.practiceStartUrl || '';
  const practiceCurrentEndpointTemplate = root.dataset.practiceCurrentUrlTemplate || '';
  const practiceAnswerEndpointTemplate = root.dataset.practiceAnswerUrlTemplate || '';
  const practiceEndEndpointTemplate = root.dataset.practiceEndUrlTemplate || '';
  let conversationId = null;
  let conversationVersion = null;
  let historySaveTimer = null;
  let historySavePromise = null;
  let historyNeedsSave = false;
  let historyLastSaveFailed = false;
  let historyListLoading = false;
  let historyListNeedsReload = false;
  let historySaveRevision = 0;
  let historySaveConflict = false;
  try {
    const storedConversationId = Number(sessionStorage.getItem(conversationKey));
    conversationId = Number.isSafeInteger(storedConversationId) && storedConversationId > 0
      ? storedConversationId : null;
  } catch (e) { conversationId = null; }
  try {
    const storedVersion = Number(sessionStorage.getItem(conversationVersionKey));
    conversationVersion = Number.isSafeInteger(storedVersion) && storedVersion > 0
      ? storedVersion : null;
  } catch (e) { conversationVersion = null; }
  let questionContext = null;
  let activeChatPractice = null;
  let imageFile = null;
  let imageBatchFiles = [];
  let imageObjectUrl = '';
  let imageSolveDraft = null;
  let imageSolveNeedsClarification = false;
  let pendingImageSolveSave = false;
  let imageCompressionNotice = '';
  let imagePreparationMetrics = null;
  let isImagePreparing = false;
  let imageSelectionGeneration = 0;
  let studentWorkspace = null;
  let selectedWrongQuestions = new Map();
  try { questionContext = JSON.parse(sessionStorage.getItem(contextKey) || 'null'); } catch (e) { /* 忽略无效状态 */ }

  function sameOriginPath(raw, pathPattern) {
    if (typeof raw !== 'string' || !raw.trim() || /[\\\u0000-\u001f\u007f]/.test(raw)) return '';
    try {
      const url = new URL(raw, window.location.href);
      if (url.origin !== window.location.origin || url.username || url.password
          || url.search || url.hash || !pathPattern.test(url.pathname)) return '';
      return url.origin + url.pathname;
    } catch (e) { return ''; }
  }

  function conversationsUrl() {
    return sameOriginPath(root.dataset.conversationsUrl,
      /^\/student\/assistant\/conversations$/);
  }

  function practiceOptionsUrl() {
    return sameOriginPath(practiceOptionsEndpoint,
      /^\/student\/assistant\/practice\/options$/);
  }

  function practiceStartUrl() {
    return sameOriginPath(practiceStartEndpoint,
      /^\/student\/assistant\/practice\/start$/);
  }

  function practiceSessionUrl(template, sessionId, action) {
    const id = Number(sessionId);
    if (!Number.isSafeInteger(id) || id <= 0) return '';
    const base = sameOriginPath(template, /^\/student\/assistant\/practice\/0\/(?:current|answer|end)$/);
    if (!base || base.slice(-action.length - 1) !== '/' + action) return '';
    const path = base.replace('/0/', '/' + id + '/');
    return sameOriginPath(path, new RegExp('^/student/assistant/practice/' + id
      + '/' + action + '$'));
  }

  function conversationUrl(conversationID) {
    const id = Number(conversationID);
    if (!Number.isSafeInteger(id) || id < 1) return '';
    const template = sameOriginPath(root.dataset.conversationUrlTemplate,
      /^\/student\/assistant\/conversations\/0$/);
    return template ? template.replace(/\/0$/, '/' + id) : '';
  }

  function storeConversationIdentity(id, version) {
    conversationId = Number.isSafeInteger(Number(id)) && Number(id) > 0 ? Number(id) : null;
    conversationVersion = Number.isSafeInteger(Number(version)) && Number(version) > 0
      ? Number(version) : null;
    try {
      if (conversationId) sessionStorage.setItem(conversationKey, String(conversationId));
      else sessionStorage.removeItem(conversationKey);
      if (conversationVersion) sessionStorage.setItem(conversationVersionKey, String(conversationVersion));
      else sessionStorage.removeItem(conversationVersionKey);
    } catch (e) { /* 隐私模式忽略本地身份缓存 */ }
  }

  function ensureConversationVersion() {
    if (!conversationId || Number.isSafeInteger(conversationVersion)) return true;
    historySaveConflict = true;
    historyNeedsSave = true;
    historyLastSaveFailed = true;
    showConversationConflictStatus(
      '此本地会话没有可验证的版本号；为防止覆盖服务器内容，请重新打开或另存为新会话。');
    return false;
  }

  const VARIANTS_PATH = /^\/student\/wrong-question\/(?:homework|bank|school|manual)\/[1-9]\d*\/variants$/;
  const QUESTION_PATH = /^\/student\/wrong-question\/(?:homework|bank|school|manual)\/[1-9]\d*$/;
  const SAVE_TEMPLATE_PATH = /^\/student\/practice-questions\/0\/save$/;
  const PRACTICE_PATH = /^\/student\/practice-questions\/?$/;
  function normalizeQuestionContext(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const variantsUrl = sameOriginPath(value.variantsUrl, VARIANTS_PATH);
    const saveUrlTemplate = sameOriginPath(value.saveUrlTemplate, SAVE_TEMPLATE_PATH);
    const practiceUrl = sameOriginPath(value.practiceUrl, PRACTICE_PATH);
    const questionUrl = sameOriginPath(value.url, QUESTION_PATH);
    const questionMatch = questionUrl && /^\/student\/wrong-question\/(homework|bank|school|manual)\//.exec(
      new URL(questionUrl).pathname);
    const sourceLabels = {homework: '作业错题', bank: '题库收录', school: '校内真题', manual: '自主录题'};
    const authorized = variantsUrl && saveUrlTemplate && practiceUrl && questionUrl
      && variantsUrl.slice(0, -'/variants'.length) === questionUrl;
    return {
      url: typeof value.url === 'string' ? value.url : '',
      material: typeof value.material === 'string' ? value.material : '库内题目',
      no: typeof value.no === 'string' ? value.no : '',
      part_no: typeof value.part_no === 'string' ? value.part_no : '',
      subject: typeof value.subject === 'string' ? value.subject : '',
      source_label: (typeof value.source_label === 'string' && value.source_label)
        || (questionMatch ? sourceLabels[questionMatch[1]] : ''),
      tags: Array.isArray(value.tags) ? value.tags.filter(function (tag) { return typeof tag === 'string'; }) : [],
      variantsUrl: authorized ? variantsUrl : '',
      saveUrlTemplate: authorized ? saveUrlTemplate : '',
      practiceUrl: authorized ? practiceUrl : ''
    };
  }
  questionContext = normalizeQuestionContext(questionContext);
  try { sessionStorage.setItem(contextKey, JSON.stringify(questionContext)); } catch (e) { /* 忽略 */ }

  const VARIANT_QUESTION_TYPES = ['mixed', 'grammar', 'word_bank', 'cloze', 'reading', 'zh_to_en'];
  const VARIANT_DIFFICULTIES = ['easier', 'similar', 'harder'];
  function isEnglishQuestion(context) {
    return !!(context && /^(?:(?:初中|高中))?(?:英语|english)$/i.test(context.subject.trim()));
  }
  function selectedVariantSettings() {
    if (!variantQuestionType || !variantDifficulty || !variantCount) return null;
    const questionType = variantQuestionType.value;
    const difficulty = variantDifficulty.value;
    const countValue = variantCount.value;
    const count = Number(countValue);
    if (!VARIANT_QUESTION_TYPES.includes(questionType)
        || !VARIANT_DIFFICULTIES.includes(difficulty)
        || !/^[1-5]$/.test(countValue) || !Number.isInteger(count) || count < 1 || count > 5) return null;
    return {question_type: questionType, difficulty: difficulty, count: count};
  }
  function updateVariantButton() {
    const settings = selectedVariantSettings();
    if (!generateVariantsBtn) return;
    if (settings) generateVariantsBtn.textContent = '生成 ' + settings.count + ' 道英语变式';
    const currentResults = questionContext && variantResults
      && variantResults.variantsUrl === questionContext.variantsUrl ? variantResults : null;
    generateVariantsBtn.disabled = !questionContext || !questionContext.variantsUrl || !settings
      || !!(currentResults && (currentResults.generating || currentResults.savingAll
        || currentResults.items.some(function (item) { return item.saving; })));
  }

  function showQuestionContext() {
    if (!contextLabel) return;
    contextLabel.textContent = questionContext
      ? '当前讨论：' + questionContext.material + ' 第 ' + questionContext.no + ' 题'
        + (questionContext.part_no ? ' · 小问 ' + questionContext.part_no : '')
        + (questionContext.subject ? ' · ' + questionContext.subject : '')
        + (Array.isArray(questionContext.tags) && questionContext.tags.length ? ' · ' + questionContext.tags.slice(0, 3).join('、') : '')
        + '（' + (questionContext.source_label || '库内题目') + '）'
      : '可讨论学科知识与解题方法；涉及卷内题时请说明试卷特征、题号或小问。';
    if (contextClear) contextClear.hidden = !questionContext;
    if (openQuestionBtn) {
      const questionPage = questionContext && sameOriginPath(questionContext.url, QUESTION_PATH);
      const currentPage = sameOriginPath(window.location.pathname, QUESTION_PATH);
      openQuestionBtn.hidden = !questionPage || questionPage === currentPage;
    }
    if (memoryCardsBtn) {
      memoryCardsBtn.hidden = !(root.dataset.role === 'student'
        && questionContext && sameOriginPath(questionContext.url, QUESTION_PATH));
    }
    const canGenerateVariants = root.dataset.role === 'student'
      && questionContext && questionContext.variantsUrl
      && questionContext.saveUrlTemplate && questionContext.practiceUrl
      && isEnglishQuestion(questionContext);
    if (generateVariantsBtn) generateVariantsBtn.hidden = !canGenerateVariants;
    if (variantSettings) variantSettings.hidden = !canGenerateVariants;
    updateVariantButton();
    if (variantsUnavailable) {
      const wrongQuestionPath = questionContext && sameOriginPath(questionContext.url, QUESTION_PATH);
      const english = isEnglishQuestion(questionContext);
      variantsUnavailable.hidden = !(root.dataset.role === 'student' && wrongQuestionPath
        && !english && !questionContext.variantsUrl);
    }
  }
  let variantResults = null;
  let variantNotice = '';
  let variantOutputNode = null;
  let cardSuggestionState = null;
  let cardOutputNode = null;
  function setQuestionContext(value, bridge) {
    const previousUrl = questionContext && questionContext.url;
    const next = value ? Object.assign({}, value, {
      variantsUrl: bridge ? bridge.variantsUrl : '',
      saveUrlTemplate: bridge ? bridge.saveUrlTemplate : '',
      practiceUrl: bridge ? bridge.practiceUrl : ''
    }) : null;
    questionContext = normalizeQuestionContext(next);
    if (!questionContext || previousUrl !== questionContext.url) cardSuggestionState = null;
    if (!questionContext || !questionContext.variantsUrl
        || !variantResults || variantResults.variantsUrl !== questionContext.variantsUrl) {
      variantResults = null;
      variantNotice = '';
    }
    try { sessionStorage.setItem(contextKey, JSON.stringify(questionContext)); } catch (e) { /* 忽略 */ }
    showQuestionContext();
    if (pageMode) updateSkillComposerUI();
    if (body) {
      appendVariantOutput();
      appendCardSuggestionOutput();
    }
  }
  async function loadModel() {
    if (!modelLabel) return;
    try {
      const response = await fetch('/assistant/config', { cache: 'no-store' });
      if (!response.ok) throw new Error('配置不可用');
      const config = await response.json();
      modelLabel.textContent = '当前配置：' + (config.model || '未配置');
    } catch (e) { modelLabel.textContent = '当前模型：暂无法读取'; }
  }
  async function loadStudentWorkspace(forceRefresh) {
    if (root.dataset.role !== 'student' || (studentWorkspace && !forceRefresh)) return studentWorkspace;
    const endpoint = sameOriginPath(root.dataset.studentContextUrl, /^\/student\/assistant\/context$/);
    if (!endpoint) return null;
    try {
      const response = await fetch(endpoint, {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok) throw new Error('暂时无法读取你的课程列表');
      const data = await response.json();
      studentWorkspace = {
        courses: Array.isArray(data.courses) ? data.courses.filter(function (course) {
          return course && Number.isSafeInteger(Number(course.id)) && Number(course.id) > 0
            && typeof course.name === 'string';
        }) : [],
        subjects: Array.isArray(data.subjects) ? data.subjects.filter(function (subject) {
          return typeof subject === 'string' && subject.trim();
        }) : [],
        maxUploadMb: Number.isFinite(Number(data.max_upload_mb))
          ? Math.max(1, Number(data.max_upload_mb)) : 20,
        imageSolveLimitPerMinute: Number.isSafeInteger(Number(data.image_solve_limit_per_minute))
          ? Math.max(1, Number(data.image_solve_limit_per_minute)) : 3,
        imageSolveRemaining: Number.isSafeInteger(Number(data.image_solve_remaining))
          ? Math.max(0, Number(data.image_solve_remaining)) : 0
      };
      if (imageCourseSelect) {
        imageCourseSelect.replaceChildren();
        if (pageMode) {
          const placeholder = document.createElement('option');
          placeholder.value = '';
          placeholder.textContent = '请选择课程…';
          imageCourseSelect.appendChild(placeholder);
        }
        studentWorkspace.courses.forEach(function (course) {
          const option = document.createElement('option');
          option.value = String(course.id);
          option.textContent = course.name + (course.subject ? ' · ' + course.subject : '');
          imageCourseSelect.appendChild(option);
        });
      }
      if (subjectSelect) {
        const placeholder = subjectSelect.querySelector('option[value=""]');
        subjectSelect.replaceChildren();
        if (placeholder) subjectSelect.appendChild(placeholder);
        else {
          const option = document.createElement('option');
          option.value = '';
          option.textContent = '选择学科…';
          subjectSelect.appendChild(option);
        }
        studentWorkspace.subjects.forEach(function (subject) {
          const option = document.createElement('option');
          option.value = subject;
          option.textContent = subject;
          subjectSelect.appendChild(option);
        });
      }
      if (analyzeSubjectBtn) analyzeSubjectBtn.disabled = !studentWorkspace.subjects.length;
      if (imageChooseBtn) imageChooseBtn.disabled = false;
      if (imageDrop) imageDrop.removeAttribute('aria-disabled');
      if (pageMode) updateSkillComposerUI();
      return studentWorkspace;
    } catch (error) {
      if (analyzeSubjectBtn) analyzeSubjectBtn.disabled = true;
      if (imageStatus) showImageStatus(error.message || '课程列表暂不可用。', true);
      if (pageMode) updateSkillComposerUI();
      return null;
    }
  }

  function cleanSkillText(value, maxLength) {
    return typeof value === 'string' ? value.trim().slice(0, maxLength || 240) : '';
  }

  function normalizeSkillOption(raw, parameter) {
    function friendlyLabel(value, label) {
      if (parameter && parameter.id === 'source') {
        return {homework: '作业错题', notebook: '题库错题', manual: '自主录题'}[String(value)] || label;
      }
      return label;
    }
    if (typeof raw === 'string' || typeof raw === 'number') {
      const value = String(raw);
      return value ? {value: value, label: friendlyLabel(value, value)} : null;
    }
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    const value = raw.value != null ? raw.value
      : (raw.id != null ? raw.id : (raw.key != null ? raw.key : raw.label));
    const label = cleanSkillText(raw.label || raw.name || raw.title || value, 160);
    return value == null || !label ? null
      : {value: String(value), label: friendlyLabel(value, label)};
  }

  function normalizeSkillDefinition(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)
        || typeof raw.id !== 'string' || !/^[a-z][a-z0-9_]{0,79}$/.test(raw.id)
        || typeof raw.label !== 'string' || !raw.label.trim()) return null;
    const parameters = Array.isArray(raw.parameters) ? raw.parameters.map(function (parameter) {
      if (!parameter || typeof parameter !== 'object' || Array.isArray(parameter)
          || typeof parameter.id !== 'string' || !/^[a-z][a-z0-9_]{0,79}$/.test(parameter.id)
          || typeof parameter.label !== 'string' || !parameter.label.trim()) return null;
      return {
        id: parameter.id,
        label: cleanSkillText(parameter.label, 100),
        type: cleanSkillText(parameter.type, 40).toLowerCase() || 'text',
        required: parameter.required === true,
        options_source: cleanSkillText(parameter.options_source, 120),
        options: Array.isArray(parameter.options) ? parameter.options.map(function (option) {
          return normalizeSkillOption(option, parameter);
        }).filter(Boolean) : [],
        description: cleanSkillText(parameter.description || parameter.validation_hint, 240)
      };
    }).filter(Boolean) : [];
    return {
      id: raw.id,
      label: cleanSkillText(raw.label, 120),
      aliases: Array.isArray(raw.aliases) ? raw.aliases.filter(function (alias) {
        return typeof alias === 'string' && alias.trim();
      }).slice(0, 12).map(function (alias) { return cleanSkillText(alias, 80); }) : [],
      category: cleanSkillText(raw.category, 80) || '学习技能',
      description: cleanSkillText(raw.description, 300),
      parameters: parameters
    };
  }

  async function loadStudentSkills() {
    if (!pageMode) return [];
    if (skillRegistryLoaded) return studentSkills;
    if (skillRegistryLoading) return skillRegistryLoading;
    const endpoint = sameOriginPath(root.dataset.studentSkillsUrl, /^\/student\/assistant\/skills$/);
    if (!endpoint) {
      if (skillMenuStatus) skillMenuStatus.textContent = '学习技能暂不可用；你仍可以直接输入问题。';
      pendingExampleSkillId = '';
      updateSkillComposerUI(false);
      return [];
    }
    skillRegistryLoading = (async function () {
      try {
        const response = await fetch(endpoint, {cache: 'no-store', credentials: 'same-origin',
          headers: {'Accept': 'application/json'}});
        if (!response.ok) throw new Error('暂时无法读取学习技能');
        const data = await response.json();
        studentSkills = Array.isArray(data.skills) ? data.skills.map(normalizeSkillDefinition).filter(Boolean) : [];
        skillRegistryLoaded = true;
        if (skillListbox) skillListbox.setAttribute('aria-busy', 'false');
        if (!studentSkills.length) {
          if (skillMenuStatus) skillMenuStatus.textContent = '暂时没有可用的学习技能；你仍可以直接输入问题。';
        } else if (skillMenuStatus) {
          skillMenuStatus.textContent = '';
        }
        renderSkillOptions();
        if (pendingExampleSkillId) {
          const pending = pendingExampleSkillId;
          pendingExampleSkillId = '';
          const skill = findStudentSkill(pending);
          if (skill) selectStudentSkill(skill, '', null, false);
        }
      } catch (error) {
        if (skillListbox) skillListbox.setAttribute('aria-busy', 'false');
        if (skillMenuStatus) skillMenuStatus.textContent = error.message || '学习技能暂不可用；你仍可以直接输入问题。';
        studentSkills = [];
        skillRegistryLoaded = false;
        pendingExampleSkillId = '';
      } finally {
        skillRegistryLoading = null;
      }
      updateSkillComposerUI();
      return studentSkills;
    })();
    return skillRegistryLoading;
  }

  let pendingExampleSkillId = '';

  function findStudentSkill(id) {
    return studentSkills.find(function (skill) { return skill.id === id; }) || null;
  }

  function normalizedSkillQuery(value) {
    try { return String(value || '').normalize('NFKC').toLocaleLowerCase(); }
    catch (e) { return String(value || '').toLowerCase(); }
  }

  function matchingSkillIndexes(query) {
    const needle = normalizedSkillQuery(query).replace(/^[@＠]/, '').trim();
    return studentSkills.map(function (skill, index) {
      const fields = [skill.label, skill.category, skill.description].concat(skill.aliases || []);
      const matches = !needle || fields.some(function (field) {
        return normalizedSkillQuery(field).indexOf(needle) >= 0;
      });
      return matches ? index : -1;
    }).filter(function (index) { return index >= 0; });
  }

  function renderSkillOptions() {
    if (!skillListbox) return;
    filteredSkillIndexes = matchingSkillIndexes(skillPickerQuery);
    if (activeSkillIndex >= 0 && filteredSkillIndexes.indexOf(activeSkillIndex) < 0) activeSkillIndex = -1;
    skillListbox.replaceChildren();
    const groups = new Map();
    filteredSkillIndexes.forEach(function (index) {
      const skill = studentSkills[index];
      const category = skill.category || '学习技能';
      if (!groups.has(category)) groups.set(category, []);
      groups.get(category).push({skill: skill, index: index});
    });
    let optionPosition = 0;
    groups.forEach(function (items, category) {
      const group = document.createElement('div');
      group.className = 'assistant-skill-group';
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', category);
      const heading = document.createElement('p');
      heading.className = 'assistant-skill-category';
      heading.textContent = category;
      group.appendChild(heading);
      items.forEach(function (item) {
        optionPosition += 1;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'assistant-skill-option';
        button.id = 'assistant-skill-option-' + item.index;
        button.dataset.skillIndex = String(item.index);
        button.setAttribute('role', 'option');
        button.setAttribute('tabindex', '-1');
        button.setAttribute('aria-selected', activeSkillIndex === item.index ? 'true' : 'false');
        button.setAttribute('aria-posinset', String(optionPosition));
        button.setAttribute('aria-setsize', String(filteredSkillIndexes.length));
        const name = document.createElement('strong');
        name.textContent = item.skill.label;
        button.appendChild(name);
        const detail = document.createElement('small');
        const aliases = (item.skill.aliases || []).slice(0, 3).map(function (alias) { return '@' + alias; });
        detail.textContent = aliases.join(' · ') || item.skill.description || item.skill.category;
        button.appendChild(detail);
        button.addEventListener('mouseenter', function () { setActiveSkillOption(item.index); });
        button.addEventListener('click', function () {
          const alias = preferredSkillAlias(item.skill, skillPickerQuery);
          selectStudentSkill(item.skill, alias, skillPickerRange, true);
        });
        group.appendChild(button);
      });
      skillListbox.appendChild(group);
    });
    if (skillMenuStatus) {
      if (!studentSkills.length && skillRegistryLoading) skillMenuStatus.textContent = '正在读取学习技能…';
      else if (!filteredSkillIndexes.length && studentSkills.length) skillMenuStatus.textContent = '没有匹配的学习技能。';
      else if (filteredSkillIndexes.length) skillMenuStatus.textContent = '';
    }
    if (skillToggle) skillToggle.setAttribute('aria-expanded', skillPickerOpen ? 'true' : 'false');
    if (input && pageMode) input.setAttribute('aria-expanded', skillPickerOpen && skillPickerFromMention ? 'true' : 'false');
    if (skillSearch) skillSearch.setAttribute('aria-expanded', skillPickerOpen ? 'true' : 'false');
  }

  function preferredSkillAlias(skill, query) {
    const needle = normalizedSkillQuery(query).replace(/^[@＠]/, '').trim();
    if (needle) {
      const match = (skill.aliases || []).find(function (alias) {
        return normalizedSkillQuery(alias).indexOf(needle) >= 0
          || needle.indexOf(normalizedSkillQuery(alias)) >= 0;
      });
      if (match) return match;
    }
    return (skill.aliases && skill.aliases[0]) || skill.label;
  }

  function setActiveSkillOption(index) {
    if (filteredSkillIndexes.indexOf(index) < 0) return;
    activeSkillIndex = index;
    skillListbox.querySelectorAll('[role="option"]').forEach(function (option) {
      const active = Number(option.dataset.skillIndex) === index;
      option.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    const activeId = 'assistant-skill-option-' + index;
    if (skillPickerFromMention && input) input.setAttribute('aria-activedescendant', activeId);
    if (skillSearch) skillSearch.setAttribute('aria-activedescendant', activeId);
  }

  function activeSkillDefinition() {
    return activeSkillIndex >= 0 ? studentSkills[activeSkillIndex] : null;
  }

  function openSkillPicker(fromMention, query, range) {
    if (!pageMode || !skillMenu || isComposing) return;
    skillPickerOpen = true;
    skillPickerFromMention = !!fromMention;
    skillPickerRange = range || {
      start: input ? input.selectionStart || 0 : 0,
      end: input ? input.selectionEnd || 0 : 0,
      caret: input ? input.selectionEnd || 0 : 0,
      trigger: '@'
    };
    skillPickerQuery = String(query || '');
    activeSkillIndex = -1;
    skillMenu.hidden = false;
    if (skillSearch) skillSearch.value = skillPickerFromMention ? '' : skillPickerQuery;
    renderSkillOptions();
    loadStudentSkills();
    if (skillPickerFromMention && input) {
      input.setAttribute('aria-expanded', 'true');
    } else if (skillSearch) {
      skillSearch.focus();
      skillSearch.select();
    }
  }

  function closeSkillPicker(restoreFocus) {
    if (!skillMenu) return;
    const returnToMention = skillPickerFromMention;
    const savedRange = skillPickerRange;
    skillPickerOpen = false;
    skillPickerFromMention = false;
    skillMenu.hidden = true;
    activeSkillIndex = -1;
    if (input) {
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }
    if (skillSearch) {
      skillSearch.setAttribute('aria-expanded', 'false');
      skillSearch.removeAttribute('aria-activedescendant');
    }
    if (skillToggle) skillToggle.setAttribute('aria-expanded', 'false');
    if (restoreFocus) {
      if (returnToMention && input) {
        input.focus();
        const caret = savedRange && Number.isInteger(savedRange.caret) ? savedRange.caret
          : (savedRange ? savedRange.end : input.selectionEnd);
        if (Number.isInteger(caret)) input.setSelectionRange(caret, caret);
      } else if (skillToggle) skillToggle.focus();
    }
    skillPickerRange = null;
  }

  function mentionAtCaret() {
    if (!input) return null;
    const value = input.value;
    const caret = input.selectionStart == null ? value.length : input.selectionStart;
    const before = value.slice(0, caret);
    const match = /[@＠]([^@＠\s]*)$/.exec(before);
    if (!match) return null;
    const start = caret - match[0].length;
    let end = caret;
    while (end < value.length && !/[\s@＠]/.test(value.charAt(end))) end += 1;
    const previous = start > 0 ? value.charAt(start - 1) : '';
    // Avoid opening on an email address; @ tokens can otherwise appear after punctuation or whitespace.
    if (previous && /[A-Za-z0-9._%+-]/.test(previous)) return null;
    return {start: start, end: end, caret: caret, query: match[1], trigger: value.charAt(start)};
  }

  function insertSkillAlias(alias, range) {
    if (!input) return;
    const value = input.value;
    const start = range && Number.isInteger(range.start) ? range.start : (input.selectionStart || 0);
    const end = range && Number.isInteger(range.end) ? range.end : (input.selectionEnd || start);
    const token = (range && range.trigger === '＠' ? '＠' : '@') + alias;
    const suffix = value.slice(end);
    const punctuationSuffix = /^[,.;:!?，。；！？、)\]}]/.test(suffix);
    const inserted = token + (!suffix || (!/^\s/.test(suffix) && !punctuationSuffix) ? ' ' : '');
    input.value = value.slice(0, start) + inserted + suffix;
    const caret = start + inserted.length;
    selectedSkillTokenText = token;
    selectedSkillTokenStart = start;
    input.focus();
    input.setSelectionRange(caret, caret);
    fitAssistantInput();
  }

  function selectedSkillTokenRange() {
    if (!input || !selectedSkillTokenText) return null;
    const value = input.value;
    let start = selectedSkillTokenStart;
    if (start < 0 || value.slice(start, start + selectedSkillTokenText.length) !== selectedSkillTokenText) {
      const candidates = [];
      let index = value.indexOf(selectedSkillTokenText);
      while (index >= 0) {
        candidates.push(index);
        index = value.indexOf(selectedSkillTokenText, index + 1);
      }
      if (!candidates.length) {
        selectedSkillTokenText = '';
        selectedSkillTokenStart = -1;
        return null;
      }
      const caret = input.selectionStart || 0;
      start = candidates.sort(function (a, b) {
        return Math.abs(a - selectedSkillTokenStart) - Math.abs(b - selectedSkillTokenStart)
          || Math.abs(a - caret) - Math.abs(b - caret);
      })[0];
      selectedSkillTokenStart = start;
    }
    return {start: start, end: start + selectedSkillTokenText.length,
      caret: start + selectedSkillTokenText.length, trigger: selectedSkillTokenText.charAt(0)};
  }

  function composerTextWithoutSkillToken() {
    if (!input) return '';
    const value = input.value;
    const token = selectedSkillTokenRange();
    if (!token) return value.trim();
    const before = value.slice(0, token.start);
    const after = value.slice(token.end).replace(/^[ \t]/, '');
    return (before + after).trim();
  }

  function selectStudentSkill(skill, alias, range, insertToken) {
    if (!pageMode || !skill) return;
    if (insertToken) insertSkillAlias(alias || skill.label, range || skillPickerRange);
    else if (selectedSkill && selectedSkill !== skill) {
      removeSelectedSkill();
    } else if (!selectedSkill) {
      selectedSkillTokenText = '';
      selectedSkillTokenStart = -1;
    }
    closeSkillPicker(false);
    if (selectedSkill !== skill) selectedSkillValues = {};
    selectedSkill = skill;
    selectedSkillAlias = alias || preferredSkillAlias(skill, '');
    if ((skill.id === 'capture_wrong_question' || skill.id === 'solve_image_question')
        && imageComposer) imageComposer.hidden = false;
    if (imageCourseWrap) {
      imageCourseWrap.hidden = !(skill.id === 'capture_wrong_question' && imageFile);
    }
    renderSkillParameterSlots();
    updateSkillComposerUI(false);
  }

  function removeSelectedSkill() {
    const tokenRange = selectedSkillTokenRange();
    if (input && tokenRange) {
      const before = input.value.slice(0, tokenRange.start);
      const after = input.value.slice(tokenRange.end).replace(/^[ \t]/, '');
      input.value = before + after;
      const caret = before.length;
      input.focus();
      input.setSelectionRange(caret, caret);
      fitAssistantInput();
    }
    selectedSkill = null;
    selectedSkillAlias = '';
    selectedSkillValues = {};
    selectedSkillTokenText = '';
    selectedSkillTokenStart = -1;
    renderSkillParameterSlots();
    updateSkillComposerUI(false);
  }

  function skillParameters(skill) {
    return skill && Array.isArray(skill.parameters) ? skill.parameters.slice() : [];
  }

  function isCourseParameter(parameter) {
    const id = String(parameter && parameter.id || '').toLowerCase();
    const source = String(parameter && parameter.options_source || '').toLowerCase();
    return /^(?:course|course_id|course_ref)$/.test(id) || source.indexOf('course') >= 0;
  }

  function isSubjectParameter(parameter) {
    const id = String(parameter && parameter.id || '').toLowerCase();
    const source = String(parameter && parameter.options_source || '').toLowerCase();
    return id === 'subject' || source.indexOf('subject') >= 0;
  }

  function isQuestionParameter(parameter) {
    const id = String(parameter && parameter.id || '').toLowerCase();
    const type = String(parameter && parameter.type || '').toLowerCase();
    return /question|wrong_ref|source_ref/.test(id) || /question_ref|question_url/.test(type);
  }

  function isFileParameter(parameter) {
    const id = String(parameter && parameter.id || '').toLowerCase();
    const type = String(parameter && parameter.type || '').toLowerCase();
    return /^(?:file|image|attachment)$/.test(id) || /^(?:file|image|attachment)$/.test(type);
  }

  function isRequiredSkillParameter(skill, parameter) {
    if (parameter.required) return true;
    if (skill && skill.id === 'subject_weakness' && isSubjectParameter(parameter)) return true;
    if (skill && skill.id === 'capture_wrong_question' && isCourseParameter(parameter)) return true;
    if (skill && skill.id === 'memory_card' && isQuestionParameter(parameter)) return true;
    return false;
  }

  function parametersForComposer(skill) {
    const parameters = skillParameters(skill);
    if (skill && skill.id === 'subject_weakness' && !parameters.some(isSubjectParameter)) {
      parameters.push({id: 'subject', label: '学科', type: 'enum', required: true,
        options_source: 'student_assistant_context.subjects', options: []});
    }
    if (skill && skill.id === 'capture_wrong_question'
        && !parameters.some(isCourseParameter)) {
      parameters.push({id: 'course_id', label: '课程', type: 'enum', required: true,
        options_source: 'student_assistant_context.courses', options: []});
    }
    return parameters;
  }

  function skillNeedsQuestion(skill) {
    if (!skill) return false;
    return skill.id !== 'memory_card' && parametersForComposer(skill).some(function (parameter) {
      return isQuestionParameter(parameter) && isRequiredSkillParameter(skill, parameter);
    });
  }

  function currentQuestionPath() {
    return questionContext ? sameOriginPath(questionContext.url, QUESTION_PATH) : '';
  }

  function parameterOptions(parameter) {
    const source = String(parameter.options_source || '').toLowerCase();
    if (isSubjectParameter(parameter)) {
      return studentWorkspace ? studentWorkspace.subjects.map(function (subject) {
        return {value: subject, label: subject};
      }) : [];
    }
    if (isCourseParameter(parameter)) {
      return studentWorkspace ? studentWorkspace.courses.map(function (course) {
        return {value: String(course.id), label: course.name + (course.subject ? ' · ' + course.subject : '')};
      }) : [];
    }
    if (source.indexOf('student_assistant_context.') >= 0 && !parameter.options.length) return [];
    if (String(parameter.id || '').toLowerCase() === 'source') {
      const labels = {homework: '作业错题', notebook: '题库收录', manual: '自主录题'};
      return (parameter.options || []).map(normalizeSkillOption).filter(Boolean).map(function (option) {
        return {value: option.value, label: labels[option.value] || option.label};
      });
    }
    return (parameter.options || []).map(normalizeSkillOption).filter(Boolean);
  }

  function parameterNeedsValue(skill, parameter) {
    // Chat skills are contextual suggestions; missing filters should be clarified
    // in the conversation, not block the composer. Workflow APIs remain explicit.
    return !isChatToolSkill(skill) && isRequiredSkillParameter(skill, parameter);
  }

  function validateSelectedSkill(skill, values) {
    const args = {};
    const missing = [];
    const parameters = parametersForComposer(skill);
    parameters.forEach(function (parameter) {
      const required = parameterNeedsValue(skill, parameter);
      if (isFileParameter(parameter)) {
        if (required && !imageFile) missing.push(parameter.label || '图片');
        return;
      }
      if (isQuestionParameter(parameter)) {
        const ref = currentQuestionPath();
        if (ref) args[parameter.id] = ref;
        else if (required) missing.push(parameter.label || '本人可见题目');
        return;
      }
      if (parameter.type === 'boolean') {
        if (Object.prototype.hasOwnProperty.call(values, parameter.id)) args[parameter.id] = values[parameter.id] === true;
        else if (required) missing.push(parameter.label);
        return;
      }
      const value = values[parameter.id];
      const options = parameterOptions(parameter);
      const hasValue = value != null && String(value).trim() !== '';
      const type = String(parameter.type || '').toLowerCase();
      const source = String(parameter.options_source || '').toLowerCase();
      const expectsOption = ['enum', 'select', 'course', 'subject'].includes(type)
        || isCourseParameter(parameter) || isSubjectParameter(parameter) || source === 'static';
      const optionValid = options.length
        ? options.some(function (option) { return String(option.value) === String(value); })
        : !expectsOption;
      const textValue = typeof value === 'string' ? value.trim() : value;
      const maxLength = parameter.id === 'query' ? 200 : (parameter.id === 'description' ? 1000 : 500);
      const textValid = type !== 'text' || !hasValue
        || (typeof textValue === 'string' && textValue.length <= maxLength
          && !/[\u0000-\u001f\u007f]/.test(textValue));
      if (hasValue && optionValid && textValid) {
        args[parameter.id] = isCourseParameter(parameter) && /^[1-9]\d*$/.test(String(value))
          ? Number(value) : textValue;
      } else if (required) {
        missing.push(parameter.label || '必填项');
      } else if (hasValue && (!optionValid || !textValid)) {
        missing.push(textValid ? (parameter.label || '参数') + '请选择有效选项'
          : (parameter.label || '参数') + '不能超过 ' + maxLength + ' 字');
      }
    });
    if (skill && skill.id === 'capture_wrong_question') {
      if (!imageFile && !missing.some(function (item) { return /图片|文件/.test(item); })) missing.push('题目图片');
      const courseParameter = parameters.find(isCourseParameter);
      if (courseParameter && !args[courseParameter.id]
          && !missing.some(function (item) { return /课程/.test(item); })) missing.push('课程');
      if (!studentWorkspace || !studentWorkspace.courses.length) {
        if (!missing.some(function (item) { return /课程/.test(item); })) missing.push('已加入的课程');
      }
    }
    if (skill && skill.id === 'memory_card' && !cardSuggestionEndpoints()) {
      if (!missing.some(function (item) { return /题/.test(item); })) missing.push('本人可见的当前错题');
    }
    if (!isChatToolSkill(skill) && skillNeedsQuestion(skill) && !currentQuestionPath()
        && !missing.some(function (item) { return /题|question/i.test(item); })) {
      missing.push('本人可见的当前题目');
    }
    return {args: args, missing: missing};
  }

  function renderSkillParameterSlots() {
    if (!skillParametersBox) return;
    skillParametersBox.replaceChildren();
    if (!selectedSkill) {
      skillParametersBox.hidden = true;
      return;
    }
    const parameters = parametersForComposer(selectedSkill);
    const questionCovered = parameters.some(isQuestionParameter);
    parameters.forEach(function (parameter) {
      const wrapper = document.createElement('div');
      wrapper.className = 'assistant-skill-parameter';
      const required = parameterNeedsValue(selectedSkill, parameter);
      if (required) wrapper.classList.add('is-required');
      const label = document.createElement('label');
      label.textContent = parameter.label + (required ? ' *' : '');
      const controlId = 'assistant-skill-parameter-' + parameter.id;
      label.htmlFor = controlId;

      if (isQuestionParameter(parameter)) {
        const question = currentQuestionPath();
        const value = document.createElement('span');
        value.className = 'assistant-question-ref';
        if (question) {
          const title = questionContext && questionContext.material
            ? questionContext.material + (questionContext.no ? ' · 第 ' + questionContext.no + ' 题' : '')
            : '当前本人可见题目';
          value.textContent = '✓ ' + title;
        } else {
          value.textContent = '先从错题本/题目页打开一道题';
          if (required) wrapper.classList.add('is-missing');
        }
        value.id = controlId;
        wrapper.append(label, value);
        skillParametersBox.appendChild(wrapper);
        return;
      }

      if (isFileParameter(parameter)) {
        const value = document.createElement('span');
        value.id = controlId;
        value.className = 'assistant-question-ref';
        value.textContent = imageFile ? (imageFile.name || '已选择图片') : '尚未选择图片';
        if (!imageFile) wrapper.classList.add('is-missing');
        wrapper.append(label, value);
        skillParametersBox.appendChild(wrapper);
        return;
      }

      if (parameter.type === 'boolean') {
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.id = controlId;
        checkbox.checked = selectedSkillValues[parameter.id] === true;
        checkbox.addEventListener('change', function () {
          selectedSkillValues[parameter.id] = checkbox.checked;
          updateSkillSendState();
        });
        wrapper.append(label, checkbox);
        skillParametersBox.appendChild(wrapper);
        return;
      }

      const type = String(parameter.type || 'text').toLowerCase();
      const options = parameterOptions(parameter);
      if (type === 'enum' || type === 'select' || type === 'course' || type === 'subject' || options.length) {
        const select = document.createElement('select');
        select.id = controlId;
        select.setAttribute('aria-label', parameter.label + (required ? '（必填）' : '（可选）'));
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = required ? '请选择…' : '不指定';
        select.appendChild(placeholder);
        options.forEach(function (item) {
          const option = document.createElement('option');
          option.value = String(item.value);
          option.textContent = item.label;
          select.appendChild(option);
        });
        select.value = selectedSkillValues[parameter.id] == null ? '' : String(selectedSkillValues[parameter.id]);
        select.disabled = options.length === 0;
        select.dataset.noOptions = options.length ? 'false' : 'true';
        select.addEventListener('change', function () {
          selectedSkillValues[parameter.id] = select.value;
          if (isCourseParameter(parameter) && imageCourseSelect) imageCourseSelect.value = select.value;
          updateSkillSendState();
        });
        wrapper.append(label, select);
      } else {
        const inputControl = document.createElement('input');
        inputControl.type = type === 'number' ? 'number' : 'text';
        inputControl.id = controlId;
        inputControl.maxLength = parameter.id === 'query' ? 200
          : (parameter.id === 'description' ? 1000 : 500);
        inputControl.value = selectedSkillValues[parameter.id] == null ? '' : String(selectedSkillValues[parameter.id]);
        inputControl.setAttribute('aria-label', parameter.label + (required ? '（必填）' : '（可选）'));
        inputControl.placeholder = required ? '填写' + parameter.label : '可选';
        inputControl.addEventListener('input', function () {
          selectedSkillValues[parameter.id] = inputControl.value;
          updateSkillSendState();
        });
        wrapper.append(label, inputControl);
      }
      skillParametersBox.appendChild(wrapper);
    });

    if (selectedSkill.id === 'memory_card' && !questionCovered) {
      const wrapper = document.createElement('div');
      wrapper.className = 'assistant-skill-parameter is-missing';
      const label = document.createElement('span');
      label.textContent = '当前题目 *';
      const value = document.createElement('span');
      value.className = 'assistant-question-ref';
      const question = cardSuggestionEndpoints() ? currentQuestionPath() : '';
      value.textContent = question
        ? '✓ ' + ((questionContext.material || '当前题目') + (questionContext.no ? ' · 第 ' + questionContext.no + ' 题' : ''))
        : '先从错题本/题目页打开一道本人可见题';
      wrapper.classList.toggle('is-missing', !question);
      wrapper.append(label, value);
      if (!question) {
        const link = document.createElement('a');
        link.href = '/student/wrong-questions';
        link.textContent = '打开我的错题本';
        wrapper.appendChild(link);
      }
      skillParametersBox.appendChild(wrapper);
    }

    skillParametersBox.hidden = !parameters.length && selectedSkill.id !== 'memory_card';
  }

  function updateSkillComposerUI(renderSlots) {
    if (!pageMode || !sendBtn) return;
    if (renderSlots !== false) renderSkillParameterSlots();
    if (selectedSkillBox) selectedSkillBox.hidden = !selectedSkill;
    if (selectedSkillLabel) selectedSkillLabel.textContent = selectedSkill
      ? '@' + (selectedSkillAlias || selectedSkill.label) : '';
    const validation = selectedSkill ? validateSelectedSkill(selectedSkill, selectedSkillValues)
      : {args: {}, missing: []};
    if (skillFeedback) {
      if (!selectedSkill) {
        skillFeedback.hidden = true;
        skillFeedback.textContent = '';
        skillFeedback.classList.remove('is-error', 'is-ready');
      } else {
        skillFeedback.hidden = false;
        skillFeedback.classList.remove('is-error', 'is-ready');
        if (isImagePreparing) {
          skillFeedback.textContent = '正在准备图片…';
        } else if (isAssistantBusy) {
          skillFeedback.textContent = '正在发送' + selectedSkill.label + '…';
        } else if (isChatToolSkill(selectedSkill) && validation.missing.length) {
          skillFeedback.textContent = '这是可选上下文；缺少的学科或范围可直接在对话中补充。';
          skillFeedback.classList.add('is-ready');
        } else if (validation.missing.length) {
          skillFeedback.textContent = '还需要：' + validation.missing.join('、');
          skillFeedback.classList.add('is-error');
        } else if (selectedSkill.id === 'memory_card' && !cardSuggestionEndpoints()) {
          skillFeedback.textContent = '请先从错题本或题目页打开一道本人可见的错题；点击发送会提示如何选择。';
          skillFeedback.classList.add('is-error');
        } else if (selectedSkill.id === 'solve_image_question' && !imageSolveDraft) {
          skillFeedback.textContent = '图片已就绪；点击“开始解题”后才会发送给 AI，结果不会自动保存。';
          skillFeedback.classList.add('is-ready');
        } else if (selectedSkill.id === 'solve_image_question' && imageSolveDraft
            && !composerTextWithoutSkillToken()) {
          skillFeedback.textContent = '图片分析已完成；可继续输入问题，或在结果卡单独保存。';
          skillFeedback.classList.add('is-ready');
        } else {
          skillFeedback.textContent = '已准备好；点击发送后才会开始查询。';
          skillFeedback.classList.add('is-ready');
        }
      }
    }
    if (pageAttachButton) {
      pageAttachButton.textContent = '＋';
      pageAttachButton.disabled = isAssistantBusy || isImagePreparing;
    }
    if (imageOptionsToggle) {
      imageOptionsToggle.disabled = isAssistantBusy || isImagePreparing;
    }
    if (imageChooseBtn) imageChooseBtn.disabled = isAssistantBusy || isImagePreparing;
    if (imageRemoveBtn) imageRemoveBtn.disabled = isAssistantBusy || isImagePreparing;
    if (resetBtn) resetBtn.disabled = isAssistantBusy || isImagePreparing;
    if (skillToggle) skillToggle.disabled = isAssistantBusy || isImagePreparing;
    if (skillChangeButton) skillChangeButton.disabled = isAssistantBusy || isImagePreparing;
    if (skillRemoveButton) skillRemoveButton.disabled = isAssistantBusy || isImagePreparing;
    if (skillParametersBox) skillParametersBox.querySelectorAll('select,input,button').forEach(function (control) {
      control.disabled = isAssistantBusy || isImagePreparing || control.dataset.noOptions === 'true';
    });
    const hasDraft = !!String(input && input.value || '').trim();
    const hasImageAttachment = !!imageFile || imageBatchFiles.length > 0;
    const multiBatchPending = multiImageEnabled && imageBatchFiles.length > 1;
    const imageSolvePending = pageMode && hasImageAttachment
      && !(selectedSkill && selectedSkill.id === 'capture_wrong_question');
    const solvePrompt = selectedSkill && selectedSkill.id === 'solve_image_question'
      ? composerTextWithoutSkillToken() : '';
    const waitingForExampleSkill = !!pendingExampleSkillId;
    const chatHint = !!(selectedSkill && isChatToolSkill(selectedSkill));
    const waitingForPracticeSelfJudge = !!(activeChatPractice
      && activeChatPractice.state === 'awaiting_self_judge');
    const canSend = !waitingForExampleSkill && !waitingForPracticeSelfJudge && (imageSolvePending
      ? (multiBatchPending ? !isImagePreparing : (!imageSolveDraft || hasDraft))
      : (!!selectedSkill
        ? ((chatHint ? (hasDraft || (!!hasImageAttachment && !imageSolveDraft)) : !validation.missing.length)
          && !(selectedSkill.id === 'solve_image_question'
            && ((imageSolveDraft || imageSolveNeedsClarification) && !solvePrompt)))
        : (!selectedSkill && hasDraft)));
    const wrongModeFile = hasImageAttachment && !imageSolvePending && (selectedSkill
      ? !IMAGE_WORKFLOW_SKILL_IDS.has(selectedSkill.id)
      : true);
    const canStopGeneration = isAssistantBusy && !!activeGenerationController;
    let idleSendLabel = '发送';
    if (multiBatchPending) {
      const availableImageAnalyses = Number.isSafeInteger(studentWorkspace && studentWorkspace.imageSolveRemaining)
        ? studentWorkspace.imageSolveRemaining : 3;
      idleSendLabel = availableImageAnalyses > 0
        ? '最多分析 ' + Math.min(imageBatchFiles.length, availableImageAnalyses)
          + ' 道（已选 ' + imageBatchFiles.length + '）'
        : '本分钟额度已用完';
    } else if (imageSolvePending) {
      idleSendLabel = imageSolveDraft ? '继续提问' : (hasDraft ? '发送并分析' : '开始解题');
    } else if (selectedSkill && selectedSkill.id === 'capture_wrong_question') {
      idleSendLabel = '识别并录入';
    } else if (selectedSkill && selectedSkill.id === 'solve_image_question') {
      idleSendLabel = imageSolveNeedsClarification && !solvePrompt ? '补充问题后再发送'
        : (imageSolveDraft ? '继续提问' : (solvePrompt ? '发送并分析' : '开始解题'));
    } else if (isChatToolSkill(selectedSkill) && imageFile) {
      idleSendLabel = imageSolveDraft ? '继续提问' : '发送并分析';
    }
    if (pageMode && activeChatPractice) {
      if (activeChatPractice.state === 'awaiting_answer') idleSendLabel = '提交作答';
      else if (activeChatPractice.state === 'awaiting_self_judge') idleSendLabel = '等待自评';
      else if (activeChatPractice.state === 'awaiting_next') idleSendLabel = '下一题或继续提问';
    }
    sendBtn.textContent = canStopGeneration ? '停止'
      : (isAssistantBusy ? '发送中…' : (isImagePreparing ? '准备图片…' : idleSendLabel));
    sendBtn.classList.toggle('is-stop', canStopGeneration);
    sendBtn.disabled = (!canStopGeneration && isAssistantBusy) || isImagePreparing || isComposing
      || (!canStopGeneration && (!canSend || wrongModeFile));
  }

  function updateSkillSendState() {
    if (!pageMode || !sendBtn) return;
    updateSkillComposerUI(false);
  }

  function chooseActiveSkill() {
    let index = activeSkillIndex;
    if (index < 0 && filteredSkillIndexes.length) index = filteredSkillIndexes[0];
    const skill = index >= 0 ? studentSkills[index] : null;
    if (!skill) return false;
    const alias = preferredSkillAlias(skill, skillPickerQuery);
    selectStudentSkill(skill, alias, skillPickerRange, true);
    return true;
  }

  function moveSkillOption(delta) {
    if (!filteredSkillIndexes.length) return;
    let position = filteredSkillIndexes.indexOf(activeSkillIndex);
    position = position < 0 ? (delta > 0 ? 0 : filteredSkillIndexes.length - 1)
      : (position + delta + filteredSkillIndexes.length) % filteredSkillIndexes.length;
    setActiveSkillOption(filteredSkillIndexes[position]);
    const option = document.getElementById('assistant-skill-option-' + filteredSkillIndexes[position]);
    if (option && typeof option.scrollIntoView === 'function') option.scrollIntoView({block: 'nearest'});
  }

  function handleSkillPickerKeydown(event) {
    if (!pageMode || !skillPickerOpen || event.isComposing || isComposing || event.keyCode === 229) return false;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      moveSkillOption(1);
      return true;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      moveSkillOption(-1);
      return true;
    }
    if (event.key === 'Enter') {
      if (chooseActiveSkill()) event.preventDefault();
      else if (event.currentTarget === skillSearch) event.preventDefault();
      return true;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeSkillPicker(true);
      return true;
    }
    if (event.key === 'Tab') {
      closeSkillPicker(false);
      return false;
    }
    return false;
  }

  function handleAssistantInput(event) {
    fitAssistantInput();
    if (!pageMode || event && (event.isComposing || isComposing)) {
      if (pageMode) updateSkillSendState();
      return;
    }
    updateSkillSendState();
    selectedSkillTokenRange();
    const mention = mentionAtCaret();
    if (mention) {
      openSkillPicker(true, mention.query, mention);
    } else if (skillPickerOpen && skillPickerFromMention) {
      closeSkillPicker(false);
    }
  }

  function openImageCapture() {
    if (!pageMode) {
      if (imageChooseBtn) imageChooseBtn.click();
      return;
    }
    if (!skillRegistryLoaded) {
      pendingExampleSkillId = 'capture_wrong_question';
      loadStudentSkills();
    }
    const captureSkill = findStudentSkill('capture_wrong_question');
    if (captureSkill && selectedSkill !== captureSkill) selectStudentSkill(captureSkill, '', null, false);
    if (imageComposer) imageComposer.hidden = false;
    if (studentWorkspace && !studentWorkspace.courses.length) {
      showImageStatus('自主录入图片错题需要先加入至少一门课程。', true);
      return;
    }
    loadStudentWorkspace();
    if (imageFileInput) imageFileInput.click();
  }

  function openImageSolve() {
    if (!pageMode) {
      if (imageFileInput) imageFileInput.click();
      return;
    }
    if (imageCourseWrap) imageCourseWrap.hidden = true;
    loadStudentWorkspace();
    if (imageFileInput) imageFileInput.click();
  }

  function showImageStatus(message, isError, isLoading) {
    if (!imageStatus) return;
    imageStatus.textContent = message || '';
    imageStatus.hidden = !message;
    imageStatus.classList.toggle('is-error', !!isError);
    imageStatus.classList.toggle('is-loading', !!isLoading && !!message);
  }

  function refreshImagePreparationUI() {
    if (pageMode) updateSkillComposerUI();
    else {
      if (sendBtn) {
        sendBtn.disabled = isAssistantBusy || isImagePreparing;
        sendBtn.textContent = isImagePreparing ? '准备图片…' : (imageFile ? '识别并录入' : '发送');
      }
      if (imageChooseBtn) imageChooseBtn.disabled = isAssistantBusy || isImagePreparing;
      if (imageRemoveBtn) imageRemoveBtn.disabled = isAssistantBusy || isImagePreparing;
    }
    if (imageCourseSelect) imageCourseSelect.disabled = isAssistantBusy || isImagePreparing;
  }

  function clearAssistantImage() {
    imageSelectionGeneration += 1;
    const removeImageSolveSkill = pageMode && selectedSkill
      && selectedSkill.id === 'solve_image_question';
    invalidateImageSolveDraft('原图片已移除，不能再保存这条分析结果。');
    isImagePreparing = false;
    imageFile = null;
    clearImageBatchAttachments();
    if (pageMode && form) form.classList.remove('has-image-attachment');
    if (pageMode && imageComposer) imageComposer.hidden = true;
    imageSolveNeedsClarification = false;
    imageCompressionNotice = '';
    imagePreparationMetrics = null;
    if (imageObjectUrl) URL.revokeObjectURL(imageObjectUrl);
    imageObjectUrl = '';
    if (imageFileInput) imageFileInput.value = '';
    if (imagePreviewImg) imagePreviewImg.removeAttribute('src');
    if (imagePreview) imagePreview.hidden = true;
    if (imageCourseWrap) imageCourseWrap.hidden = true;
    if (imageNote) imageNote.hidden = true;
    if (imageDrop) imageDrop.hidden = false;
    if (sendBtn) sendBtn.textContent = '发送';
    if (removeImageSolveSkill) removeSelectedSkill();
    else if (pageMode) updateSkillComposerUI();
  }

  function formatImageSize(bytes) {
    const megabytes = bytes / (1024 * 1024);
    return (megabytes < 10 ? megabytes.toFixed(1) : megabytes.toFixed(0)) + ' MB';
  }

  function imageFileNameForMime(filename, mimeType) {
    const extension = { 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/png': 'png' }[mimeType]
      || 'jpg';
    const stem = String(filename || 'student-question').replace(/\.[^.]+$/, '') || 'student-question';
    return stem + '.' + extension;
  }

  async function decodeImageForCompression(file) {
    if (typeof window.createImageBitmap === 'function') {
      const bitmap = await window.createImageBitmap(file);
      return {source: bitmap, width: bitmap.width, height: bitmap.height,
        cleanup: function () { if (typeof bitmap.close === 'function') bitmap.close(); }};
    }
    const sourceUrl = URL.createObjectURL(file);
    try {
      const image = new Image();
      await new Promise(function (resolve, reject) {
        image.onload = resolve;
        image.onerror = function () { reject(new Error('图片无法解码')); };
        image.src = sourceUrl;
      });
      return {source: image, width: image.naturalWidth, height: image.naturalHeight,
        cleanup: function () { URL.revokeObjectURL(sourceUrl); }};
    } catch (error) {
      URL.revokeObjectURL(sourceUrl);
      throw error;
    }
  }

  function encodeCanvasBlob(canvas, mimeType, quality) {
    return new Promise(function (resolve) {
      canvas.toBlob(resolve, mimeType, quality);
    });
  }

  const IMAGE_MAX_EDGE = 2048;
  const IMAGE_JPEG_QUALITY = 0.8;

  async function compressImageLocally(file, targetBytes) {
    let decoded;
    try {
      decoded = await decodeImageForCompression(file);
      const sourceWidth = decoded.width;
      const sourceHeight = decoded.height;
      const needsResize = Math.max(sourceWidth, sourceHeight) > IMAGE_MAX_EDGE;
      if (file.size <= targetBytes && !needsResize) {
        return {file: file, compressed: false, resized: false, targetReached: true,
          sourceWidth: sourceWidth, sourceHeight: sourceHeight};
      }
      const canvas = document.createElement('canvas');
      const context = canvas.getContext('2d', {alpha: true});
      if (!context || !decoded.width || !decoded.height) throw new Error('图片尺寸无效');

      const initialScale = Math.min(1, IMAGE_MAX_EDGE / Math.max(decoded.width, decoded.height));
      const requestedTypes = file.type === 'image/jpeg'
        ? ['image/jpeg'] : ['image/webp', 'image/jpeg'];
      const qualities = [IMAGE_JPEG_QUALITY, 0.76, 0.72];
      let bestBlob = null;
      let bestWidth = sourceWidth;
      let bestHeight = sourceHeight;
      let scale = initialScale;
      for (let resizePass = 0; resizePass < 6; resizePass += 1) {
        const width = Math.max(1, Math.round(decoded.width * scale));
        const height = Math.max(1, Math.round(decoded.height * scale));
        canvas.width = width;
        canvas.height = height;
        for (const mimeType of requestedTypes) {
          context.clearRect(0, 0, width, height);
          if (mimeType === 'image/jpeg') {
            context.fillStyle = '#ffffff';
            context.fillRect(0, 0, width, height);
          }
          context.drawImage(decoded.source, 0, 0, width, height);
          for (const quality of qualities) {
            const blob = await encodeCanvasBlob(canvas, mimeType, quality);
            if (!blob || !blob.size) continue;
            if (!bestBlob || blob.size < bestBlob.size) {
              bestBlob = blob;
              bestWidth = width;
              bestHeight = height;
            }
            if (blob.size <= targetBytes) {
              const actualType = blob.type || mimeType;
              return {
                file: new File([blob], imageFileNameForMime(file.name, actualType), {
                  type: actualType, lastModified: file.lastModified || Date.now()
                }),
                compressed: blob.size < file.size,
                resized: width < sourceWidth || height < sourceHeight,
                targetReached: true,
                sourceWidth: sourceWidth, sourceHeight: sourceHeight,
                width: width, height: height,
              };
            }
          }
        }
        scale *= 0.82;
      }
      if (!bestBlob || (bestBlob.size >= file.size
          && bestWidth >= sourceWidth && bestHeight >= sourceHeight)) {
        return {file: file, compressed: false, resized: false, targetReached: false,
          sourceWidth: sourceWidth, sourceHeight: sourceHeight,
          width: sourceWidth, height: sourceHeight};
      }
      const actualType = bestBlob.type || requestedTypes[0];
      return {
        file: new File([bestBlob], imageFileNameForMime(file.name, actualType), {
          type: actualType, lastModified: file.lastModified || Date.now()
        }),
        compressed: bestBlob.size < file.size,
        resized: bestWidth < sourceWidth || bestHeight < sourceHeight,
        targetReached: false,
        sourceWidth: sourceWidth, sourceHeight: sourceHeight,
        width: bestWidth, height: bestHeight,
      };
    } catch (error) {
      return {file: file, compressed: false, targetReached: false, error: error};
    } finally {
      if (decoded && typeof decoded.cleanup === 'function') decoded.cleanup();
    }
  }

  function clearImageBatchAttachments() {
    imageBatchFiles.forEach(function (item) {
      if (item.objectUrl) URL.revokeObjectURL(item.objectUrl);
    });
    imageBatchFiles = [];
    if (imageBatchPreview) {
      imageBatchPreview.replaceChildren();
      imageBatchPreview.hidden = true;
    }
  }

  function renderImageBatchAttachments() {
    if (!imageBatchPreview) return;
    imageBatchPreview.replaceChildren();
    imageBatchPreview.hidden = !imageBatchFiles.length;
    imageBatchPreview.setAttribute('aria-label', '已选 ' + imageBatchFiles.length + ' 张题图，最多 10 张');
    if (imageBatchCount) {
      imageBatchCount.textContent = imageBatchFiles.length + '/10';
      imageBatchPreview.appendChild(imageBatchCount);
    }
    imageBatchFiles.forEach(function (item, index) {
      const chip = document.createElement('div');
      chip.className = 'assistant-image-batch-item';
      chip.setAttribute('role', 'listitem');
      chip.setAttribute('aria-label', '第 ' + (index + 1) + ' 张题图');
      chip.setAttribute('aria-keyshortcuts', 'Alt+ArrowUp Alt+ArrowDown');
      chip.setAttribute('tabindex', '0');
      chip.setAttribute('draggable', 'true');
      chip.dataset.imageId = item.id;
      chip.addEventListener('keydown', function (event) {
        if (!event.altKey || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return;
        event.preventDefault();
        moveImageBatchItem(index, index + (event.key === 'ArrowUp' ? -1 : 1));
      });
      chip.addEventListener('dragstart', function (event) {
        if (!event.dataTransfer) return;
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', item.id);
      });
      chip.addEventListener('dragover', function (event) {
        event.preventDefault();
        chip.classList.add('is-drop-target');
      });
      chip.addEventListener('dragleave', function () { chip.classList.remove('is-drop-target'); });
      chip.addEventListener('drop', function (event) {
        event.preventDefault();
        chip.classList.remove('is-drop-target');
        const draggedId = event.dataTransfer && event.dataTransfer.getData('text/plain');
        const from = imageBatchFiles.findIndex(function (candidate) { return candidate.id === draggedId; });
        if (from >= 0 && from !== index) moveImageBatchItem(from, index);
      });
      const preview = document.createElement('img');
      preview.src = item.objectUrl;
      preview.alt = '';
      const order = document.createElement('span');
      order.className = 'assistant-image-batch-order';
      order.textContent = String(index + 1);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'assistant-image-batch-remove';
      remove.setAttribute('aria-label', '移除第 ' + (index + 1) + ' 张题图');
      remove.textContent = '×';
      remove.disabled = isAssistantBusy || isImagePreparing;
      remove.addEventListener('click', function () {
        if (isAssistantBusy || isImagePreparing) return;
        const removed = imageBatchFiles.splice(index, 1)[0];
        if (removed && removed.objectUrl) URL.revokeObjectURL(removed.objectUrl);
        if (imageBatchFiles.length === 1) {
          const remaining = imageBatchFiles[0].file;
          clearImageBatchAttachments();
          setAssistantImage(remaining);
          return;
        }
        if (!imageBatchFiles.length) {
          clearAssistantImage();
          showImageStatus('', false);
          return;
        }
        renderImageBatchAttachments();
        showImageStatus('已移除图片；剩余 ' + imageBatchFiles.length + ' 张题图。', false);
        refreshImagePreparationUI();
      });
      chip.append(preview, order, remove);
      imageBatchPreview.appendChild(chip);
    });
  }

  function moveImageBatchItem(from, to) {
    if (from < 0 || from >= imageBatchFiles.length || to < 0 || to >= imageBatchFiles.length
        || from === to) return;
    const item = imageBatchFiles.splice(from, 1)[0];
    imageBatchFiles.splice(to, 0, item);
    renderImageBatchAttachments();
    const chips = imageBatchPreview.querySelectorAll('.assistant-image-batch-item');
    if (chips[to]) chips[to].focus();
    showImageStatus('题图顺序已更新。', false);
  }

  async function setAssistantImageFiles(files) {
    const selectedFiles = Array.from(files || []).filter(Boolean);
    if (!selectedFiles.length) return;
    if (selectedFiles.length === 1) {
      return setAssistantImage(selectedFiles[0]);
    }
    if (!multiImageEnabled) {
      showImageStatus('当前版本暂不开放多图批量解题；请一次选择一道题图。', true);
      return;
    }
    if (selectedSkill && selectedSkill.id === 'capture_wrong_question') {
      showImageStatus('图片录题仍一次处理一道题；请先选择一张，其他题图可稍后分别录入。', true);
      return;
    }
    if (isAssistantBusy || isImagePreparing) {
      showImageStatus('当前图片请求/准备尚未结束，请稍后再选一批。', true);
      return;
    }
    if (selectedFiles.length > 10) {
      showImageStatus('一批最多选择 10 张题图；请删减后再继续。', true);
      return;
    }
    const allowed = ['image/png', 'image/jpeg', 'image/webp'];
    const invalid = selectedFiles.find(function (file) {
      return !allowed.includes(file.type) || !file.size;
    });
    if (invalid) {
      showImageStatus('批量题图仅支持非空 PNG、JPG 或 WEBP 文件；请检查后重选。', true);
      return;
    }

    clearAssistantImage();
    const selectionId = imageSelectionGeneration;
    imageFile = null;
    if (pageMode && form) form.classList.add('has-image-attachment');
    if (imageComposer) imageComposer.hidden = false;
    if (imageDrop) imageDrop.hidden = true;
    if (imagePreview) imagePreview.hidden = true;
    if (imageBatchPreview) imageBatchPreview.hidden = false;
    if (imageCourseWrap) imageCourseWrap.hidden = true;
    if (imageNote) imageNote.hidden = true;
    if (imageFileInput) imageFileInput.value = '';
    imageBatchFiles = selectedFiles.map(function (file, index) {
      return {id: 'image-' + selectionId + '-' + (index + 1), file: file,
        originalBytes: file.size, objectUrl: URL.createObjectURL(file),
        sourceWidth: 0, sourceHeight: 0, preparedWidth: 0, preparedHeight: 0,
        optimizationMs: 0};
    });
    renderImageBatchAttachments();
    isImagePreparing = true;
    showImageStatus('正在本机检查 ' + imageBatchFiles.length + ' 张题图；尚未发送给 AI。', false, true);
    refreshImagePreparationUI();

    const workspace = studentWorkspace || await loadStudentWorkspace();
    if (selectionId !== imageSelectionGeneration) return;
    const maxBytes = (workspace && workspace.maxUploadMb ? workspace.maxUploadMb : 20)
      * 1024 * 1024;
    const perImageTarget = Math.min(900 * 1024, Math.floor(maxBytes * 0.82));
    const batchTarget = Math.min(30 * 1024 * 1024, maxBytes * 3);
    let totalPreparedBytes = 0;
    let overLimit = false;
    for (const item of imageBatchFiles) {
      const started = performance.now();
      const optimized = await compressImageLocally(item.file, perImageTarget);
      if (selectionId !== imageSelectionGeneration || isAssistantBusy) return;
      const prepared = optimized.file || item.file;
      if (prepared.size > maxBytes) {
        overLimit = true;
        break;
      }
      totalPreparedBytes += prepared.size;
      if (totalPreparedBytes > batchTarget) {
        overLimit = true;
        break;
      }
      item.optimizationMs = Math.max(0, Math.round(performance.now() - started));
      item.sourceWidth = Number(optimized.sourceWidth) || 0;
      item.sourceHeight = Number(optimized.sourceHeight) || 0;
      item.preparedWidth = Number(optimized.width || optimized.sourceWidth) || 0;
      item.preparedHeight = Number(optimized.height || optimized.sourceHeight) || 0;
      item.compressionNotice = optimized.compressed || optimized.resized
        ? '已在本机优化；原图不会上传。' : '';
      if (prepared !== item.file) {
        URL.revokeObjectURL(item.objectUrl);
        item.file = prepared;
        item.objectUrl = URL.createObjectURL(prepared);
      }
      renderImageBatchAttachments();
      showImageStatus('已检查 ' + (imageBatchFiles.indexOf(item) + 1) + ' / '
        + imageBatchFiles.length + ' 张题图；尚未发送给 AI。', false, true);
    }
    if (overLimit) {
      isImagePreparing = false;
      renderImageBatchAttachments();
      showImageStatus('批次图片总量超过当前上限；请移除部分图片或选择更小的图片。', true);
      refreshImagePreparationUI();
      return;
    }
    isImagePreparing = false;
    renderImageBatchAttachments();
    imageCompressionNotice = '已准备 ' + imageBatchFiles.length
      + ' 张题图；点击发送后会按顺序逐题分析。';
    showImageStatus(imageCompressionNotice, false);
    refreshImagePreparationUI();
  }

  async function setAssistantImage(file) {
    if (!file || !imageFileInput) return;
    if (isAssistantBusy || isImagePreparing) {
      showImageStatus('当前请求正在处理，请等完成后再更换图片。', true);
      return;
    }
    const allowed = ['image/png', 'image/jpeg', 'image/webp'];
    if (!allowed.includes(file.type)) {
      showImageStatus('仅支持 PNG、JPG 或 WEBP 图片；一次请上传一道题。', true);
      return;
    }
    if (!file.size) {
      showImageStatus('图片文件为空，请重新选择。', true);
      return;
    }
    clearImageBatchAttachments();
    if (pageMode && imageComposer) imageComposer.hidden = false;
    const selectionId = ++imageSelectionGeneration;
    const preparationStarted = performance.now();
    invalidateImageSolveDraft('图片已更换，旧的分析结果不能再保存。');
    imageSolveNeedsClarification = false;
    if (imageObjectUrl) URL.revokeObjectURL(imageObjectUrl);
    imageFile = file;
    if (pageMode && form) form.classList.add('has-image-attachment');
    imageCompressionNotice = '';
    imagePreparationMetrics = {
      original_bytes: file.size,
      optimization_ms: 0,
      source_width: 0,
      source_height: 0,
      prepared_width: 0,
      prepared_height: 0,
      ready_ms: 0,
    };
    imageObjectUrl = URL.createObjectURL(file);
    if (imagePreviewImg) imagePreviewImg.src = imageObjectUrl;
    if (imageName) imageName.textContent = (file.name || '剪贴板图片')
      + ' · ' + formatImageSize(file.size);
    if (imagePreview) imagePreview.hidden = false;
    if (imageDrop) imageDrop.hidden = true;
    const initialCaptureMode = !pageMode || !!(selectedSkill
      && selectedSkill.id === 'capture_wrong_question')
      || pendingExampleSkillId === 'capture_wrong_question';
    if (imageCourseWrap) imageCourseWrap.hidden = !initialCaptureMode;
    if (imageNote) imageNote.hidden = false;
    if (imageNote) imageNote.textContent = initialCaptureMode
      ? '图片录题会在确认后调用 AI，并立即保存到你选择课程的错题本。'
      : '图片会先在此预览；点击“开始解题”或“发送并分析”前不会交给 AI，也不会自动保存。';
    isImagePreparing = true;
    showImageStatus('图片已接收，正在准备预览…', false, true);
    refreshImagePreparationUI();

    const workspace = studentWorkspace || await loadStudentWorkspace();
    if (selectionId !== imageSelectionGeneration) return;
    if (isAssistantBusy) {
      isImagePreparing = false;
      refreshImagePreparationUI();
      return;
    }
    const maxBytes = (workspace && workspace.maxUploadMb ? workspace.maxUploadMb : 20) * 1024 * 1024;
    const targetBytes = Math.min(900 * 1024, Math.floor(maxBytes * 0.82));
    let selectedFile = file;
    let compressionNotice = '';
    showImageStatus(file.size > targetBytes
      ? '图片较大，正在本机压缩；原图不会上传…'
      : '正在检查图片尺寸…', false, true);
    const compressionStarted = performance.now();
    const optimized = await compressImageLocally(file, targetBytes);
    if (selectionId !== imageSelectionGeneration || isAssistantBusy) return;
    selectedFile = optimized.file || file;
    imagePreparationMetrics = Object.assign({}, imagePreparationMetrics, {
      optimization_ms: Math.max(0, Math.round(performance.now() - compressionStarted)),
      source_width: Number(optimized.sourceWidth) || 0,
      source_height: Number(optimized.sourceHeight) || 0,
      prepared_width: Number(optimized.width || optimized.sourceWidth) || 0,
      prepared_height: Number(optimized.height || optimized.sourceHeight) || 0,
    });
    if (optimized.compressed || optimized.resized) {
      const changes = [];
      if (selectedFile !== file) {
        changes.push(formatImageSize(file.size) + ' → ' + formatImageSize(selectedFile.size));
      }
      if (optimized.resized) {
        changes.push(optimized.sourceWidth + '×' + optimized.sourceHeight + ' → '
          + optimized.width + '×' + optimized.height + ' px');
      }
      compressionNotice = '已在本机优化：' + changes.join('；') + '；原图不会上传。'
        + (optimized.targetReached ? '' : '优化效果有限，仍请确认图片清晰可读。');
    } else if (optimized.error) {
      compressionNotice = file.size > targetBytes
        ? '本机压缩不可用，暂保留原图。'
        : '图片尺寸暂无法检查，保留当前图片。';
    } else if (!optimized.targetReached) {
      compressionNotice = '未能有效压缩，保留当前图片；请检查题目文字是否清晰。';
    }
    if (selectedFile.size > maxBytes && file.size <= maxBytes) {
      selectedFile = file;
      compressionNotice = '本机优化会增加图片体积，已保留原图；文件仍在上传限制内。';
    }
    if (selectedFile.size > maxBytes) {
      imageFile = null;
      if (pageMode && form) form.classList.remove('has-image-attachment');
      if (pageMode && imageComposer) imageComposer.hidden = true;
      isImagePreparing = false;
      showImageStatus('本机压缩后图片仍超过上传上限，请裁剪题目后重试。', true);
      refreshImagePreparationUI();
      return;
    }
    imageFile = selectedFile;
    imageCompressionNotice = compressionNotice;
    if (selectedFile !== file) {
      if (imageObjectUrl) URL.revokeObjectURL(imageObjectUrl);
      imageObjectUrl = URL.createObjectURL(selectedFile);
      if (imagePreviewImg) imagePreviewImg.src = imageObjectUrl;
    }
    if (imageName) imageName.textContent = (selectedFile.name || '剪贴板图片')
      + ' · ' + formatImageSize(selectedFile.size);
    const captureMode = !pageMode || !!(selectedSkill && selectedSkill.id === 'capture_wrong_question');
    if (imageCourseWrap) imageCourseWrap.hidden = !captureMode;
    if (captureMode && (!workspace || !workspace.courses.length)) {
      isImagePreparing = false;
      showImageStatus('图片录题需要先加入至少一门课程；图片解题无需选择课程。', true);
      refreshImagePreparationUI();
      return;
    }
    if (imageNote) imageNote.textContent = captureMode
      ? '图片录题会在确认后调用 AI，并立即保存到你选择课程的错题本；补充说明前 1000 字会保存为个人回忆/错因笔记，更长内容只用于本轮对话。'
      : '点击“开始解题”会将图片发送给 AI；分析和后续对话都不会自动保存。需要留存时，再单独确认保存到个人错题本（不关联课程）。';
    imagePreparationMetrics = Object.assign({}, imagePreparationMetrics, {
      prepared_bytes: selectedFile.size,
      ready_ms: Math.max(0, Math.round(performance.now() - preparationStarted)),
    });
    isImagePreparing = false;
    showImageStatus(compressionNotice, false);
    refreshImagePreparationUI();
  }

  function invalidateImageSolveDraft(message) {
    imageSolveDraft = null;
    pendingImageSolveSave = false;
    if (body) body.querySelectorAll('[data-image-solve-save]').forEach(function (button) {
      if (button._imageSolveBatchItem && button._imageSolveBatchItem.file
          && button._imageSolveBatchItem.draft) return;
      button.disabled = true;
      button.textContent = message || '原图片已更换，不能再保存';
    });
    if (body) body.querySelectorAll('[data-image-solve-retry]').forEach(function (button) {
      const batchItem = button._imageSolveRetryState
        && button._imageSolveRetryState.batchItem;
      if (batchItem && batchItem.file && button._imageSolveRetryState.imageFile === batchItem.file) return;
      button.disabled = true;
      button.textContent = '原图片已更换，不能再重试';
      if (button._imageSolveRetryState) {
        button._imageSolveRetryState.imageFile = null;
        button._imageSolveRetryState.submission = null;
        button._imageSolveRetryState.text = '';
      }
    });
  }

  if (contextClear) contextClear.addEventListener('click', function () { setQuestionContext(null); input.focus(); });
  showQuestionContext();
  const FONT_SIZES = [15, 18];

  let messages = [];
  try {
    messages = JSON.parse(sessionStorage.getItem(key) || '[]');
  } catch (e) {
    messages = [];
  }

  function latestPracticeStateMessage() {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index];
      if (message && ['choose_range', 'no_options', 'selected', 'awaiting_answer',
        'awaiting_self_judge', 'answered', 'awaiting_next', 'complete', 'abandoned']
        .includes(message.practice_state)) {
        return message;
      }
    }
    return null;
  }

  function syncActiveChatPracticeFromMessages() {
    const message = latestPracticeStateMessage();
    if (!message || !['awaiting_answer', 'awaiting_self_judge', 'awaiting_next']
        .includes(message.practice_state)) {
      activeChatPractice = null;
      return;
    }
    const sessionId = Number(message.practice_session_id);
    const itemIndex = Number(message.practice_item_index);
    if (!Number.isSafeInteger(sessionId) || sessionId <= 0
        || !Number.isSafeInteger(itemIndex) || itemIndex <= 0) {
      activeChatPractice = null;
      return;
    }
    activeChatPractice = {sessionId: sessionId, itemIndex: itemIndex,
      state: message.practice_state, title: String(message.practice_title || '')};
  }

  function showConversationHistoryStatus(message, isError) {
    if (!conversationList) return;
    conversationList.innerHTML = '';
    const status = document.createElement('p');
    status.className = 'assistant-history-empty' + (isError ? ' is-error' : '');
    status.textContent = message;
    conversationList.appendChild(status);
  }

  function showConversationConflictStatus(message) {
    showConversationHistoryStatus(message || '此会话已在其他标签页更新。', true);
    if (!conversationList) return;
    const actions = document.createElement('div');
    actions.className = 'assistant-history-conflict-actions';
    const reload = document.createElement('button');
    reload.type = 'button';
    reload.className = 'assistant-history-new';
    reload.textContent = '打开服务器最新版本';
    reload.addEventListener('click', function () {
      if (conversationId) openSavedConversation(conversationId, true);
    });
    const keepLocal = document.createElement('button');
    keepLocal.type = 'button';
    keepLocal.className = 'assistant-history-new';
    keepLocal.textContent = '本地内容另存为新会话';
    keepLocal.addEventListener('click', saveConflictCopyAsNewConversation);
    actions.append(reload, keepLocal);
    conversationList.appendChild(actions);
  }

  async function saveConflictCopyAsNewConversation() {
    const endpoint = conversationsUrl();
    if (!endpoint || !messages.length) return;
    const button = conversationList
      && conversationList.querySelector('.assistant-history-conflict-actions button:last-child');
    if (button) { button.disabled = true; button.textContent = '正在另存…'; }
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({messages: messages.slice(-200)}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw new Error(data.error || '另存本地会话失败。');
      storeConversationIdentity(data.conversation_id, data.version);
      historySaveConflict = false;
      historyNeedsSave = false;
      historyLastSaveFailed = false;
      showConversationHistoryStatus('本地内容已另存为新会话；服务器上的原版本未被覆盖。', false);
      saveLocalMessages();
      loadConversationHistory();
    } catch (error) {
      showConversationConflictStatus(error.message || '另存本地会话失败。');
    }
  }

  function renderConversationHistory(items) {
    if (!conversationList) return;
    conversationList.innerHTML = '';
    if (!Array.isArray(items) || !items.length) {
      showConversationHistoryStatus('自动保存的会话会显示在这里；上传的题图不会保留。', false);
      return;
    }
    items.forEach(function (item) {
      if (!item || !Number.isSafeInteger(Number(item.id))) return;
      const row = document.createElement('div');
      row.className = 'assistant-history-row'
        + (Number(item.id) === conversationId ? ' is-active' : '');
      const open = document.createElement('button');
      open.type = 'button';
      open.className = 'assistant-history-open';
      open.setAttribute('role', 'listitem');
      const title = document.createElement('span');
      title.className = 'assistant-history-title';
      title.textContent = String(item.title || '学习助手对话');
      const date = document.createElement('small');
      date.className = 'assistant-history-date';
      date.textContent = String(item.updated_at || '').replace('T', ' ').slice(0, 16);
      open.append(title, date);
      open.addEventListener('click', function () { openSavedConversation(Number(item.id)); });

      const rename = document.createElement('button');
      rename.type = 'button';
      rename.className = 'assistant-history-rename';
      rename.textContent = '✎';
      rename.setAttribute('aria-label', '重命名会话：' + String(item.title || '学习助手对话'));
      rename.addEventListener('click', function (event) {
        event.stopPropagation();
        renameSavedConversation(Number(item.id), String(item.title || '学习助手对话'),
          Number(item.version) || null);
      });

      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'assistant-history-delete';
      remove.textContent = '×';
      remove.setAttribute('aria-label', '删除会话：' + String(item.title || '学习助手对话'));
      remove.addEventListener('click', function (event) {
        event.stopPropagation();
        deleteSavedConversation(Number(item.id), String(item.title || '学习助手对话'),
          Number(item.version) || null);
      });
      row.append(open, rename, remove);
      conversationList.appendChild(row);
    });
  }

  async function loadConversationHistory() {
    if (!pageMode || !conversationList) return;
    const endpoint = conversationsUrl();
    if (!endpoint) {
      showConversationHistoryStatus('会话历史入口暂不可用。', true);
      return;
    }
    if (historyListLoading) {
      historyListNeedsReload = true;
      return;
    }
    historyListLoading = true;
    try {
      const response = await fetch(endpoint, {
        method: 'GET', credentials: 'same-origin',
        headers: {'Accept': 'application/json'}, cache: 'no-store',
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) {
        throw new Error(data.error || '暂时无法读取会话历史。');
      }
      renderConversationHistory(data.conversations);
    } catch (error) {
      showConversationHistoryStatus(error.message || '暂时无法读取会话历史。', true);
    } finally {
      historyListLoading = false;
      if (historyListNeedsReload) {
        historyListNeedsReload = false;
        loadConversationHistory();
      }
    }
  }

  function scheduleConversationSave(delay) {
    if (!pageMode || root.dataset.role !== 'student' || !messages.length) return;
    historyNeedsSave = true;
    historySaveRevision += 1;
    if (historySaveConflict) return;
    if (historySavePromise) return;
    if (historySaveTimer) window.clearTimeout(historySaveTimer);
    historySaveTimer = window.setTimeout(function () {
      historySaveTimer = null;
      syncConversationHistory();
    }, Number.isFinite(Number(delay)) ? Number(delay) : 650);
  }

  async function syncConversationHistory() {
    if (!pageMode || !messages.length) return true;
    if (historySaveConflict) return false;
    if (historySaveTimer) {
      window.clearTimeout(historySaveTimer);
      historySaveTimer = null;
    }
    if (historySavePromise) {
      const waitingRevision = historySaveRevision;
      await historySavePromise.catch(function () { return null; });
      if (historySaveConflict) return false;
      if (historyNeedsSave && historySaveRevision !== waitingRevision) {
        return syncConversationHistory();
      }
      return true;
    }
    if (!historyNeedsSave) return true;
    if (conversationId && !(await ensureConversationVersion())) {
      historyNeedsSave = true;
      historyLastSaveFailed = true;
      return false;
    }
    if (historySavePromise) {
      const waitingRevision = historySaveRevision;
      await historySavePromise.catch(function () { return null; });
      if (historySaveConflict) return false;
      if (historyNeedsSave && historySaveRevision !== waitingRevision) {
        return syncConversationHistory();
      }
      return true;
    }

    const base = conversationsUrl();
    const endpoint = conversationId ? conversationUrl(conversationId) : base;
    if (!endpoint) {
      showConversationHistoryStatus('会话历史入口暂不可用；当前对话仍保留在此浏览器标签页。', true);
      historyNeedsSave = false;
      historyLastSaveFailed = true;
      return false;
    }
    const revision = historySaveRevision;
    const snapshot = messages.slice(-200);
    historyNeedsSave = false;
    const method = conversationId ? 'PUT' : 'POST';
    const promise = (async function () {
      const response = await fetch(endpoint, {
        method: method, credentials: 'same-origin',
        headers: {
          'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : '',
        },
        body: JSON.stringify(Object.assign({messages: snapshot},
          method === 'PUT' && Number.isSafeInteger(conversationVersion)
            ? {version: conversationVersion} : {})),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) {
        const error = new Error(data.error || '会话自动保存失败。');
        error.status = response.status;
        throw error;
      }
      return data;
    })();
    historySavePromise = promise;
    let saved = false;
    try {
      const data = await promise;
      if (!conversationId && Number.isSafeInteger(Number(data.conversation_id))) {
        storeConversationIdentity(data.conversation_id, data.version);
      } else if (Number.isSafeInteger(Number(data.version)) && Number(data.version) > 0) {
        storeConversationIdentity(conversationId, data.version);
      }
      saved = true;
      historyLastSaveFailed = false;
      loadConversationHistory();
    } catch (error) {
      if (error.status === 404 && conversationId) {
        storeConversationIdentity(null, null);
        historyNeedsSave = true;
        historySaveRevision += 1;
      }
      if (error.status === 409) {
        historySaveConflict = true;
        historyNeedsSave = true;
        historyLastSaveFailed = true;
        showConversationConflictStatus(error.message);
        return false;
      }
      historyLastSaveFailed = true;
      showConversationHistoryStatus(error.message || '会话自动保存失败；当前对话仍保留在此标签页。', true);
    } finally {
      if (historySavePromise === promise) historySavePromise = null;
    }
    if (historyNeedsSave && (saved || revision !== historySaveRevision)) {
      return syncConversationHistory();
    }
    return saved;
  }

  async function flushConversationSave() {
    if (historySaveTimer) {
      window.clearTimeout(historySaveTimer);
      historySaveTimer = null;
    }
    if (historySavePromise) {
      await historySavePromise.catch(function () { return null; });
    }
    if (historySaveConflict) return false;
    if (historyNeedsSave) return syncConversationHistory();
    return !historyLastSaveFailed;
  }

  async function openSavedConversation(id, forceReload) {
    const reloadCurrent = forceReload === true && id === conversationId;
    if (isAssistantBusy || isImagePreparing || (id === conversationId && !reloadCurrent)) return;
    if (reloadCurrent) {
      if (!window.confirm('服务器上的会话已更新。重新加载会丢弃本标签页尚未同步的内容，继续吗？')) return;
    } else {
      if ((String(input && input.value || '').trim() || imageFile)
          && !window.confirm('切换会话会清除当前未发送的文字或图片，确定继续吗？')) return;
      if (!(await flushConversationSave())
          && !window.confirm('当前会话暂未成功保存。仍要切换并暂时放弃未保存内容吗？')) return;
    }
    const endpoint = conversationUrl(id);
    if (!endpoint) return;
    try {
      const response = await fetch(endpoint, {
        method: 'GET', credentials: 'same-origin',
        headers: {'Accept': 'application/json'}, cache: 'no-store',
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok || !Array.isArray(data.messages)) {
        throw new Error(data.error || '无法打开这条会话。');
      }
      storeConversationIdentity(id, data.version);
      historyNeedsSave = false;
      historyLastSaveFailed = false;
      historySaveConflict = false;
      releaseTransientConversationImageUrls();
      messages = data.messages;
      selectedWrongQuestions.clear();
      cardSuggestionState = null;
      assistantTaskCategoryButtons.forEach(function (button) {
        button.classList.remove('is-active');
        button.setAttribute('aria-pressed', 'false');
      });
      if (skillPickerOpen) closeSkillPicker(false);
      selectedSkill = null;
      selectedSkillAlias = '';
      selectedSkillTokenText = '';
      selectedSkillTokenStart = -1;
      selectedSkillValues = {};
      if (input) input.value = '';
      clearAssistantImage();
      showImageStatus('', false);
      setQuestionContext(null);
      saveLocalMessages();
      renderAll();
      renderSkillParameterSlots();
      updateSkillComposerUI(false);
      if (conversationSidebar) conversationSidebar.classList.remove('is-open');
      if (conversationToggleButton) conversationToggleButton.setAttribute('aria-expanded', 'false');
      loadConversationHistory();
    } catch (error) {
      showConversationHistoryStatus(error.message || '无法打开这条会话。', true);
    }
  }

  async function deleteSavedConversation(id, title, listedVersion) {
    if (!window.confirm('确定删除会话“' + title + '”吗？删除后无法恢复。')) return;
    if (id === conversationId && !(await flushConversationSave())) return;
    const endpoint = conversationUrl(id);
    if (!endpoint) return;
    const expectedVersion = id === conversationId ? conversationVersion : listedVersion;
    try {
      const response = await fetch(endpoint, {
        method: 'DELETE', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify(Number.isSafeInteger(expectedVersion) && expectedVersion > 0
          ? {version: expectedVersion} : {}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) {
        const error = new Error(data.error || '删除会话失败。');
        error.status = response.status;
        throw error;
      }
      if (conversationId === id) {
        storeConversationIdentity(null, null);
        historyNeedsSave = false;
        historyLastSaveFailed = false;
        historySaveConflict = false;
        releaseTransientConversationImageUrls();
        messages = [];
        selectedWrongQuestions.clear();
        cardSuggestionState = null;
        assistantTaskCategoryButtons.forEach(function (button) {
          button.classList.remove('is-active');
          button.setAttribute('aria-pressed', 'false');
        });
        if (input) input.value = '';
        clearAssistantImage();
        showImageStatus('', false);
        setQuestionContext(null);
        saveLocalMessages();
        renderAll();
        updateSkillComposerUI(false);
      }
      loadConversationHistory();
    } catch (error) {
      if (error.status === 409) loadConversationHistory();
      showConversationHistoryStatus(error.message || '删除会话失败。', true);
    }
  }

  async function renameSavedConversation(id, currentTitle, listedVersion) {
    const proposed = window.prompt('会话名称（最多 80 个字符）', currentTitle);
    if (proposed === null) return;
    const title = String(proposed).trim();
    if (!title || title.length > 80) {
      showConversationHistoryStatus('会话名称需为 1～80 个字符。', true);
      return;
    }
    if (id === conversationId && !(await flushConversationSave())) return;
    const version = id === conversationId ? conversationVersion : listedVersion;
    if (!Number.isSafeInteger(version) || version < 1) {
      showConversationHistoryStatus('无法确认会话版本，请刷新历史后重试。', true);
      loadConversationHistory();
      return;
    }
    const endpoint = conversationUrl(id);
    if (!endpoint) return;
    try {
      const response = await fetch(endpoint, {
        method: 'PUT', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({title: title, version: version}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) {
        const error = new Error(data.error || '重命名会话失败。');
        error.status = response.status;
        throw error;
      }
      if (id === conversationId) storeConversationIdentity(id, data.version);
      loadConversationHistory();
    } catch (error) {
      if (error.status === 409 && id === conversationId) {
        historySaveConflict = true;
        historyLastSaveFailed = true;
        showConversationConflictStatus(error.message);
      } else {
        await loadConversationHistory();
        showConversationHistoryStatus(error.message || '重命名会话失败。', true);
      }
    }
  }

  function hasSeen() {
    try { return localStorage.getItem(seenKey) === '1'; } catch (e) { return true; }
  }
  function markSeen() {
    try { localStorage.setItem(seenKey, '1'); } catch (e) { /* 隐私模式忽略 */ }
  }

  const TOOL_LABEL = {
    ask_help: '查使用文档',
    list_courses: '查课程列表',
    list_lectures: '查讲次列表',
    lecture_status: '查作业情况',
    find_student: '查学生',
    student_report: '查批改结果',
    my_courses: '查我的课程',
    my_lectures: '查我的作业',
    my_pending: '查未交作业',
    my_report: '查我的批改',
    my_course_papers: '查课程试卷资料',
    my_exam_scores: '查我的成绩',
    my_wrong_questions: '查我的错题与知识点',
    my_weak_points: '查我的薄弱点',
    my_similar_questions: '查相似练习与出处',
    search_my_library_questions: '按叙述定位库内题',
    my_library_question: '读取库内原题与解法',
    admin_overview: '查系统概况',
    admin_list_users: '查用户',
    admin_list_courses: '查全部课程',
    admin_ai_usage: '查 AI 用量'
  };

  function saveLocalMessages() {
    try { sessionStorage.setItem(key, JSON.stringify(messages.slice(-20))); }
    catch (e) { /* 隐私模式或配额不足时忽略本地副本 */ }
  }

  function save() {
    saveLocalMessages();
    scheduleConversationSave();
  }

  function avatar() {
    const img = document.createElement('img');
    img.className = 'assistant-avatar';
    img.src = root.dataset.avatar;
    img.alt = '';
    img.setAttribute('aria-hidden', 'true');
    return img;
  }

  // ---------- Markdown + LaTeX 渲染 ----------
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  // 只放行 http/https/mailto 与站内绝对路径/锚点，阻止 javascript:/data: 及 url 等占位词
  function safeUrl(url) {
    const s = String(url || '').trim();
    if (!s || /[\u0000-\u001f\u007f]/.test(s)) return '';
    const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(s);
    if (scheme) return /^(https?|mailto)$/i.test(scheme[1]) ? s : '';
    if (s.indexOf('\\') >= 0 || !/^[\/#]/.test(s) || s.indexOf('//') === 0) return '';
    return s;
  }

  // 站内路径与网址：即使模型输出的是裸链接（含单独放在行内代码里的），也渲染成可点击超链
  const LINK_PREFIX = '(?:https?:\\/\\/|\\/(?:student|teacher|admin)(?:\\/|#))';
  const LINK_CHARS = '[^\\s<>"\'（）()【】，。；！!、]+';
  const LINK_URL_RE = new RegExp('^' + LINK_PREFIX + LINK_CHARS + '$');
  // 前置字符不限（破折号、冒号、括号等都可能紧贴链接），只排除 Markdown 链接语法用到的 ( 和 [
  const LINK_TEXT_RE = new RegExp('(^|[^(\\[])(' + LINK_PREFIX + LINK_CHARS + ')', 'g');

  function linkHtml(url, label) {
    const href = safeUrl(url);
    if (!href) return '';
    return '<a href="' + href + '" target="_blank" rel="noopener noreferrer">'
      + (label || url) + '</a>';
  }

  function linkify(html) {
    // 按标签切分，只处理纯文本；代码块和已有链接内部保持原样
    let skip = 0;
    return String(html).split(/(<[^>]*>)/g).map(function (part, index) {
      if (index % 2) {
        if (/^<(?:code|a)\b/i.test(part)) skip += 1;
        else if (/^<\/(?:code|a)>/i.test(part)) skip = Math.max(0, skip - 1);
        return part;
      }
      if (skip) return part;
      return part.replace(LINK_TEXT_RE, function (match, prefix, url) {
        // 句末可能紧跟英文标点或残缺 HTML 实体，取链接时去掉尾部杂物、其余原样保留
        const clean = url.replace(/(?:&(?:gt|lt|amp|quot|#\d+);?)+$/, '')
          .replace(/[.,;:]+$/, '');
        const tail = url.slice(clean.length);
        const anchor = linkHtml(clean);
        return anchor ? prefix + anchor + tail : match;
      });
    }).join('');
  }

  function inlineMarkdown(escaped) {
    let s = escaped;
    // CommonMark 允许 [标题](<地址>) 用尖括号包裹地址，先归一化，避免尖括号混进链接
    s = s.replace(/\]\(\s*(?:&lt;|<)\s*([^)\s<>]+)\s*(?:&gt;|>)\s*\)/g, ']($1)');
    s = s.replace(/`([^`]+)`/g, function (m, code) {
      const url = code.trim();
      if (LINK_URL_RE.test(url)) {
        const anchor = linkHtml(url);
        if (anchor) return anchor;
      }
      return '<code>' + code + '</code>';
    });
    s = linkify(s);
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, function (m, label, url) {
      const href = safeUrl(url);
      if (!href) return label;
      return '<a href="' + href + '" target="_blank" rel="noopener noreferrer">'
        + label + '</a>';
    });
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    return s;
  }

  function splitRow(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '')
      .split('|').map(function (cell) { return cell.trim(); });
  }

  // 模型偶尔会直接输出 a_1、x^2、√2 这类不带 $ 的轻量 LaTeX；补齐定界符后
  // KaTeX 才能画出根号、上下标，历史会话里的旧消息也能一并修正。
  const BARE_ROOT = /√\s*(?:\{([^{}]*)\}|\(([^()\n]*)\)|([0-9]+|[A-Za-z]))/g;
  const BARE_SCRIPT = /(^|[^A-Za-z0-9_\\])([A-Za-z])((?:_\{[^{}\n]*\}|\^\{[^{}\n]*\}|_[A-Za-z0-9]|\^[A-Za-z0-9])+(?:\([^()\n]*\))?)/g;

  function wrapBareScripts(chunk) {
    return chunk.split(/(\$[^$\n]*\$)/).map(function (part, index) {
      if (index % 2 === 1) return part;  // 已有公式保持原样，避免二次包裹
      return part.replace(BARE_SCRIPT, function (match, prefix, base, script) {
        return prefix + '$' + base + script + '$';
      });
    }).join('');
  }

  function normalizeBareMath(source) {
    return String(source == null ? '' : source)
      .split(/(```[\s\S]*?```|\$\$[\s\S]+?\$\$|\$[^$\n]+\$)/)
      .map(function (chunk, index) {
        if (index % 2 === 1) return chunk;  // 代码块与已有公式不参与补全
        return wrapBareScripts(chunk.replace(BARE_ROOT,
          function (match, braced, parenthesized, plain) {
            return '$\\sqrt{' + (braced != null ? braced
              : (parenthesized != null ? parenthesized : plain)) + '}$';
          }));
      })
      .join('');
  }

  function renderMarkdown(source) {
    const math = [];
    // 先把数学片段抽成占位符，避免被 Markdown 规则误伤（与原报告渲染逻辑一致）
    let text = normalizeBareMath(source);
    text = text.replace(/\$\$[\s\S]+?\$\$/g, function (m) {
      math.push(m);
      return '\u0000M' + (math.length - 1) + '\u0000';
    });
    text = text.replace(/\$[^$\n]+\$/g, function (m) {
      math.push(m);
      return '\u0000M' + (math.length - 1) + '\u0000';
    });

    const lines = text.split(/\r?\n/);
    const html = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }

      if (line.trim().indexOf('```') === 0) {
        const lang = line.trim().slice(3).trim();
        const code = [];
        i += 1;
        while (i < lines.length && lines[i].trim().indexOf('```') !== 0) {
          code.push(lines[i]);
          i += 1;
        }
        i += 1;
        html.push('<pre><code' + (lang ? ' class="lang-' + escapeHtml(lang) + '"' : '')
          + '>' + escapeHtml(code.join('\n')) + '</code></pre>');
        continue;
      }

      if (/^\s*>/.test(line)) {
        const quotes = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          quotes.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        html.push('<blockquote>' + quotes.map(function (q) {
          return '<p>' + inlineMarkdown(escapeHtml(q)) + '</p>';
        }).join('') + '</blockquote>');
        continue;
      }

      if (/^\s*(?:-{3,}|\*{3,})\s*$/.test(line)) {
        html.push('<hr>');
        i += 1;
        continue;
      }

      const heading = /^(#{1,4})\s+(.*)$/.exec(line);
      if (heading) {
        const level = heading[1].length;
        html.push('<h' + level + '>' + inlineMarkdown(escapeHtml(heading[2]))
          + '</h' + level + '>');
        i += 1;
        continue;
      }

      if (line.trim().indexOf('|') === 0 && i + 1 < lines.length
          && /^\s*\|[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
        const rows = [splitRow(line)];
        i += 2;
        while (i < lines.length && lines[i].trim().indexOf('|') === 0) {
          rows.push(splitRow(lines[i]));
          i += 1;
        }
        html.push('<table>');
        rows.forEach(function (cells, r) {
          const tag = r === 0 ? 'th' : 'td';
          html.push('<tr>' + cells.map(function (cell) {
            return '<' + tag + '>' + inlineMarkdown(escapeHtml(cell)) + '</' + tag + '>';
          }).join('') + '</tr>');
        });
        html.push('</table>');
        continue;
      }

      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, ''));
          i += 1;
        }
        html.push('<ol>' + items.map(function (item) {
          return '<li>' + inlineMarkdown(escapeHtml(item)) + '</li>';
        }).join('') + '</ol>');
        continue;
      }

      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
          i += 1;
        }
        html.push('<ul>' + items.map(function (item) {
          return '<li>' + inlineMarkdown(escapeHtml(item)) + '</li>';
        }).join('') + '</ul>');
        continue;
      }

      // 普通段落：连续非空行合并，单换行保留为 <br>
      const para = [];
      while (i < lines.length && lines[i].trim()
             && !/^\s*(?:```|>|#{1,4}\s|\d+\.\s+|[-*+]\s+)/.test(lines[i])
             && lines[i].trim().indexOf('|') !== 0) {
        para.push(lines[i]);
        i += 1;
      }
      html.push('<p>' + para.map(function (row) {
        return inlineMarkdown(escapeHtml(row));
      }).join('<br>') + '</p>');
    }

    // 还原数学片段：转义后交给 KaTeX 读取文本，避免 < > 被当作标签
    return html.join('').replace(/\u0000M(\d+)\u0000/g, function (m, n) {
      const raw = math[Number(n)];
      return raw == null ? '' : escapeHtml(raw);
    });
  }

  // KaTeX 脚本为 defer 加载，渲染时轮询等待 renderKatexIn 就绪
  function renderMath(el) {
    if (!el) return;
    let tries = 0;
    (function attempt() {
      if (typeof window.renderKatexIn === 'function') {
        window.renderKatexIn(el);
        return;
      }
      if (tries < 50) {
        tries += 1;
        window.setTimeout(attempt, 100);
      }
    })();
  }

  // 解答模型署名前的小图标：按模型标识识别厂商并用品牌色区分，仅作来源提示，不是官方商标。
  const MODEL_ICON_RULES = [
    {test: /deepseek/i, key: 'deepseek', text: 'D'},
    {test: /claude|anthropic/i, key: 'claude', text: 'C'},
    {test: /gemini|bard|google/i, key: 'gemini', text: 'G'},
    {test: /openai|gpt|chatgpt|\bo[1-9]\b/i, key: 'openai', text: 'O'},
    {test: /qwen|tongyi|通义/i, key: 'qwen', text: 'Q'},
    {test: /kimi|moonshot/i, key: 'kimi', text: 'K'},
    {test: /doubao|豆包|seed/i, key: 'doubao', text: '豆'},
    {test: /glm|zhipu|智谱/i, key: 'glm', text: 'Z'},
    {test: /llama|meta/i, key: 'llama', text: 'L'},
    {test: /mistral|mixtral/i, key: 'mistral', text: 'M'},
  ];

  function modelIcon(modelId) {
    const text = String(modelId || '');
    const rule = MODEL_ICON_RULES.find(function (item) { return item.test.test(text); });
    const icon = document.createElement('span');
    icon.className = 'assistant-model-icon is-' + (rule ? rule.key : 'generic');
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = rule ? rule.text : 'AI';
    return icon;
  }

  // 统一生成「解答模型：xxx」，图标与文字并排，历史记录未记录模型时不猜测品牌。
  function appendModelCredit(credit, answerModel, fallbackText) {
    const model = document.createElement('span');
    model.className = 'assistant-model-text';
    const name = String(answerModel || '').trim();
    model.appendChild(modelIcon(name));
    model.appendChild(document.createTextNode('解答模型：' + (name || fallbackText)));
    credit.appendChild(model);
  }

  function bubble(role, text, answerModel, generatedBy, skillMeta) {
    const div = document.createElement('div');
    div.className = 'assistant-msg assistant-' + role;
    if (role === 'error') div.setAttribute('role', 'alert');
    if (role === 'assistant') {
      if (skillMeta && skillMeta.image_solve_analysis
          && typeof skillMeta.image_solve_analysis === 'object') {
        renderImageSolveAnalysisContent(div, skillMeta.image_solve_analysis,
          skillMeta.image_batch_position, skillMeta.image_batch_total);
      } else {
        const md = document.createElement('div');
        md.className = 'assistant-md';
        md.innerHTML = renderMarkdown(text);
        div.appendChild(md);
      }
      const credit = document.createElement('p');
      credit.className = 'assistant-model-credit';
      const label = document.createElement('span');
      label.className = generatedBy === 'system' ? 'assistant-system-label' : 'assistant-ai-label';
      label.textContent = generatedBy === 'system' ? '系统提示' : 'AI 生成 · 请核对';
      credit.appendChild(label);
      if (generatedBy !== 'system') {
        appendModelCredit(credit, answerModel, '历史记录未记录模型');
        credit.title = '接口返回的模型标识；未提供时使用本次配置标识。第三方网关内部路由无法核验。';
        appendImageSolveReviewCredit(credit, skillMeta && skillMeta.image_solve_analysis);
      }
      div.appendChild(credit);
    } else if (role === 'user' && skillMeta && typeof skillMeta.skill_label === 'string'
        && skillMeta.skill_label.trim()) {
      const skillBadge = document.createElement('span');
      skillBadge.className = 'assistant-msg-skill';
      skillBadge.textContent = '@' + cleanSkillText(skillMeta.skill_label, 120).replace(/^[@＠]/, '');
      div.appendChild(skillBadge);
      div.appendChild(document.createTextNode(String(text == null ? '' : text)));
    } else {
      div.textContent = text;
    }
    if (role === 'assistant') {
      const row = document.createElement('div');
      row.className = 'assistant-msg-row';
      row.appendChild(avatar());
      row.appendChild(div);
      body.appendChild(row);
      renderMath(div);
    } else {
      body.appendChild(div);
    }
    if (pageMode && skillMeta && skillMeta.practice_state
        && latestPracticeStateMessage() === skillMeta) {
      appendChatPracticeControls(div, skillMeta);
    }
    body.scrollTop = body.scrollHeight;
    return div;
  }

  const transientConversationImageUrls = new Set();

  function appendTransientImageStrip(messageNode, items) {
    if (!messageNode || !Array.isArray(items) || !items.length) return;
    const strip = document.createElement('div');
    strip.className = 'assistant-message-images';
    items.forEach(function (item, index) {
      const file = item && (item.file || item);
      if (!(file instanceof Blob)) return;
      const url = URL.createObjectURL(file);
      transientConversationImageUrls.add(url);
      const image = document.createElement('img');
      image.src = url;
      image.alt = '已发送的第 ' + (item.index || index + 1) + ' 张题图；刷新后不保留原图';
      image.loading = 'lazy';
      strip.appendChild(image);
    });
    if (strip.childElementCount) messageNode.appendChild(strip);
  }

  function releaseTransientConversationImageUrls() {
    transientConversationImageUrls.forEach(function (url) { URL.revokeObjectURL(url); });
    transientConversationImageUrls.clear();
  }

  window.addEventListener('pagehide', releaseTransientConversationImageUrls);

  function addSystemMessage(text) {
    const content = String(text || '').trim();
    if (!content) return;
    messages.push({role: 'assistant', content: content, generated_by: 'system'});
    save();
    bubble('assistant', content, '', 'system');
  }

  function practiceQuestionText(item) {
    return [
      '**针对范围：** ' + (item.title || '个人薄弱点'),
      '**第 ' + item.item_index + ' / ' + item.total_count + ' 题**'
        + (item.source_label ? ' · ' + item.source_label : '')
        + (item.source_meta ? ' · ' + item.source_meta : ''),
      item.stem || '题目内容暂不可用，请结束本轮并选择其他范围。',
      '先独立作答。提交后自评，才会显示参考答案与解析；自评不等于教师判定。',
    ].join('\n\n');
  }

  function practiceFeedbackText(result) {
    const item = result.item || {};
    const labels = {right: '你自评为正确', partial: '你自评为部分正确',
      wrong: '你自评为需要订正', skip: '你选择跳过'};
    const lines = [
      '**本题反馈：** ' + (labels[item.self_judge] || '已记录你的自评'),
      '**参考答案：** ' + (item.reference_answer || '当前题目没有附参考答案'),
      item.solution ? '**参考解析：**\n\n' + item.solution : '',
      '**练习进度：** ' + (result.progress && result.progress.answered || 0)
        + ' / ' + (result.progress && result.progress.total || item.total_count || 0)
        + ' 题。以上是练习参考，不是教师批改。',
    ];
    return lines.filter(Boolean).join('\n\n');
  }

  function practiceEndpointFor(action, sessionId) {
    const templates = {
      current: practiceCurrentEndpointTemplate,
      answer: practiceAnswerEndpointTemplate,
      end: practiceEndEndpointTemplate,
    };
    return practiceSessionUrl(templates[action], sessionId, action);
  }

  function appendPracticeActionButton(parent, label, action, className) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'assistant-practice-action' + (className ? ' ' + className : '');
    button.textContent = label;
    button.addEventListener('click', action);
    parent.appendChild(button);
    return button;
  }

  function appendChatPracticeControls(messageNode, message) {
    if (!messageNode || !message || latestPracticeStateMessage() !== message) return;
    const state = message.practice_state;
    const box = document.createElement('div');
    box.className = 'assistant-practice-actions';
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', '对话练习操作');
    if (state === 'choose_range') {
      const status = document.createElement('p');
      status.className = 'assistant-practice-status';
      status.setAttribute('role', 'status');
      status.setAttribute('aria-live', 'polite');
      status.textContent = '正在读取你本人可练习的薄弱点范围…';
      box.appendChild(status);
      messageNode.appendChild(box);
      box._loadPromise = loadChatPracticeOptions(messageNode, message, box);
      return;
    }
    if (state === 'awaiting_answer') {
      const note = document.createElement('p');
      note.className = 'assistant-practice-status';
      note.textContent = '在下方输入你的作答；答案与解析暂未发送。也可以选择结束练习。';
      box.appendChild(note);
      appendPracticeActionButton(box, '结束练习', function () {
        endChatPractice(Number(message.practice_session_id));
      }, 'is-secondary');
    } else if (state === 'awaiting_self_judge' && message.role === 'user') {
      const note = document.createElement('p');
      note.className = 'assistant-practice-status';
      note.textContent = '已收到作答。先选择自评，再显示本题参考答案与解析。';
      box.appendChild(note);
      [
        ['right', '我认为正确'], ['partial', '部分正确'],
        ['wrong', '需要订正'], ['skip', '跳过'],
      ].forEach(function (choice) {
        appendPracticeActionButton(box, choice[1], function (event) {
          submitChatPracticeSelfJudge(message, choice[0], event.currentTarget, box);
        });
      });
    } else if (state === 'awaiting_next') {
      appendPracticeActionButton(box, '下一题', function () {
        advanceChatPractice(Number(message.practice_session_id));
      }, 'is-primary');
      appendPracticeActionButton(box, 'AI 讲解（点击后调用）', function () {
        requestChatPracticeAiFeedback(message);
      });
      appendPracticeActionButton(box, '结束练习', function () {
        endChatPractice(Number(message.practice_session_id));
      }, 'is-secondary');
    } else if (state === 'complete') {
      appendPracticeActionButton(box, 'AI 讲解（点击后调用）', function () {
        requestChatPracticeAiFeedback(message);
      });
    }
    if (box.childNodes.length) messageNode.appendChild(box);
  }

  async function loadChatPracticeOptions(messageNode, message, box) {
    const endpoint = practiceOptionsUrl();
    if (!endpoint) {
      const status = box.querySelector('.assistant-practice-status');
      if (status) { status.classList.add('is-error'); status.textContent = '练习范围暂不可用，请刷新页面重试。'; }
      return;
    }
    try {
      const response = await fetch(endpoint, {
        method: 'GET', credentials: 'same-origin', cache: 'no-store',
        headers: {'Accept': 'application/json'},
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok || !Array.isArray(data.options)) {
        throw new Error(data.error || '暂时无法读取练习范围。');
      }
      if (!messageNode.isConnected || latestPracticeStateMessage() !== message) return;
      box.innerHTML = '';
      if (!data.options.length) {
        message.practice_state = 'no_options';
        message.content = '目前没有可直接练习的本人薄弱点范围。你可以先打开薄弱点页查看，或继续用自然语言讨论题目。';
        const rendered = messageNode.querySelector('.assistant-md');
        if (rendered) rendered.innerHTML = renderMarkdown(message.content);
        box.remove();
        save();
        return;
      }
      const status = document.createElement('p');
      status.className = 'assistant-practice-status';
      status.textContent = '选择一个本人已有记录的范围开始。题目逐题显示，未作答前答案留在服务器。';
      box.appendChild(status);
      data.options.forEach(function (option) {
        if (!option || !Number.isSafeInteger(Number(option.course_id))
            || typeof option.group_key !== 'string' || !option.group_key) return;
        const counts = Number(option.wrong_count || 0) + Number(option.partial_count || 0);
        const button = appendPracticeActionButton(box,
          [option.course_name, option.title, counts ? (counts + ' 条错/半对线索') : '已有练习范围']
            .filter(Boolean).join(' · '), function (event) {
              startChatPracticeFromRange(message, option, event.currentTarget, box);
            });
        button.title = (option.tags || []).join('、');
      });
    } catch (error) {
      if (!messageNode.isConnected) return;
      const status = box.querySelector('.assistant-practice-status') || document.createElement('p');
      status.className = 'assistant-practice-status is-error';
      status.textContent = error.message || '暂时无法读取练习范围。';
      if (!status.parentNode) box.appendChild(status);
    }
  }

  async function startChatPracticeFromRange(optionsMessage, option, button, box) {
    if (isAssistantBusy) return;
    const endpoint = practiceStartUrl();
    if (!endpoint) return;
    box.querySelectorAll('button').forEach(function (control) { control.disabled = true; });
    button.textContent = '正在准备一题…';
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({course_id: Number(option.course_id), group_key: option.group_key}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok || !data.item) {
        throw new Error(data.error || '暂时无法开始这组练习。');
      }
      optionsMessage.practice_state = 'selected';
      box.remove();
      const item = data.item;
      const assistantMessage = {
        role: 'assistant', content: practiceQuestionText(item), generated_by: 'system',
        practice_session_id: data.session_id, practice_item_index: item.item_index,
        practice_state: 'awaiting_answer', practice_title: item.title || '',
      };
      messages.push(assistantMessage);
      syncActiveChatPracticeFromMessages();
      bubble('assistant', assistantMessage.content, '', 'system', assistantMessage);
      save();
      if (selectedSkill && isChatToolSkill(selectedSkill)) removeSelectedSkill();
    } catch (error) {
      const status = box.querySelector('.assistant-practice-status') || document.createElement('p');
      status.className = 'assistant-practice-status is-error';
      status.textContent = error.message || '暂时无法开始练习。';
      box.querySelectorAll('button').forEach(function (control) { control.disabled = false; });
      button.textContent = [option.course_name, option.title].filter(Boolean).join(' · ');
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
    }
  }

  async function sendChatPracticeAnswer(text) {
    const content = String(text || '').trim();
    if (!content || !activeChatPractice || activeChatPractice.state !== 'awaiting_answer') return false;
    if (content.length > 5000) {
      if (input) input.value = content;
      fitAssistantInput();
      addSystemMessage('这道练习作答最多 5000 字，请删减后再发送。');
      return false;
    }
    const message = {role: 'user', content: content,
      practice_session_id: activeChatPractice.sessionId,
      practice_item_index: activeChatPractice.itemIndex,
      practice_state: 'awaiting_self_judge'};
    messages.push(message);
    activeChatPractice.state = 'awaiting_self_judge';
    bubble('user', content, '', '', message);
    save();
    return true;
  }

  async function submitChatPracticeSelfJudge(message, selfJudge, button, box) {
    const sessionId = Number(message.practice_session_id);
    const itemIndex = Number(message.practice_item_index);
    const endpoint = practiceSessionUrl(practiceAnswerEndpointTemplate, sessionId, 'answer');
    if (!endpoint || isAssistantBusy) return false;
    box.querySelectorAll('button').forEach(function (control) { control.disabled = true; });
    button.textContent = '正在核对…';
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({item_index: itemIndex, answer: message.content, self_judge: selfJudge}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok || !data.item
          || !Object.prototype.hasOwnProperty.call(data.item, 'reference_answer')) {
        throw new Error(data.error || '暂时无法读取本题解析。');
      }
      message.practice_state = 'answered';
      const complete = data.all_answered === true;
      const feedbackMessage = {
        role: 'assistant', content: practiceFeedbackText(data), generated_by: 'system',
        practice_session_id: sessionId, practice_item_index: itemIndex,
        practice_state: complete ? 'complete' : 'awaiting_next',
      };
      messages.push(feedbackMessage);
      if (complete) activeChatPractice = null;
      else activeChatPractice = {sessionId: sessionId, itemIndex: itemIndex, state: 'awaiting_next'};
      bubble('assistant', feedbackMessage.content, '', 'system', feedbackMessage);
      save();
      return true;
    } catch (error) {
      const status = box.querySelector('.assistant-practice-status') || document.createElement('p');
      status.className = 'assistant-practice-status is-error';
      status.textContent = error.message || '提交自评失败；答案尚未显示。';
      box.querySelectorAll('button').forEach(function (control) { control.disabled = false; });
      button.textContent = '重试：' + button.textContent.replace(/^正在核对…$/, '提交自评');
      return false;
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
    }
  }

  async function advanceChatPractice(sessionId) {
    const endpoint = practiceSessionUrl(practiceCurrentEndpointTemplate, sessionId, 'current');
    if (!endpoint || isAssistantBusy) return;
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    try {
      const response = await fetch(endpoint, {
        method: 'GET', credentials: 'same-origin', cache: 'no-store',
        headers: {'Accept': 'application/json'},
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok || !data.item) {
        throw new Error(data.error || '无法继续这组练习。');
      }
      if (data.item.done) {
        activeChatPractice = null;
        const completeMessage = {role: 'assistant', content: '这组练习已完成。你可以继续讨论错因，或开始新的练习范围。',
          generated_by: 'system', practice_session_id: sessionId, practice_item_index: 1,
          practice_state: 'complete'};
        messages.push(completeMessage);
        bubble('assistant', completeMessage.content, '', 'system', completeMessage);
      } else {
        const item = data.item;
        const questionMessage = {role: 'assistant', content: practiceQuestionText(item),
          generated_by: 'system', practice_session_id: sessionId,
          practice_item_index: item.item_index, practice_state: 'awaiting_answer',
          practice_title: item.title || ''};
        messages.push(questionMessage);
        syncActiveChatPracticeFromMessages();
        bubble('assistant', questionMessage.content, '', 'system', questionMessage);
      }
      save();
    } catch (error) {
      addSystemMessage(error.message || '无法继续这组练习。');
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
    }
  }

  async function requestChatPracticeAiFeedback(message) {
    if (!message || isAssistantBusy) return;
    const answerState = message.practice_state === 'awaiting_next' || message.practice_state === 'complete';
    if (!answerState) return;
    const practiceAnswer = messages.slice().reverse().find(function (item) {
      return item.role === 'user' && item.practice_session_id === message.practice_session_id
        && item.practice_item_index === message.practice_item_index
        && item.practice_state === 'answered';
    });
    const feedbackContext = ('我的作答：' + String(practiceAnswer && practiceAnswer.content || '').slice(0, 1800)
      + '\n\n参考反馈：' + String(message.content || '').trim().slice(0, 5400)).slice(0, 7600);
    await sendTextMessage(
      '我已完成这道练习并选择了自评。请基于以下已揭示的题目反馈，进一步解释关键一步或我可能卡住的概念；'
      + '这是练习讨论，不是教师批改。\n\n' + feedbackContext);
  }

  async function endChatPractice(sessionId) {
    const endpoint = practiceSessionUrl(practiceEndEndpointTemplate, sessionId, 'end');
    if (!endpoint || isAssistantBusy) return;
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({}),
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw new Error(data.error || '结束练习失败。');
      activeChatPractice = null;
      const message = {role: 'assistant', content: data.message || '已结束练习。',
        generated_by: 'system', practice_session_id: sessionId,
        practice_item_index: 1, practice_state: 'abandoned'};
      messages.push(message);
      bubble('assistant', message.content, '', 'system', message);
      save();
    } catch (error) {
      addSystemMessage(error.message || '结束练习失败。');
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
    }
  }

  function isPracticeIntent(text) {
    const value = String(text || '');
    const explicitPractice = /开始练习|想练|我要练|练习|练一练|练几题|做几道题|出一道题|每次只出/;
    const diagnosticIntent = /分析|错因|薄弱点|复盘/;
    if (diagnosticIntent.test(value)
        && !/(开始练习|想练|我要练|练一练|练几题|做几道题|出一道题|每次只出)/.test(value)) {
      return false;
    }
    return explicitPractice.test(value);
  }

  function isPracticeNextIntent(text) {
    return /^(下一题|下一道|继续练|开始下一题)[。！!？?]*$/.test(String(text || '').trim());
  }

  function isPracticeEndIntent(text) {
    return /结束练习|退出练习|停止练习/.test(String(text || ''));
  }

  function isPracticeSkipIntent(text) {
    return /^(换题|下一题|下一道|跳过|先跳过)[。！!？?]*$/.test(String(text || '').trim());
  }

  function isPracticeHelpRequest(text) {
    return /提示|hint|讲解|解释|为什么|怎么做|第二步|不明白|不会/i.test(String(text || ''));
  }

  async function beginChatPracticeOptions(content, historySkill, historyAlias) {
    input.value = '';
    fitAssistantInput();
    if (skillPickerOpen) closeSkillPicker(false);
    const userMessage = {role: 'user', content: content};
    if (historySkill && typeof historySkill.id === 'string') {
      userMessage.skill_id = historySkill.id;
      userMessage.skill_label = historyAlias || historySkill.label;
    }
    messages.push(userMessage);
    bubble('user', content, '', '', userMessage);
    const promptMessage = {
      role: 'assistant',
      content: '先选一个你本人有记录的知识范围。我会每次只展示一道题；你作答并自评后，才显示参考答案与解析。',
      generated_by: 'system', practice_state: 'choose_range',
    };
    messages.push(promptMessage);
    const promptNode = bubble('assistant', promptMessage.content, '', 'system', promptMessage);
    if (selectedSkill) removeSelectedSkill();
    save();
    isAssistantBusy = true;
    updateSkillComposerUI(false);
    try {
      const box = promptNode.querySelector('.assistant-practice-actions');
      if (box && box._loadPromise) await box._loadPromise;
      return true;
    } finally {
      isAssistantBusy = false;
      updateSkillComposerUI(false);
      input.focus();
    }
  }

  function chips(trace) {
    if (!trace || !trace.length) return;
    const box = document.createElement('div');
    box.className = 'assistant-trace';
    trace.forEach(function (t) {
      const span = document.createElement('span');
      span.textContent = TOOL_LABEL[t.tool]
        || (root.dataset.role === 'student' ? '处理已授权学习数据' : t.tool);
      box.appendChild(span);
    });
    body.appendChild(box);
    body.scrollTop = body.scrollHeight;
  }

  function studentWorkflowTarget(raw) {
    if (typeof raw !== 'string' || raw.length > 2048 || !raw.trim()
        || /[\\\u0000-\u001f\u007f]/.test(raw)) return null;
    let url;
    try { url = new URL(raw, window.location.href); } catch (e) { return null; }
    if (url.origin !== window.location.origin || url.username || url.password
        || url.pathname.indexOf('%') >= 0) return null;

    function queryMatches(allowed, required) {
      const params = Array.from(url.searchParams.entries());
      const keys = params.map(function (pair) { return pair[0]; });
      if (new Set(keys).size !== keys.length
          || required.some(function (key) { return !keys.includes(key); })) return false;
      return params.every(function (pair) {
        return allowed[pair[0]] && allowed[pair[0]].test(pair[1]);
      });
    }

    const wrong = /^\/student\/wrong-question\/(homework|bank|school|manual)\/([1-9]\d*)$/.exec(url.pathname);
    if (wrong && !url.hash && queryMatches({part: /^[A-Za-z0-9_.-]{1,120}$/}, [])) {
      return {href: url.pathname + url.search};
    }

    const bank = /^\/student\/bank\/questions\/([A-Za-z0-9_.-]+)$/.exec(url.pathname);
    if (bank && /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(bank[1]) && !url.hash) {
      if (queryMatches({part: /^[A-Za-z0-9_.-]{1,120}$/, review: /^1$/}, []))
        return {href: url.pathname + url.search};
    }

    const school = /^\/student\/bank\/school\/papers\/([A-Za-z0-9_.-]+)\/question$/.exec(url.pathname);
    if (school && /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(school[1]) && !url.hash) {
      if (queryMatches({key: /^[A-Za-z0-9_.-]{1,120}$/, review: /^1$/}, ['key']))
        return {href: url.pathname + url.search};
    }

    if (url.pathname === '/student/bank/school' && !url.hash
        && /^\?course=[1-9]\d*$/.test(url.search)
        && queryMatches({course: /^[1-9]\d*$/}, ['course'])) {
      return {href: url.pathname + url.search, clearQuestionContext: true};
    }

    if (url.pathname === '/student' && !url.search
        && url.hash === '#student-homework') {
      return {href: url.pathname + url.hash, clearQuestionContext: true};
    }

    const lecture = /^\/student\/lecture\/([A-Za-z0-9_.-]+)$/.exec(url.pathname);
    if (lecture && /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(lecture[1])
        && !url.search && (!url.hash || /^#question-[1-9]\d*$/.test(url.hash))) {
      return {href: url.pathname + url.hash};
    }
    return null;
  }

  function renderWorkflowActions(rawActions) {
    if (root.dataset.role !== 'student' || !Array.isArray(rawActions) || !rawActions.length) return;
    const actions = [];
    const seen = new Set();
    rawActions.forEach(function (action) {
      if (!action || typeof action !== 'object' || Array.isArray(action)
          || action.type !== 'navigate' || typeof action.label !== 'string'
          || !action.label.trim()) return;
      const target = studentWorkflowTarget(action.href);
      if (!target || seen.has(target.href)) return;
      seen.add(target.href);

      let context = null;
      const source = action.context;
      const contextTarget = source && typeof source === 'object' && !Array.isArray(source)
        && source.url != null ? studentWorkflowTarget(source.url) : null;
      if (!target.clearQuestionContext
          && source && typeof source === 'object' && !Array.isArray(source)
          && (source.url == null || contextTarget && contextTarget.href === target.href)) {
        const cleanString = function (value, max) {
          return typeof value === 'string' ? value.trim().slice(0, max) : '';
        };
        context = {
          url: target.href,
          material: cleanString(source.material, 100),
          no: cleanString(source.no, 40),
          part_no: cleanString(source.part_no, 40),
          subject: cleanString(source.subject, 80),
          tags: Array.isArray(source.tags) ? source.tags.filter(function (tag) {
            return typeof tag === 'string' && tag.trim();
          }).slice(0, 10).map(function (tag) { return tag.trim().slice(0, 80); }) : []
        };
      }
      actions.push({href: target.href, context: context,
        clearQuestionContext: !!target.clearQuestionContext,
        label: action.label.trim().slice(0, 160)});
    });
    if (!actions.length) return;
    const box = document.createElement('div');
    box.className = 'assistant-workflow-actions';
    box.setAttribute('aria-label', '可在前台继续的流程');
    actions.slice(0, 6).forEach(function (action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'ghost assistant-workflow-action';
      button.textContent = action.label;
      button.addEventListener('click', function () {
        if (action.clearQuestionContext) setQuestionContext(null);
        else if (action.context) setQuestionContext(action.context, null);
        else setQuestionContext(null);
        window.location.assign(action.href);
      });
      box.appendChild(button);
    });
    body.appendChild(box);
    body.scrollTop = body.scrollHeight;
  }

  function selectedQuestionRows() {
    return Array.from(selectedWrongQuestions.values());
  }

  function renderWrongQuestionSelections(payload) {
    if (root.dataset.role !== 'student' || !payload || !Array.isArray(payload.items)
        || !payload.items.length) return;
    const rows = [];
    payload.items.forEach(function (raw) {
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return;
      const source = raw.source_type;
      const recordId = Number(raw.record_id);
      const context = normalizeQuestionContext(raw.context);
      const path = context && sameOriginPath(context.url, QUESTION_PATH);
      const match = path && /^\/student\/wrong-question\/(homework|bank|school|manual)\/([1-9]\d*)$/.exec(new URL(path).pathname);
      if (!match || match[1] !== source || Number(match[2]) !== recordId
          || !Number.isSafeInteger(recordId) || recordId < 1
          || typeof raw.label !== 'string' || !raw.label.trim()) return;
      rows.push({
        source_type: source, record_id: recordId, context: context,
        label: raw.label.trim().slice(0, 240), subject: typeof raw.subject === 'string' ? raw.subject : '',
        verdict: typeof raw.verdict === 'string' ? raw.verdict : '',
        review_status: typeof raw.review_status === 'string' ? raw.review_status : 'open',
        reviewed: raw.reviewed === true,
        tags: Array.isArray(raw.tags) ? raw.tags.filter(function (tag) {
          return typeof tag === 'string' && tag.trim();
        }).slice(0, 8) : []
      });
    });
    if (!rows.length) return;

    const box = document.createElement('section');
    box.className = 'assistant-wrong-selections';
    box.setAttribute('aria-label', '可勾选的本人错题');
    box.appendChild(textElement('h3', '', '勾选要继续复习的题目'));
    box.appendChild(textElement('p', 'assistant-card-meta',
      '只显示刚才本人错题查询返回的题目；自主收录不等于老师判错。'));
    const list = document.createElement('div');
    list.className = 'assistant-wrong-selections-list';
    rows.forEach(function (row) {
      const key = row.source_type + ':' + row.record_id;
      const label = document.createElement('label');
      label.className = 'assistant-wrong-selection';
      label.dataset.selectionKey = key;
      label._assistantSelection = row;
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.checked = selectedWrongQuestions.has(key);
      checkbox.setAttribute('aria-label', '选择' + row.label);
      const copy = document.createElement('span');
      copy.appendChild(textElement('strong', '', row.label));
      copy.appendChild(textElement('small', '', selectionSummary(row)));
      label.append(checkbox, copy);
      checkbox.addEventListener('change', function () {
        if (checkbox.checked) selectedWrongQuestions.set(key, row);
        else selectedWrongQuestions.delete(key);
        refreshSelectionUi();
      });
      list.appendChild(label);
    });
    box.appendChild(list);
    if (payload.truncated > 0) {
      box.appendChild(textElement('p', 'assistant-card-meta',
        '还有 ' + payload.truncated + ' 道未显示；可缩小学科/来源范围后再查。'));
    }
    const toolbar = document.createElement('div');
    toolbar.className = 'assistant-selection-actions';
    const countLabel = textElement('span', 'assistant-card-meta', '尚未勾选');
    const continueButton = document.createElement('button');
    continueButton.type = 'button';
    continueButton.className = 'ghost';
    continueButton.textContent = '带入对话';
    continueButton.disabled = true;
    continueButton.addEventListener('click', function () {
      const selected = selectedQuestionRows();
      if (!selected.length) return;
      if (selected.length === 1) {
        const selectedContext = selected[0].context;
        setQuestionContext(selectedContext, {
          variantsUrl: selectedContext.variantsUrl,
          saveUrlTemplate: selectedContext.saveUrlTemplate,
          practiceUrl: selectedContext.practiceUrl
        });
      } else setQuestionContext(null);
      input.value = '请结合我刚才勾选的 ' + selected.length
        + ' 道题，按学科和知识点比较它们的共同点与差异；区分正式判错和个人主动收录，'
        + '不要替我推断确定的错因。';
      fitAssistantInput();
      input.focus();
    });
    const reviewedButton = document.createElement('button');
    reviewedButton.type = 'button';
    reviewedButton.className = 'ghost';
    reviewedButton.textContent = '批量标记学习中';
    reviewedButton.disabled = true;
    reviewedButton.addEventListener('click', function () { updateSelectedQuestionStatus('reviewed'); });
    const masteredButton = document.createElement('button');
    masteredButton.type = 'button';
    masteredButton.className = 'ghost';
    masteredButton.textContent = '批量标记已掌握';
    masteredButton.disabled = true;
    masteredButton.addEventListener('click', function () { updateSelectedQuestionStatus('mastered'); });
    const clearButton = document.createElement('button');
    clearButton.type = 'button';
    clearButton.className = 'btn-link';
    clearButton.textContent = '清空选择';
    clearButton.addEventListener('click', function () {
      selectedWrongQuestions.clear();
      refreshSelectionUi();
    });
    toolbar.append(countLabel, continueButton, reviewedButton, masteredButton, clearButton);
    box.appendChild(toolbar);
    body.appendChild(box);
    body.scrollTop = body.scrollHeight;
    updateSelectionToolbar(toolbar, countLabel, continueButton, reviewedButton, masteredButton);
  }

  function refreshSelectionUi() {
    body.querySelectorAll('.assistant-wrong-selection').forEach(function (label) {
      const key = label.dataset.selectionKey;
      const checkbox = label.querySelector('input[type="checkbox"]');
      if (checkbox) checkbox.checked = selectedWrongQuestions.has(key);
      const detail = label.querySelector('small');
      if (detail && label._assistantSelection) detail.textContent = selectionSummary(label._assistantSelection);
    });
    body.querySelectorAll('.assistant-selection-actions').forEach(function (toolbar) {
      const controls = toolbar.querySelectorAll('button');
      const count = toolbar.querySelector('span');
      if (controls.length >= 3 && count) {
        updateSelectionToolbar(toolbar, count, controls[0], controls[1], controls[2]);
      }
    });
  }

  function selectionSummary(row) {
    const status = {open: '未掌握', reviewed: '学习中', mastered: '已掌握'}[row.review_status]
      || (row.reviewed ? '已复习' : '待复习');
    return [row.subject, row.verdict || '个人复习素材', status,
      (row.tags || []).join('、')].filter(Boolean).join(' · ');
  }

  function updateSelectionToolbar(toolbar, countLabel, continueButton, reviewedButton, masteredButton) {
    const count = selectedWrongQuestions.size;
    countLabel.textContent = count ? '已选 ' + count + ' 道' : '尚未勾选';
    continueButton.disabled = !count;
    reviewedButton.disabled = !count;
    masteredButton.disabled = !count;
  }

  async function updateSelectedQuestionStatus(status) {
    if (root.dataset.role !== 'student') return;
    const selected = selectedQuestionRows();
    if (!selected.length || !['reviewed', 'mastered'].includes(status)) return;
    const label = status === 'reviewed' ? '学习中' : '已掌握';
    if (!window.confirm('将把你勾选的 ' + selected.length + ' 道题标记为“' + label
        + '”。这只更新你本人的复习状态，不改变老师判定或成绩；继续吗？')) return;
    try {
      const response = await fetch('/student/wrong-questions/batch-status', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''},
        body: JSON.stringify({status: status, items: selected.map(function (item) {
          return {source_type: item.source_type, record_id: item.record_id};
        })})
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw new Error(data.error || '状态更新失败');
      selected.forEach(function (item) {
        item.review_status = status;
        item.reviewed = true;
      });
      refreshSelectionUi();
      addSystemMessage(data.message || ('已更新 ' + selected.length + ' 道题的个人复习状态。'));
    } catch (error) {
      addSystemMessage(error.message || '状态更新失败；题目可能已失效，请刷新错题列表。');
    }
  }

  function textElement(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    el.textContent = text == null ? '' : String(text);
    return el;
  }

  function isActiveVariantResults(results) {
    return root.dataset.role === 'student' && !!results && variantResults === results
      && !!questionContext && questionContext.variantsUrl === results.variantsUrl;
  }

  function appendVariantOutput() {
    if (variantOutputNode && variantOutputNode.parentNode) variantOutputNode.remove();
    variantOutputNode = null;
    updateVariantButton();
    if (!questionContext || !questionContext.variantsUrl
        || (!variantNotice && !variantResults)) return;
    const section = document.createElement('section');
    section.className = 'assistant-variant-output';
    section.setAttribute('aria-live', 'polite');
    section.appendChild(textElement('h3', '', '英语变式练习'));
    section.appendChild(textElement('p', 'assistant-variant-disclaimer',
      'AI 生成仅供练习与核对。未保存的变式只在当前对话页显示；请先保存，再离开或切换题目。'));
    if (variantNotice) section.appendChild(textElement('p', 'assistant-variant-status', variantNotice));

    if (variantResults && variantResults.variantsUrl === questionContext.variantsUrl) {
      if (variantResults.items.some(function (item) { return item.saved; })) {
        const link = document.createElement('a');
        link.href = variantResults.practiceUrl;
        link.textContent = '去我的专属题库';
        link.className = 'assistant-variant-practice-link';
        section.appendChild(link);
      }
      const unsavedItems = variantResults.items.filter(function (item) { return !item.saved; });
      if (unsavedItems.length) {
        const results = variantResults;
        const saveAllButton = document.createElement('button');
        saveAllButton.type = 'button';
        saveAllButton.className = 'btn-link';
        saveAllButton.textContent = results.savingAll
          ? '正在逐题保存…' : '全部保存到我的专属题库';
        saveAllButton.disabled = !!results.savingAll || !!results.generating
          || results.items.some(function (item) { return item.saving; });
        saveAllButton.addEventListener('click', function () { saveAllVariants(results); });
        section.appendChild(saveAllButton);
      }
      if (variantResults.bulkNotice) {
        section.appendChild(textElement('p', 'assistant-variant-status', variantResults.bulkNotice));
      }
      variantResults.items.forEach(function (item, index) {
        const results = variantResults;
        const question = item.question;
        const card = document.createElement('article');
        card.className = 'assistant-variant-item';
        card.appendChild(textElement('h4', '', (index + 1) + '. ' + (question.title || '英语练习')));
        card.appendChild(textElement('p', 'assistant-variant-stem', question.stem || '（暂无题干）'));
        const concepts = Array.isArray(question.tested_concepts)
          ? question.tested_concepts.filter(function (tag) { return typeof tag === 'string' && tag; })
          : (Array.isArray(question.target_tags) ? question.target_tags : []);
        card.appendChild(textElement('p', 'assistant-variant-meta',
          '题型：' + (question.question_type_label || question.question_type || '待标注')
          + ' · 考点：' + (concepts.length ? concepts.join('、') : '待标注')));
        card.appendChild(textElement('p', 'assistant-variant-meta',
          'AI 模型：' + (question.model || '未记录') + ' · 生成时间：' + (question.generated_at || '未记录')));

        const details = document.createElement('details');
        details.className = 'assistant-variant-answer';
        details.appendChild(textElement('summary', '', '答案与解析（默认折叠）'));
        details.appendChild(textElement('p', '', '答案：' + (question.answer || '未提供')));
        details.appendChild(textElement('p', '', '解析：' + (question.solution || '未提供')));
        card.appendChild(details);

        const saveRow = document.createElement('div');
        saveRow.className = 'assistant-variant-save-row';
        const saveButton = document.createElement('button');
        saveButton.type = 'button';
        saveButton.textContent = item.saved ? '已存入我的专属题库' : '存入我的专属题库';
        saveButton.disabled = !!results.savingAll || !!results.generating || !!item.saved
          || results.items.some(function (savingItem) { return savingItem.saving; });
        const receipt = textElement('span', 'assistant-variant-save-receipt', item.receipt || '');
        saveButton.addEventListener('click', function () { saveVariant(item, results); });
        saveRow.appendChild(saveButton);
        saveRow.appendChild(receipt);
        card.appendChild(saveRow);
        section.appendChild(card);
      });
    }
    body.appendChild(section);
    variantOutputNode = section;
  }

  function cardSuggestionEndpoints() {
    const questionUrl = questionContext && sameOriginPath(questionContext.url, QUESTION_PATH);
    if (!questionUrl) return null;
    const base = questionUrl;
    const suggest = base + '/card-suggestions';
    const generate = suggest + '/generate';
    const adopt = suggest + '/adopt';
    if (!sameOriginPath(suggest, /^\/student\/wrong-question\/(?:homework|bank|school|manual)\/[1-9]\d*\/card-suggestions$/)
        || !sameOriginPath(generate, /^\/student\/wrong-question\/(?:homework|bank|school|manual)\/[1-9]\d*\/card-suggestions\/generate$/)
        || !sameOriginPath(adopt, /^\/student\/wrong-question\/(?:homework|bank|school|manual)\/[1-9]\d*\/card-suggestions\/adopt$/)) return null;
    return {questionUrl: questionUrl, suggest: suggest, generate: generate, adopt: adopt};
  }

  function isCurrentCardSuggestion(state) {
    const endpoints = cardSuggestionEndpoints();
    return root.dataset.role === 'student' && !!state && cardSuggestionState === state
      && !!endpoints && endpoints.questionUrl === state.questionUrl;
  }

  function appendCardSuggestionOutput() {
    if (cardOutputNode && cardOutputNode.parentNode) cardOutputNode.remove();
    cardOutputNode = null;
    const endpoints = cardSuggestionEndpoints();
    const state = cardSuggestionState;
    if (!endpoints || !state || endpoints.questionUrl !== state.questionUrl) return;
    const section = document.createElement('section');
    section.className = 'assistant-card-output';
    section.setAttribute('aria-live', 'polite');
    section.appendChild(textElement('h3', '', '这道错题 · 专属记忆卡'));
    section.appendChild(textElement('p', 'assistant-card-meta',
      '先查本人可见的系统卡覆盖情况；AI 候选不会自动写入。你检查、编辑并确认采纳后，才会进入个人卡组。'));
    if (state.loading) section.appendChild(textElement('p', 'assistant-card-status', '正在检查系统卡覆盖情况…'));
    if (state.generating) section.appendChild(textElement('p', 'assistant-card-status', '正在针对未覆盖内容生成候选卡…'));
    if (state.notice) section.appendChild(textElement('p', 'assistant-card-status', state.notice));
    if (state.error) {
      const error = textElement('p', 'assistant-card-status is-error', state.error);
      section.appendChild(error);
      if (/补录当时的答案/.test(state.error)) {
        const open = document.createElement('a');
        open.href = endpoints.questionUrl;
        open.textContent = '去题目详情补录答案 →';
        open.className = 'assistant-variant-practice-link';
        section.appendChild(open);
      }
    }

    if (state.decks && state.decks.length && (state.matches.length || state.cards.length)) {
      const label = document.createElement('label');
      label.className = 'assistant-card-meta';
      label.textContent = '个人卡组：';
      const select = document.createElement('select');
      const create = document.createElement('option');
      create.value = '0';
      create.textContent = '新建「错题卡片」';
      select.appendChild(create);
      state.decks.forEach(function (deck) {
        if (!deck || !Number.isSafeInteger(Number(deck.id)) || Number(deck.id) < 1
            || typeof deck.name !== 'string') return;
        const option = document.createElement('option');
        option.value = String(Number(deck.id));
        option.textContent = deck.name + '（' + (Number(deck.card_count) || 0) + ' 张）';
        select.appendChild(option);
      });
      if (Number.isSafeInteger(Number(state.deckId))) select.value = String(Number(state.deckId));
      select.addEventListener('change', function () { state.deckId = Number(select.value) || 0; });
      label.appendChild(select);
      section.appendChild(label);
    }

    if (state.matches && state.matches.length) {
      section.appendChild(textElement('h4', '', state.localOnly
        ? '本地召回（没有进行 AI 语义查重）' : '可能相关的系统卡'));
      state.matches.forEach(function (match) {
        if (!match || typeof match !== 'object') return;
        const item = document.createElement('article');
        item.className = 'assistant-card-match';
        item.appendChild(textElement('p', 'assistant-card-meta',
          (match.deck_name || '系统卡组') + (match.ai_coverage ? ' · ' + match.ai_coverage : '')
          + (match.ai_confidence != null ? ' · 置信度 ' + Math.round(Number(match.ai_confidence) * 100) + '%' : '')));
        item.appendChild(textElement('strong', '', match.front || '（无卡片正面）'));
        const back = document.createElement('details');
        back.appendChild(textElement('summary', '', '查看卡片背面'));
        back.appendChild(textElement('p', '', match.back || '（无卡片背面）'));
        item.appendChild(back);
        if (match.ai_reason || match.reason) {
          item.appendChild(textElement('p', 'assistant-card-meta', match.ai_reason || match.reason));
        }
        const actions = document.createElement('div');
        actions.className = 'assistant-card-actions';
        if (!match.joined && !match.adopted) {
          const link = document.createElement('a');
          link.href = '/student/cards?source=system';
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = '去系统卡片页查看 / 加入';
          actions.appendChild(link);
        } else {
          const copy = document.createElement('button');
          copy.type = 'button';
          copy.textContent = match.adopted ? '已复制到个人卡组' : '复制到我的专属卡片';
          copy.disabled = !!match.adopted || state.loading || state.generating;
          copy.addEventListener('click', function () {
            if (!Number.isSafeInteger(Number(match.card_id)) || Number(match.card_id) < 1) return;
            adoptAssistantCard(state, item, {system_card_id: Number(match.card_id)}, match);
          });
          actions.appendChild(copy);
        }
        if (match.receipt) actions.appendChild(textElement('span', 'assistant-card-meta', match.receipt));
        if (match.deck_url) {
          const link = document.createElement('a');
          link.href = match.deck_url;
          link.textContent = '查看个人卡组';
          actions.appendChild(link);
        }
        item.appendChild(actions);
        section.appendChild(item);
      });
    }

    if (state.uncoveredPoints && state.uncoveredPoints.length) {
      const list = document.createElement('ul');
      state.uncoveredPoints.slice(0, 12).forEach(function (point) {
        if (typeof point === 'string' && point.trim()) list.appendChild(textElement('li', '', point));
      });
      if (list.childNodes.length) {
        section.appendChild(textElement('h4', '', '尚未覆盖的知识点 / 错因'));
        section.appendChild(list);
      }
    }

    if (state.stageToken && !state.localOnly && !state.fullyCovered && !state.generating) {
      const generate = document.createElement('button');
      generate.type = 'button';
      generate.textContent = '生成未覆盖内容的记忆卡候选';
      generate.addEventListener('click', function () { generateAssistantCards(state); });
      section.appendChild(generate);
    }
    (state.cards || []).forEach(function (card) {
      if (!card || typeof card !== 'object') return;
      const item = document.createElement('article');
      item.className = 'assistant-card-suggestion';
      item.appendChild(textElement('p', 'assistant-card-meta',
        (card.kind === 'error' ? '错因提醒' : '知识点')
        + (card.confidence != null ? ' · 置信度 ' + Math.round(Number(card.confidence) * 100) + '%' : '')
        + (card.reason ? ' · ' + card.reason : '')));
      const front = document.createElement('textarea');
      front.rows = 2;
      front.value = card.front || '';
      front.setAttribute('aria-label', '记忆卡正面');
      const back = document.createElement('textarea');
      back.rows = 3;
      back.value = card.back || '';
      back.setAttribute('aria-label', '记忆卡背面');
      const tags = document.createElement('input');
      tags.value = card.tags || '';
      tags.placeholder = '标签（空格分隔）';
      tags.setAttribute('aria-label', '记忆卡标签');
      item.append(front, back, tags);
      const actions = document.createElement('div');
      actions.className = 'assistant-card-actions';
      const adopt = document.createElement('button');
      adopt.type = 'button';
      adopt.textContent = card.adopted ? '已加入专属卡片' : '确认采纳到专属卡片';
      adopt.disabled = !!card.adopted;
      adopt.addEventListener('click', function () {
        adoptAssistantCard(state, item, {
          front: front.value, back: back.value, tags: tags.value
        }, card);
      });
      actions.appendChild(adopt);
      if (card.receipt) actions.appendChild(textElement('span', 'assistant-card-meta', card.receipt));
      if (card.deck_url) {
        const link = document.createElement('a');
        link.href = card.deck_url;
        link.textContent = '查看个人卡组';
        actions.appendChild(link);
      }
      item.appendChild(actions);
      section.appendChild(item);
    });
    body.appendChild(section);
    cardOutputNode = section;
    body.scrollTop = body.scrollHeight;
  }

  async function assistantCardPost(endpoint, payload) {
    const url = new URL(endpoint, window.location.href);
    if (url.origin !== window.location.origin || url.username || url.password) {
      throw new Error('记忆卡流程地址无效，请刷新页面重试。');
    }
    const response = await fetch(url.pathname, {
      method: 'POST', credentials: 'same-origin',
      headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
        'X-CSRF-Token': csrf ? csrf.content : ''},
      body: JSON.stringify(payload || {})
    });
    const data = await response.json().catch(function () { return {}; });
    if (!response.ok || !data.ok) {
      const error = new Error(data.error || '记忆卡操作失败，请稍后重试。');
      error.payload = data;
      throw error;
    }
    return data;
  }

  async function startCardSuggestionCheck(skillSubmission) {
    skillSubmission = skillSubmission || pendingSkillWorkflowSubmission;
    const endpoints = cardSuggestionEndpoints();
    if (root.dataset.role !== 'student' || !endpoints) return false;
    if (!window.confirm('将检查这道错题与本人可见系统卡的覆盖情况。系统会在 AI 可用时进行语义查重；此步不会生成或保存卡片。继续吗？')) return false;
    const isSkillSubmission = pageMode && skillSubmission && skillSubmission.skill
      && skillSubmission.skill.id === 'memory_card';
    const skillDraft = input ? input.value.trim() : '';
    if (isSkillSubmission) {
      const message = {
        role: 'user',
        content: skillDraft || '请围绕当前这道本人可见的错题检查记忆卡覆盖情况。',
        skill_id: skillSubmission.skill.id,
        skill_label: skillSubmission.alias || skillSubmission.skill.label
      };
      messages.push(message);
      bubble('user', message.content, '', '', message);
      save();
      isAssistantBusy = true;
      updateSkillComposerUI(false);
    }
    const state = {
      questionUrl: endpoints.questionUrl, loading: true, generating: false,
      stageToken: '', matches: [], uncoveredPoints: [], cards: [], decks: [],
      deckId: 0, fullyCovered: false, localOnly: false, notice: '', error: ''
    };
    cardSuggestionState = state;
    appendCardSuggestionOutput();
    try {
      const data = await assistantCardPost(endpoints.suggest, {});
      if (!isCurrentCardSuggestion(state)) return;
      state.stageToken = typeof data.stage_token === 'string' ? data.stage_token : '';
      state.matches = Array.isArray(data.matches) ? data.matches : [];
      state.uncoveredPoints = Array.isArray(data.uncovered_points) ? data.uncovered_points : [];
      state.cards = [];
      state.decks = Array.isArray(data.decks) ? data.decks : [];
      state.deckId = Number(data.default_deck_id) || 0;
      state.fullyCovered = data.fully_covered === true;
      state.localOnly = data.local_only === true;
      state.notice = data.notice || (state.fullyCovered
        ? '已有系统卡完整覆盖主要内容，可复用或复制到个人卡组。'
        : '查重完成；是否生成缺口卡由你决定。');
    } catch (error) {
      if (!isCurrentCardSuggestion(state)) return;
      state.error = error.message || '查重失败，请稍后重试。';
    } finally {
      state.loading = false;
      if (isCurrentCardSuggestion(state)) appendCardSuggestionOutput();
      if (isSkillSubmission) {
        if (!state.error) {
          input.value = '';
          fitAssistantInput();
          if (selectedSkill === skillSubmission.skill) removeSelectedSkill();
        } else {
          input.value = skillDraft;
          fitAssistantInput();
        }
        isAssistantBusy = false;
        updateSkillComposerUI(false);
      }
    }
    return !state.error;
  }

  async function generateAssistantCards(state) {
    const endpoints = cardSuggestionEndpoints();
    if (!endpoints || !isCurrentCardSuggestion(state) || !state.stageToken || state.generating) return;
    if (!window.confirm('将针对未覆盖知识点调用 AI 生成个人记忆卡候选；候选只预览，不会自动保存。继续吗？')) return;
    state.generating = true;
    state.error = '';
    appendCardSuggestionOutput();
    try {
      const data = await assistantCardPost(endpoints.generate, {stage_token: state.stageToken});
      state.stageToken = '';
      state.cards = Array.isArray(data.cards) ? data.cards : [];
      state.notice = '候选卡已生成。你可以编辑正面、背面和标签，再逐张确认采纳。';
    } catch (error) {
      state.stageToken = '';
      state.error = error.message || '生成候选卡失败，请重新查重后重试。';
    } finally {
      state.generating = false;
      if (isCurrentCardSuggestion(state)) appendCardSuggestionOutput();
    }
  }

  async function adoptAssistantCard(state, itemNode, cardPayload, targetCard) {
    const endpoints = cardSuggestionEndpoints();
    if (!endpoints || !isCurrentCardSuggestion(state)) return;
    const chosenDeck = Number(state.deckId) || 0;
    if (!window.confirm('确认把这张卡写入你自己的专属卡片？系统卡仍保持只读，个人卡可在“我的专属卡片”中管理。')) return;
    state.error = '';
    itemNode.querySelectorAll('button').forEach(function (button) { button.disabled = true; });
    try {
      const data = await assistantCardPost(endpoints.adopt, Object.assign({}, cardPayload, {
        deck_id: chosenDeck
      }));
      const deckId = Number(data.deck_id);
      const deckUrl = Number.isSafeInteger(deckId) && deckId > 0
        ? '/student/cards?source=personal&deck=' + encodeURIComponent(deckId) : '';
      if (targetCard) {
        targetCard.adopted = true;
        targetCard.receipt = data.message || '已加入个人卡组。';
        targetCard.deck_url = deckUrl;
      }
      state.notice = data.message || (data.duplicate ? '这张卡已在当前卡组中。' : '已加入个人专属卡片。');
    } catch (error) {
      state.error = error.message || '采纳失败，请稍后重试。';
      itemNode.querySelectorAll('button').forEach(function (button) { button.disabled = false; });
    } finally {
      if (isCurrentCardSuggestion(state)) appendCardSuggestionOutput();
    }
  }

  async function saveVariant(item, results) {
    if (root.dataset.role !== 'student' || !results || !results.items.includes(item)
        || results.generating || item.saving || item.saved) return false;
    const template = sameOriginPath(results.saveUrlTemplate, SAVE_TEMPLATE_PATH);
    const id = Number(item.question && item.question.id);
    if (!template || !Number.isSafeInteger(id) || id < 1) {
      item.receipt = '保存失败：题目缺少有效的保存信息，请重试或联系老师。';
      if (isActiveVariantResults(results)) appendVariantOutput();
      return false;
    }
    const url = template.replace(/\/0\/save$/, '/' + id + '/save');
    item.saving = true;
    item.receipt = '正在保存…';
    if (isActiveVariantResults(results)) appendVariantOutput();
    let succeeded = false;
    try {
      const response = await fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Accept': 'application/json', 'X-CSRF-Token': csrf ? csrf.content : '' }
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw new Error(data.error || ('保存失败（' + response.status + '）'));
      item.saved = true;
      item.receipt = '已成功存入我的专属题库。';
      succeeded = true;
    } catch (error) {
      item.receipt = error.message || '保存失败，请稍后重试。';
    } finally {
      item.saving = false;
      if (isActiveVariantResults(results)) appendVariantOutput();
    }
    return succeeded;
  }

  async function saveAllVariants(results) {
    if (!isActiveVariantResults(results) || results.savingAll || results.generating
        || results.items.some(function (item) { return item.saving; })) return;
    results.savingAll = true;
    results.bulkNotice = '';
    if (isActiveVariantResults(results)) appendVariantOutput();
    const pendingItems = results.items.filter(function (item) { return !item.saved; });
    let attempted = 0;
    try {
      for (let index = 0; index < pendingItems.length; index += 1) {
        if (!isActiveVariantResults(results)) break;
        const item = pendingItems[index];
        if (item.saved || item.saving) continue;
        attempted += 1;
        results.bulkNotice = '正在保存第 ' + (index + 1) + ' / ' + pendingItems.length + ' 道英语变式…';
        if (isActiveVariantResults(results)) appendVariantOutput();
        await saveVariant(item, results);
      }
      const unsavedCount = results.items.filter(function (item) { return !item.saved; }).length;
      results.bulkNotice = unsavedCount
        ? '已处理 ' + attempted + ' 道；' + unsavedCount + ' 道未保存成功，可单题重试或再次批量保存。'
        : '全部变式已成功存入我的专属题库。';
    } finally {
      results.savingAll = false;
      if (isActiveVariantResults(results)) appendVariantOutput();
    }
  }

  async function generateVariants() {
    if (!questionContext || root.dataset.role !== 'student' || !isEnglishQuestion(questionContext)) return;
    const endpoint = sameOriginPath(questionContext.variantsUrl, VARIANTS_PATH);
    const saveUrlTemplate = sameOriginPath(questionContext.saveUrlTemplate, SAVE_TEMPLATE_PATH);
    const practiceUrl = sameOriginPath(questionContext.practiceUrl, PRACTICE_PATH);
    if (!endpoint || !saveUrlTemplate || !practiceUrl) return;
    const previous = variantResults && variantResults.variantsUrl === endpoint ? variantResults : null;
    if (previous && (previous.savingAll || previous.generating
        || previous.items.some(function (item) { return item.saving; }))) return;
    const settings = selectedVariantSettings();
    if (!settings) return;
    if (!window.confirm('生成 ' + settings.count + ' 道英语变式会消耗一次生成额度（一次生成请求；即使生成失败也可能计入）。现在继续吗？')) return;
    const authorizedUrl = endpoint;
    generateVariantsBtn.disabled = true;
    const previousItems = previous ? previous.items.slice() : [];
    variantResults = previous || {
      variantsUrl: authorizedUrl, saveUrlTemplate: saveUrlTemplate,
      practiceUrl: practiceUrl, items: [], savingAll: false, bulkNotice: ''
    };
    variantResults.generating = true;
    variantResults.bulkNotice = '';
    variantNotice = '正在生成英语变式…';
    appendVariantOutput();
    try {
      const response = await fetch(authorizedUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Accept': 'application/json',
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''
        },
        body: JSON.stringify(settings)
      });
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw new Error(data.error || ('生成失败（' + response.status + '）'));
      if (!Array.isArray(data.variants)) throw new Error('返回内容格式异常，请稍后重试。');
      if (questionContext && questionContext.variantsUrl === authorizedUrl) {
        variantResults.items = previousItems.concat(data.variants.map(function (question) {
          return { question: question && typeof question === 'object' ? question : {}, saved: false, saving: false, receipt: '' };
        }));
        variantNotice = '已生成 ' + data.variants.length + ' 道英语变式。';
      }
    } catch (error) {
      if (questionContext && questionContext.variantsUrl === authorizedUrl) {
        variantNotice = error.message || '生成失败，请稍后重试。';
      }
    } finally {
      generateVariantsBtn.disabled = false;
      if (questionContext && questionContext.variantsUrl === authorizedUrl
          && variantResults && variantResults.variantsUrl === authorizedUrl) {
        variantResults.generating = false;
      }
      appendVariantOutput();
      body.scrollTop = body.scrollHeight;
    }
  }

  function renderAll() {
    syncActiveChatPracticeFromMessages();
    body.innerHTML = '';
    if (!messages.length) {
      const emptyTemplate = pageMode ? document.getElementById('assistant-page-empty-state') : null;
      if (emptyTemplate && emptyTemplate.content) {
        body.appendChild(emptyTemplate.content.cloneNode(true));
      } else {
        const hint = document.createElement('p');
        hint.className = 'assistant-hint';
        hint.textContent = hintText;
        body.appendChild(hint);
      }
      appendVariantOutput();
      appendCardSuggestionOutput();
      return;
    }
    messages.forEach(function (m) { bubble(m.role, m.content, m.answer_model, m.generated_by, m); });
    appendVariantOutput();
    appendCardSuggestionOutput();
  }

  function pending(announcementText, visibleMessage) {
    const row = document.createElement('div');
    row.className = 'assistant-msg-row';
    row.appendChild(avatar());
    const div = document.createElement('div');
    div.className = 'assistant-msg assistant-assistant assistant-pending';
    div.setAttribute('role', 'status');
    div.setAttribute('aria-live', 'polite');
    div.innerHTML = '<span class="dot"></span><span class="dot"></span><span class="dot"></span>';
    if (visibleMessage) {
      const visibleStatus = document.createElement('span');
      visibleStatus.className = 'assistant-pending-message';
      visibleStatus.textContent = visibleMessage;
      div.appendChild(visibleStatus);
    }
    if (pageMode) {
      const announcement = document.createElement('span');
      announcement.className = 'assistant-sr-only';
      announcement.textContent = announcementText || '正在查询你本人可见的数据…';
      div.appendChild(announcement);
    }
    row.appendChild(div);
    body.appendChild(row);
    body.scrollTop = body.scrollHeight;
    return row;
  }

  function updatePendingStatus(row, message) {
    const announcement = row && row.querySelector('.assistant-sr-only');
    if (announcement && message) announcement.textContent = message;
    const visibleStatus = row && row.querySelector('.assistant-pending-message');
    if (visibleStatus && message) visibleStatus.textContent = message;
  }

  function addImageBatchItemStopControl(container, item) {
    if (!container || !item) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'assistant-image-batch-stop';
    button.textContent = '停止本题';
    button.setAttribute('aria-label', '停止第 ' + item.index + ' 张题图分析');
    button.addEventListener('click', function () {
      if (item.state === 'queued') {
        item.state = 'cancelled';
        updatePendingStatus(item.pendingRow,
          '第 ' + item.index + ' / ' + item.total + ' 张题图：已停止，图片未发送。');
      } else if (item.state === 'processing' && item.abortController) {
        item.abortController.abort();
      }
      button.disabled = true;
      button.textContent = '已停止';
    });
    item.stopButtons = item.stopButtons || [];
    item.stopButtons.push(button);
    container.appendChild(button);
  }

  function disableImageBatchItemStopControls(item, label) {
    (item.stopButtons || []).forEach(function (button) {
      button.disabled = true;
      if (label) button.textContent = label;
    });
  }

  function createAssistantStreamCard() {
    const node = bubble('assistant', '', '', 'ai');
    const content = node.querySelector('.assistant-md');
    const credit = node.querySelector('.assistant-model-credit');
    if (credit) credit.remove();
    const status = document.createElement('p');
    status.className = 'assistant-image-solve-stream-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = '正在生成回答…';
    node.appendChild(status);
    return {node: node, contentNode: content, statusNode: status,
      text: '', renderedText: null, timer: null};
  }

  function flushAssistantStreamCard(card) {
    if (!card) return;
    const followOutput = body.scrollHeight - body.clientHeight - body.scrollTop <= 100;
    if (card.timer) {
      window.clearTimeout(card.timer);
      card.timer = null;
    }
    if (card.renderedText !== card.text && card.contentNode) {
      card.contentNode.innerHTML = renderMarkdown(card.text);
      card.renderedText = card.text;
      renderMath(card.contentNode);
    }
    if (followOutput) body.scrollTop = body.scrollHeight;
  }

  function queueAssistantStreamText(card, text) {
    if (!card || typeof text !== 'string' || !text) return;
    card.text += text;
    if (!card.timer) {
      card.timer = window.setTimeout(function () {
        flushAssistantStreamCard(card);
      }, 45);
    }
  }

  function finishAssistantStreamCard(card, finalText, answerModel, generatedBy) {
    if (!card) return null;
    flushAssistantStreamCard(card);
    const followOutput = body.scrollHeight - body.clientHeight - body.scrollTop <= 100;
    if (card.text !== finalText && card.contentNode) {
      card.contentNode.innerHTML = renderMarkdown(finalText);
      card.text = finalText;
      card.renderedText = finalText;
      renderMath(card.contentNode);
    }
    if (card.statusNode) card.statusNode.remove();
    const credit = document.createElement('p');
    credit.className = 'assistant-model-credit';
    const label = document.createElement('span');
    label.className = generatedBy === 'system' ? 'assistant-system-label' : 'assistant-ai-label';
    label.textContent = generatedBy === 'system' ? '系统提示' : 'AI 生成 · 请核对';
    credit.appendChild(label);
    if (generatedBy !== 'system') {
      appendModelCredit(credit, answerModel, '当前配置模型');
      credit.title = '接口返回的模型标识；未提供时使用本次配置标识。第三方网关内部路由无法核验。';
    }
    card.node.appendChild(credit);
    if (followOutput) body.scrollTop = body.scrollHeight;
    return card.node;
  }

  function failAssistantStreamCard(card, message) {
    if (!card) return;
    flushAssistantStreamCard(card);
    if (card.statusNode) {
      card.statusNode.classList.add('is-error');
      card.statusNode.textContent = message || '回答未完整结束；没有保存为完整答案。';
    }
  }

  async function readAssistantReplyStream(response, onEvent) {
    const contentType = String(response.headers.get('content-type') || '').toLowerCase();
    if (!response.ok || !contentType.includes('text/event-stream') || !response.body) {
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || data.error) {
        return {type: 'error', error: data.error || ('请求失败（' + response.status + '）'),
          status: response.status, error_code: data.error_code || 'request_error',
          retryable: data.retryable !== false, selections: data.selections};
      }
      const complete = Object.assign({type: 'complete'}, data);
      onEvent(complete);
      return complete;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let terminal = null;
    function dispatch(block) {
      const dataLines = block.split(/\r?\n/).filter(function (line) {
        return line.indexOf('data:') === 0;
      }).map(function (line) { return line.slice(5).replace(/^ /, ''); });
      if (!dataLines.length) return;
      let payload;
      try { payload = JSON.parse(dataLines.join('\n')); }
      catch (error) { throw new Error('对话流格式无效，请稍后重试。'); }
      if (!payload || typeof payload !== 'object') return;
      if (payload.type === 'complete' || payload.type === 'error') terminal = payload;
      onEvent(payload);
    }
    try {
      while (true) {
        const part = await reader.read();
        buffer += decoder.decode(part.value || new Uint8Array(), {stream: !part.done});
        let separator;
        while ((separator = /\r?\n\r?\n/.exec(buffer))) {
          dispatch(buffer.slice(0, separator.index));
          buffer = buffer.slice(separator.index + separator[0].length);
        }
        if (part.done) break;
      }
      if (buffer.trim()) dispatch(buffer);
    } catch (error) {
      try { await reader.cancel(); } catch (ignored) { /* already closed */ }
      throw error;
    } finally {
      try { reader.releaseLock(); } catch (ignored) { /* already released */ }
    }
    if (!terminal) {
      const error = new Error('对话连接提前结束；请检查网络后重试。');
      error.retryable = true;
      throw error;
    }
    return terminal;
  }

  async function requestAssistantReply(skillSubmission) {
    const dot = pending();
    let streamCard = null;
    const abortController = pageMode ? new AbortController() : null;
    if (abortController) {
      activeGenerationController = abortController;
      updateSkillComposerUI(false);
    }
    const waitStarted = performance.now();
    let reasoningStage = false;
    let slowNoticeTimer = null;
    // 推理阶段没有正文可流式展示，用计时提示让学生知道模型还在推导。
    function scheduleChatWaitNotice(delay) {
      window.clearTimeout(slowNoticeTimer);
      slowNoticeTimer = window.setTimeout(function () {
        if (!dot.isConnected || streamCard) return;
        const elapsedSeconds = Math.max(1, Math.floor((performance.now() - waitStarted) / 1000));
        updatePendingStatus(dot, reasoningStage
          ? '模型正在推理，已思考 ' + elapsedSeconds + ' 秒（综合题会更久）；可以随时点击“停止”。'
          : '模型仍在整理回答，已等待 ' + elapsedSeconds + ' 秒；可以随时点击“停止”。');
        scheduleChatWaitNotice(2500);
      }, delay || 2500);
    }
    if (abortController) scheduleChatWaitNotice();
    try {
      const selected = selectedQuestionRows();
      const payload = {
        messages: messages.slice(-12).map(function (message) {
          const hintedContent = message.role === 'user' && message.skill_label
            ? '（本轮提到的可选方向：' + cleanSkillText(message.skill_label, 100)
              + '；仅作上下文提示，不锁定模式或权限）\n' + message.content
            : message.content;
          return {role: message.role, content: message.image_solve_analysis
            ? imageAnalysisContext(message.image_solve_analysis) : hintedContent};
        }),
        question_url: questionContext ? questionContext.url : ''
      };
      if (abortController) payload.stream = true;
      if (root.dataset.role === 'student' && skillSubmission && isChatToolSkill(skillSubmission.skill)) {
        payload.skill_id = skillSubmission.skill.id;
        payload.skill_args = skillSubmission.skillArgs
          && typeof skillSubmission.skillArgs === 'object' && !Array.isArray(skillSubmission.skillArgs)
          ? skillSubmission.skillArgs : {};
      }
      if (selected.length) {
        payload.selected_questions = selected.map(function (item) {
          return {source_type: item.source_type, record_id: item.record_id};
        });
      }
      if (root.dataset.role === 'student' && imageSolveDraft && imageSolveDraft.token) {
        // 带上题图草稿 token，服务端才能校验并支持在对话里修订答案、标签、难度或直接保存。
        payload.draft_token = imageSolveDraft.token;
      }
      const resp = await fetch('/assistant/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Accept': abortController ? 'text/event-stream' : 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''
        },
        body: JSON.stringify(payload),
        signal: abortController ? abortController.signal : undefined,
      });
      let data;
      if (abortController) {
        data = await readAssistantReplyStream(resp, function (event) {
          if (event.type === 'status') {
            updatePendingStatus(dot, event.message || '正在整理你的问题…');
          } else if (event.type === 'thinking') {
            // 收到推理信号后换成带秒数的提示，并改用更短的刷新间隔。
            reasoningStage = true;
            updatePendingStatus(dot, event.message || '模型正在推理…');
            scheduleChatWaitNotice(1200);
          } else if (event.type === 'delta') {
            reasoningStage = false;
            window.clearTimeout(slowNoticeTimer);
            dot.remove();
            if (!streamCard) streamCard = createAssistantStreamCard();
            queueAssistantStreamText(streamCard, event.text);
          }
        });
      } else {
        data = await resp.json().catch(function () { return {}; });
      }
      dot.remove();
      if (!resp.ok || data.type === 'error' || data.error) {
        if (streamCard && data.error) failAssistantStreamCard(streamCard, data.error);
        bubble('error', data.error || ('请求失败（' + resp.status + '）'));
        if (data.selections) renderWrongQuestionSelections(data.selections);
        return false;
      }
      chips(data.trace);
      const answer = data.reply || '（没有返回内容）';
      if (data.configured_model && modelLabel) modelLabel.textContent = '当前配置：' + data.configured_model;
      if (data.reference) {
        const referencePath = sameOriginPath(data.reference.url, QUESTION_PATH);
        const activePath = questionContext && sameOriginPath(questionContext.url, QUESTION_PATH);
        const bridge = referencePath && referencePath === activePath && questionContext.variantsUrl
          ? { variantsUrl: questionContext.variantsUrl, saveUrlTemplate: questionContext.saveUrlTemplate,
            practiceUrl: questionContext.practiceUrl }
          : null;
        setQuestionContext(data.reference, bridge);
      }
      messages.push({ role: 'assistant', content: answer, answer_model: data.answer_model, generated_by: data.generated_by });
      if (streamCard) finishAssistantStreamCard(streamCard, answer, data.answer_model, data.generated_by);
      else bubble('assistant', answer, data.answer_model, data.generated_by);
      renderWorkflowActions(data.actions);
      renderWrongQuestionSelections(data.selections);
      applyImageSolveChatResult(data.image_solve);
      save();
      return true;
    } catch (e) {
      dot.remove();
      if (e && e.name === 'AbortError') {
        if (streamCard) failAssistantStreamCard(streamCard, '已停止；部分内容未保存为完整答案。');
        addSystemMessage('已停止本次回答。上方部分内容未保存为完整答案；你可以继续追问或重新发送。');
        return false;
      }
      if (streamCard) failAssistantStreamCard(streamCard, '回答未完整结束；没有保存为完整答案。');
      bubble('error', '网络异常：' + e.message);
      return false;
    } finally {
      if (abortController && activeGenerationController === abortController) {
        activeGenerationController = null;
      }
    }
  }

  async function sendTextMessage(text, options) {
    const settings = options || {};
    const content = String(text || '').trim();
    if (!content) return;
    if (pageMode && activeChatPractice) {
      if (isPracticeEndIntent(content)) {
        input.value = '';
        fitAssistantInput();
        await endChatPractice(activeChatPractice.sessionId);
        return true;
      }
      if (activeChatPractice.state === 'awaiting_answer') {
        if (isPracticeHelpRequest(content)) {
          input.value = '';
          fitAssistantInput();
          const requestHint = {role: 'user', content: content};
          messages.push(requestHint);
          bubble('user', content, '', '', requestHint);
          addSystemMessage('提示：先回想「' + cleanSkillText(activeChatPractice.title || '这个知识点', 100)
            + '」相关概念，把题目已知和所求分开，再尝试写出第一步。参考答案仍会等你作答并自评后显示。');
          return true;
        }
        if (isPracticeSkipIntent(content)) {
          input.value = '';
          fitAssistantInput();
          const skipped = {role: 'user', content: '我选择跳过这道题。',
            practice_session_id: activeChatPractice.sessionId,
            practice_item_index: activeChatPractice.itemIndex,
            practice_state: 'awaiting_self_judge'};
          messages.push(skipped);
          activeChatPractice.state = 'awaiting_self_judge';
          const node = bubble('user', skipped.content, '', '', skipped);
          save();
          const actions = node.querySelector('.assistant-practice-actions');
          const buttons = actions ? actions.querySelectorAll('button') : [];
          if (actions && buttons.length) {
            const sessionId = activeChatPractice.sessionId;
            const revealed = await submitChatPracticeSelfJudge(
              skipped, 'skip', buttons[buttons.length - 1], actions);
            if (revealed && activeChatPractice
                && activeChatPractice.state === 'awaiting_next') {
              await advanceChatPractice(sessionId);
            }
          }
          return true;
        }
        input.value = '';
        fitAssistantInput();
        return sendChatPracticeAnswer(content);
      }
      if (activeChatPractice.state === 'awaiting_self_judge') {
        addSystemMessage('请先在刚才的作答卡中选择自评，之后才能查看参考答案；也可以选择结束练习。');
        return false;
      }
      if (activeChatPractice.state === 'awaiting_next'
          && (isPracticeNextIntent(content) || isPracticeSkipIntent(content))) {
        const sessionId = activeChatPractice.sessionId;
        const itemIndex = activeChatPractice.itemIndex;
        input.value = '';
        fitAssistantInput();
        const command = {role: 'user', content: content, practice_session_id: sessionId,
          practice_item_index: itemIndex, practice_state: 'answered'};
        messages.push(command);
        bubble('user', content, '', '', command);
        save();
        await advanceChatPractice(sessionId);
        return true;
      }
    }
    if (pageMode && !activeChatPractice && !imageFile && !imageSolveDraft
        && isPracticeIntent(content)) {
      const hintSkill = Object.prototype.hasOwnProperty.call(settings, 'chatSkill')
        ? settings.chatSkill : selectedSkill;
      return beginChatPracticeOptions(content,
        isChatToolSkill(hintSkill) ? hintSkill : null,
        settings.historySkillAlias || selectedSkillAlias);
    }
    const candidateSkill = Object.prototype.hasOwnProperty.call(settings, 'chatSkill')
      ? settings.chatSkill : (pageMode ? selectedSkill : null);
    const activeSkill = isChatToolSkill(candidateSkill) ? candidateSkill : null;
    const historySkill = settings.historySkill || candidateSkill;
    const historyAlias = settings.historySkillAlias || selectedSkillAlias;
    const skillArgs = settings.skillArgs || (activeSkill ? validateSelectedSkill(activeSkill, selectedSkillValues).args : {});
    input.value = '';
    fitAssistantInput();
    if (skillPickerOpen) closeSkillPicker(false);
    const userMessage = {role: 'user', content: content};
    if (historySkill && typeof historySkill.id === 'string') {
      userMessage.skill_id = historySkill.id;
      userMessage.skill_label = historyAlias || historySkill.label;
    }
    messages.push(userMessage);
    bubble('user', content, '', '', userMessage);
    save();
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    else {
      sendBtn.disabled = true;
      sendBtn.textContent = '…';
    }
    let replyOk = false;
    try {
      replyOk = await requestAssistantReply(activeSkill ? {skill: activeSkill, skillArgs: skillArgs} : null);
      if (pageMode && activeSkill && replyOk && selectedSkill === activeSkill) {
        removeSelectedSkill();
      } else if (pageMode && activeSkill && !replyOk) {
        input.value = content;
        fitAssistantInput();
      }
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
      else {
        sendBtn.disabled = false;
        sendBtn.textContent = imageFile ? '识别并录入' : '发送';
      }
      input.focus();
      // 学生在对话里说「加入错题本」时，等本轮回答结束、忙状态释放后再提交保存。
      if (pendingImageSolveSave) {
        pendingImageSolveSave = false;
        if (imageSolveDraft) saveImageSolveDraft(imageSolveDraft.token, null, null);
      }
    }
    return replyOk;
  }

  // 综合题的双路独立解答与终审结论都放在题卡里，历史会话重绘时也能看到。
  function imageSolveCrossCheck(analysis) {
    const cross = analysis && analysis.cross_check;
    return cross && typeof cross === 'object' ? cross : null;
  }

  // 每份回文的 token 消耗统一成一行小字；数字缺失时整段不显示，避免出现 0。
  function imageSolveUsageText(usage) {
    if (!usage || typeof usage !== 'object') return '';
    function tokenText(value) {
      const number = Number(value);
      return Number.isSafeInteger(number) && number > 0
        ? number.toLocaleString('en-US') : '';
    }
    const total = tokenText(usage.total_tokens);
    if (!total) return '';
    const parts = [];
    if (tokenText(usage.prompt_tokens)) parts.push('输入 ' + tokenText(usage.prompt_tokens));
    if (tokenText(usage.completion_tokens)) {
      parts.push('输出 ' + tokenText(usage.completion_tokens));
    }
    parts.push('合计 ' + total);
    return parts.join(' · ') + ' tokens';
  }

  function imageSolveUsageLine(usage) {
    const text = imageSolveUsageText(usage);
    if (!text) return null;
    const line = document.createElement('p');
    line.className = 'assistant-image-solve-cross-usage';
    line.textContent = text;
    return line;
  }

  // 少数模型会输出 \(...\)、\[...\] 定界符，先换成 $ 才能交给 KaTeX 渲染。
  function normalizeDelimitedLatex(text) {
    return String(text || '')
      .replace(/\\\[([\s\S]+?)\\\]/g, function (m, body) { return '$$' + body + '$$'; })
      .replace(/\\\(([\s\S]+?)\\\)/g, function (m, body) { return '$' + body + '$'; });
  }

  // 交叉验证真的走到终审时，模型署名里补上终审模型，避免只留解答模型。
  function appendImageSolveReviewCredit(credit, analysis) {
    const cross = imageSolveCrossCheck(analysis);
    const review = cross && cross.review && typeof cross.review === 'object' ? cross.review : null;
    if (!credit || !review || !review.model) return;
    const label = document.createElement('span');
    label.className = 'assistant-review-label';
    label.textContent = '交叉验证';
    const model = document.createElement('span');
    model.className = 'assistant-review-model';
    model.textContent = '终审模型：' + review.model;
    credit.append(label, model);
  }

  // 与后端 _normalize_answer_text 同口径的轻量归一化，只用来决定是否高亮「不同」。
  // 区间写法与不等式链写法（0≤MN≤344/7 vs MN 的取值范围为 [0,344/7]）视为同一答案。
  function imageSolveAnswerKey(value) {
    let text = String(value || '').trim().toLowerCase();
    if (!text) return '';
    text = text.replace(/\$/g, '').replace(/\\left/g, '').replace(/\\right/g, '');
    text = text.replace(/\\[dt]?frac\{([^{}]+)\}\{([^{}]+)\}/g, '$1/$2');
    text = text.replace(/\\[dt]?frac/g, 'frac');
    text = text.replace(/\\[,;:! ]/g, '');
    text = text.replace(/\\(?:leqslant|leq|le)(?![a-z])/g, '≤')
      .replace(/\\(?:geqslant|geq|ge)(?![a-z])/g, '≥')
      .replace(/\\in(?![a-z])/g, '∈');
    text = text.replace(/，/g, ',').replace(/。/g, '.').replace(/；/g, ';')
      .replace(/＝/g, '=').replace(/（/g, '(').replace(/）/g, ')');
    text = text.replace(/\s+/g, '');
    text = text.replace(/的取值范围为|的取值范围是|的取值范围|取值范围为|取值范围|范围是|范围|答案|所以|因此|故|即|为|是/g, '');
    text = text.replace(
      /(-?\d+(?:\.\d+)?(?:\/\d+(?:\.\d+)?)?)\s*(?:≤|<)[^≤<,;\[\]]{0,20}?(?:≤|<)\s*(-?\d+(?:\.\d+)?(?:\/\d+(?:\.\d+)?)?)/g,
      function (whole, low, high) {
        const variable = (whole.match(/[a-z]+/g) || []).join('');
        return '[' + low + ',' + high + ']#' + variable;
      });
    text = text.replace(/∈/g, '').replace(/([a-z]+)(\[[^\[\]]*\])/g, '$2#$1');
    return text.replace(/^[.,;]+/, '').replace(/[.,;]+$/, '');
  }

  function imageSolveVariantRows(variant) {
    const rows = [{ label: '整题答案', answer: String(variant.answer || '').trim() }];
    (Array.isArray(variant.subquestions) ? variant.subquestions : [])
      .forEach(function (part, index) {
        const label = String((part && part.label) || '').trim() || '小问 ' + (index + 1);
        rows.push({ label: label, answer: String((part && part.answer) || '').trim() });
      });
    return rows;
  }

  function imageSolveCrossCheckCell(answer, sideLabel, conflict) {
    const cell = document.createElement('div');
    cell.className = 'assistant-image-solve-cross-cell';
    const side = document.createElement('span');
    side.className = 'assistant-image-solve-cross-side';
    side.textContent = sideLabel;
    cell.appendChild(side);
    const value = document.createElement('div');
    if (answer) {
      value.className = 'assistant-md assistant-image-solve-answer-text';
      value.innerHTML = renderMarkdown(formatImageAnswer(answer));
    } else {
      value.className = 'assistant-image-solve-cross-empty';
      value.textContent = '（未给出答案）';
    }
    cell.appendChild(value);
    if (conflict && answer) {
      const flag = document.createElement('span');
      flag.className = 'assistant-image-solve-cross-flag';
      flag.textContent = '与另一路不同';
      cell.appendChild(flag);
    }
    return cell;
  }

  // 逐项比对两路答案：整题答案 + 每个小问，写法不同但等价的答案不算分歧。
  function imageSolveCrossCheckRows(variants) {
    const rowsA = imageSolveVariantRows(variants[0]);
    const rowsB = imageSolveVariantRows(variants[1]);
    const total = Math.max(rowsA.length, rowsB.length);
    // 两路都没写整题答案时不占一行，只留逐小问的对照。
    const start = (!rowsA[0].answer && !rowsB[0].answer && total > 1) ? 1 : 0;
    const rows = [];
    for (let index = start; index < total; index += 1) {
      const left = rowsA[index] || { label: '', answer: '' };
      const right = rowsB[index] || { label: '', answer: '' };
      const keyA = imageSolveAnswerKey(left.answer);
      const keyB = imageSolveAnswerKey(right.answer);
      rows.push({
        label: left.label || right.label || ('小问 ' + index),
        left: left.answer,
        right: right.answer,
        conflict: (keyA || keyB) && keyA !== keyB,
      });
    }
    return rows;
  }

  // 并排展示两路答案，不一致的项整行高亮。
  function imageSolveCrossCheckTable(variants, rows) {
    const first = variants[0];
    const second = variants[1];
    const table = document.createElement('div');
    table.className = 'assistant-image-solve-cross-table';
    const head = document.createElement('div');
    head.className = 'assistant-image-solve-cross-row is-head';
    ['对照项', first.label || '解答 A', second.label || '解答 B'].forEach(function (text, index) {
      const cell = document.createElement('div');
      cell.className = index
        ? 'assistant-image-solve-cross-cell' : 'assistant-image-solve-cross-item';
      cell.textContent = text;
      head.appendChild(cell);
    });
    table.appendChild(head);
    rows.forEach(function (item) {
      const row = document.createElement('div');
      row.className = 'assistant-image-solve-cross-row' + (item.conflict ? ' is-conflict' : '');
      const label = document.createElement('div');
      label.className = 'assistant-image-solve-cross-item';
      label.textContent = item.label;
      row.append(label,
        imageSolveCrossCheckCell(item.left, first.label || '解答 A', item.conflict),
        imageSolveCrossCheckCell(item.right, second.label || '解答 B', item.conflict));
      table.appendChild(row);
    });
    return table;
  }

  function imageSolveCrossCheckReview(review) {
    const verdictLabels = {adopt_a: '采纳解答 A', adopt_b: '采纳解答 B',
      merged: '综合两路给出新答案', uncertain: '暂时无法定论'};
    const box = document.createElement('div');
    box.className = 'assistant-image-solve-cross-review';
    const title = document.createElement('h4');
    title.textContent = '终审模型（' + (review.model || '终审模型') + '）：'
      + (verdictLabels[review.verdict] || '已独立复核');
    box.appendChild(title);
    const usage = imageSolveUsageLine(review.usage);
    if (usage) box.appendChild(usage);
    if (review.reason) {
      // 终审回文里常直接写 $...$ 或 LaTeX 符号，必须按 Markdown + KaTeX 渲染，
      // 否则学生会看到原始美元符号和反斜杠。
      const reason = document.createElement('div');
      reason.className = 'assistant-md assistant-image-solve-cross-review-reason';
      reason.innerHTML = renderMarkdown(normalizeDelimitedLatex(String(review.reason)));
      box.appendChild(reason);
    }
    if (review.final_answer) {
      const answer = document.createElement('div');
      answer.className = 'assistant-md assistant-image-solve-cross-review-answer';
      answer.innerHTML = renderMarkdown('**终审给出的答案：**'
        + formatImageAnswer(normalizeDelimitedLatex(String(review.final_answer))));
      box.appendChild(answer);
    }
    return box;
  }

  function renderImageSolveCrossCheckSolution(messageNode, analysis) {
    const cross = imageSolveCrossCheck(analysis);
    if (!cross) return;
    const variants = (Array.isArray(cross.variants) ? cross.variants : [])
      .filter(function (item) { return item && typeof item === 'object'; });
    if (!variants.length) return;
    const section = document.createElement('section');
    section.className = 'assistant-image-solve-cross';
    // 结论只看逐项比对的真实差异，避免旧会话里存下的 agreement 与答案不一致。
    const rows = variants.length > 1 ? imageSolveCrossCheckRows(variants) : [];
    const hasConflict = rows.some(function (row) { return row.conflict; });
    const head = document.createElement('div');
    head.className = 'assistant-image-solve-cross-head';
    const title = document.createElement('h3');
    title.textContent = variants.length > 1 ? '双路独立解答对照' : '交叉验证';
    head.appendChild(title);
    if (variants.length > 1) {
      const status = document.createElement('span');
      status.className = 'assistant-image-solve-cross-status '
        + (hasConflict ? 'is-conflict' : 'is-agree');
      status.textContent = hasConflict ? '两路答案不一致' : '两路答案一致';
      head.appendChild(status);
    }
    section.appendChild(head);
    if (rows.length) section.appendChild(imageSolveCrossCheckTable(variants, rows));
    if (cross.message && (variants.length < 2 || hasConflict)) {
      const note = document.createElement('p');
      note.className = 'assistant-image-solve-cross-note';
      note.textContent = String(cross.message);
      section.appendChild(note);
    }
    // 两路解析各自折叠，默认收起，避免把题卡拉得过长。
    variants.forEach(function (variant) {
      const text = String(variant.solution || '').trim();
      if (!text) return;
      const details = document.createElement('details');
      details.className = 'assistant-image-solve-explanation assistant-image-solve-cross-solution';
      const summary = document.createElement('summary');
      summary.textContent = (variant.label || '这一路') + '的解题思路（AI 教学说明）';
      const usageText = imageSolveUsageText(variant.usage);
      if (usageText) {
        const usage = document.createElement('span');
        usage.className = 'assistant-image-solve-cross-usage';
        usage.textContent = ' · ' + usageText;
        summary.appendChild(usage);
      }
      const solution = document.createElement('div');
      solution.className = 'assistant-md assistant-image-solve-solution';
      solution.innerHTML = renderMarkdown(formatImageSolution(text, []));
      details.append(summary, solution);
      section.appendChild(details);
    });
    const review = cross.review && typeof cross.review === 'object' ? cross.review : null;
    if (review) {
      section.appendChild(imageSolveCrossCheckReview(review));
    } else if (cross.review_error) {
      const error = document.createElement('p');
      error.className = 'assistant-image-solve-cross-note is-error';
      error.textContent = '终审模型本次不可用：' + String(cross.review_error);
      section.appendChild(error);
    }
    messageNode.appendChild(section);
    renderMath(section);
  }

  function imageAnalysisMessage(analysis, includeSolution) {
    const statusLabels = {
      ready: '图片中有一道内容可辨的题目',
      needs_crop: '图片信息不足，需要补拍或裁剪',
      not_question: '图片中没有识别到题目',
      multiple_questions: '图片中有多道题，请裁成一道后重试'
    };
    const assessmentLabels = {
      not_shown: '图片中未显示学生作答',
      correct: '看起来正确',
      incorrect: '可能有误',
      partial: '可能部分正确',
      uncertain: '暂时无法确定'
    };
    const lines = [
      '**图片检查：** ' + (statusLabels[analysis.image_status] || '需要补充图片信息'),
      analysis.image_note || ''
    ].filter(Boolean);
    if (analysis.image_status !== 'ready') {
      lines.push('请补充清晰、完整的一道题图片；我不会猜测看不清的题干或答案。',
        '本次没有保存到个人错题本；会话仅保留文字分析，不保留题图。');
      return lines.join('\n\n');
    }
    const confidence = {high: '较高', medium: '一般', low: '较低'}[analysis.subject_confidence] || '一般';
    lines.push('**学科：** ' + (analysis.subject || '跨学科')
      + '（识别把握' + confidence + '）');
    lines.push('**识别出的题目**\n\n' + (analysis.question || '（未识别到完整题干）'));
    if (analysis.student_work_present) {
      lines.push('**图片中的学生作答**\n\n' + (analysis.student_work || '（能看到作答痕迹，但文字无法准确识别）'));
    }
    lines.push('**作答参考判断（AI 生成，不是教师判定）**\n\n'
      + (assessmentLabels[analysis.work_assessment] || '暂时无法确定')
      + (analysis.assessment_note ? '：' + analysis.assessment_note : ''));
    if (analysis.reasoning_mode === 'deep') {
      lines.push('**推理解答：** 综合题 · 深度推理（已让模型先推理再作答，耗时更长）');
    }
    const check = analysis.self_check && typeof analysis.self_check === 'object' ? analysis.self_check : {};
    const checkStatus = analysis.verification || check.status || 'unverified';
    const checkLabels = {
      verified: '已代回原条件逐项复核，未发现不一致',
      failed: '复核发现数值或区间可能不一致，请以解题步骤为准重新核对',
      unverified: '本次没有附自检结果，关键数值与区间请自己再核对一遍'
    };
    const revision = analysis.revision && typeof analysis.revision === 'object' ? analysis.revision : null;
    if (revision) {
      const times = Number(revision.count) > 0 ? Number(revision.count) : 1;
      lines.push('**AI 修订 · 未核验：** 本卡已在对话中修订 ' + times
        + ' 次，修订后的答案与解析没有重新自检，请先确认再保存。');
    }
    lines.push('**AI 自检：** ' + (checkLabels[checkStatus] || checkLabels.unverified));
    const checkIssues = (Array.isArray(check.issues) ? check.issues : []).filter(function (item) {
      return String(item || '').trim();
    }).slice(0, 4);
    if (checkIssues.length) {
      lines.push(checkIssues.map(function (item) {
        return '> - ' + String(item).trim();
      }).join('\n'));
    }
    if (includeSolution !== false && analysis.solution) {
      lines.push('**解题思路：** ' + analysis.solution);
    }
    return lines.join('\n\n');
  }

  function imageAnalysisContext(analysis) {
    function clip(value, limit) {
      return String(value || '').trim().slice(0, limit);
    }
    const solution = clip(analysis.solution, 2300);
    const parts = Array.isArray(analysis.subquestions) ? analysis.subquestions : [];
    const partContext = parts.map(function (part) {
      return [
        (part.label || '小问') + '（难度：' + (part.difficulty || '无法判断') + '）',
        part.question ? clip(part.question, 350) : '',
        part.answer ? '答案：' + clip(part.answer, 300) : '',
        part.knowledge_tags && part.knowledge_tags.length
          ? '考点：' + part.knowledge_tags.join('、') : '',
        part.method_tags && part.method_tags.length
          ? '方法：' + part.method_tags.join('、') : '',
      ].filter(Boolean).join('；');
    }).join('\n').slice(0, 2600);
    return [
      '此前的题图分析上下文（原图未随本轮对话重发）：',
      '题目：' + clip(analysis.question, 2000),
      '学科：' + clip(analysis.subject, 40) + '；难度参考：' + clip(analysis.difficulty, 40),
      analysis.student_work_present
        ? '学生作答：' + clip(analysis.student_work, 500) : '图片中未显示学生作答。',
      '作答参考判断（AI，非教师判定）：'
        + clip(analysis.work_assessment, 40)
        + (analysis.assessment_note ? '；' + clip(analysis.assessment_note, 350) : ''),
      partContext ? '分小问分析：\n' + partContext
        : (analysis.answer ? '参考答案：' + clip(analysis.answer, 700) : ''),
      solution ? '解题思路节选：' + solution
        + (String(analysis.solution || '').length > solution.length ? '…（原解析较长）' : '') : '',
    ].filter(Boolean).join('\n\n').slice(0, 7600);
  }

  function renderImageSolveAnalysisContent(messageNode, analysis, batchPosition, batchTotal) {
    if (Number.isSafeInteger(batchPosition) && batchPosition > 0
        && Number.isSafeInteger(batchTotal) && batchTotal > 1) {
      const batchLabel = document.createElement('p');
      batchLabel.className = 'assistant-image-batch-result-label';
      batchLabel.textContent = '第 ' + batchPosition + ' / ' + batchTotal + ' 张题图';
      messageNode.appendChild(batchLabel);
    }
    const summary = document.createElement('div');
    summary.className = 'assistant-md';
    summary.innerHTML = renderMarkdown(imageAnalysisMessage(analysis, false));
    messageNode.appendChild(summary);
    const parts = Array.isArray(analysis.subquestions) ? analysis.subquestions : [];
    if (analysis.image_status === 'ready') renderImageSolveAnswerBox(messageNode, analysis, parts);
    if (analysis.image_status === 'ready' && analysis.solution) {
      const details = document.createElement('details');
      details.className = 'assistant-image-solve-explanation';
      details.open = true;
      const label = document.createElement('summary');
      label.textContent = '解题思路与步骤（AI 教学说明）';
      const solution = document.createElement('div');
      solution.className = 'assistant-md assistant-image-solve-solution';
      solution.innerHTML = renderMarkdown(formatImageSolution(analysis.solution, parts));
      details.append(label, solution);
      messageNode.appendChild(details);
    }
    if (analysis.image_status === 'ready') renderImageSolveLabelBox(messageNode, analysis, parts);
    if (analysis.image_status === 'ready') renderImageSolveCrossCheckSolution(messageNode, analysis);
    const disclaimer = document.createElement('p');
    disclaimer.className = 'assistant-image-solve-disclaimer assistant-image-solve-note';
    disclaimer.textContent = 'AI 学习参考，不替代教师批改。会话文字已自动保存；题图不会保留。加入错题本仍需单独确认。';
    messageNode.appendChild(disclaimer);
    renderMath(messageNode);
  }

  function renderImageSolveAnswerBox(messageNode, analysis, parts) {
    const hasPartAnswers = parts.some(function (part) { return !!part.answer; });
    if (!analysis.answer && !hasPartAnswers) return;
    const box = document.createElement('section');
    box.className = 'assistant-image-solve-answer-box';
    const title = document.createElement('h3');
    title.textContent = '参考答案';
    box.appendChild(title);
    if (hasPartAnswers) {
      parts.forEach(function (part, index) {
        if (!part.answer) return;
        const row = document.createElement('div');
        row.className = 'assistant-image-solve-answer-part';
        const label = document.createElement('strong');
        label.className = 'assistant-image-solve-answer-label';
        label.textContent = part.label || '小问 ' + (index + 1);
        const answer = document.createElement('div');
        answer.className = 'assistant-md assistant-image-solve-answer-text';
        answer.innerHTML = renderMarkdown(formatImageAnswer(part.answer));
        row.append(label, answer);
        box.appendChild(row);
      });
      if (parts.some(function (part) { return !part.answer; }) && analysis.answer) {
        const overview = document.createElement('div');
        overview.className = 'assistant-md assistant-image-solve-answer-overview';
        overview.innerHTML = renderMarkdown('整体答案概览：' + formatImageAnswer(analysis.answer));
        box.appendChild(overview);
      }
    } else {
      const answer = document.createElement('div');
      answer.className = 'assistant-md assistant-image-solve-answer-text';
      answer.innerHTML = renderMarkdown(analysis.answer);
      box.appendChild(answer);
    }
    messageNode.appendChild(box);
  }

  function difficultyRating(value) {
    const aliases = {基础: 1, 简单: 2, 中等: 3, 较难: 4, 困难: 5, 无法判断: null};
    if (typeof value === 'string' && Object.prototype.hasOwnProperty.call(aliases, value.trim())) {
      return aliases[value.trim()];
    }
    const rating = Number(value);
    if (!Number.isFinite(rating) || rating < 1 || rating > 5) return null;
    return Math.floor(rating * 2 + 0.5) / 2;
  }

  function appendImageDifficulty(parent, label, value) {
    const row = document.createElement('div');
    row.className = 'assistant-image-solve-difficulty-row';
    const caption = document.createElement('strong');
    caption.textContent = label + '：';
    row.appendChild(caption);
    const rating = difficultyRating(value);
    if (rating == null) {
      const unknown = document.createElement('span');
      unknown.className = 'assistant-image-solve-difficulty-unknown';
      unknown.textContent = '未评估';
      row.appendChild(unknown);
    } else {
      const stars = document.createElement('span');
      stars.className = 'difficulty-stars assistant-image-solve-stars';
      stars.setAttribute('role', 'img');
      stars.setAttribute('aria-label', label + ' ' + rating + ' / 5 星');
      for (let index = 1; index <= 5; index += 1) {
        const star = document.createElement('span');
        star.className = 'difficulty-star' + (rating >= index ? ' is-full'
          : (rating >= index - 0.5 ? ' is-half' : ''));
        star.setAttribute('aria-hidden', 'true');
        star.textContent = '★';
        stars.appendChild(star);
      }
      const number = document.createElement('span');
      number.className = 'assistant-image-solve-rating-number';
      number.textContent = String(rating).replace(/\.0$/, '') + ' / 5 星';
      row.append(stars, number);
    }
    parent.appendChild(row);
  }

  function renderImageSolveLabelBox(messageNode, analysis, parts) {
    const hasPartLabels = parts.some(function (part) {
      return (part.knowledge_tags && part.knowledge_tags.length)
        || (part.method_tags && part.method_tags.length) || part.core_method;
    });
    const hasOverallLabels = (analysis.knowledge_tags && analysis.knowledge_tags.length)
      || (analysis.method_tags && analysis.method_tags.length) || analysis.core_method;
    if (difficultyRating(analysis.difficulty) == null && !hasPartLabels && !hasOverallLabels) return;

    const box = document.createElement('section');
    box.className = 'assistant-image-solve-label-box';
    const title = document.createElement('h3');
    title.textContent = '难度与学习标签（AI 参考）';
    box.appendChild(title);
    if (analysis.difficulty != null) {
      appendImageDifficulty(box, '整体难度', analysis.difficulty);
    }
    if (parts.length) {
      parts.forEach(function (part, index) {
        const group = document.createElement('div');
        group.className = 'assistant-image-solve-label-group';
        const heading = document.createElement('h4');
        heading.textContent = part.label || '小问 ' + (index + 1);
        group.appendChild(heading);
        appendImageDifficulty(group, '难度参考', part.difficulty);
        appendImageSubquestionTags(group, '知识点', part.knowledge_tags);
        appendImageSubquestionTags(group, '方法', part.method_tags);
        if (part.core_method) {
          const core = document.createElement('p');
          core.className = 'assistant-image-solve-label-core';
          const label = document.createElement('strong');
          label.textContent = '核心方法：';
          core.append(label, document.createTextNode(part.core_method));
          group.appendChild(core);
        }
        box.appendChild(group);
      });
    }
    if (hasOverallLabels && (!parts.length || !hasPartLabels)) {
      const group = document.createElement('div');
      group.className = 'assistant-image-solve-label-group assistant-image-solve-label-overall';
      appendImageSubquestionTags(group, '整体知识点', analysis.knowledge_tags);
      appendImageSubquestionTags(group, '整体方法', analysis.method_tags);
      if (analysis.core_method) {
        const core = document.createElement('p');
        core.className = 'assistant-image-solve-label-core';
        const label = document.createElement('strong');
        label.textContent = '核心方法：';
        core.append(label, document.createTextNode(analysis.core_method));
        group.appendChild(core);
      }
      box.appendChild(group);
    }
    messageNode.appendChild(box);
  }

  function appendImageSubquestionTags(card, label, values) {
    if (!Array.isArray(values) || !values.length) return;
    const row = document.createElement('p');
    row.className = 'assistant-image-subquestion-tags';
    const title = document.createElement('strong');
    title.textContent = label + '：';
    row.appendChild(title);
    values.forEach(function (value) {
      const chip = document.createElement('span');
      chip.className = 'assistant-image-solve-tag';
      chip.textContent = String(value);
      row.appendChild(chip);
    });
    card.appendChild(row);
  }

  function imagePartMarkerCount(text) {
    const labels = String(text || '').match(/（\s*\d+\s*）|\(\s*\d+\s*\)/g) || [];
    return new Set(labels.map(function (label) { return label.replace(/\s/g, ''); })).size;
  }

  function formatImageAnswer(value) {
    let text = String(value || '').trim();
    if (imagePartMarkerCount(text) < 2 || /\n/.test(text)) return text;
    return text.replace(/\s*(（\s*\d+\s*）|\(\s*\d+\s*\))/g, '\n$1').trim();
  }

  function formatImageSolution(value, parts) {
    let text = String(value || '').trim();
    if (!text) return '';
    const hasParts = (parts && parts.length > 1) || imagePartMarkerCount(text) > 1;
    if (!/\n/.test(text) && hasParts) {
      text = text.replace(/\s*(（\s*\d+\s*）|\(\s*\d+\s*\))/g,
        '\n\n### $1').trim();
    }
    if (!/\n/.test(text)) {
      text = text.replace(/([。；;])\s*(\d+[.、])/g, '$1\n$2');
    }
    return text;
  }

  function createImageSolveStreamCard(answerModel, batchItem) {
    const node = bubble('assistant', '', answerModel, 'ai');
    const initial = node.querySelector('.assistant-md');
    if (initial) initial.remove();
    const initialCredit = node.querySelector('.assistant-model-credit');
    if (initialCredit) initialCredit.remove();

    const questionBox = document.createElement('section');
    questionBox.className = 'assistant-image-solve-question-box';
    questionBox.hidden = true;
    const questionLabel = document.createElement('h3');
    questionLabel.textContent = '题干';
    const question = document.createElement('div');
    question.className = 'assistant-md assistant-image-solve-stream-question';
    questionBox.append(questionLabel, question);

    const answerBox = document.createElement('section');
    answerBox.className = 'assistant-image-solve-answer-box assistant-image-solve-stream-box';
    const answerLabel = document.createElement('h3');
    answerLabel.textContent = '参考答案';
    const answer = document.createElement('div');
    answer.className = 'assistant-md assistant-image-solve-stream-answer';
    answerBox.append(answerLabel, answer);

    const details = document.createElement('details');
    details.className = 'assistant-image-solve-explanation';
    details.open = true;
    const detailsLabel = document.createElement('summary');
    detailsLabel.textContent = '解题思路与步骤（生成中实时展示，完成后保持展开）';
    const solution = document.createElement('div');
    solution.className = 'assistant-md assistant-image-solve-solution';
    details.append(detailsLabel, solution);

    const status = document.createElement('p');
    status.className = 'assistant-image-solve-stream-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = '正在生成解题内容…';
    const batchLabel = batchItem && batchItem.total > 1
      ? document.createElement('p') : null;
    if (batchLabel) {
      batchLabel.className = 'assistant-image-batch-result-label';
      batchLabel.textContent = '第 ' + batchItem.index + ' / ' + batchItem.total + ' 张题图';
    }
    [batchLabel, questionBox, answerBox, details, status].filter(Boolean).forEach(function (element) {
      node.appendChild(element);
    });
    return {
      node: node, questionBox: questionBox, questionNode: question,
      answerNode: answer, solutionNode: solution, details: details,
      answerModel: answerModel, batchLabelNode: batchLabel,
      statusNode: status, questionText: '', answerText: '', solutionText: '',
      timer: null, renderedQuestion: null, renderedAnswer: null, renderedSolution: null,
    };
  }

  function flushImageSolveStreamCard(card) {
    if (!card) return;
    const followOutput = body.scrollHeight - body.clientHeight - body.scrollTop <= 100;
    if (card.timer) {
      window.clearTimeout(card.timer);
      card.timer = null;
    }
    if (card.questionBox && card.questionText
        && card.renderedQuestion !== card.questionText) {
      card.questionNode.innerHTML = renderMarkdown(card.questionText);
      card.renderedQuestion = card.questionText;
      card.questionBox.hidden = false;
      renderMath(card.questionNode);
    }
    if (card.renderedAnswer !== card.answerText) {
      card.answerNode.innerHTML = renderMarkdown(formatImageAnswer(card.answerText));
      card.renderedAnswer = card.answerText;
      renderMath(card.answerNode);
    }
    if (card.renderedSolution !== card.solutionText) {
      card.solutionNode.innerHTML = renderMarkdown(formatImageSolution(card.solutionText, []));
      card.renderedSolution = card.solutionText;
      renderMath(card.solutionNode);
    }
    if (followOutput) body.scrollTop = body.scrollHeight;
  }

  function queueImageSolveStreamText(card, field, text) {
    if (!card || !text) return;
    const key = field === 'answer' ? 'answerText'
      : (field === 'question' ? 'questionText' : 'solutionText');
    card[key] += text;
    if (!card.timer) {
      card.timer = window.setTimeout(function () {
        flushImageSolveStreamCard(card);
      }, 45);
    }
  }

  function finishImageSolveStreamCard(card, analysis) {
    if (!card) return null;
    flushImageSolveStreamCard(card);
    // 终审采纳另一路时解析会被改写，这里按最终结果覆盖已流式显示的文本。
    if (analysis.solution && analysis.solution !== card.solutionText) {
      card.solutionText = analysis.solution;
      flushImageSolveStreamCard(card);
    }
    // 完成后的完整分析摘要已包含题干，移除流式草稿避免重复。
    if (card.questionBox) card.questionBox.remove();
    const followOutput = body.scrollHeight - body.clientHeight - body.scrollTop <= 100;
    const streamedAnswer = card.node.querySelector('.assistant-image-solve-stream-box');
    if (streamedAnswer) {
      const validatedAnswer = document.createElement('div');
      renderImageSolveAnswerBox(validatedAnswer, analysis,
        Array.isArray(analysis.subquestions) ? analysis.subquestions : []);
      const finalAnswer = validatedAnswer.firstElementChild;
      if (finalAnswer) streamedAnswer.replaceWith(finalAnswer);
      else streamedAnswer.remove();
    }
    const summary = document.createElement('div');
    summary.className = 'assistant-md';
    summary.innerHTML = renderMarkdown(imageAnalysisMessage(analysis, false));
    if (card.batchLabelNode) card.node.insertBefore(summary, card.batchLabelNode.nextSibling);
    else card.node.insertBefore(summary, card.node.firstChild);
    const finalDetails = card.node.querySelector('.assistant-image-solve-explanation');
    if (finalDetails) {
      finalDetails.open = true;
      const label = finalDetails.querySelector('summary');
      if (label) label.textContent = '解题思路与步骤（AI 教学说明）';
    }
    const credit = document.createElement('p');
    credit.className = 'assistant-model-credit';
    const aiLabel = document.createElement('span');
    aiLabel.className = 'assistant-ai-label';
    aiLabel.textContent = 'AI 生成 · 请核对';
    credit.appendChild(aiLabel);
    appendModelCredit(credit, card.answerModel, '当前配置模型');
    credit.title = '接口返回的模型标识；第三方网关内部路由无法核验。';
    appendImageSolveReviewCredit(credit, analysis);
    renderImageSolveLabelBox(card.node, analysis,
      Array.isArray(analysis.subquestions) ? analysis.subquestions : []);
    renderImageSolveCrossCheckSolution(card.node, analysis);
    const disclaimer = document.createElement('p');
    disclaimer.className = 'assistant-image-solve-disclaimer assistant-image-solve-note';
    disclaimer.textContent = 'AI 学习参考，不替代教师批改。会话文字已自动保存；题图不会保留。加入错题本仍需单独确认。';
    card.node.append(disclaimer, credit);
    renderMath(card.node);
    card.statusNode.remove();
    if (followOutput) body.scrollTop = body.scrollHeight;
    return card.node;
  }

  function failImageSolveStreamCard(card, incomplete) {
    if (!card) return;
    flushImageSolveStreamCard(card);
    card.statusNode.classList.add('is-error');
    card.statusNode.textContent = incomplete
      ? '输出未完整结束；本次没有保存。'
      : '本次分析失败；没有保存。';
  }

  function applyImageSolveChatResult(result) {
    if (!result || !imageSolveDraft) return;
    if (result.draft_token) imageSolveDraft.token = result.draft_token;
    if (result.analysis) {
      imageSolveDraft.analysis = result.analysis;
      if (imageSolveDraft.message) {
        imageSolveDraft.message.image_solve_analysis = result.analysis;
        imageSolveDraft.message.content = imageAnalysisMessage(result.analysis, false);
      }
      rerenderImageSolveCard();
    }
    if (result.action === 'save') pendingImageSolveSave = true;
  }

  function rerenderImageSolveCard() {
    const draft = imageSolveDraft;
    if (!draft || !draft.analysis || !draft.messageNode) return;
    const node = draft.messageNode;
    // 重绘时保留解答模型标识，其余内容按最新分析结果生成。
    const credits = Array.prototype.slice.call(node.querySelectorAll('.assistant-model-credit'));
    node.textContent = '';
    renderImageSolveAnalysisContent(node, draft.analysis);
    credits.forEach(function (credit) { node.appendChild(credit); });
    renderMath(node);
    addImageSolveSaveAction(node, draft.analysis, draft.token, null);
    if (body) body.scrollTop = body.scrollHeight;
  }

  function addImageSolveSaveAction(messageNode, analysis, draftToken, batchItem) {
    if (!messageNode || !analysis || analysis.save_allowed !== true || !draftToken) return;
    const actions = document.createElement('div');
    actions.className = 'assistant-image-solve-actions';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'assistant-image-solve-save';
    button.dataset.imageSolveSave = 'true';
    if (batchItem) button._imageSolveBatchItem = batchItem;
    button.textContent = '单独确认后，保存到个人错题本';
    button.addEventListener('click', function () {
      const currentDraft = batchItem ? batchItem.draft : imageSolveDraft;
      // 草稿可能在对话里被修订并重新签名，这里用最新 token，避免按钮绑定旧签名。
      if (!currentDraft || !currentDraft.token
          || (batchItem ? !batchItem.file : !imageFile)) {
        button.disabled = true;
        button.textContent = '原图片已更换，不能再保存';
        return;
      }
      saveImageSolveDraft(currentDraft.token, button, batchItem);
    });
    const note = document.createElement('span');
    note.className = 'assistant-image-solve-disclaimer';
    note.textContent = '不关联课程；AI 参考判断不是教师判定。';
    actions.append(button, note);
    messageNode.appendChild(actions);
    body.scrollTop = body.scrollHeight;
  }

  function imageSolveStreamError(payload, status) {
    const data = payload && typeof payload === 'object' ? payload : {};
    const error = new Error(data.error || '图片分析失败，请稍后重试。');
    error.status = Number(data.status || status) || 0;
    error.code = data.error_code || '';
    error.retryable = data.retryable !== false;
    return error;
  }

  async function readImageSolveStream(response, onEvent) {
    const contentType = String(response.headers.get('content-type') || '').toLowerCase();
    if (!response.ok || !contentType.includes('text/event-stream') || !response.body) {
      const data = await response.json().catch(function () { return {}; });
      if (!response.ok || !data.ok) throw imageSolveStreamError(data, response.status);
      const complete = Object.assign({type: 'complete'}, data);
      onEvent(complete);
      return complete;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let complete = null;
    function dispatch(block) {
      const dataLines = block.split(/\r?\n/).filter(function (line) {
        return line.indexOf('data:') === 0;
      }).map(function (line) {
        return line.slice(5).replace(/^ /, '');
      });
      if (!dataLines.length) return;
      let payload;
      try { payload = JSON.parse(dataLines.join('\n')); }
      catch (e) { throw new Error('图片分析流格式无效，请稍后重试。'); }
      if (!payload || typeof payload !== 'object') return;
      if (payload.type === 'error') throw imageSolveStreamError(payload, response.status);
      if (payload.type === 'complete') complete = payload;
      onEvent(payload);
    }

    try {
      while (true) {
        const part = await reader.read();
        buffer += decoder.decode(part.value || new Uint8Array(), {stream: !part.done});
        let separator;
        while ((separator = /\r?\n\r?\n/.exec(buffer))) {
          dispatch(buffer.slice(0, separator.index));
          buffer = buffer.slice(separator.index + separator[0].length);
        }
        if (part.done) break;
      }
      if (buffer.trim()) dispatch(buffer);
    } catch (error) {
      try { await reader.cancel(); } catch (ignored) { /* already closed */ }
      throw error;
    } finally {
      try { reader.releaseLock(); } catch (ignored) { /* already released */ }
    }
    if (!complete) {
      const error = new Error('图片分析连接提前结束；请检查网络后重试。');
      error.retryable = true;
      throw error;
    }
    return complete;
  }

  async function analyzeImageQuestion(studentPrompt, submission, retryContext) {
    const retry = retryContext && retryContext.retry === true;
    const batchItem = retryContext && retryContext.batchItem;
    const batchManaged = !!(batchItem && retryContext && retryContext.batchController);
    const analysisFile = retry ? retryContext.imageFile : (batchItem ? batchItem.file : imageFile);
    const selectionId = retry ? retryContext.selectionId
      : (batchItem ? batchItem.selectionId : imageSelectionGeneration);
    const compressionNotice = retry ? retryContext.compressionNotice
      : (batchItem ? batchItem.compressionNotice || '' : imageCompressionNotice);
    const retryButton = retry ? retryContext.button : null;
    if (root.dataset.role !== 'student' || !analysisFile) return;
    const currentBatchItem = !batchItem || batchItem.file === analysisFile;
    const currentSingleImage = batchItem || (imageFile === analysisFile);
    if (selectionId !== imageSelectionGeneration || !currentBatchItem || !currentSingleImage) {
      if (retryButton) {
        retryButton.disabled = true;
        retryButton.textContent = '原图片已更换，不能再重试';
      }
      return;
    }
    const endpoint = sameOriginPath(root.dataset.imageSolveUrl,
      /^\/student\/assistant\/image-solve$/);
    if (!endpoint) {
      showImageStatus('图片解题入口暂不可用，请刷新页面重试。', true);
      return;
    }
    const text = String(studentPrompt || '').trim();
    if (!batchItem && imageSolveNeedsClarification && !retry && !text) {
      showImageStatus('请先在输入框指定小问或要求简明解法；无需重新上传图片。', true);
      if (input) input.focus();
      return;
    }
    if (text.length > 1000) {
      showImageStatus('图片分析的补充说明最多 1000 字，请先删减后再继续。', true);
      if (input) input.focus();
      return;
    }
    const subjectParameter = submission && submission.skill
      ? parametersForComposer(submission.skill).find(isSubjectParameter) : null;
    const subject = subjectParameter && submission.skillArgs
      ? submission.skillArgs[subjectParameter.id] : '';
    const historySkill = submission && (submission.historySkill || submission.skill);
    const historySkillAlias = submission && (submission.historySkillAlias || submission.alias);
    const hintPrefix = submission && submission.historySkill
      ? '（可选学习方向：' + cleanSkillText(historySkillAlias || historySkill.label, 100)
        + '；仅作上下文提示，不锁定任务）\n' : '';
    const analysisPrompt = hintPrefix && text.length + hintPrefix.length <= 1000
      ? hintPrefix + text : text;
    if (!retry && !batchItem && input) {
      input.value = '';
      fitAssistantInput();
    }
    const skill = submission && submission.skill;
    const userMessage = {
      role: 'user',
      content: text || (batchItem
        ? '请讲解第 ' + batchItem.index + ' 张题图中的一道题。'
        : '请检查这张图片，并讲解图片中的一道题。')
    };
    if (historySkill) {
      userMessage.skill_id = historySkill.id;
      userMessage.skill_label = historySkillAlias || historySkill.label;
    }
    if (!retry && !batchItem) {
      messages.push(userMessage);
      const userNode = bubble('user', userMessage.content, '', '', userMessage);
      appendTransientImageStrip(userNode, [{file: analysisFile, index: 1}]);
      save();
    }
    if (!batchManaged) {
      isAssistantBusy = true;
      activeGenerationController = null;
      updateSkillComposerUI(false);
      if (!batchItem) {
        showImageStatus((compressionNotice ? compressionNotice + ' ' : '')
          + (retry ? '正在重试图片分析…' : '正在把图片发送给 AI 分析；本次不会保存错题…'), false);
      }
    }
    const pendingMessage = batchItem
      ? '第 ' + batchItem.index + ' / ' + batchItem.total + ' 张题图：正在等待公开解答…'
      : '正在连接图片分析服务…';
    const dot = retryContext && retryContext.pendingRow ? retryContext.pendingRow
      : (batchItem && batchItem.pendingRow ? batchItem.pendingRow
        : pending('正在分析这张题目图片…', pendingMessage));
    if (batchItem) batchItem.pendingRow = dot;
    let streamCard = null;
    const bodyData = new FormData();
    bodyData.append('_csrf', csrf ? csrf.content : '');
    bodyData.append('confirm_ai', '1');
    bodyData.append('stream', '1');
    bodyData.append('subject', subject || '');
    bodyData.append('student_prompt', analysisPrompt);
    bodyData.append('file', analysisFile, analysisFile.name || 'student-question.png');
    if (batchItem) {
      bodyData.append('batch_id', batchItem.batchId);
      bodyData.append('image_id', batchItem.id);
    }
    const prep = batchItem ? {
      original_bytes: batchItem.originalBytes,
      prepared_bytes: analysisFile.size,
      optimization_ms: batchItem.optimizationMs,
      ready_ms: batchItem.readyMs,
      source_width: batchItem.sourceWidth,
      source_height: batchItem.sourceHeight,
      prepared_width: batchItem.preparedWidth,
      prepared_height: batchItem.preparedHeight,
    } : (imagePreparationMetrics || {});
    ['original_bytes', 'prepared_bytes', 'optimization_ms', 'ready_ms',
      'source_width', 'source_height', 'prepared_width', 'prepared_height'].forEach(function (key) {
      if (Number.isFinite(Number(prep[key]))) bodyData.append('client_' + key, String(prep[key]));
    });
    const waitStarted = performance.now();
    let slowNoticeTimer = null;
    // 推理阶段没有正文可流式展示，用计时提示让学生知道模型还在推导。
    let reasoningStage = false;
    function scheduleVisibleWaitNotice(delay) {
      slowNoticeTimer = window.setTimeout(function () {
        if (!isAssistantBusy || streamCard) return;
        const elapsedSeconds = Math.max(1, Math.floor((performance.now() - waitStarted) / 1000));
        const message = reasoningStage
          ? '模型正在推理，已思考 ' + elapsedSeconds + ' 秒（综合题会更久）；可以随时点击“停止”。'
          : '模型仍在分析题目，已等待 ' + elapsedSeconds
            + ' 秒；公开解答到达后会显示在这里。你可以随时点击“停止”。';
        updatePendingStatus(dot, message);
        if (!batchItem) showImageStatus(message, false);
        scheduleVisibleWaitNotice(delay);
      }, delay || 2500);
    }
    scheduleVisibleWaitNotice();
    const abortController = batchManaged ? retryContext.batchController : new AbortController();
    if (batchItem) {
      batchItem.abortController = abortController;
      if (batchItem.state !== 'queued') batchItem.state = 'processing';
      const hasActiveStopControl = (batchItem.stopButtons || []).some(function (button) {
        return !button.disabled;
      });
      if (!hasActiveStopControl) addImageBatchItemStopControl(dot, batchItem);
    }
    if (!batchManaged) {
      activeGenerationController = abortController;
      updateSkillComposerUI(false);
    }
    let lastStreamSequence = 0;
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin', body: bodyData,
        headers: {'Accept': 'text/event-stream', 'X-CSRF-Token': csrf ? csrf.content : ''},
        signal: abortController.signal,
      });
      const result = await readImageSolveStream(response, function (event) {
        if (batchItem && event.batch_id && event.batch_id !== batchItem.batchId) {
          throw new Error('图片流事件批次标识与当前批次不匹配。');
        }
        if (batchItem && event.image_id && event.image_id !== batchItem.id) {
          throw new Error('图片流事件标识与当前题图不匹配。');
        }
        if (batchItem && Number.isSafeInteger(event.sequence)) {
          if (event.sequence <= lastStreamSequence) {
            throw new Error('图片流事件顺序无效，请稍后重试。');
          }
          lastStreamSequence = event.sequence;
        }
        if (event.type === 'status') {
          // 交叉验证与终审阶段答案已流完，提示要落在题卡自己的状态行上。
          if (streamCard && streamCard.statusNode && event.message) {
            streamCard.statusNode.textContent = event.message;
          }
          updatePendingStatus(dot, event.message || '正在分析图片并准备公开解答…');
          if (!batchItem) {
            showImageStatus((compressionNotice ? compressionNotice + ' ' : '')
              + (event.message || '正在分析图片…'), false, true);
          }
        } else if (event.type === 'thinking') {
          reasoningStage = true;
          window.clearTimeout(slowNoticeTimer);
          slowNoticeTimer = null;
          const thinkingMessage = event.message || '模型正在推理…';
          updatePendingStatus(dot, thinkingMessage);
          if (!batchItem) showImageStatus(thinkingMessage, false, true);
          // 推理可能要几十秒，重排一条更快的计时提示，避免看起来像卡住。
          scheduleVisibleWaitNotice(1200);
        } else if (event.type === 'question_delta' || event.type === 'answer_delta'
            || event.type === 'solution_delta') {
          reasoningStage = false;
          window.clearTimeout(slowNoticeTimer);
          slowNoticeTimer = null;
          if (!streamCard) {
            streamCard = createImageSolveStreamCard('', batchItem);
            if (batchItem && batchItem.pendingRow
                && batchItem.pendingRow.parentNode === body) {
              const stopControl = (batchItem.stopButtons || []).find(function (button) {
                return !button.disabled;
              });
              if (stopControl) streamCard.node.appendChild(stopControl);
              body.insertBefore(streamCard.node.parentNode, batchItem.pendingRow);
              batchItem.pendingRow.remove();
              batchItem.pendingRow = null;
            } else {
              dot.remove();
            }
          } else if (!batchItem) {
            dot.remove();
          }
          queueImageSolveStreamText(streamCard,
            event.type === 'question_delta' ? 'question'
              : (event.type === 'answer_delta' ? 'answer' : 'solution'), event.text);
          if (!batchItem) {
            showImageStatus((compressionNotice ? compressionNotice + ' ' : '')
              + '正在逐步生成解答；本次不会自动保存。', false);
          }
        }
      });
      if (!batchItem) {
        dot.remove();
      }
      if (!response.ok || !result.ok || !result.analysis) {
        throw imageSolveStreamError(result, response.status);
      }
      const draft = {token: result.draft_token, analysis: result.analysis, saved: false};
      if (batchItem) {
        batchItem.draft = draft;
        batchItem.state = 'complete';
      }
      else {
        imageSolveDraft = draft;
        imageSolveNeedsClarification = false;
      }
      const assistantMessage = {
        role: 'assistant', content: imageAnalysisMessage(result.analysis, false),
        answer_model: result.model || '', generated_by: 'ai',
        image_solve_analysis: result.analysis,
      };
      if (batchItem) {
        assistantMessage.content = '第 ' + batchItem.index + ' / ' + batchItem.total
          + ' 张题图的解答。\n\n' + assistantMessage.content;
        assistantMessage.image_batch_position = batchItem.index;
        assistantMessage.image_batch_total = batchItem.total;
      }
      messages.push(assistantMessage);
      let messageNode;
      if (streamCard) {
        streamCard.answerModel = assistantMessage.answer_model;
        messageNode = finishImageSolveStreamCard(streamCard, result.analysis);
      } else {
        messageNode = bubble('assistant', assistantMessage.content,
          assistantMessage.answer_model, 'ai', assistantMessage);
      }
      if (batchItem && batchItem.pendingRow
          && batchItem.pendingRow.parentNode === body) {
        const resultRow = messageNode.closest('.assistant-msg-row') || messageNode;
        body.insertBefore(resultRow, batchItem.pendingRow);
        batchItem.pendingRow.remove();
        batchItem.pendingRow = null;
      }
      if (!batchItem) {
        // 对话里修订答案/标签/难度后要重绘同一张题卡，这里保留节点和消息引用。
        imageSolveDraft.messageNode = messageNode;
        imageSolveDraft.message = assistantMessage;
        pendingImageSolveSave = false;
      }
      addImageSolveSaveAction(messageNode, result.analysis, result.draft_token, batchItem);
      save();
      if (submission && submission.historySkill && selectedSkill === submission.historySkill) {
        removeSelectedSkill();
      }
      if (retryButton) {
        retryButton.disabled = true;
        retryButton.textContent = '已重新分析';
      }
      if (retry && input && input.value.trim() === text) {
        input.value = '';
        fitAssistantInput();
      }
      if (!batchItem) {
        showImageStatus((compressionNotice ? compressionNotice + ' ' : '')
          + (result.analysis.save_allowed
            ? '分析已完成，未保存。你可以继续提问，或单独确认保存。'
            : '分析已完成，未保存；请按提示补充图片后再试。'), false);
      }
    } catch (error) {
      if (batchItem) {
        batchItem.state = error && error.name === 'AbortError' ? 'cancelled' : 'error';
        batchItem.errorStatus = Number(error && error.status) || 0;
        if (error && error.name === 'AbortError') {
          updatePendingStatus(dot, '第 ' + batchItem.index + ' / ' + batchItem.total + ' 张题图已停止。');
        }
      } else {
        dot.remove();
      }
      if (error.code === 'output_too_long' && !batchItem) imageSolveNeedsClarification = true;
      if (streamCard) {
        failImageSolveStreamCard(streamCard,
          error.code === 'output_too_long' || /输出长度|超出本次/i.test(error.message || ''));
      }
      if (error && error.name === 'AbortError') {
        if (!batchItem) {
          showImageStatus('已停止生成；部分内容没有作为完整解答保存。', false);
          addSystemMessage('已停止本次图片解题。上方部分内容仅供参考，没有保存完整答案；题图未写入会话历史。');
        }
        return;
      }
      if (retryButton) {
        retryButton.disabled = true;
        retryButton.textContent = '已重试';
      }
      if (!batchItem && !retry && text && input && !input.value) {
        input.value = text;
        fitAssistantInput();
      }
      const publicError = batchItem
        ? '第 ' + batchItem.index + ' / ' + batchItem.total + ' 张题图：'
          + (error.message || '图片分析失败，请稍后重试。')
        : (error.message || '图片分析失败，请稍后重试。');
      if (!batchItem) showImageStatus(publicError, true);
      const errorNode = bubble('error', publicError);
      if (batchItem && batchItem.pendingRow && batchItem.pendingRow.parentNode === body) {
        body.insertBefore(errorNode, batchItem.pendingRow);
        batchItem.pendingRow.remove();
        batchItem.pendingRow = null;
      }
      if (error.retryable !== false && error.code !== 'output_too_long') {
        const actions = document.createElement('div');
        actions.className = 'assistant-image-solve-actions';
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'assistant-image-solve-retry';
        button.dataset.imageSolveRetry = 'true';
        const rateLimited = error.status === 429 || /(?:429|限频|频繁)/i.test(error.message || '');
        button.textContent = rateLimited ? '稍后重试分析' : '重试分析';
        button._imageSolveRetryState = {
          imageFile: analysisFile, selectionId: selectionId,
          text: text, submission: submission, compressionNotice: compressionNotice,
          batchItem: batchItem,
        };
        button.addEventListener('click', function () {
          if (isAssistantBusy || isImagePreparing) return;
          const state = button._imageSolveRetryState;
          const retryImageIsCurrent = state && state.batchItem
            ? state.batchItem.file === state.imageFile
            : (state && state.imageFile && imageFile === state.imageFile);
          const retrySelectionIsCurrent = state && state.batchItem
            ? state.batchItem.selectionId === state.selectionId
            : (state && imageSelectionGeneration === state.selectionId);
          if (!state || !retryImageIsCurrent || !retrySelectionIsCurrent) {
            button.disabled = true;
            button.textContent = '原图片已更换，不能再重试';
            return;
          }
          button.disabled = true;
          button.textContent = '正在重试…';
          const request = analyzeImageQuestion(state.text, state.submission, {
            retry: true, imageFile: state.imageFile,
            selectionId: state.selectionId, compressionNotice: state.compressionNotice,
            button: button, batchItem: state.batchItem,
          });
          const releaseRetryFile = function () {
            state.imageFile = null;
            state.submission = null;
            state.text = '';
          };
          request.then(releaseRetryFile, releaseRetryFile);
        });
        actions.appendChild(button);
        errorNode.appendChild(actions);
      }
    } finally {
      window.clearTimeout(slowNoticeTimer);
      if (batchItem && batchItem.state !== 'processing') {
        disableImageBatchItemStopControls(batchItem,
          batchItem.state === 'complete' ? '已完成'
            : (batchItem.state === 'cancelled' ? '已停止' : '已结束'));
      }
      if (!batchManaged) {
        if (activeGenerationController === abortController) activeGenerationController = null;
        isAssistantBusy = false;
        updateSkillComposerUI(false);
        if (input) input.focus();
      }
    }
  }

  async function saveImageSolveDraft(draftToken, button, batchItem) {
    const targetFile = batchItem ? batchItem.file : imageFile;
    const targetDraft = batchItem ? batchItem.draft : imageSolveDraft;
    if (root.dataset.role !== 'student' || !targetFile || !targetDraft
        || targetDraft.token !== draftToken || isAssistantBusy) return;
    const endpoint = sameOriginPath(root.dataset.imageSolveSaveUrl,
      /^\/student\/assistant\/image-solve\/save$/);
    if (!endpoint) {
      showImageStatus('个人错题本保存入口暂不可用，请刷新页面重试。', true);
      return;
    }
    const revision = targetDraft.analysis && targetDraft.analysis.revision;
    const revisedNote = revision && typeof revision === 'object'
      ? '\n\n注意：这道题的答案/解析在对话中被 AI 修订过，修订内容没有重新核验，保存前请自己核对一遍。' : '';
    if (!window.confirm('确定把这道题和 AI 生成的参考解答保存到你的个人错题本吗？'
        + '保存不关联课程，作答判断仍不是教师判定。' + revisedNote)) return;

    isAssistantBusy = true;
    updateSkillComposerUI(false);
    showImageStatus('正在保存到个人错题本…', false);
    if (button) {
      button.disabled = true;
      button.textContent = '正在保存…';
    }
    const bodyData = new FormData();
    bodyData.append('_csrf', csrf ? csrf.content : '');
    bodyData.append('confirm_save', '1');
    bodyData.append('draft_token', draftToken);
    bodyData.append('file', targetFile, targetFile.name || 'student-question.png');
    try {
      const response = await fetch(endpoint, {
        method: 'POST', credentials: 'same-origin', body: bodyData,
        headers: {'Accept': 'application/json', 'X-CSRF-Token': csrf ? csrf.content : ''}
      });
      const result = await response.json().catch(function () { return {}; });
      if (!response.ok || !result.ok) {
        throw new Error(result.error || '保存失败，请稍后重试。');
      }
      targetDraft.saved = true;
      const detailUrl = sameOriginPath(result.detail_url, QUESTION_PATH);
      if (button) {
        button.textContent = result.already_saved ? '已在个人错题本中' : '已保存到个人错题本';
        if (detailUrl) {
          const link = document.createElement('a');
          link.href = detailUrl;
          link.textContent = '打开这道题';
          link.className = 'assistant-image-solve-link';
          button.parentNode.appendChild(link);
        }
      }
      const receipt = (result.message || '已保存到个人错题本。')
        + (detailUrl ? '\n[打开这道题](' + detailUrl + ')' : '');
      addSystemMessage(receipt);
      showImageStatus('已保存到个人错题本；你可以继续讨论这道题。', false);
    } catch (error) {
      if (button) {
        button.disabled = false;
        button.textContent = '单独确认后，保存到个人错题本';
      }
      showImageStatus(error.message || '保存失败，请稍后重试。', true);
      bubble('error', error.message || '保存失败，请稍后重试。');
    } finally {
      isAssistantBusy = false;
      updateSkillComposerUI(false);
      if (input) input.focus();
    }
  }

  async function captureWrongQuestion(description, skillSubmission) {
    if (root.dataset.role !== 'student' || !imageFile || sendBtn.disabled) return;
    const workspace = studentWorkspace || await loadStudentWorkspace();
    if (!workspace || !workspace.courses.length) {
      showImageStatus('自主录入图片错题需要先加入至少一门课程。', true);
      return;
    }
    const courseParameter = skillSubmission && skillSubmission.skill
      ? parametersForComposer(skillSubmission.skill).find(isCourseParameter) : null;
    const selectedCourse = courseParameter && skillSubmission.skillArgs
      ? skillSubmission.skillArgs[courseParameter.id] : '';
    if (selectedCourse && imageCourseSelect) imageCourseSelect.value = String(selectedCourse);
    const courseId = imageCourseSelect ? imageCourseSelect.value : '';
    if (!/^[1-9]\d*$/.test(courseId || '')) {
      showImageStatus('请先选择这道题所属课程。', true);
      return;
    }
    const uploadUrl = sameOriginPath(root.dataset.manualUploadUrl,
      /^\/student\/manual-wrong-question\/upload$/);
    if (!uploadUrl) {
      showImageStatus('图片录入入口暂不可用，请刷新页面重试。', true);
      return;
    }
    const followupText = String(description || '').trim();
    const supplementalDescription = skillSubmission && skillSubmission.skillArgs
      && typeof skillSubmission.skillArgs.description === 'string'
      ? skillSubmission.skillArgs.description.trim() : '';
    const textParts = [followupText, supplementalDescription].filter(Boolean);
    const text = Array.from(new Set(textParts)).join('\n');
    const savedDescription = text.slice(0, 1000);
    if (!window.confirm('将使用平台 AI 识别这张错题图片，并把记录保存到你自己的错题本。'
        + (imageCompressionNotice ? ' ' + imageCompressionNotice : '')
        + (savedDescription ? ' 补充描述前 1000 字会作为个人回忆/错因笔记保存。' : '')
        + (text.length > 1000 ? ' 其余描述仅用于本轮对话。' : '')
        + ' 现在继续吗？')) return;
    isAssistantBusy = true;
    if (pageMode) updateSkillComposerUI(false);
    else {
      sendBtn.disabled = true;
      sendBtn.textContent = '识别中…';
    }
    showImageStatus('正在识别题干并关联知识点…', false);
    const dot = pending();
    const bodyData = new FormData();
    bodyData.append('_csrf', csrf ? csrf.content : '');
    bodyData.append('course_id', courseId);
    bodyData.append('description', savedDescription);
    bodyData.append('file', imageFile, imageFile.name || 'student-wrong-question.png');
    try {
      const response = await fetch(uploadUrl, {
        method: 'POST', credentials: 'same-origin', body: bodyData,
        headers: {'Accept': 'application/json', 'X-CSRF-Token': csrf ? csrf.content : ''}
      });
      const result = await response.json().catch(function () { return {}; });
      dot.remove();
      if (!response.ok || !result.ok || !result.question) {
        throw new Error(result.error || '错题识别失败，请稍后重试。');
      }
      const question = result.question;
      const context = question.assistant_context || {
        url: question.detail_url, material: question.context || '自主录题',
        no: String(question.no || ''), subject: question.subject || '',
        tags: question.tags || [], source_label: '自主录题'
      };
      const bridge = {
        variantsUrl: sameOriginPath(context.variantsUrl, VARIANTS_PATH),
        saveUrlTemplate: sameOriginPath(context.saveUrlTemplate, SAVE_TEMPLATE_PATH),
        practiceUrl: sameOriginPath(context.practiceUrl, PRACTICE_PATH)
      };
      selectedWrongQuestions.clear();
      setQuestionContext(context, bridge);
      clearAssistantImage();
      if (pageMode && skillSubmission && selectedSkill === skillSubmission.skill) removeSelectedSkill();
      const detailUrl = sameOriginPath(question.detail_url, QUESTION_PATH);
      const receipt = (result.message || '错题已加入你的错题本。')
        + (result.warning ? '\n' + result.warning : '')
        + (detailUrl ? '\n[查看这道自主录题](' + detailUrl + ')' : '');
      if (!followupText) {
        const captureMessage = {role: 'user', content: '请识别并录入这张错题图片。'};
        if (skillSubmission && skillSubmission.skill) {
          captureMessage.skill_id = skillSubmission.skill.id;
          captureMessage.skill_label = skillSubmission.alias || skillSubmission.skill.label;
        }
        messages.push(captureMessage);
        bubble('user', captureMessage.content, '', '', captureMessage);
        save();
      }
      addSystemMessage(receipt);
      showImageStatus('已成功录入；你可以继续描述这道题的思路或疑问。', false);
      if (followupText) await sendTextMessage(followupText, skillSubmission && skillSubmission.skill
        ? {historySkill: skillSubmission.skill, historySkillAlias: skillSubmission.alias, chatSkill: null}
        : null);
    } catch (error) {
      dot.remove();
      showImageStatus(error.message || '图片录入失败，请稍后重试。', true);
      bubble('error', error.message || '图片录入失败，请稍后重试。');
    } finally {
      isAssistantBusy = false;
      if (pageMode) updateSkillComposerUI(false);
      else {
        sendBtn.disabled = false;
        sendBtn.textContent = imageFile ? '识别并录入' : '发送';
      }
      input.focus();
    }
  }

  async function sendAssistantImageBatch(text, hintSkill) {
    const allItems = imageBatchFiles.slice();
    let items = allItems;
    let deferredItems = [];
    if (!multiImageEnabled || items.length < 2 || isAssistantBusy || isImagePreparing) return;

    isAssistantBusy = true;
    const batchController = new AbortController();
    activeGenerationController = batchController;
    updateSkillComposerUI(false);
    let sentMessage = false;
    let quotaExhausted = false;
    try {
      const workspace = await loadStudentWorkspace(true);
      if (batchController.signal.aborted) return;
      const remaining = workspace && Number.isSafeInteger(workspace.imageSolveRemaining)
        ? workspace.imageSolveRemaining : 0;
      if (remaining < 1) {
        showImageStatus('本分钟图片分析额度已用完；题图仍保留在输入区，请稍后再试。', true);
        return;
      }
      if (items.length > remaining) {
        items = allItems.slice(0, remaining);
        deferredItems = allItems.slice(remaining);
      }
      const sharedPrompt = String(text || '').trim();
      const itemInstructions = items.map(function (item, index) {
        return '本批第 ' + (index + 1) + ' / ' + items.length
          + ' 张题图；请只解答当前图片中的题目。';
      });
      if (items.some(function (item, index) {
        return sharedPrompt.length + itemInstructions[index].length + 2 > 1000;
      })) {
        showImageStatus('多图批量分析的补充说明最多 800 字，请删减后再发送。', true);
        return;
      }

      const batchId = 'batch-' + Date.now().toString(36) + '-'
        + Math.random().toString(36).slice(2, 10);
      const total = items.length;
      items.forEach(function (item, index) {
        item.index = index + 1;
        item.total = total;
        item.batchId = batchId;
        item.selectionId = imageSelectionGeneration;
        item.state = 'queued';
        item.errorStatus = 0;
        item.draft = null;
        item.abortController = new AbortController();
        item.stopButtons = [];
        item.prompt = [sharedPrompt, itemInstructions[index]].filter(Boolean).join('\n\n');
      });
      batchController.signal.addEventListener('abort', function () {
        items.forEach(function (item) {
          if (item.abortController && !item.abortController.signal.aborted) {
            item.abortController.abort();
          }
        });
      }, {once: true});

      const userMessage = {
        role: 'user',
        content: sharedPrompt || '请按图片顺序分别解答本次上传的 ' + total + ' 道题。',
        image_batch_total: total,
      };
      if (hintSkill) {
        userMessage.skill_id = hintSkill.id;
        userMessage.skill_label = selectedSkillAlias || hintSkill.label;
      }
      messages.push(userMessage);
      const userNode = bubble('user', userMessage.content, '', '', userMessage);
      appendTransientImageStrip(userNode, items);
      save();
      sentMessage = true;
      if (input) input.value = '';
      fitAssistantInput();
      if (imageComposer) imageComposer.hidden = true;
      if (form) form.classList.remove('has-image-attachment');

      items.forEach(function (item) {
        item.pendingRow = pending('正在分析第 ' + item.index + ' / ' + total + ' 张题图…',
          '第 ' + item.index + ' / ' + total + ' 张题图：排队中。可随时停止整批分析。');
        addImageBatchItemStopControl(item.pendingRow, item);
      });

      let nextIndex = 0;
      async function worker() {
        while (!batchController.signal.aborted && nextIndex < items.length) {
          const item = items[nextIndex++];
          if (item.state !== 'queued') continue;
          item.state = 'processing';
          updatePendingStatus(item.pendingRow,
            '第 ' + item.index + ' / ' + total + ' 张题图：正在发送并等待公开解答…');
          const submission = hintSkill ? {
            historySkill: hintSkill, historySkillAlias: selectedSkillAlias,
          } : null;
          try {
            await analyzeImageQuestion(item.prompt, submission, {
              batchItem: item, batchController: item.abortController, pendingRow: item.pendingRow,
            });
          } catch (error) {
            item.state = 'error';
            updatePendingStatus(item.pendingRow,
              '第 ' + item.index + ' / ' + total + ' 张题图：'
                + (error && error.message || '分析流程意外中断；可检查网络后重试。'));
          }
          if (item.state === 'processing') {
            item.state = 'error';
            updatePendingStatus(item.pendingRow,
              '第 ' + item.index + ' / ' + total + ' 张题图：无法启动分析，请检查页面或网络。');
          }
          if (item.errorStatus === 429) {
            quotaExhausted = true;
            nextIndex = items.length;
          }
          if (item.state !== 'processing') disableImageBatchItemStopControls(item,
            item.state === 'complete' ? '已完成' : (item.state === 'cancelled' ? '已停止' : '已结束'));
        }
      }
      const workerResults = await Promise.allSettled(
        Array.from({length: Math.min(2, total)}, worker));
      workerResults.forEach(function (result) {
        if (result.status === 'rejected') {
          addSystemMessage(result.reason && result.reason.message
            ? result.reason.message : '某道题的分析流程意外中断；其他题目不受影响。');
        }
      });
    } catch (error) {
      if (sentMessage) addSystemMessage(error.message || '批量图片分析暂时失败。');
      else showImageStatus(error.message || '读取图片分析额度失败，请稍后再试。', true);
    } finally {
      items.forEach(function (item) {
        if (item.state !== 'queued' || !item.pendingRow) return;
        item.state = 'cancelled';
        disableImageBatchItemStopControls(item, '已停止');
        updatePendingStatus(item.pendingRow, batchController.signal.aborted
          ? '第 ' + item.index + ' / ' + total + ' 张题图：批次已停止，图片未发送。'
          : '第 ' + item.index + ' / ' + total + ' 张题图：未发送，本分钟分析额度已用完。');
      });
      if (sentMessage && batchController.signal.aborted) {
        addSystemMessage('批量解题已停止；已完成的题目保留，未完成的题图仍留在输入区。');
      } else if (sentMessage && (quotaExhausted || deferredItems.length)) {
        addSystemMessage('本次已按剩余额度开始分析；尚未发送的题图仍留在输入区，可稍后继续。');
      }
      if (activeGenerationController === batchController) activeGenerationController = null;
      isAssistantBusy = false;
      if (sentMessage) {
        const keep = new Set(deferredItems.concat(items.filter(function (item) {
          return item.state === 'cancelled'
            || item.errorStatus === 429;
        })));
        imageBatchFiles = allItems.filter(function (item) { return keep.has(item); });
        allItems.forEach(function (item) {
          if (!keep.has(item) && item.objectUrl) URL.revokeObjectURL(item.objectUrl);
        });
        if (imageBatchFiles.length === 1) {
          const remainingFile = imageBatchFiles[0].file;
          if (imageBatchFiles[0].objectUrl) URL.revokeObjectURL(imageBatchFiles[0].objectUrl);
          imageBatchFiles = [];
          renderImageBatchAttachments();
          if (form) form.classList.remove('has-image-attachment');
          await setAssistantImage(remainingFile);
        } else if (imageBatchFiles.length > 1) {
          renderImageBatchAttachments();
          if (form) form.classList.add('has-image-attachment');
          if (imageComposer) imageComposer.hidden = false;
          refreshImagePreparationUI();
        } else {
          renderImageBatchAttachments();
          if (form) form.classList.remove('has-image-attachment');
          if (imageComposer) imageComposer.hidden = true;
          if (imageFileInput) imageFileInput.value = '';
        }
        await loadStudentWorkspace(true);
      }
      if (pageMode) updateSkillComposerUI(false);
      if (input) input.focus();
    }
  }

  async function send() {
    if (isAssistantBusy && activeGenerationController) {
      activeGenerationController.abort();
      return;
    }
    if (isComposing || sendBtn.disabled) return;
    const text = pageMode && selectedSkill
      ? composerTextWithoutSkillToken() : input.value.trim();
    if (pageMode) {
      if (multiImageEnabled && imageBatchFiles.length > 1) {
        const hintSkill = selectedSkill && selectedSkill.id !== 'solve_image_question'
          && isChatToolSkill(selectedSkill) ? selectedSkill : null;
        await sendAssistantImageBatch(text, hintSkill);
        return;
      }
      if (imageFile && !(selectedSkill && selectedSkill.id === 'capture_wrong_question')) {
        const hintSkill = selectedSkill && selectedSkill.id !== 'solve_image_question'
          && isChatToolSkill(selectedSkill) ? selectedSkill : null;
        if (imageSolveDraft) {
          if (text) await sendTextMessage(text, {
            historySkill: hintSkill,
            historySkillAlias: selectedSkillAlias,
            chatSkill: null,
          });
        } else {
          await analyzeImageQuestion(text, hintSkill ? {
            historySkill: hintSkill, historySkillAlias: selectedSkillAlias,
          } : null);
        }
        return;
      }
      if (selectedSkill) {
        const validation = validateSelectedSkill(selectedSkill, selectedSkillValues);
        if (validation.missing.length && !isChatToolSkill(selectedSkill)) {
          updateSkillComposerUI(false);
          const firstMissing = skillParametersBox
            && skillParametersBox.querySelector('select:not(:disabled),input:not(:disabled)');
          if (firstMissing) firstMissing.focus();
          else if (pageAttachButton && selectedSkill.id === 'capture_wrong_question' && !imageFile) pageAttachButton.focus();
          return;
        }
        const submission = {skill: selectedSkill, alias: selectedSkillAlias, skillArgs: validation.args};
        if (selectedSkill.id === 'capture_wrong_question') {
          await captureWrongQuestion(text, submission);
          return;
        }
        if (selectedSkill.id === 'solve_image_question') {
          if (imageSolveDraft) {
            if (text) await sendTextMessage(text, {
              historySkill: submission.skill,
              historySkillAlias: submission.alias,
              chatSkill: null
            });
          } else {
            await analyzeImageQuestion(text, submission);
          }
          return;
        }
        if (selectedSkill.id === 'memory_card') {
          if (!cardSuggestionEndpoints()) {
            addSystemMessage('记忆卡整理需要一道本人可见的错题。请先从我的错题本或题目详情页打开一道题，再回来继续；当前不会自动查找、生成或保存卡片。');
            return;
          }
          pendingSkillWorkflowSubmission = submission;
          try {
            await startCardSuggestionCheck();
          } finally {
            pendingSkillWorkflowSubmission = null;
          }
          return;
        }
        if (!isChatToolSkill(selectedSkill)) {
          addSystemMessage('这个学习技能暂时不可用。你仍可以直接输入问题，或从学习空间入口继续。');
          return;
        }
        if (imageFile && !imageSolveDraft) {
          const solveSkill = findStudentSkill('solve_image_question')
            || {id: 'solve_image_question', label: '图片解题', parameters: []};
          await analyzeImageQuestion(text, {
            skill: solveSkill,
            skillArgs: validation.args,
            historySkill: selectedSkill,
            historySkillAlias: selectedSkillAlias,
          });
          return;
        }
        const content = text || ('请帮我使用“' + selectedSkill.label + '”。');
        await sendTextMessage(content, {skill: selectedSkill, skillArgs: validation.args});
        return;
      }
      if (imageFile) {
        if (!imageSolveDraft) {
          showImageStatus('请先选择“图片解题”或“图片录题”，或移除这张待处理图片。', true);
          return;
        }
      }
      if (text) await sendTextMessage(text);
      return;
    }
    if (imageFile) {
      await captureWrongQuestion(text);
      return;
    }
    if (!text) return;
    await sendTextMessage(text);
  }

  // ---------- 桌面端拖拽调整尺寸 ----------
  const MIN_W = 300;
  const MIN_H = 320;
  const MAX_W = 760;

  function isDesktop() {
    return window.matchMedia('(min-width: 521px)').matches;
  }

  function sizeLimits() {
    return {
      w: Math.min(MAX_W, Math.max(MIN_W, window.innerWidth - 48)),
      h: Math.max(MIN_H, window.innerHeight - 120)
    };
  }

  let savedSize = null;
  try {
    const stored = JSON.parse(localStorage.getItem(sizeKey) || 'null');
    if (stored && typeof stored.w === 'number' && typeof stored.h === 'number') {
      savedSize = stored;
    }
  } catch (e) { savedSize = null; }

  function applySize() {
    if (!savedSize || !isDesktop()) {
      panel.style.width = '';
      panel.style.height = '';
      panel.style.top = '';
      panel.style.bottom = '';
      return;
    }
    const limit = sizeLimits();
    panel.style.width = Math.round(Math.max(MIN_W, Math.min(savedSize.w, limit.w))) + 'px';
    const height = Math.round(Math.max(MIN_H, Math.min(savedSize.h, limit.h)));
    panel.style.height = height + 'px';
    const maxOffset = Math.max(8, window.innerHeight - height - 12);
    if (typeof savedSize.top === 'number') {
      const top = Math.max(8, Math.min(savedSize.top, maxOffset));
      panel.style.top = Math.round(top) + 'px';
      panel.style.bottom = 'auto';
    } else if (typeof savedSize.bottom === 'number') {
      const bottom = Math.max(8, Math.min(savedSize.bottom, maxOffset));
      panel.style.bottom = Math.round(bottom) + 'px';
      panel.style.top = 'auto';
    } else {
      panel.style.top = '';
      panel.style.bottom = '';
    }
  }

  let drag = null;
  function startResize(e) {
      if (!isDesktop() || e.button !== 0) return;
      e.preventDefault();
      const rect = panel.getBoundingClientRect();
      const topAnchored = root.dataset.resizeAnchor === 'top';
      drag = {
        anchor: e.currentTarget.dataset.anchor,
        handle: e.currentTarget,
        pointerId: e.pointerId,
        x: e.clientX,
        y: e.clientY,
        w: rect.width,
        h: rect.height,
        top: rect.top,
        bottom: rect.bottom,
        topAnchored: topAnchored
      };
      if (drag.handle.setPointerCapture) drag.handle.setPointerCapture(e.pointerId);
      document.body.classList.add('assistant-resizing');
  }

  function resizePanel(e) {
      if (!drag) return;
      const limit = sizeLimits();
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      const w = Math.max(MIN_W, Math.min(drag.w - dx, limit.w));
      const growsUp = drag.anchor === 'top-left';
      let h = drag.h + (growsUp ? -dy : dy);
      const maxH = Math.max(MIN_H, Math.min(
        limit.h,
        growsUp ? drag.bottom - 12 : window.innerHeight - drag.top - 12));
      h = Math.max(MIN_H, Math.min(h, maxH));
      panel.style.width = Math.round(w) + 'px';
      panel.style.height = Math.round(h) + 'px';

      // 左上锚点固定面板右下角；左下锚点固定右上角。
      if (drag.anchor === 'top-left' && drag.topAnchored) {
        panel.style.top = Math.round(drag.bottom - h) + 'px';
        panel.style.bottom = 'auto';
      } else if (drag.anchor === 'bottom-left' && !drag.topAnchored) {
        panel.style.bottom = Math.round(window.innerHeight - drag.top - h) + 'px';
        panel.style.top = 'auto';
      }
  }

  function endResize(e) {
      if (!drag) return;
      const activeDrag = drag;
      drag = null;
      document.body.classList.remove('assistant-resizing');
      if (activeDrag.handle.hasPointerCapture &&
          activeDrag.handle.hasPointerCapture(activeDrag.pointerId)) {
        activeDrag.handle.releasePointerCapture(activeDrag.pointerId);
      }
      savedSize = {
        w: Math.round(parseFloat(panel.style.width) || panel.offsetWidth),
        h: Math.round(parseFloat(panel.style.height) || panel.offsetHeight)
      };
      const top = parseFloat(panel.style.top);
      const bottom = parseFloat(panel.style.bottom);
      if (Number.isFinite(top)) savedSize.top = top;
      else if (Number.isFinite(bottom)) savedSize.bottom = bottom;
      try {
        localStorage.setItem(sizeKey, JSON.stringify(savedSize));
      } catch (err) { /* 隐私模式忽略 */ }
  }

  resizeHandles.forEach(function (handle) {
    handle.addEventListener('pointerdown', startResize);
    handle.addEventListener('pointermove', resizePanel);
    handle.addEventListener('pointerup', endResize);
    handle.addEventListener('pointercancel', endResize);
  });
  if (resizeHandles.length) {
    applySize();
    window.addEventListener('resize', applySize);
  }

  // ---------- 明确选择 15 / 18 号字号 ----------
  let fontSize = 15;
  try {
    const stored = parseInt(localStorage.getItem(fontKey) || '', 10);
    if (FONT_SIZES.includes(stored)) {
      fontSize = stored;
    } else if (stored >= 0 && stored <= 4) {
      // 兼容旧版循环字号索引 [14, 15, 16, 18, 20]。
      fontSize = stored >= 3 ? 18 : 15;
    }
  } catch (e) { fontSize = 15; }

  function applyFont() {
    root.style.setProperty('--assistant-font-size', fontSize + 'px');
    fontButtons.forEach(function (button) {
      const active = Number(button.dataset.fontSize) === fontSize;
      button.setAttribute('aria-pressed', active ? 'true' : 'false');
      button.title = active ? '当前字号 ' + fontSize + 'px' : '切换到 ' + button.dataset.fontSize + 'px';
    });
  }

  fontButtons.forEach(function (button) {
    button.addEventListener('click', function () {
      fontSize = Number(button.dataset.fontSize);
      try {
        localStorage.setItem(fontKey, String(fontSize));
      } catch (e) { /* 隐私模式忽略 */ }
      applyFont();
    });
  });
  applyFont();

  function open() {
    panel.hidden = false;
    if (fab) {
      fab.classList.add('assistant-fab-open');
      fab.setAttribute('aria-expanded', 'true');
    }
    hideCallout();
    stopAttention();
    markSeen();
    renderAll();
    if (!pageMode && input) input.focus();
    loadModel();
    loadStudentWorkspace();
    if (pageMode) loadStudentSkills();
  }

  function close() {
    if (pageMode) return;
    panel.hidden = true;
    if (fab) {
      fab.classList.remove('assistant-fab-open');
      fab.setAttribute('aria-expanded', 'false');
    }
  }

  function showCallout() {
    if (panel.hidden === false || !callout) return;
    callout.hidden = false;
    callout.classList.add('assistant-callout-in');
    window.setTimeout(hideCallout, 9000);
  }

  function hideCallout() {
    if (callout) callout.hidden = true;
  }

  function startAttention() {
    if (pageMode || !fab) return;
    if (hasSeen()) return;
    fab.classList.add('assistant-fab-attn');
    window.setTimeout(showCallout, 700);
  }

  function stopAttention() {
    if (fab) fab.classList.remove('assistant-fab-attn');
  }

  document.addEventListener('click', function (event) {
    const trigger = event.target.closest('[data-assistant-question],[data-assistant-prompt],[data-assistant-skill]');
    if (!trigger || root.dataset.role !== 'student') return;
    if (pageMode && isComposing) return;
    const path = trigger.dataset.assistantQuestion;
    const draft = path
      ? (trigger.dataset.assistantPrompt
        ? trigger.dataset.assistantPrompt + '\n当前题目的站内链接：' + path
        : '我正在复习' + (trigger.dataset.questionLabel || '这道题') + '。题目站内链接：' + path
          + '\n请先读取参考题和我的收录范围，分析相关知识点。我允许你检索3道相似练习，提供真实题目链接、试卷出处和匹配理由。我的错误过程是：（请在发送前补充）。不要将主动收录当作老师判错。')
      : (trigger.dataset.assistantPrompt || '');
    if (input.value.trim() && !window.confirm('替换尚未发送的提问草稿？')) return;
    open();
    selectedWrongQuestions.clear();
    refreshSelectionUi();
    if (pageMode) {
      removeSelectedSkill();
      const skillId = trigger.dataset.assistantSkill || '';
      if (skillId) {
        const skill = findStudentSkill(skillId);
        if (skill) selectStudentSkill(skill, '', null, false);
        else {
          pendingExampleSkillId = skillId;
          loadStudentSkills();
        }
      }
    }
    if (path) {
      let tags = [];
      try { tags = JSON.parse(trigger.dataset.questionTags || '[]'); } catch (e) { tags = []; }
      const bridge = {
        variantsUrl: sameOriginPath(trigger.dataset.assistantVariantsUrl, VARIANTS_PATH),
        saveUrlTemplate: sameOriginPath(trigger.dataset.assistantSaveUrlTemplate, SAVE_TEMPLATE_PATH),
        practiceUrl: sameOriginPath(trigger.dataset.assistantPracticeUrl, PRACTICE_PATH)
      };
      setQuestionContext({url: path, material: trigger.dataset.questionMaterial || '库内题目',
        no: trigger.dataset.questionNo || '', subject: trigger.dataset.questionSubject || '', tags: tags}, bridge);
    } else if (questionContext) {
      // 非错题快捷提问不应继承上一道题的生成授权。
      setQuestionContext(questionContext, null);
    }
    input.value = draft;
    fitAssistantInput();
    updateSkillSendState();
    input.focus();
    // 只填草稿；由学生补充错误过程并确认发送，不自动调用 AI。
  });

  fab.addEventListener('click', function () {
    if (panel.hidden) { open(); } else { close(); }
  });
  if (callout) {
    callout.addEventListener('click', open);
  }
  document.addEventListener('keydown', function (e) {
    if (!pageMode && e.key === 'Escape' && !panel.hidden) {
      close();
      if (fab) fab.focus();
    }
  });

  if (closeBtn) closeBtn.addEventListener('click', close);
  document.querySelectorAll('[data-open-student-assistant]').forEach(function (button) {
    button.addEventListener('click', function () {
      if (root.dataset.role === 'student') {
        open();
        if (pageMode && input) input.focus();
      }
    });
  });
  if (openQuestionBtn) openQuestionBtn.addEventListener('click', function () {
    if (root.dataset.role !== 'student' || !questionContext) return;
    const target = sameOriginPath(questionContext.url, QUESTION_PATH);
    const current = sameOriginPath(window.location.pathname, QUESTION_PATH);
    if (target && target !== current) window.location.assign(target);
  });
  if (memoryCardsBtn) memoryCardsBtn.addEventListener('click', startCardSuggestionCheck);
  [variantQuestionType, variantDifficulty, variantCount].forEach(function (select) {
    if (select) select.addEventListener('change', updateVariantButton);
  });
  if (analyzeSubjectBtn) analyzeSubjectBtn.addEventListener('click', function () {
    if (root.dataset.role !== 'student') return;
    const subject = subjectSelect ? subjectSelect.value.trim() : '';
    if (!subject) {
      if (subjectSelect) subjectSelect.focus();
      return;
    }
    if (input.value.trim() && !window.confirm('替换尚未发送的提问草稿？')) return;
    open();
    selectedWrongQuestions.clear();
    refreshSelectionUi();
    setQuestionContext(null);
    input.value = '请按单一学科分析我在「' + subject + '」的薄弱知识点。'
      + '先查询我本人的薄弱点记录，再结合判定数量、复习状态和知识点定义说明：'
      + '哪些值得优先回顾、哪些样本还不足；不要把主动收录或自主录题说成老师正式判错，也不要推断没有证据的确定根因。';
    fitAssistantInput();
    input.focus();
  });
  if (imageChooseBtn && imageFileInput) imageChooseBtn.addEventListener('click', function () {
    const captureMode = !pageMode || !!(selectedSkill && selectedSkill.id === 'capture_wrong_question');
    if (captureMode && studentWorkspace && !studentWorkspace.courses.length) {
      showImageStatus('图片录题需要先加入至少一门课程；图片解题无需选择课程。', true);
      return;
    }
    if (!studentWorkspace) loadStudentWorkspace();
    imageFileInput.click();
  });
  if (pageAttachButton) pageAttachButton.addEventListener('click', openImageSolve);
  if (imageOptionsToggle) imageOptionsToggle.addEventListener('click', function () {
    if (!imageCaptureMenu) return;
    const openMenu = imageCaptureMenu.hidden;
    imageCaptureMenu.hidden = !openMenu;
    imageOptionsToggle.setAttribute('aria-expanded', openMenu ? 'true' : 'false');
  });
  if (imageCaptureOption) imageCaptureOption.addEventListener('click', function () {
    if (imageCaptureMenu) imageCaptureMenu.hidden = true;
    if (imageOptionsToggle) imageOptionsToggle.setAttribute('aria-expanded', 'false');
    openImageCapture();
  });
  if (skillToggle) skillToggle.addEventListener('click', function () {
    if (skillPickerOpen) {
      closeSkillPicker(false);
      return;
    }
    const currentToken = selectedSkillTokenRange();
    const start = input && input.selectionStart != null ? input.selectionStart : 0;
    const end = input && input.selectionEnd != null ? input.selectionEnd : start;
    openSkillPicker(false, '', currentToken || {start: start, end: end, caret: end, trigger: '@'});
  });
  if (skillChangeButton) skillChangeButton.addEventListener('click', function () {
    if (skillPickerOpen) closeSkillPicker(false);
    const currentToken = selectedSkillTokenRange();
    const start = input && input.selectionStart != null ? input.selectionStart : 0;
    const end = input && input.selectionEnd != null ? input.selectionEnd : start;
    openSkillPicker(false, '', currentToken || {start: start, end: end, caret: end, trigger: '@'});
  });
  if (skillRemoveButton) skillRemoveButton.addEventListener('click', function () {
    removeSelectedSkill();
    if (input) input.focus();
  });
  if (skillSearch) {
    skillSearch.addEventListener('input', function (event) {
      if (event.isComposing || isComposing) return;
      skillPickerQuery = skillSearch.value;
      activeSkillIndex = -1;
      renderSkillOptions();
    });
    skillSearch.addEventListener('compositionstart', function () {
      isComposing = true;
      updateSkillSendState();
    });
    skillSearch.addEventListener('compositionend', function () {
      isComposing = false;
      skillPickerQuery = skillSearch.value;
      activeSkillIndex = -1;
      renderSkillOptions();
      updateSkillSendState();
    });
    skillSearch.addEventListener('keydown', handleSkillPickerKeydown);
  }
  if (pageMode) {
    document.addEventListener('click', function (event) {
      if (imageCaptureMenu && !imageCaptureMenu.hidden
          && !event.target.closest('#assistant-image-capture-menu')
          && !event.target.closest('#assistant-image-options-toggle')) {
        imageCaptureMenu.hidden = true;
        if (imageOptionsToggle) imageOptionsToggle.setAttribute('aria-expanded', 'false');
      }
      if (!skillPickerOpen || !skillMenu) return;
      if (event.target.closest('#assistant-skill-menu') || event.target.closest('#assistant-skill-toggle')
          || event.target.closest('#assistant-skill-change')) return;
      closeSkillPicker(false);
    });
  }
  if (imageFileInput) imageFileInput.addEventListener('change', function () {
    const files = Array.from(imageFileInput.files || []);
    imageFileInput.value = '';
    setAssistantImageFiles(files);
  });
  if (imageCourseSelect) imageCourseSelect.addEventListener('change', function () {
    if (!pageMode || !selectedSkill || selectedSkill.id !== 'capture_wrong_question') return;
    const parameter = parametersForComposer(selectedSkill).find(isCourseParameter);
    if (parameter) selectedSkillValues[parameter.id] = imageCourseSelect.value;
    updateSkillSendState();
  });
  if (imageRemoveBtn) imageRemoveBtn.addEventListener('click', function () {
    clearAssistantImage();
    showImageStatus('', false);
    input.focus();
  });
  if (imageDrop) {
    imageDrop.addEventListener('click', function (event) {
      if (event.target.closest('button')) return;
      if (imageChooseBtn && !imageChooseBtn.disabled) imageChooseBtn.click();
    });
    imageDrop.addEventListener('keydown', function (event) {
      if ((event.key === 'Enter' || event.key === ' ') && !event.target.closest('button')) {
        event.preventDefault();
        if (imageChooseBtn && !imageChooseBtn.disabled) imageChooseBtn.click();
      }
    });
    ['dragenter', 'dragover'].forEach(function (name) {
      imageDrop.addEventListener(name, function (event) {
        event.preventDefault();
        imageDrop.classList.add('is-dragging');
      });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      imageDrop.addEventListener(name, function (event) {
        event.preventDefault();
        if (name === 'drop') {
          event.stopPropagation();
          const files = event.dataTransfer && event.dataTransfer.files
            ? Array.from(event.dataTransfer.files) : [];
          if (files.length) setAssistantImageFiles(files);
        }
        imageDrop.classList.remove('is-dragging');
      });
    });
  }
  if (pageMode && panel) {
    panel.addEventListener('dragover', function (event) {
      const files = event.dataTransfer && Array.from(event.dataTransfer.types || []).includes('Files');
      if (!files) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    });
    panel.addEventListener('drop', function (event) {
      if (event.target.closest('#assistant-image-drop')) return;
      const files = event.dataTransfer && event.dataTransfer.files
        ? Array.from(event.dataTransfer.files) : [];
      if (!files.length) return;
      event.preventDefault();
      if (isAssistantBusy) {
        showImageStatus('当前请求正在处理，请等完成后再更换图片。', true);
        return;
      }
      setAssistantImageFiles(files);
    });
  }
  document.addEventListener('paste', function (event) {
    if (root.dataset.role !== 'student' || panel.hidden) return;
    const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
    const files = items.filter(function (item) { return item.type.indexOf('image/') === 0; })
      .map(function (item) { return item.getAsFile(); }).filter(Boolean);
    if (files.length) {
      event.preventDefault();
      const named = files.map(function (file, index) {
        return new File([file], 'clipboard-' + (index + 1) + '.png',
          {type: file.type || 'image/png'});
      });
      setAssistantImageFiles(named);
    }
  });
  if (generateVariantsBtn) generateVariantsBtn.addEventListener('click', generateVariants);
  resetBtn.addEventListener('click', async function () {
    if (!messages.length || confirm('清空当前对话？')) {
      if (pageMode) {
        const saved = await flushConversationSave();
        if (!saved && messages.length
            && !confirm('当前会话尚未成功同步到历史记录。仍要开始新对话吗？')) return;
      }
      releaseTransientConversationImageUrls();
      messages = [];
      storeConversationIdentity(null, null);
      historyNeedsSave = false;
      historyLastSaveFailed = false;
      historySaveConflict = false;
      assistantTaskCategoryButtons.forEach(function (button) {
        button.classList.remove('is-active');
        button.setAttribute('aria-pressed', 'false');
      });
      selectedWrongQuestions.clear();
      cardSuggestionState = null;
      if (pageMode) {
        if (skillPickerOpen) closeSkillPicker(false);
        selectedSkill = null;
        selectedSkillAlias = '';
        selectedSkillTokenText = '';
        selectedSkillTokenStart = -1;
        selectedSkillValues = {};
        input.value = '';
        clearAssistantImage();
        showImageStatus('', false);
      }
      setQuestionContext(null);
      save();
      renderSkillParameterSlots();
      updateSkillComposerUI(false);
      renderAll();
      if (pageMode) loadConversationHistory();
    }
  });
  if (conversationNewButton) conversationNewButton.addEventListener('click', function () {
    resetBtn.click();
  });
  if (conversationToggleButton && conversationSidebar) {
    conversationToggleButton.addEventListener('click', function () {
      const open = !conversationSidebar.classList.contains('is-open');
      conversationSidebar.classList.toggle('is-open', open);
      conversationToggleButton.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (event) {
      if (!conversationSidebar.classList.contains('is-open')
          || conversationSidebar.contains(event.target)
          || conversationToggleButton.contains(event.target)) return;
      conversationSidebar.classList.remove('is-open');
      conversationToggleButton.setAttribute('aria-expanded', 'false');
    });
  }
  if (assistantTaskCategoryButtons.length) {
    assistantTaskCategoryButtons.forEach(function (button) {
      button.addEventListener('click', function () {
        assistantTaskCategoryButtons.forEach(function (item) {
          const active = item === button;
          item.classList.toggle('is-active', active);
          item.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
        const starter = String(button.dataset.assistantStarter || '').trim();
        if (starter && !String(input.value || '').trim()) {
          input.value = starter;
          fitAssistantInput();
          handleAssistantInput({target: input, isComposing: false});
        } else {
          input.focus();
        }
      });
    });
  }
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (isAssistantBusy && activeGenerationController) {
      activeGenerationController.abort();
      return;
    }
    if (isComposing || e.isComposing) return;
    send();
  });
  input.addEventListener('keydown', function (e) {
    if (e.isComposing || isComposing || e.keyCode === 229) return;
    if (pageMode && skillPickerOpen && handleSkillPickerKeydown(e)) return;
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  input.addEventListener('input', handleAssistantInput);
  input.addEventListener('compositionstart', function () {
    isComposing = true;
    if (skillPickerOpen && skillPickerFromMention) closeSkillPicker(false);
    updateSkillSendState();
  });
  input.addEventListener('compositionend', function (event) {
    isComposing = false;
    handleAssistantInput({isComposing: false, target: event.target});
  });

  if (pageMode) {
    panel.hidden = false;
    renderAll();
    updateSkillComposerUI();
    loadModel();
    loadStudentWorkspace();
    loadStudentSkills();
    loadConversationHistory();
    if (messages.length && !conversationId) scheduleConversationSave(150);
  } else {
    startAttention();
  }
})();
