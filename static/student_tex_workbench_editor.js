(function () {
  'use strict';

  var root = document.querySelector('.tex-workbench');
  if (!root) return;

  var revision = Number(root.dataset.revision);
  var saveButton = root.querySelector('[data-save]');
  var saveState = root.querySelector('[data-save-state]');
  var tabs = Array.prototype.slice.call(root.querySelectorAll('[data-tab-file]'));
  var fileItems = Array.prototype.slice.call(root.querySelectorAll('[data-file]'));
  var editors = Object.create(null);
  var savedContent = Object.create(null);
  var activeFile = 'exam.tex';
  var saving = false;

  root.querySelectorAll('[data-source-editor]').forEach(function (textarea) {
    var entry = {
      textarea: textarea,
      cm: null,
      getValue: function () { return this.cm ? this.cm.getValue() : textarea.value; },
      setValue: function (text) {
        if (this.cm) this.cm.setValue(text);
        else textarea.value = text;
      }
    };
    editors[textarea.dataset.sourceEditor] = entry;
    savedContent[textarea.dataset.sourceEditor] = textarea.value;
    textarea.addEventListener('input', function () { updateSaveState(); });
    textarea.addEventListener('keydown', function (event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        saveActiveFile();
      }
    });
  });

  function isDirty(file) {
    return editors[file].getValue() !== savedContent[file];
  }

  function updateSaveState(message) {
    var dirty = Object.keys(editors).some(isDirty);
    saveButton.disabled = saving || !isDirty(activeFile);
    root.classList.toggle('has-unsaved-changes', dirty);
    if (message) {
      saveState.textContent = message;
    } else {
      saveState.textContent = dirty ? '有未保存的更改' : '已保存';
    }
  }

  function activateFile(file, moveFocus) {
    if (!editors[file]) return;
    var editor = editors[file];
    if (!editor.cm && window.GradeLogyTexEditor && editor.textarea.parentElement) {
      try {
        editor.cm = window.GradeLogyTexEditor.create(
          editor.textarea.parentElement,
          editor.textarea.value,
          function () { updateSaveState(); }
        );
        editor.cm.view.dom.setAttribute('role', 'textbox');
        editor.cm.view.dom.setAttribute('aria-label', editor.textarea.getAttribute('aria-label'));
        editor.cm.view.dom.setAttribute('aria-multiline', 'true');
        editor.textarea.hidden = true;
        editor.cm.view.dom.addEventListener('keydown', function (event) {
          if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
            event.preventDefault();
            saveActiveFile();
          }
        });
      } catch (_error) {
        editor.cm = null;
      }
    }
    activeFile = file;
    tabs.forEach(function (tab) {
      var selected = tab.dataset.tabFile === file;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      tab.classList.toggle('is-active', selected);
    });
    root.querySelectorAll('[data-editor-panel]').forEach(function (panel) {
      panel.hidden = panel.dataset.editorPanel !== file;
    });
    if (editor.cm && editor.cm.view.requestMeasure) editor.cm.view.requestMeasure();
    fileItems.forEach(function (item) {
      var selected = item.dataset.file === file;
      item.classList.toggle('is-active', selected);
      if (selected) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    });
    if (moveFocus) {
      root.querySelector('[data-tab-file="' + file + '"]').focus();
    }
    updateSaveState();
  }

  tabs.forEach(function (tab, index) {
    tab.addEventListener('click', function () { activateFile(tab.dataset.tabFile, false); });
    tab.addEventListener('keydown', function (event) {
      var nextIndex;
      if (event.key === 'ArrowRight') nextIndex = (index + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') nextIndex = (index + tabs.length - 1) % tabs.length;
      else if (event.key === 'Home') nextIndex = 0;
      else if (event.key === 'End') nextIndex = tabs.length - 1;
      else return;
      event.preventDefault();
      activateFile(tabs[nextIndex].dataset.tabFile, true);
    });
  });

  fileItems.forEach(function (item) {
    item.addEventListener('click', function () { activateFile(item.dataset.file, false); });
  });

  function getSaveUrl(file) {
    var directUrl = file === 'exam.tex' ? root.dataset.examUrl : root.dataset.solutionsUrl;
    var template = root.dataset.saveUrlTemplate || '';
    var url = directUrl || template
      .replace(/\{file\}|<file>|__FILE__/g, encodeURIComponent(file))
      .replace(/\{project_id\}|<project_id>|__PROJECT_ID__/g, encodeURIComponent(root.dataset.projectId));
    if (!url) throw new Error('保存地址不可用');
    var parsed = new URL(url, window.location.href);
    if (parsed.origin !== window.location.origin) throw new Error('仅允许保存到本站地址');
    return parsed.href;
  }

  function saveActiveFile() {
    if (saving || !isDirty(activeFile)) return;
    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    if (!csrfMeta || !csrfMeta.content) {
      updateSaveState('缺少安全令牌，无法保存');
      return;
    }
    var file = activeFile;
    var url;
    try {
      url = getSaveUrl(file);
    } catch (error) {
      updateSaveState(error.message || '保存地址无效');
      return;
    }

    saving = true;
    updateSaveState('正在保存…');
    var submittedContent = editors[file].getValue();
    fetch(url, {
      method: 'PUT',
      credentials: 'same-origin',
      mode: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfMeta.content
      },
      body: JSON.stringify({ content: submittedContent, expected_revision: revision })
    }).then(function (response) {
      if (!response.ok) {
        if (response.status === 409) throw new Error('项目已在其他位置更新。请重新载入后再保存。');
        throw new Error(response.status === 403 ? '保存未获授权，请刷新页面后重试。' : '保存失败，请稍后重试。');
      }
      return response.json();
    }).then(function (result) {
      var updatedProject = result.project || result;
      var nextRevision = updatedProject.revision;
      if (Number.isInteger(Number(nextRevision))) revision = Number(nextRevision);
      root.dataset.revision = String(revision);
      savedContent[file] = submittedContent;
      var dirty = Object.keys(editors).some(isDirty);
      updateSaveState(dirty ? '当前文件已保存；另一个文件仍有未保存更改' : '已保存');
    }).catch(function (error) {
      updateSaveState(error.message || '保存失败，请稍后重试。');
    }).finally(function () {
      saving = false;
      saveButton.disabled = !isDirty(activeFile);
    });
  }

  document.addEventListener('student-latex:navigate-to-line', function (event) {
    var detail = event.detail || {};
    if (detail.projectId !== root.dataset.projectId || !editors[detail.file]) return;
    var lineNumber = Number(detail.line);
    if (!Number.isInteger(lineNumber) || lineNumber < 1) return;
    activateFile(detail.file, false);
    var editor = editors[detail.file];
    if (editor.cm) {
      try {
        var line = editor.cm.view.state.doc.line(lineNumber);
        editor.cm.view.dispatch({ selection: { anchor: line.from } });
        editor.cm.view.focus();
      } catch (_error) { /* The diagnostic may refer to a line no longer present. */ }
    }
  });

  saveButton.addEventListener('click', saveActiveFile);
  activateFile('exam.tex', false);
  updateSaveState();
})();
