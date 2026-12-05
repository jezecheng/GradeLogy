/* Pure scorecard helpers. Server-side validation remains authoritative. */
(function (global) {
  'use strict';

  function escapeHtml(value) {
    var replacements = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (character) {
      return replacements[character];
    });
  }

  function buildCommitPayload(parsed, selectedRows, studentChoices, questionChoices) {
    if (!parsed || !Array.isArray(parsed.rows) || !parsed.match || !Array.isArray(parsed.match.items)) {
      return { error: '请先解析小分表' };
    }
    if (!Array.isArray(selectedRows) || !selectedRows.length) {
      return { error: '请至少勾选一位学生' };
    }
    var selected = Array.from(new Set(selectedRows));
    if (selected.some(function (index) { return !Number.isInteger(index) || index < 0 || index >= parsed.rows.length; })) {
      return { error: '导入行号无效，请重新解析' };
    }
    var matchItems = [];
    var choices = studentChoices || {};
    for (var i = 0; i < parsed.match.items.length; i++) {
      var item = parsed.match.items[i];
      if (selected.indexOf(item.row_index) < 0 || item.status !== 'fuzzy') continue;
      var uid = choices[item.row_index];
      if (!(item.fuzzy_candidates || []).some(function (candidate) { return candidate.user_id === uid; })) {
        return { error: '请明确选择模糊匹配的学生，或取消该行' };
      }
      matchItems.push({ row_index: item.row_index, status: 'fuzzy_confirmed', user_id: uid });
    }
    return { payload: {
      filename: parsed.filename,
      rows: parsed.rows,
      include_rows: selected,
      match_items: matchItems,
      // Empty strings explicitly mean skip; never drop them during serialization.
      question_mapping_overrides: Object.assign({}, questionChoices || {})
    } };
  }

  global.GradeLogyScorecard = { escapeHtml: escapeHtml, buildCommitPayload: buildCommitPayload };
})(window);
