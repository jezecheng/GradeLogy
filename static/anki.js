(function () {
  'use strict';
  var form = document.getElementById('anki-confirm');
  if (!form) return;
  var cards = Array.from(form.querySelectorAll('[data-duplicate-status]'));
  var filter = form.querySelector('[data-anki-duplicates-only]');
  filter.addEventListener('change', function () {
    cards.forEach(function (card) { card.hidden = filter.checked && card.dataset.duplicateStatus === 'unique'; });
  });
  form.querySelectorAll('[data-anki-select]').forEach(function (button) {
    button.addEventListener('click', function () {
      cards.filter(function (card) { return !card.hidden; }).forEach(function (card) {
        var selected = card.querySelector('[data-anki-selected]');
        selected.checked = button.dataset.ankiSelect === 'invert' ? !selected.checked : button.dataset.ankiSelect === 'all';
      });
    });
  });
  form.querySelectorAll('[data-anki-action]').forEach(function (button) {
    button.addEventListener('click', function () {
      cards.forEach(function (card) {
        if (!card.hidden && card.querySelector('[data-anki-selected]').checked) {
          card.querySelector('[data-anki-card-action]').value = button.dataset.ankiAction;
        }
      });
    });
  });
  form.addEventListener('submit', function (event) {
    if (event.submitter && event.submitter.formNoValidate) return;
    for (var card of cards) {
      if (card.querySelector('[data-anki-selected]').checked && card.querySelector('[data-anki-card-action]').value === 'overwrite' && !card.querySelector('[data-anki-target]').value) {
        event.preventDefault(); card.hidden = false; filter.checked = false;
        card.querySelector('[data-anki-target]').focus();
        alert('覆盖前请选择已经比对过的现有目标卡片。'); return;
      }
    }
  });
})();
