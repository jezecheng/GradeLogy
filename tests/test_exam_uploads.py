"""考试 PDF 上传回归；使用临时数据库，不启动后台 AI 任务。"""
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

import app as a
from utilities.sessions import session_epoch


PDF = b"%PDF-1.4\nsynthetic exam upload test\n%%EOF\n"


class ExamUploadTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-exam-upload-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = a.create_app({
            "DATA_DIR": str(self.root),
            "SECRET_KEY": "exam-upload-test-secret",
            "TESTING": True,
            "AUTO_BACKUP": False,
            "AUTO_MODEL_SYNC": False,
            "AUTO_GRADE": False,
        })
        a.initialize_app(self.app, start_workers=False)
        with self.app.app_context():
            db = a.get_db()
            db.execute("INSERT INTO users(id,username,password_hash,display_name,role,active) "
                       "VALUES(2,'upload_teacher','x','上传老师','teacher',1)")
            db.execute("INSERT INTO courses(id,name,teacher_id,workspace_owner_id,subject) VALUES(10,'物理工作台',2,2,'物理')")
            db.execute("INSERT INTO course_teachers(course_id,teacher_id) VALUES(10,2)")
            db.execute("INSERT INTO exams(id,course_id,title) VALUES(20,10,'阶段考试')")
            db.execute("INSERT INTO lectures(id,course_id,title,answer_pdf) "
                       "VALUES(30,10,'独立作业','lecture-answer.pdf')")
            # 大多数测试需要 AI Key 才能触发后台任务
            db.executemany("INSERT INTO system_ai_settings(key,value,updated_by) VALUES(?,?,1)",
                           [('ai_api_url', 'https://api.test/v1'), ('ai_api_key', 'test-key'), ('ai_model', 'gpt-test')])
            db.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["uid"] = 2
            session["auth_epoch"] = session_epoch(str(self.root))
            session["_csrf"] = "exam-upload-token"

    def exam(self):
        with self.app.app_context():
            return dict(a.get_db().execute("SELECT * FROM exams WHERE id=20").fetchone())

    def upload(self, mode="split", **files):
        with mock.patch.object(a, "_ai_task_queue") as queue:
            queue.submit = mock.MagicMock(return_value=({"id": 1}, None))
            response = self.client.post(
                "/exam/20/upload",
                data={"_csrf": "exam-upload-token", "mode": mode, **files},
                content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        return response, queue

    def existing_files(self):
        paths = {}
        for field in ("exam_pdf", "answer_pdf"):
            paths[field] = f"course_10/exams/exam_20/old-{field}.pdf"
            path = self.root / "uploads" / paths[field]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(PDF)
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET exam_pdf=?,answer_pdf=? WHERE id=20",
                       (paths["exam_pdf"], paths["answer_pdf"]))
            db.commit()
        return paths

    def test_split_upload_accepts_chinese_paper_without_optional_answer(self):
        response, queue = self.upload(exam_pdf=(io.BytesIO(PDF), "试卷.pdf"),
                                       answer_pdf=(io.BytesIO(), ""))
        self.assertIn("文件已上传", response.text)
        exam = self.exam()
        self.assertTrue(exam["exam_pdf"].startswith("course_10/exams/exam_20/"))
        self.assertTrue(exam["exam_pdf"].endswith(".pdf"))
        self.assertEqual((exam["answer_pdf"], exam["parse_status"]), ("", "queued"))
        self.assertEqual((self.root / "uploads" / exam["exam_pdf"]).read_bytes(), PDF)
        queue.submit.assert_called_once()
        call_kwargs = queue.submit.call_args.kwargs
        self.assertEqual(call_kwargs["dedup_key"], "exam_scope|20")
        with self.app.app_context():
            lecture = a.get_db().execute("SELECT answer_pdf FROM lectures WHERE id=30").fetchone()
        self.assertEqual(lecture["answer_pdf"], "lecture-answer.pdf")

    def test_split_upload_accepts_chinese_answer_filename(self):
        response, queue = self.upload(exam_pdf=(io.BytesIO(PDF), "exam.pdf"),
                                       answer_pdf=(io.BytesIO(PDF), "答案.PDF"))
        self.assertIn("文件已上传", response.text)
        exam = self.exam()
        for field in ("exam_pdf", "answer_pdf"):
            self.assertTrue(exam[field].endswith(".pdf"))
            self.assertEqual((self.root / "uploads" / exam[field]).read_bytes(), PDF)
        queue.submit.assert_called_once()

    def test_combined_upload_accepts_chinese_pdf(self):
        response, queue = self.upload("combined", combined_pdf=(io.BytesIO(PDF), "试卷与答案.pdf"))
        self.assertIn("文件已上传", response.text)
        exam = self.exam()
        self.assertEqual(exam["answer_pdf"], "")
        self.assertEqual((self.root / "uploads" / exam["exam_pdf"]).read_bytes(), PDF)
        queue.submit.assert_called_once()
        self.assertEqual(queue.submit.call_args.kwargs["dedup_key"], "exam_scope|20")

    def test_combined_mode_ignores_hidden_split_files_and_old_answer(self):
        old = self.existing_files()
        combined = PDF + b"combined paper"
        response, queue = self.upload(
            "combined", combined_pdf=(io.BytesIO(combined), "combined.pdf"),
            exam_pdf=(io.BytesIO(PDF), "hidden.pdf"),
            answer_pdf=(io.BytesIO(b"not a PDF"), "hidden.txt"))
        self.assertIn("文件已上传", response.text)
        exam = self.exam()
        self.assertEqual(exam["answer_pdf"], "")
        self.assertEqual((self.root / "uploads" / exam["exam_pdf"]).read_bytes(), combined)
        self.assertEqual((self.root / "uploads" / old["answer_pdf"]).read_bytes(), PDF)
        queue.submit.assert_called_once()

    def test_split_mode_does_not_fall_back_to_hidden_combined_file(self):
        before = self.exam()
        response, queue = self.upload(combined_pdf=(io.BytesIO(PDF), "combined.pdf"))
        self.assertIn("请先选择试卷 PDF", response.text)
        self.assertEqual(self.exam(), before)
        queue.submit.assert_not_called()

    def test_new_exam_requires_a_paper_before_queuing(self):
        before = self.exam()
        for mode in ("split", "combined"):
            with self.subTest(mode=mode):
                response, queue = self.upload(mode)
                self.assertIn("上传失败", response.text)
                self.assertEqual(self.exam(), before)
                queue.submit.assert_not_called()

    def test_answer_only_update_preserves_existing_paper(self):
        old = self.existing_files()
        response, queue = self.upload(answer_pdf=(io.BytesIO(PDF), "答案.pdf"))
        self.assertIn("文件已上传", response.text)
        exam = self.exam()
        self.assertEqual(exam["exam_pdf"], old["exam_pdf"])
        self.assertNotEqual(exam["answer_pdf"], old["answer_pdf"])
        self.assertEqual((self.root / "uploads" / exam["answer_pdf"]).read_bytes(), PDF)
        queue.submit.assert_called_once()

    def test_invalid_answer_does_not_write_paper_or_change_exam(self):
        before = self.exam()
        response, queue = self.upload(exam_pdf=(io.BytesIO(PDF), "exam.pdf"),
                                       answer_pdf=(io.BytesIO(b"not a PDF"), "answer.pdf"))
        self.assertIn("文件内容与扩展名不符", response.text)
        self.assertEqual(self.exam(), before)
        self.assertEqual(list((self.root / "uploads").rglob("*.pdf")), [])
        queue.submit.assert_not_called()

    def test_invalid_mode_does_not_upload_or_queue(self):
        before = self.exam()
        response, queue = self.upload("invalid", exam_pdf=(io.BytesIO(PDF), "exam.pdf"))
        self.assertIn("请选择分开上传", response.text)
        self.assertEqual(self.exam(), before)
        queue.submit.assert_not_called()

    def upload_form_states(self):
        class Inputs(HTMLParser):
            def __init__(self):
                super().__init__()
                self.inputs = {}

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "input" and attrs.get("type") == "file" and "name" in attrs:
                    self.inputs[attrs["name"]] = attrs

        html = self.client.get("/exam/20").text
        parser = Inputs()
        parser.feed(html)
        # 只提取模式切换脚本（避免执行上传进度脚本）
        script_match = re.search(
            r"// ============ 上传模式 tab 切换 ============.*?^\}\)\(\);",
            html, re.S | re.M)
        script = script_match.group(0) if script_match else ""
        runner = r"""
const fs = require('fs');
const vm = require('vm');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
const inputs = Object.fromEntries(Object.entries(payload.inputs).map(([name, attrs]) => [name, {
  name, required: 'required' in attrs, disabled: 'disabled' in attrs,
  dataset: {required: attrs['data-required']}
}]));
const tabs = ['split', 'combined'].map(mode => ({
  dataset: {mode}, classList: {toggle() {}}, listeners: {},
  radio: {value: mode, checked: mode === 'split'},
  querySelector() { return this.radio; },
  addEventListener(event, callback) { this.listeners[event] = callback; }
}));
const fields = ['split', 'combined'].map(mode => ({
  dataset: {modeFields: mode}, classList: {toggle() {}},
  querySelectorAll() {
    return mode === 'split' ? [inputs.exam_pdf, inputs.answer_pdf] : [inputs.combined_pdf];
  }
}));
const document = {
  querySelectorAll(selector) {
    if (selector === '.upload-mode-tab') return tabs;
    if (selector === '.upload-fields') return fields;
    return [];
  },
  querySelector(selector) {
    if (selector === '.upload-mode-tab input:checked') return tabs.find(tab => tab.radio.checked).radio;
    return null;
  }
};
vm.runInNewContext(payload.script, {document});
function state() {
  const targetFields = ['exam_pdf', 'answer_pdf', 'combined_pdf'];
  return Object.fromEntries(Object.entries(inputs)
    .filter(([name]) => targetFields.includes(name))
    .map(([name, input]) =>
      [name, {required: input.required, disabled: input.disabled}]));
}
const result = {split: state()};
tabs[1].listeners.click();
result.combined = state();
tabs[0].listeners.click();
result.splitAgain = state();
process.stdout.write(JSON.stringify(result));
"""
        result = subprocess.run([shutil.which("node"), "-e", runner],
                                input=json.dumps({"script": script, "inputs": parser.inputs}),
                                capture_output=True, text=True, check=True, timeout=10)
        return json.loads(result.stdout)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查上传模式脚本")
    def test_mode_switch_keeps_answer_optional_and_disables_hidden_files(self):
        states = self.upload_form_states()
        split = {
            "exam_pdf": {"required": True, "disabled": False},
            "answer_pdf": {"required": False, "disabled": False},
            "combined_pdf": {"required": False, "disabled": True},
        }
        combined = {
            "exam_pdf": {"required": False, "disabled": True},
            "answer_pdf": {"required": False, "disabled": True},
            "combined_pdf": {"required": True, "disabled": False},
        }
        self.assertEqual(states["split"], split)
        self.assertEqual(states["combined"], combined)
        self.assertEqual(states["splitAgain"], split)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查上传模式脚本")
    def test_existing_paper_allows_answer_only_upload_in_form(self):
        self.existing_files()
        states = self.upload_form_states()
        self.assertFalse(states["split"]["exam_pdf"]["required"])
        self.assertFalse(states["split"]["answer_pdf"]["required"])
        self.assertFalse(states["combined"]["combined_pdf"]["required"])

    def test_upload_without_ai_key_fails_before_saving_file(self):
        """没有配置 AI Key 时，上传前就报错，不保存文件也不启动后台任务。"""
        # 先删除 setUp 中创建的 AI Key
        with self.app.app_context():
            db = a.get_db()
            db.execute("DELETE FROM system_ai_settings")
            db.commit()
        before = self.exam()
        response = self.client.post(
            "/exam/20/upload",
            data={"_csrf": "exam-upload-token", "mode": "split",
                  "exam_pdf": (io.BytesIO(PDF), "exam.pdf")},
            content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("未配置 AI API Key", response.text)
        self.assertEqual(self.exam(), before)
        self.assertEqual(list((self.root / "uploads").rglob("*.pdf")), [])

    def test_upload_with_ai_key_queues_background_task(self):
        """配置了 AI Key 后，上传成功并加入任务队列。"""
        # setUp 中已经插入了 AI Key，直接测试上传
        with mock.patch.object(a, "_ai_task_queue") as queue:
            queue.submit = mock.MagicMock(return_value=({"id": 1}, None))
            response = self.client.post(
                "/exam/20/upload",
                data={"_csrf": "exam-upload-token", "mode": "split",
                      "exam_pdf": (io.BytesIO(PDF), "exam.pdf")},
                content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("文件已上传", response.text)
        queue.submit.assert_called_once()
        call_kwargs = queue.submit.call_args.kwargs
        self.assertEqual(call_kwargs["dedup_key"], "exam_scope|20")

    def upload_layout(self):
        class Layout(HTMLParser):
            def __init__(self):
                super().__init__()
                self.panel, self.form, self.files = {}, {}, {}
                self.links_inside, self.status_inside, self.warnings_inside = [], [], []
                self.panel_depth = 0

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "details":
                    if attrs.get("id") == "exam-upload-panel":
                        self.panel = attrs
                        self.panel_depth = 1
                    elif self.panel_depth:
                        self.panel_depth += 1
                if tag == "form" and attrs.get("id") == "exam-upload-form":
                    self.form = attrs
                if tag == "input" and attrs.get("type") == "file" and attrs.get("name"):
                    self.files[attrs["name"]] = attrs
                if "data-exam-preview" in attrs:
                    self.links_inside.append(bool(self.panel_depth))
                classes = attrs.get("class", "").split()
                if "exam-parse-status" in classes:
                    self.status_inside.append(bool(self.panel_depth))
                if "exam-reupload-warning" in classes:
                    self.warnings_inside.append(bool(self.panel_depth))

            def handle_endtag(self, tag):
                if tag == "details" and self.panel_depth:
                    self.panel_depth -= 1

        parser = Layout()
        parser.html = self.client.get("/exam/20").text
        parser.feed(parser.html)
        return parser

    def test_missing_paper_keeps_upload_panel_open(self):
        layout = self.upload_layout()
        self.assertIn("open", layout.panel)
        self.assertEqual(layout.form["data-existing-materials"], "0")
        self.assertEqual(layout.warnings_inside, [])

    def test_existing_paper_collapses_upload_without_hiding_preview_or_parse_status(self):
        self.existing_files()
        for status in ("", "queued", "running", "done", "failed"):
            with self.subTest(status=status):
                with self.app.app_context():
                    db = a.get_db()
                    db.execute("UPDATE exams SET parse_status=? WHERE id=20", (status,))
                    db.commit()
                layout = self.upload_layout()
                self.assertNotIn("open", layout.panel)
                self.assertNotIn("data-fold", layout.panel)  # 不被上一次展开的存储状态覆盖。
                self.assertEqual(layout.links_inside, [False, False])
                self.assertEqual(layout.status_inside, [False] if status else [])
                self.assertEqual(layout.warnings_inside, [True])
                self.assertEqual(layout.form["data-existing-materials"], "1")
                self.assertIn("<strong>重新上传</strong>", layout.html)

    def test_paper_only_is_sufficient_to_collapse_upload(self):
        self.existing_files()
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET answer_pdf='' WHERE id=20")
            db.commit()
        layout = self.upload_layout()
        self.assertNotIn("open", layout.panel)
        self.assertEqual(layout.links_inside, [False])
        self.assertNotIn("data-required", layout.files["answer_pdf"])

    def test_answer_only_does_not_hide_required_paper_upload(self):
        self.existing_files()
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET exam_pdf='' WHERE id=20")
            db.commit()
        layout = self.upload_layout()
        self.assertIn("open", layout.panel)
        self.assertIn("data-required", layout.files["exam_pdf"])
        self.assertEqual(layout.warnings_inside, [True])

    def upload_progress_state(self, *, mode="split", confirm_result=False, counts=None, failure="", repeat=False):
        layout = self.upload_layout()
        match = re.search(r"// ============ 上传进度动画 ============.*?^\}\)\(\);", layout.html, re.S | re.M)
        self.assertIsNotNone(match)
        label = re.search(r'<button[^>]+id="exam-upload-btn">([^<]+)</button>', layout.html).group(1)
        runner = r"""
const fs = require('fs'), vm = require('vm');
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
const result = { confirmations: [], requests: 0, sent: 0, formData: 0, prevented: 0, progressHidden: true };
const form = {action: '/exam/20/upload', dataset: {existingMaterials: data.form['data-existing-materials']},
  addEventListener(event, callback) {this[event] = callback;}};
const button = {disabled: false, textContent: data.label};
const bar = {style: {}}, text = {textContent: ''};
const progress = {classList: {remove() {result.progressHidden = false;}},
  querySelector(selector) {return selector === '.upload-progress-fill' ? bar : text;}};
const inputs = Object.fromEntries(Object.entries(data.files).map(([name, attrs]) => [name, {
  dataset: {required: attrs['data-required']},
  disabled: data.mode === 'combined' ? name !== 'combined_pdf' : name === 'combined_pdf',
  files: Array.from({length: (data.counts || {})[name] || 0}, () => ({}))
}]));
const document = {
  getElementById(id) {return {'exam-upload-form': form, 'exam-upload-btn': button, 'upload-progress': progress}[id];},
  querySelector(selector) {
    if (selector === 'input[name="mode"]:checked') return {value: data.mode};
    if (selector === 'input[name="_csrf"]') return {value: 'exam-upload-token'};
    const match = /input\[name="([^"]+)"\]/.exec(selector);
    return match ? inputs[match[1]] : null;
  }
};
let xhr;
class XMLHttpRequest {
  constructor() {result.requests++; xhr = this; this.listeners = {}; this.upload = {addEventListener() {}};}
  addEventListener(event, callback) {this.listeners[event] = callback;}
  open() {}
  setRequestHeader() {}
  send() {result.sent++;}
}
class FormData {constructor() {result.formData++;}}
vm.runInNewContext(data.script, {document, XMLHttpRequest, FormData,
  confirm(message) {result.confirmations.push(message); return data.confirm_result;},
  setTimeout() {}, window: {location: {reload() {}}}});
const event = {preventDefault() {result.prevented++;}};
form.submit(event);
if (data.repeat) form.submit(event);
if (xhr && data.failure === 'network') xhr.listeners.error();
if (xhr && data.failure === 'http') {xhr.status = 500; xhr.listeners.load();}
result.disabled = button.disabled;
result.label = button.textContent;
result.progressText = text.textContent;
process.stdout.write(JSON.stringify(result));
"""
        result = subprocess.run([shutil.which("node"), "-e", runner],
                                input=json.dumps({"script": match.group(0), "form": layout.form,
                                                  "files": layout.files, "label": label, "mode": mode,
                                                  "confirm_result": confirm_result, "counts": counts,
                                                  "failure": failure, "repeat": repeat}),
                                capture_output=True, text=True, check=True, timeout=10)
        return json.loads(result.stdout)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查重新上传确认")
    def test_cancelled_reupload_does_not_send_request_or_change_busy_state(self):
        self.existing_files()
        before = self.exam()
        state = self.upload_progress_state(counts={"exam_pdf": 1})
        self.assertEqual((state["requests"], state["sent"], state["formData"]), (0, 0, 0))
        self.assertFalse(state["disabled"])
        self.assertTrue(state["progressHidden"])
        self.assertEqual(state["label"], "重新上传并识别题目")
        self.assertIn("覆盖", state["confirmations"][0])
        self.assertIn("重置", state["confirmations"][0])
        self.assertIn("未保存的成绩请先保存", state["confirmations"][0])
        self.assertEqual(self.exam(), before)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查重新上传确认")
    def test_confirmed_reupload_starts_only_one_request(self):
        self.existing_files()
        state = self.upload_progress_state(counts={"answer_pdf": 1}, confirm_result=True, repeat=True)
        self.assertEqual((state["requests"], state["sent"], len(state["confirmations"])), (1, 1, 1))
        self.assertTrue(state["disabled"])
        self.assertFalse(state["progressHidden"])

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查重新上传确认")
    def test_first_upload_does_not_ask_overwrite_confirmation(self):
        state = self.upload_progress_state(counts={"exam_pdf": 1})
        self.assertEqual(state["confirmations"], [])
        self.assertEqual(state["sent"], 1)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查重新识别确认")
    def test_reidentify_without_new_files_warns_before_sending(self):
        self.existing_files()
        state = self.upload_progress_state()
        self.assertTrue(state["confirmations"][0].startswith("未选择新文件"))
        self.assertIn("附加图片关联将被重置", state["confirmations"][0])
        self.assertEqual(state["sent"], 0)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查一体上传确认")
    def test_combined_confirmation_ignores_files_from_hidden_mode(self):
        self.existing_files()
        state = self.upload_progress_state(mode="combined", counts={"exam_pdf": 1, "answer_pdf": 1})
        self.assertTrue(state["confirmations"][0].startswith("未选择新文件"))
        self.assertIn("取消单独答案附件的关联", state["confirmations"][0])
        self.assertEqual(state["sent"], 0)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查上传失败恢复")
    def test_failed_reupload_restores_original_submit_label(self):
        self.existing_files()
        for failure in ("network", "http"):
            with self.subTest(failure=failure):
                state = self.upload_progress_state(counts={"exam_pdf": 1}, confirm_result=True, failure=failure)
                self.assertEqual(state["label"], "重新上传并识别题目")
                self.assertFalse(state["disabled"])
                self.assertIn("上传失败", state["progressText"])


if __name__ == "__main__":
    unittest.main()
