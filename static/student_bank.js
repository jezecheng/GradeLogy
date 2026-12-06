/* 选择后自动保存；表单保留无 JS 退化入口，失败不伪装成已收录。 */
(function () {
  'use strict';
  document.querySelectorAll('[data-bank-selection]').forEach(function (form) {
    var message = form.querySelector('.sb-save-message');
    var card = form.closest('.sb-question');
    var saved = Array.from(form.querySelectorAll('input[name="part_key"]:checked')).map(function (input) { return input.value; });
    var pending = false;

    function save() {
      if (pending) return;
      var body = new FormData(form);
      var controls = Array.from(form.querySelectorAll('input[type="checkbox"],button'));
      var reviewCard = document.querySelector('[data-review-card="' + card.id + '"]');
      if (reviewCard) controls.push(reviewCard.querySelector('button'));
      pending = true;
      controls.forEach(function (control) { control.disabled = true; });
      form.setAttribute('aria-busy', 'true');
      message.className = 'sb-save-message';
      message.textContent = '正在保存勾选…';
      fetch(form.action, {method: 'POST', body: body, headers: {'Accept': 'application/json'}})
        .then(function (response) {
          if (!(response.headers.get('content-type') || '').includes('application/json')) {
            throw new Error('登录可能已过期，请刷新页面确认；勾选尚未保存。');
          }
          return response.json().then(function (data) {
            if (!response.ok || !data.ok) throw new Error(data.error || '保存失败，请重试。');
            return data;
          });
        })
        .then(function (data) {
          var changed = JSON.stringify(saved) !== JSON.stringify(data.keys);
          saved = data.keys;
          form.querySelector('input[name="revision"]').value = data.revision;
          var whole = form.querySelector('[data-whole-key]');
          var all = data.keys.includes(whole.value);
          form.querySelectorAll('input[name="part_key"]').forEach(function (input) { input.checked = data.keys.includes(input.value); });
          card.querySelectorAll('[data-part-key]').forEach(function (part) {
            var selected = all || data.keys.includes(part.dataset.partKey);
            if (!selected) {
              var parent = part.parentElement.closest('[data-part-key]');
              while (parent && !selected) {
                selected = data.keys.includes(parent.dataset.partKey);
                parent = parent.parentElement.closest('[data-part-key]');
              }
            }
            part.classList.toggle('is-collected', selected);
            part.querySelector(':scope > summary .sb-part-state').textContent = selected ? '已收录' : '未收录 · 可展开';
          });
          var badge = card.querySelector('[data-review-badge]');
          if (!badge && data.keys.length) {
            badge = document.createElement('span');
            badge.setAttribute('data-review-badge', '');
            card.querySelector('.bank-question-actions').appendChild(badge);
          }
          if (badge) {
            badge.hidden = !data.keys.length;
            badge.className = 'sb-status sb-status-' + data.status;
            badge.textContent = data.status === 'reviewed' ? '已复习' : '待复习';
          }
          var reviewArea = document.querySelector('[data-review-card="' + card.id + '"]');
          if (reviewArea) {
            reviewArea.hidden = !data.keys.length;
            reviewArea.querySelector('input[name="revision"]').value = data.revision;
            reviewArea.querySelector('input[name="status"]').value = data.status === 'reviewed' ? 'open' : 'reviewed';
            reviewArea.querySelector('button').textContent = data.status === 'reviewed' ? '重新放入待复习' : '标记已复习';
          }
          // 不继续展示旧勾选范围算出的推荐；点击后按最新记录重新匹配。
          var similar = document.querySelector('.sb-similar[data-refresh-url]');
          if (changed && similar) {
            similar.querySelectorAll('.sb-similar-item,.sb-similar-empty,[data-similar-refresh]').forEach(function (item) { item.remove(); });
            var refresh = document.createElement('a');
            refresh.href = similar.dataset.refreshUrl;
            refresh.className = 'sb-similar-action';
            refresh.setAttribute('data-similar-refresh', '');
            refresh.textContent = '收录范围已更新，重新查看相似题 →';
            similar.querySelector('.sb-similar-head').insertAdjacentElement('afterend', refresh);
          }
          message.className = 'sb-save-message is-saved';
          message.textContent = data.keys.length ? (all ? '已收录整道题，含全部小问' : '已收录 ' + data.keys.length + ' 个小问，母题已自动关联') : data.message;
        })
        .catch(function (error) {
          message.className = 'sb-save-message is-error';
          message.textContent = error.message || '保存失败，勾选尚未保存，请点击「保存勾选」重试。';
        })
        .finally(function () {
          pending = false;
          controls.forEach(function (control) { control.disabled = false; });
          form.removeAttribute('aria-busy');
        });
    }
    form.addEventListener('change', function (event) {
      if (!event.target.matches('input[name="part_key"]')) return;
      // 从整题切换到个别小问时，明确取消“整题”选择。
      if (!event.target.hasAttribute('data-whole-key')) form.querySelector('[data-whole-key]').checked = false;
      save();
    });
    form.addEventListener('submit', function (event) { event.preventDefault(); save(); });
    window.addEventListener('beforeunload', function (event) {
      var desired = Array.from(form.querySelectorAll('input[name="part_key"]:checked')).map(function (input) { return input.value; });
      if (pending || JSON.stringify(desired) !== JSON.stringify(saved)) { event.preventDefault(); event.returnValue = ''; }
    });
  });
  function openFeedback() {
    var feedback = document.getElementById('feedback');
    if (feedback && window.location.hash === '#feedback') { feedback.open = true; feedback.scrollIntoView({block: 'start'}); }
  }
  window.addEventListener('hashchange', openFeedback);
  openFeedback();
})();
