(function () {
  'use strict';

  var actions = document.querySelectorAll('[data-variant-workbench-action]');
  var library = document.querySelector('[data-variant-practice-library]');
  var basketSummary = document.querySelector('[data-variant-basket-count]');
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var storageKey = 'gradelogy.tex_workbench.variants.' + (library && library.dataset.studentId || '');
  function readBasket() {
    try {
      var saved = JSON.parse(window.sessionStorage.getItem(storageKey) || '[]');
      if (!Array.isArray(saved)) return [];
      return saved.filter(function (id, index) {
        return Number.isSafeInteger(id) && id > 0 && saved.indexOf(id) === index;
      });
    } catch (_error) {
      return [];
    }
  }
  function saveBasket(ids) {
    try {
      window.sessionStorage.setItem(storageKey, JSON.stringify(ids));
      return true;
    } catch (_error) {
      return false;
    }
  }
  var basket = readBasket();
  if (basketSummary) basketSummary.textContent = '当前混合组卷题篮中有 ' + basket.length + ' 道已保存个人变式。选择会保存在此浏览器会话中。';
  if (!actions.length) return;

  actions.forEach(function (action) {
    var button = action.querySelector('[data-variant-workbench]');
    var basketInput = action.querySelector('[data-variant-workbench-basket]');
    var status = action.querySelector('[data-variant-workbench-status]');
    if (!button || !basketInput || !status) return;

    var cardVariantId = Number(action.dataset.variantId);
    basketInput.checked = basket.indexOf(cardVariantId) !== -1;
    basketInput.addEventListener('change', function () {
      var previousSelection = !basketInput.checked;
      basket = readBasket();
      if (basketInput.checked && basket.indexOf(cardVariantId) === -1) basket.push(cardVariantId);
      if (!basketInput.checked) basket = basket.filter(function (id) { return id !== cardVariantId; });
      if (!saveBasket(basket)) {
        basketInput.checked = previousSelection;
        basket = readBasket();
        status.textContent = '浏览器暂不能保存此题篮选择，当前选择未更改。';
        return;
      }
      if (basketSummary) basketSummary.textContent = '当前混合组卷题篮中有 ' + basket.length + ' 道已保存个人变式。选择会保存在此浏览器会话中。';
      status.textContent = basketInput.checked
        ? '已加入混合组卷题篮；当前有 ' + basket.length + ' 道个人变式。'
        : '已从混合组卷题篮移除；当前有 ' + basket.length + ' 道个人变式。';
    });

    button.addEventListener('click', function () {
      if (button.disabled) return;
      var variantId = Number(action.dataset.variantId);
      var title = (action.dataset.title || '个人变式练习').trim();
      if (!Number.isSafeInteger(variantId) || variantId <= 0 || !csrfMeta || !csrfMeta.content) {
        status.textContent = '缺少有效题目编号或安全令牌，请刷新页面后重试。';
        return;
      }

      button.disabled = true;
      action.setAttribute('aria-busy', 'true');
      status.textContent = '正在创建包含此变式单题的私人项目…';

      fetch('/student/tex-workbench/projects', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrfMeta.content
        },
        body: JSON.stringify({
          items: [{ source_type: 'practice_variant', id: variantId }],
          title: title || '个人变式练习',
          include_images: false
        })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          if (!response.ok || !data || data.ok !== true || !data.project ||
              typeof data.project.url !== 'string') {
            throw new Error(data && typeof data.error === 'string'
              ? data.error : '项目创建失败，请稍后重试。');
          }
          var destination = new URL(data.project.url, window.location.href);
          if (destination.origin !== window.location.origin) {
            throw new Error('项目链接无效，请刷新后重试。');
          }
          var link = document.createElement('a');
          link.href = destination.href;
          link.textContent = '打开私人 Workbench 项目';
          status.textContent = '变式单题项目已创建：';
          status.appendChild(document.createTextNode(' '));
          status.appendChild(link);
          action.setAttribute('aria-busy', 'false');
          if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            window.location.assign(destination.href);
          } else {
            window.setTimeout(function () { window.location.assign(destination.href); }, 450);
          }
        });
      }).catch(function (error) {
        action.setAttribute('aria-busy', 'false');
        button.disabled = false;
        status.textContent = error.message || '网络连接失败，请稍后重试。';
      });
    });
  });
})();
