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
  const imageDrop = document.getElementById('assistant-image-drop');
  const imageChooseBtn = document.getElementById('assistant-image-choose');
  const imagePreview = document.getElementById('assistant-image-preview');
  const imagePreviewImg = document.getElementById('assistant-image-preview-img');
  const imageName = document.getElementById('assistant-image-name');
  const imageRemoveBtn = document.getElementById('assistant-image-remove');
  const imageCourseWrap = document.getElementById('assistant-image-course-wrap');
  const imageCourseSelect = document.getElementById('assistant-image-course');
  const imageNote = document.getElementById('assistant-image-note');
  const imageStatus = document.getElementById('assistant-image-status');
  function fitAssistantInput() {
    if (!input || root.dataset.role !== 'student') return;
    const maxHeight = 180;
    input.style.height = 'auto';
    const height = Math.min(maxHeight, input.scrollHeight || maxHeight);
    input.style.height = height + 'px';
    input.style.overflowY = input.scrollHeight > maxHeight ? 'auto' : 'hidden';
  }
  const contextKey = key + '.question';
  let questionContext = null;
  let imageFile = null;
  let imageObjectUrl = '';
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
  async function loadStudentWorkspace() {
    if (root.dataset.role !== 'student' || studentWorkspace) return studentWorkspace;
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
          ? Math.max(1, Number(data.max_upload_mb)) : 20
      };
      if (imageCourseSelect) {
        imageCourseSelect.replaceChildren();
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
      if (imageChooseBtn) imageChooseBtn.disabled = !studentWorkspace.courses.length;
      if (imageDrop && !studentWorkspace.courses.length) {
        imageDrop.setAttribute('aria-disabled', 'true');
      }
      if (!studentWorkspace.courses.length && imageStatus) {
        showImageStatus('自主录入图片错题需要先加入至少一门课程。', false);
      }
      return studentWorkspace;
    } catch (error) {
      if (analyzeSubjectBtn) analyzeSubjectBtn.disabled = true;
      if (imageStatus) showImageStatus(error.message || '课程列表暂不可用。', true);
      return null;
    }
  }

  function showImageStatus(message, isError) {
    if (!imageStatus) return;
    imageStatus.textContent = message || '';
    imageStatus.hidden = !message;
    imageStatus.classList.toggle('is-error', !!isError);
  }

  function clearAssistantImage() {
    imageFile = null;
    if (imageObjectUrl) URL.revokeObjectURL(imageObjectUrl);
    imageObjectUrl = '';
    if (imageFileInput) imageFileInput.value = '';
    if (imagePreviewImg) imagePreviewImg.removeAttribute('src');
    if (imagePreview) imagePreview.hidden = true;
    if (imageCourseWrap) imageCourseWrap.hidden = true;
    if (imageNote) imageNote.hidden = true;
    if (imageDrop) imageDrop.hidden = false;
    if (sendBtn) sendBtn.textContent = '发送';
  }

  async function setAssistantImage(file) {
    if (!file || !imageFileInput) return;
    const allowed = ['image/png', 'image/jpeg', 'image/webp'];
    if (!allowed.includes(file.type)) {
      showImageStatus('仅支持 PNG、JPG 或 WEBP 图片；一次请上传一道题。', true);
      return;
    }
    const workspace = studentWorkspace || await loadStudentWorkspace();
    const maxBytes = (workspace && workspace.maxUploadMb ? workspace.maxUploadMb : 20) * 1024 * 1024;
    if (file.size > maxBytes) {
      showImageStatus('图片超过当前上传上限，请压缩后重试。', true);
      return;
    }
    if (!workspace || !workspace.courses.length) {
      showImageStatus('自主录入图片错题需要先加入至少一门课程。', true);
      return;
    }
    if (imageObjectUrl) URL.revokeObjectURL(imageObjectUrl);
    imageFile = file;
    imageObjectUrl = URL.createObjectURL(file);
    if (imagePreviewImg) imagePreviewImg.src = imageObjectUrl;
    if (imageName) imageName.textContent = file.name || '剪贴板图片';
    if (imagePreview) imagePreview.hidden = false;
    if (imageDrop) imageDrop.hidden = true;
    if (imageCourseWrap) imageCourseWrap.hidden = false;
    if (imageNote) imageNote.hidden = false;
    showImageStatus('', false);
    if (sendBtn) sendBtn.textContent = '识别并录入';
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
    my_exam_scores: '查我的成绩',
    my_wrong_questions: '查我的错题与知识点',
    my_similar_questions: '查相似练习与出处',
    search_my_library_questions: '按叙述定位库内题',
    my_library_question: '读取库内原题与解法',
    admin_overview: '查系统概况',
    admin_list_users: '查用户',
    admin_list_courses: '查全部课程',
    admin_ai_usage: '查 AI 用量'
  };

  function save() {
    try {
      sessionStorage.setItem(key, JSON.stringify(messages.slice(-20)));
    } catch (e) { /* 隐私模式忽略 */ }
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

  function renderMarkdown(source) {
    const math = [];
    // 先把数学片段抽成占位符，避免被 Markdown 规则误伤（与原报告渲染逻辑一致）
    let text = String(source == null ? '' : source);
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

  function bubble(role, text, answerModel, generatedBy) {
    const div = document.createElement('div');
    div.className = 'assistant-msg assistant-' + role;
    if (role === 'assistant') {
      const md = document.createElement('div');
      md.className = 'assistant-md';
      md.innerHTML = renderMarkdown(text);
      div.appendChild(md);
      const credit = document.createElement('p');
      credit.className = 'assistant-model-credit';
      const label = document.createElement('span');
      label.className = generatedBy === 'system' ? 'assistant-system-label' : 'assistant-ai-label';
      label.textContent = generatedBy === 'system' ? '系统提示' : 'AI 生成 · 请核对';
      credit.appendChild(label);
      if (generatedBy !== 'system') {
        const model = document.createElement('span');
        model.textContent = '解答模型：' + (answerModel || '历史记录未记录模型');
        credit.appendChild(model);
        credit.title = '接口返回的模型标识；未提供时使用本次配置标识。第三方网关内部路由无法核验。';
      }
      div.appendChild(credit);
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
    body.scrollTop = body.scrollHeight;
    return div;
  }

  function addSystemMessage(text) {
    const content = String(text || '').trim();
    if (!content) return;
    messages.push({role: 'assistant', content: content, generated_by: 'system'});
    save();
    bubble('assistant', content, '', 'system');
  }

  function chips(trace) {
    if (!trace || !trace.length) return;
    const box = document.createElement('div');
    box.className = 'assistant-trace';
    trace.forEach(function (t) {
      const span = document.createElement('span');
      span.textContent = TOOL_LABEL[t.tool] || t.tool;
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

  async function startCardSuggestionCheck() {
    const endpoints = cardSuggestionEndpoints();
    if (root.dataset.role !== 'student' || !endpoints) return;
    if (!window.confirm('将检查这道错题与本人可见系统卡的覆盖情况。系统会在 AI 可用时进行语义查重；此步不会生成或保存卡片。继续吗？')) return;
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
    }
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
    body.innerHTML = '';
    if (!messages.length) {
      const hint = document.createElement('p');
      hint.className = 'assistant-hint';
      hint.textContent = hintText;
      body.appendChild(hint);
      appendVariantOutput();
      appendCardSuggestionOutput();
      return;
    }
    messages.forEach(function (m) { bubble(m.role, m.content, m.answer_model, m.generated_by); });
    appendVariantOutput();
    appendCardSuggestionOutput();
  }

  function pending() {
    const row = document.createElement('div');
    row.className = 'assistant-msg-row';
    row.appendChild(avatar());
    const div = document.createElement('div');
    div.className = 'assistant-msg assistant-assistant assistant-pending';
    div.innerHTML = '<span class="dot"></span><span class="dot"></span><span class="dot"></span>';
    row.appendChild(div);
    body.appendChild(row);
    body.scrollTop = body.scrollHeight;
    return row;
  }

  async function requestAssistantReply() {
    const dot = pending();
    try {
      const selected = selectedQuestionRows();
      const payload = {
        messages: messages.slice(-12),
        question_url: questionContext ? questionContext.url : ''
      };
      if (selected.length) {
        payload.selected_questions = selected.map(function (item) {
          return {source_type: item.source_type, record_id: item.record_id};
        });
      }
      const resp = await fetch('/assistant/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf ? csrf.content : ''
        },
        body: JSON.stringify(payload)
      });
      const data = await resp.json().catch(function () { return {}; });
      dot.remove();
      if (!resp.ok) {
        bubble('error', data.error || ('请求失败（' + resp.status + '）'));
        if (data.selections) renderWrongQuestionSelections(data.selections);
        return;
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
      bubble('assistant', answer, data.answer_model, data.generated_by);
      renderWorkflowActions(data.actions);
      renderWrongQuestionSelections(data.selections);
      save();
    } catch (e) {
      dot.remove();
      bubble('error', '网络异常：' + e.message);
    }
  }

  async function sendTextMessage(text) {
    const content = String(text || '').trim();
    if (!content) return;
    input.value = '';
    fitAssistantInput();
    messages.push({role: 'user', content: content});
    bubble('user', content);
    save();
    sendBtn.disabled = true;
    sendBtn.textContent = '…';
    try {
      await requestAssistantReply();
    } finally {
      sendBtn.disabled = false;
      sendBtn.textContent = imageFile ? '识别并录入' : '发送';
      input.focus();
    }
  }

  async function captureWrongQuestion(description) {
    if (root.dataset.role !== 'student' || !imageFile || sendBtn.disabled) return;
    const workspace = studentWorkspace || await loadStudentWorkspace();
    if (!workspace || !workspace.courses.length) {
      showImageStatus('自主录入图片错题需要先加入至少一门课程。', true);
      return;
    }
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
    const text = String(description || '').trim();
    const savedDescription = text.slice(0, 1000);
    if (!window.confirm('将使用平台 AI 识别这张错题图片，并把记录保存到你自己的错题本。'
        + (savedDescription ? ' 补充描述前 1000 字会作为个人回忆/错因笔记保存。' : '')
        + (text.length > 1000 ? ' 其余描述仅用于本轮对话。' : '')
        + ' 现在继续吗？')) return;
    sendBtn.disabled = true;
    sendBtn.textContent = '识别中…';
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
      const detailUrl = sameOriginPath(question.detail_url, QUESTION_PATH);
      const receipt = (result.message || '错题已加入你的错题本。')
        + (result.warning ? '\n' + result.warning : '')
        + (detailUrl ? '\n[查看这道自主录题](' + detailUrl + ')' : '');
      addSystemMessage(receipt);
      showImageStatus('已成功录入；你可以继续描述这道题的思路或疑问。', false);
      if (text) await sendTextMessage(text);
    } catch (error) {
      dot.remove();
      showImageStatus(error.message || '图片录入失败，请稍后重试。', true);
      bubble('error', error.message || '图片录入失败，请稍后重试。');
    } finally {
      sendBtn.disabled = false;
      sendBtn.textContent = imageFile ? '识别并录入' : '发送';
      input.focus();
    }
  }

  async function send() {
    if (sendBtn.disabled) return;
    const text = input.value.trim();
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
    fab.classList.add('assistant-fab-open');
    fab.setAttribute('aria-expanded', 'true');
    hideCallout();
    stopAttention();
    markSeen();
    renderAll();
    input.focus();
    loadModel();
    loadStudentWorkspace();
  }

  function close() {
    panel.hidden = true;
    fab.classList.remove('assistant-fab-open');
    fab.setAttribute('aria-expanded', 'false');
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
    if (hasSeen()) return;
    fab.classList.add('assistant-fab-attn');
    window.setTimeout(showCallout, 700);
  }

  function stopAttention() {
    fab.classList.remove('assistant-fab-attn');
  }

  document.addEventListener('click', function (event) {
    const trigger = event.target.closest('[data-assistant-question],[data-assistant-prompt]');
    if (!trigger || root.dataset.role !== 'student') return;
    const path = trigger.dataset.assistantQuestion;
    const draft = path
      ? (trigger.dataset.assistantPrompt
        ? trigger.dataset.assistantPrompt + '\n当前题目的站内链接：' + path
        : '我正在复习' + (trigger.dataset.questionLabel || '这道题') + '。题目站内链接：' + path
          + '\n请先读取参考题和我的收录范围，分析相关知识点。我允许你检索3道相似练习，提供真实题目链接、试卷出处和匹配理由。我的错误过程是：（请在发送前补充）。不要将主动收录当作老师判错。')
      : trigger.dataset.assistantPrompt;
    if (input.value.trim() && !window.confirm('替换尚未发送的提问草稿？')) return;
    open();
    selectedWrongQuestions.clear();
    refreshSelectionUi();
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
    if (e.key === 'Escape' && !panel.hidden) { close(); fab.focus(); }
  });

  closeBtn.addEventListener('click', close);
  document.querySelectorAll('[data-open-student-assistant]').forEach(function (button) {
    button.addEventListener('click', function () {
      if (root.dataset.role === 'student') open();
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
  if (imageChooseBtn && imageFileInput) imageChooseBtn.addEventListener('click', async function () {
    const workspace = studentWorkspace || await loadStudentWorkspace();
    if (!workspace || !workspace.courses.length) {
      showImageStatus('自主录入图片错题需要先加入至少一门课程。', true);
      return;
    }
    imageFileInput.click();
  });
  if (imageFileInput) imageFileInput.addEventListener('change', function () {
    setAssistantImage(imageFileInput.files && imageFileInput.files[0]);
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
          const file = event.dataTransfer && event.dataTransfer.files
            ? event.dataTransfer.files[0] : null;
          if (file) setAssistantImage(file);
        }
        imageDrop.classList.remove('is-dragging');
      });
    });
  }
  document.addEventListener('paste', function (event) {
    if (root.dataset.role !== 'student' || panel.hidden) return;
    const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
    const imageItem = items.find(function (item) { return item.type.indexOf('image/') === 0; });
    const file = imageItem && imageItem.getAsFile();
    if (file) {
      event.preventDefault();
      setAssistantImage(new File([file], 'clipboard.png', {type: file.type || 'image/png'}));
    }
  });
  if (generateVariantsBtn) generateVariantsBtn.addEventListener('click', generateVariants);
  resetBtn.addEventListener('click', function () {
    if (!messages.length || confirm('清空当前对话？')) {
      messages = [];
      selectedWrongQuestions.clear();
      cardSuggestionState = null;
      setQuestionContext(null);
      save();
      renderAll();
    }
  });
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    send();
  });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  input.addEventListener('input', fitAssistantInput);

  startAttention();
})();
