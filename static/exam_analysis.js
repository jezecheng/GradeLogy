/* Post-attachment teaching analysis updates in place; never reload an unsaved score form. */
(function () {
  'use strict';
  var watching = new Set();
  var labels = {done: '✓ 已自动分析', needs_review: '⚠ 建议待复核', failed: '分析失败', waiting: '等待资料完整'};
  function rows() { return Array.from(document.querySelectorAll('tr[data-question-key]')); }
  function updateState(row, status, reason, confidence) {
    var badge = row.querySelector('[data-analysis-state]');
    if (!badge) return;
    badge.dataset.analysisState = status;
    badge.textContent = (labels[status] || '正在分析') + (Number.isFinite(confidence) ? ' · ' + confidence + '%' : '');
    badge.title = reason || '';
    var note = row.querySelector('[data-analysis-reason]');
    if (note) note.textContent = reason || '';
  }
  function render(updates) {
    updates.forEach(function (item) {
      var row = rows().find(function (node) { return node.dataset.questionKey === item.key; });
      if (!row || row.querySelector('textarea, .tag-input')) return;
      updateState(row, item.status, item.reason, item.confidence);
      var button = row.querySelector('.confirm-btn');
      if (button && typeof item.confirmed === 'boolean') {
        button.classList.toggle('confirmed', item.confirmed);
        button.textContent = item.confirmed ? '✓ 已确认' : '待确认';
        var regenerate = row.querySelector('.regen-btn');
        if (regenerate) regenerate.style.display = item.confirmed ? 'none' : '';
      }
      if (item.status === 'done') {
        var difficulty = row.querySelector('.exam-difficulty');
        if (difficulty) {
          difficulty.dataset.difficulty = item.difficulty;
          difficulty.querySelectorAll('.star').forEach(function (star, index) { star.classList.toggle('filled', index < item.difficulty); });
        }
        var reason = row.querySelector('[data-difficulty-reason]');
        if (reason) reason.textContent = item.difficulty_reason || '';
        ['tags', 'method_tags'].forEach(function (field) {
          var tags = row.querySelector('.exam-tags[data-field="' + field + '"]');
          if (!tags || !Array.isArray(item[field])) return;
          tags.querySelectorAll('.tag-editable').forEach(function (tag) { tag.remove(); });
          item[field].forEach(function (text) {
            var tag = document.createElement('span');
            tag.className = 'tag ' + (field === 'method_tags' ? 'tag-method' : 'tag-knowledge') + ' tag-editable';
            tag.dataset.tag = text;
            tag.textContent = text;
            var remove = document.createElement('span');
            remove.className = 'tag-remove'; remove.title = '删除'; remove.textContent = '×';
            tag.appendChild(remove);
            tags.insertBefore(tag, tags.querySelector('.tag-add'));
          });
          document.dispatchEvent(new CustomEvent('exam:tags-updated', {detail: tags}));
        });
        var method = row.querySelector('.exam-method-editable');
        if (method) method.textContent = item.method || '—';
        var solution = row.querySelector('.exam-solution-editable');
        if (!solution && item.solution) {
          var add = row.querySelector('.exam-solution-add');
          if (add) {
            var details = document.createElement('details'); details.className = 'solution-details';
            var summary = document.createElement('summary'); summary.className = 'small muted'; summary.textContent = '📝 解题步骤';
            solution = document.createElement('div'); solution.className = 'question-stem exam-solution-editable';
            solution.dataset.examId = add.dataset.examId; solution.dataset.questionKey = item.key; solution.dataset.field = 'solution';
            solution.style.cursor = 'pointer'; solution.title = '点击编辑';
            details.append(summary, solution); add.replaceWith(details);
          }
        }
        if (solution) {
          solution.textContent = item.solution || '';
          // 触发 KaTeX 重新渲染（base.html 暴露 window.renderKatexIn）
          if (typeof window.renderKatexIn === 'function') {
            window.renderKatexIn(solution);
          }
        }
        var answer = row.querySelector('.exam-answer-editable');
        if (answer && item.answer) {
          answer.textContent = item.answer;
          if (typeof window.renderKatexIn === 'function') {
            window.renderKatexIn(answer);
          }
        }
        var stem = row.querySelector('.exam-stem-editable');
        if (stem && item.stem && row.dataset.hasChildren !== 'true') {
          stem.textContent = item.stem;
          if (typeof window.renderKatexIn === 'function') {
            window.renderKatexIn(stem);
          }
        }
        row.querySelectorAll('.exam-analysis-draft').forEach(function (draft) { draft.remove(); });
      } else if (item.status === 'needs_review' && item.suggestion && item.suggestion.solution) {
        var answer = row.querySelector('.exam-answer-editable');
        if (answer) {
          var draft = answer.parentElement.querySelector('.exam-analysis-draft');
          if (!draft) {
            draft = document.createElement('details'); draft.className = 'exam-analysis-draft';
            var title = document.createElement('summary'); title.className = 'small muted'; title.textContent = 'AI 待复核建议（未覆盖正式内容）';
            var body = document.createElement('div'); body.className = 'question-stem';
            draft.append(title, body); answer.parentElement.appendChild(draft);
          }
          draft.querySelector('.question-stem').textContent = item.suggestion.solution;
        }
      }
    });
    rows().filter(function (row) { return row.dataset.hasChildren === 'true'; }).forEach(function (parent) {
      var children = rows().filter(function (row) { return row.dataset.parentRow === parent.dataset.questionKey; });
      var confirmed = children.length && children.every(function (child) { return child.querySelector('.confirm-btn').classList.contains('confirmed'); });
      var button = parent.querySelector('.confirm-btn');
      if (button) { button.classList.toggle('confirmed', !!confirmed); button.textContent = confirmed ? '✓ 已确认' : '待确认'; }
    });
  }
  document.addEventListener('exam:analysis-updates', function (event) { render(event.detail || []); });
  document.addEventListener('exam:input-edited', function (event) {
    var key = event.detail.key;
    rows().filter(function (row) { return row.dataset.questionKey === key || row.dataset.parentRow === key; }).forEach(function (row) {
      updateState(row, 'waiting', '资料已修改，请核对文字与附图后确认');
      var button = row.querySelector('.confirm-btn');
      if (button) { button.classList.remove('confirmed'); button.textContent = '待确认'; }
    });
  });
  window.gradeLogyWatchExamAnalysis = function (eid) {
    if (watching.has(eid)) return;
    watching.add(eid);
    var note = document.querySelector('[data-analysis-progress]');
    if (!note) {
      note = document.createElement('p'); note.className = 'small muted'; note.dataset.analysisProgress = '1'; note.setAttribute('role', 'status');
      var status = document.querySelector('.exam-parse-status');
      (status || document.querySelector('.exam-scope-table').parentElement).appendChild(note);
    }
    note.textContent = '题目分析已加入后台队列，将结合文字与附图生成讲解。';
    var failures = 0;
    function poll() {
      fetch('/exam/' + eid + '/scope/status', {credentials: 'same-origin'}).then(function (response) {
        if (!response.ok) throw new Error('状态查询失败');
        return response.json();
      }).then(function (data) {
        failures = 0;
        render(data.analysis_updates || []);
        if (data.image_updates) document.dispatchEvent(new CustomEvent('exam:image-updates', {detail: data.image_updates}));
        if (data.parse_status === 'queued' || data.parse_status === 'running') {
          note.textContent = data.current_stage || '正在分析题目，当前成绩编辑不会被清空。';
          setTimeout(poll, 2000);
        } else {
          watching.delete(eid);
          note.textContent = '题目分析已结束，难度、解题步骤和两类标签已更新；待补齐或待复核题目请查看各题提示。';
        }
      }).catch(function () {
        if (++failures < 4) setTimeout(poll, 5000);
        else { watching.delete(eid); note.textContent = '暂时无法查询分析进度，可稍后刷新查看；已保存的数据不受影响。'; }
      });
    }
    poll();
  };
})();
