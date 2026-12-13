(function () {
  'use strict';

  var library = document.querySelector('[data-variant-practice-library]');
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  if (!library || !csrfMeta || !csrfMeta.content || typeof window.fetch !== 'function') return;

  var labels = {
    new: '待练习',
    learning: '学习中',
    review: '间隔复习',
    mastered: '已掌握 · 维护复习',
    lapsed: '需重新学习'
  };

  library.querySelectorAll('[data-variant-scheduler]').forEach(function (scheduler) {
    var url = scheduler.getAttribute('data-review-url');
    var status = scheduler.querySelector('[data-practice-scheduler-status]');
    var buttons = Array.prototype.slice.call(
      scheduler.querySelectorAll('button[data-practice-rating]'));
    if (!url || !status || !buttons.length) return;

    buttons.forEach(function (button) {
      button.addEventListener('click', function () {
        var rating = button.getAttribute('data-practice-rating');
        buttons.forEach(function (item) { item.disabled = true; });
        status.textContent = '正在保存你的自评安排…';
        window.fetch(url, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            'X-CSRF-Token': csrfMeta.content
          },
          body: JSON.stringify({ rating: rating })
        }).then(function (response) {
          return response.json().then(function (data) {
            if (!response.ok || !data || data.ok !== true || !labels[data.state]) {
              throw new Error(data && data.error ? String(data.error) : '暂时无法保存，请重试。');
            }
            status.textContent = '已保存：' + labels[data.state] + '。正在更新练习队列…';
            window.location.reload();
          });
        }).catch(function (error) {
          status.textContent = (error && error.message ? error.message : '暂时无法保存') +
            '；评分未保存，可以重试。';
          buttons.forEach(function (item) { item.disabled = false; });
        });
      });
    });
  });
}());
