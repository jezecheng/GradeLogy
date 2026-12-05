(function () {
  'use strict';
  var box = document.getElementById('bank-pipeline');
  if (!box) return;
  var master = box.querySelector('[data-bank-select-all]');
  if (master) master.addEventListener('change', function () {
    box.querySelectorAll('input[name="mother_id"]').forEach(function (input) { input.checked = master.checked; });
  });
  if (box.dataset.active !== '1') return;
  var timer;
  function poll() {
    if (document.hidden) return;
    fetch(box.dataset.statusUrl, {headers: {'Accept': 'application/json'}})
      .then(function (response) {
        if (!response.ok) { clearInterval(timer); return null; }
        return response.json();
      })
      .then(function (data) {
        if (!data) return;
        box.querySelector('[data-bank-status]').textContent = data.label;
        box.querySelector('[data-bank-progress]').textContent = data.operation ? data.operation.progress_log || '' : '';
        if (!data.active) { clearInterval(timer); window.location.reload(); }
      })
      .catch(function () {});
  }
  timer = window.setInterval(poll, 4000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
  poll();
}());
