(function () {
  'use strict';

  var launch = document.querySelector('[data-workbench-launch]');
  var section = document.querySelector('.paper-workbench-launch');
  var message = document.querySelector('[data-workbench-message]');
  var form = document.querySelector('form.paper-options');
  if (!launch || !section || !message || !form) return;

  var itemsInput = form.querySelector('input[name="items"]');
  var titleInput = form.querySelector('input[name="title"]');
  var imagesInput = section.querySelector('[data-workbench-images]');
  var csrfInput = form.querySelector('input[name="_csrf"]');
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var variantStorageKey = 'gradelogy.tex_workbench.variants.' + (section.dataset.studentId || '');
  var variantSummary = section.querySelector('[data-workbench-variant-summary]');

  function showMessage(text, isError) {
    message.textContent = text;
    message.classList.toggle('is-error', Boolean(isError));
  }

  function parseSourceReferences(raw) {
    var items = JSON.parse(raw);
    var sources = ['homework', 'bank', 'school', 'manual'];
    if (!Array.isArray(items) || items.length < 1 || items.length > 100) {
      throw new Error('请至少选择一道有效错题后再创建项目。');
    }
    return items.map(function (item) {
      if (!item || sources.indexOf(item.source_type) === -1 ||
          !Number.isSafeInteger(item.id) || item.id <= 0) {
        throw new Error('错题来源信息无效，请返回错题本重新选择。');
      }
      return { source_type: item.source_type, id: item.id };
    });
  }

  function responseError(data) {
    if (data && typeof data.error === 'string' && data.error.trim()) return data.error;
    if (data && typeof data.message === 'string' && data.message.trim()) return data.message;
    return '暂时无法创建项目，请稍后重试。';
  }

  function selectedVariantReferences() {
    var saved = [];
    try {
      var parsed = JSON.parse(window.sessionStorage.getItem(variantStorageKey) || '[]');
      if (Array.isArray(parsed)) saved = parsed;
    } catch (_error) { /* Variant selection is an optional browser-session convenience. */ }
    var references = saved.filter(function (id, index) {
      return Number.isSafeInteger(id) && id > 0 && saved.indexOf(id) === index;
    }).map(function (id) { return { source_type: 'practice_variant', id: id }; });
    if (variantSummary) {
      variantSummary.textContent = references.length
        ? references.length + ' 道已保存个人变式将与本次错题一起组卷，并作为独立单题重新核验。'
        : '当前没有待加入的个人变式；本次只使用错题本中选择的题目。';
    }
    return references;
  }

  selectedVariantReferences();

  launch.addEventListener('click', function () {
    if (launch.disabled) return;
    message.textContent = '';
    message.classList.remove('is-error');

    var title = titleInput ? titleInput.value.trim() : '';
    if (!title || title.length > 120) {
      showMessage('请填写不超过 120 个字符的试卷标题。', true);
      if (titleInput) titleInput.focus();
      return;
    }

    var items;
    try {
      items = parseSourceReferences(itemsInput ? itemsInput.value : '');
      items = items.concat(selectedVariantReferences());
      if (items.length > 100) throw new Error('组卷最多包含 100 个题目来源，请先减少题目。');
    } catch (error) {
      showMessage(error.message || '错题来源信息无效，请重新选择。', true);
      return;
    }

    var csrf = (csrfInput && csrfInput.value) || (csrfMeta && csrfMeta.content) || '';
    launch.disabled = true;
    section.setAttribute('aria-busy', 'true');
    showMessage('正在创建私人 Workbench 项目…', false);

    fetch(section.dataset.endpoint || '/student/tex-workbench/projects', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrf
      },
      body: JSON.stringify({
        items: items,
        title: title,
        include_images: Boolean(imagesInput && imagesInput.checked)
      })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || !data || data.ok !== true) throw new Error(responseError(data));
        var project = data.project;
        if (!project || !project.id || typeof project.title !== 'string' ||
            typeof project.url !== 'string' || !project.url) {
          throw new Error('项目已响应，但返回信息不完整；请刷新后检查项目列表。');
        }
        var projectUrl = new URL(project.url, window.location.href);
        if (projectUrl.origin !== window.location.origin) {
          throw new Error('项目链接无效，请稍后重试。');
        }

        section.setAttribute('aria-busy', 'false');
        showMessage('私人项目“' + project.title + '”已创建，正在打开：', false);
          var openLink = document.createElement('a');
        openLink.href = projectUrl.href;
        openLink.textContent = '立即打开项目';
        message.appendChild(document.createTextNode(' '));
          message.appendChild(openLink);
          try { window.sessionStorage.removeItem(variantStorageKey); } catch (_error) { /* Ignore optional storage. */ }
        window.setTimeout(function () { window.location.assign(projectUrl.href); }, 600);
      });
    }).catch(function (error) {
      section.setAttribute('aria-busy', 'false');
      launch.disabled = false;
      showMessage(error.message || '网络连接失败，请稍后重试。', true);
    });
  });
})();
