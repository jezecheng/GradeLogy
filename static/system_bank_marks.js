(function () {
  'use strict';
  var form = document.querySelector('[data-bank-mark-form]');
  if (!form) return;
  function boxes() { return Array.from(document.querySelectorAll('[data-bank-mark-value]')); }
  function selected() { return boxes().filter(function (box) { return box.checked; }); }
  var counter = document.querySelector('[data-bank-mark-count]');
  var all = document.querySelector('[data-bank-mark-select-all]');
  function sync() {
    var list = boxes(), count = selected().length;
    if (counter) counter.textContent = count ? '已选 ' + count + ' 项' : '未选择';
    if (all) { all.checked = list.length > 0 && count === list.length; all.indeterminate = count > 0 && count < list.length; }
  }
  document.addEventListener('change', sync);
  if (all) all.addEventListener('change', function () {
    boxes().forEach(function (box) { box.checked = all.checked; });
    sync();
  });
  form.addEventListener('submit', function (event) {
    form.querySelectorAll('[data-bank-mark-selection]').forEach(function (input) { input.remove(); });
    var checked = selected();
    if (!checked.length || checked.length > 100) {
      event.preventDefault();
      alert('请明确勾选 1～100 道母题或小问');
      return;
    }
    checked.forEach(function (box) {
      if (box.form === form) return;
      var input = document.createElement('input');
      input.type = 'hidden'; input.name = 'selected'; input.value = box.dataset.bankMarkValue;
      input.setAttribute('data-bank-mark-selection', '');
      form.appendChild(input);
    });
  });
  sync();
})();
