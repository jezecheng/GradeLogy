"""考试附件预览与截图附加回归；只使用临时数据库和合成 PDF / 图片。"""
import io
import json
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

from PIL import Image, ImageDraw

import app as a
from utilities.sessions import session_epoch


def synthetic_image(fmt="PNG", size=(90, 60)):
    output = io.BytesIO()
    with Image.new("RGB", size, "#dce9ff") as image:
        ImageDraw.Draw(image).rectangle((8, 8, 50, 40), outline="#1456f0", width=2)
        image.save(output, format=fmt)
    return output.getvalue()


def synthetic_pdf(pages=3):
    images = [Image.new("RGB", (240, 320), "white") for _ in range(pages)]
    try:
        for number, image in enumerate(images, 1):
            draw = ImageDraw.Draw(image)
            draw.text((20, 20), f"Synthetic exam page {number}", fill="black")
            draw.rectangle((20, 80, 200, 200), outline="#1456f0", width=3)
        output = io.BytesIO()
        images[0].save(output, format="PDF", save_all=True, append_images=images[1:], resolution=72)
        return output.getvalue()
    finally:
        for image in images:
            image.close()


class ExamWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-exam-workspace-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = a.create_app({
            "DATA_DIR": str(self.root), "SECRET_KEY": "exam-workspace-test-secret", "TESTING": True,
            "AUTO_BACKUP": False, "AUTO_MODEL_SYNC": False, "AUTO_GRADE": False,
            "TEMPORARY_GLOBAL_TEACHER_ACCESS": False,
        })
        a.initialize_app(self.app, start_workers=False)
        self.paper = "course_10/exams/exam_20/paper.pdf"
        self.answer = "course_10/exams/exam_20/answer.pdf"
        self.candidates = [
            {"key": "1", "no": "1", "stem": "合成题干", "needs_image": True,
             "ai_generated": True, "confidence": 90, "answer": "合成答案"},
            {"key": "2", "no": "2", "stem": "公共条件", "subquestions": [
                {"key": "2.1", "no": "1", "stem": "小问一", "answer": "答案一"},
                {"no": "2", "stem": "小问二", "answer": "答案二"},
            ]},
        ]
        for filename in (self.paper, self.answer):
            path = self.root / "uploads" / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(synthetic_pdf())
        with self.app.app_context():
            db = a.get_db()
            db.executemany("INSERT INTO users(id,username,password_hash,display_name,role,active) "
                           "VALUES(?,?,'x',?,?,1)", [
                               (2, "exam_owner", "考试老师", "teacher"),
                               (3, "exam_student", "合成学生", "student"),
                               (4, "exam_member", "共同老师", "teacher"),
                               (5, "exam_outsider", "其他老师", "teacher"),
                           ])
            db.execute("INSERT INTO courses(id,name,teacher_id,workspace_owner_id,subject) VALUES(10,'合成物理工作台',2,2,'物理')")
            db.executemany("INSERT INTO course_teachers(course_id,teacher_id) VALUES(10,?)", [(2,), (4,)])
            db.execute("INSERT INTO enrollments(course_id,student_id) VALUES(10,3)")
            db.execute("INSERT INTO exams(id,course_id,title,exam_pdf,answer_pdf,parse_status,scope_candidates,scope_selected) "
                       "VALUES(20,10,'合成考试',?,?,'done',?,?)",
                       (self.paper, self.answer, json.dumps(self.candidates, ensure_ascii=False),
                        json.dumps(["1", "2.1", "2.2"])))
            db.execute("INSERT INTO exam_scores(exam_id,student_id,score,comment,status) "
                       "VALUES(20,3,'88','保留原评语','recorded')")
            db.commit()
        self.client = self.client_as(2)

    def client_as(self, uid):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["uid"] = uid
            session["auth_epoch"] = session_epoch(str(self.root))
            session["_csrf"] = "exam-workspace-token"
        return client

    def exam(self):
        with self.app.app_context():
            return dict(a.get_db().execute("SELECT * FROM exams WHERE id=20").fetchone())

    def upload_image(self, key="1", field="stem_image", filename="exam-screenshot.png", content=None, client=None):
        return (client or self.client).post(
            "/exam/20/scope/upload-image",
            headers={"X-CSRF-Token": "exam-workspace-token", "Accept": "application/json"},
            data={"question_key": key, "field": field,
                  "file": (io.BytesIO(content if content is not None else synthetic_image()), filename)},
            content_type="multipart/form-data")

    def test_batch_delete_questions_and_mother_subtree(self):
        def delete(keys):
            return self.client.post("/exam/20/scope/delete",
                                    headers={"X-CSRF-Token": "exam-workspace-token"},
                                    json={"question_keys": keys})

        response = delete(["2.1"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["deleted_parts"], 1)
        candidates = json.loads(self.exam()["scope_candidates"])
        self.assertEqual(len(candidates[1]["subquestions"]), 1)
        self.assertEqual(json.loads(self.exam()["scope_selected"]), ["1", "2.2"])
        response = delete(["2"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.get_json()["deleted_mothers"],
                          response.get_json()["deleted_parts"]), (1, 1))
        self.assertEqual([item["key"] for item in json.loads(self.exam()["scope_candidates"])], ["1"])
        self.assertEqual(json.loads(self.exam()["scope_selected"]), ["1"])
        self.assertEqual(delete(["1"]).status_code, 400)
        self.assertEqual(json.loads(self.exam()["scope_candidates"])[0]["key"], "1")

    def test_exam_ai_marks_manual_add_dedupe_and_remove(self):
        def post_marks(**data):
            return self.client.post("/exam/20/ai-marks",
                                    headers={"X-CSRF-Token": "exam-workspace-token"}, data=data)

        self.assertEqual(post_marks(action="add", mark="anthropic|Claude Opus 4.5").status_code, 302)
        post_marks(action="add", mark="anthropic|claude-opus-4-5")
        post_marks(action="add", mark="anthropic|不存在模型")
        marks = json.loads(self.exam()["ai_marks"])
        self.assertEqual([mark["model"] for mark in marks], ["Claude Opus 4.5"])
        self.assertEqual(marks[0]["vendor"], "anthropic")
        html = self.client.get("/exam/20").text
        self.assertIn("Claude Opus 4.5", html)
        self.assertIn("ai-mark-menu", html)
        self.assertIn("claude.svg", html)
        with self.app.test_request_context():
            course_url = a.url_for("course_detail", cid=10)
        self.assertIn("claude.svg", self.client.get(course_url).text)
        post_marks(action="remove", vendor="anthropic", model="Claude Opus 4.5")
        self.assertEqual(json.loads(self.exam()["ai_marks"]), [])

    def test_page_has_preview_links_and_capture_buttons_for_parent_and_subquestions(self):
        class Controls(HTMLParser):
            def __init__(self):
                super().__init__()
                self.sources, self.slots, self.capture_buttons = [], [], []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if "data-exam-preview" in attrs:
                    self.sources.append(attrs)
                if tag == "div" and "exam-image-upload" in attrs.get("class", "").split():
                    self.slots.append((attrs["data-question-key"], attrs["data-field"]))
                if tag == "button" and "data-exam-capture" in attrs:
                    self.capture_buttons.append(attrs)

        response = self.client.get("/exam/20")
        self.assertEqual(response.status_code, 200)
        parser = Controls()
        parser.feed(response.text)
        self.assertEqual([link["data-exam-preview"] for link in parser.sources], ["exam", "answer"])
        self.assertTrue(all(link["aria-controls"] == "exam-preview" for link in parser.sources))
        self.assertEqual(parser.slots, [("1", "stem_image"), ("1", "answer_image"), ("2", "stem_image"),
                                       ("2.1", "stem_image"), ("2.1", "answer_image"),
                                       ("2.2", "stem_image"), ("2.2", "answer_image")])
        self.assertEqual(len(parser.capture_buttons), 7)
        self.assertTrue(all("disabled" not in button for button in parser.capture_buttons))
        self.assertIn("exam_workspace.js", response.text)
        self.assertIn("exam_workspace.css", response.text)
        self.assertIn("PDF 连续页面，可滚动翻页", response.text)

    def test_exam_edit_dialog_listener_runs_after_dialog_markup(self):
        response = self.client.get("/exam/20")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('data-dialog-open="exam-edit-dialog"', html)
        dialog_position = html.index('<dialog id="exam-edit-dialog"')
        listener_position = html.index("var dlg = document.getElementById('exam-edit-dialog')")
        self.assertLess(dialog_position, listener_position)

    def test_capture_buttons_remain_visible_but_disabled_without_pdf(self):
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET exam_pdf='',answer_pdf='' WHERE id=20")
            db.commit()
        response = self.client.get("/exam/20")
        self.assertIn("动态截图", response.text)
        self.assertIn('disabled title="请先上传试卷或答案 PDF"', response.text)

    def test_teacher_and_course_member_can_preview_pdf_metadata_and_all_pages(self):
        for uid in (2, 4):
            client = self.client_as(uid)
            for filename in (self.paper, self.answer):
                with self.subTest(uid=uid, filename=filename):
                    self.assertEqual(client.get("/files/" + filename).status_code, 200)
                    response = client.get("/files/" + filename + "?meta=1")
                    self.assertEqual((response.status_code, response.json), (200, {"pages": 3}))
                    for number in (1, 2, 3):
                        page = client.get("/files/" + filename + f"?page={number}")
                        self.assertEqual((page.status_code, page.mimetype), (200, "image/jpeg"))
                        with Image.open(io.BytesIO(page.data)) as image:
                            self.assertEqual(image.size, (432, 576))
                    self.assertEqual(client.get("/files/" + filename + "?page=4").status_code, 404)

    def test_screenshot_is_saved_to_correct_field_without_changing_scores_or_source_pdf(self):
        before = self.exam()
        image = synthetic_image()
        with mock.patch.object(a, "_ai_task_queue") as queue:
            response = self.upload_image(content=image)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        filename = response.json["filename"]
        self.assertTrue(filename.startswith("course_10/exams/exam_20/stem_image_"))
        self.assertEqual((self.root / "uploads" / filename).read_bytes(), image)
        self.assertEqual(self.client.get(response.json["url"]).data, image)
        after = self.exam()
        candidates = json.loads(after.pop("scope_candidates"))
        original_candidates = json.loads(before.pop("scope_candidates"))
        self.assertEqual(candidates[0].pop("stem_image"), filename)
        self.assertEqual(candidates[0].pop("stem_image_source"), "manual")
        self.assertEqual(candidates[0].pop("stem_image_meta"), {"status": "manual"})
        self.assertFalse(candidates[0].pop("confirmed"))
        self.assertFalse(candidates[0].pop("inputs_confirmed"))
        self.assertEqual(candidates[0].pop("analysis_status"), "waiting")
        self.assertIn("确认", candidates[0].pop("analysis_reason"))
        self.assertEqual(candidates, original_candidates)
        self.assertEqual(after, before)
        with self.app.app_context():
            score = a.get_db().execute("SELECT score,comment,status FROM exam_scores WHERE exam_id=20").fetchone()
        self.assertEqual(tuple(score), ("88", "保留原评语", "recorded"))
        queue.submit.assert_not_called()

    def test_subquestion_without_key_uses_same_fallback_as_capture_button(self):
        response = self.upload_image(key="2.2", field="answer_image")
        self.assertEqual(response.status_code, 200)
        candidates = json.loads(self.exam()["scope_candidates"])
        self.assertEqual(candidates[1]["subquestions"][1]["answer_image"], response.json["filename"])
        self.assertNotIn("answer_image", candidates[1]["subquestions"][0])
        self.assertNotIn("answer_image", candidates[1])

    def test_replacing_image_keeps_old_file_and_only_replaces_requested_field(self):
        first = self.upload_image()
        second = self.upload_image(content=synthetic_image(size=(120, 80)))
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(first.json["filename"], second.json["filename"])
        self.assertTrue((self.root / "uploads" / first.json["filename"]).exists())
        candidates = json.loads(self.exam()["scope_candidates"])
        self.assertEqual(candidates[0]["stem_image"], second.json["filename"])
        self.assertNotIn("answer_image", candidates[0])

    def test_exam_files_and_images_do_not_grant_access_to_students_or_unrelated_teachers(self):
        image = self.upload_image().json
        for uid in (3, 5):
            client = self.client_as(uid)
            for filename in (self.paper, self.answer, image["filename"]):
                for query in ("", "?meta=1", "?page=1"):
                    with self.subTest(uid=uid, filename=filename, query=query):
                        self.assertEqual(client.get("/files/" + filename + query).status_code, 403)
            self.assertEqual(self.upload_image(client=client).status_code, 403)
        self.assertEqual(self.client_as(4).get(image["url"]).status_code, 200)

    def test_orphan_file_in_exam_directory_is_not_authorized(self):
        path = self.root / "uploads/course_10/exams/exam_20/orphan.png"
        path.write_bytes(synthetic_image())
        self.assertEqual(self.client.get("/files/course_10/exams/exam_20/orphan.png").status_code, 403)

    def test_invalid_target_or_field_does_not_leave_an_uploaded_file(self):
        before = self.exam()
        for key, field, status in (("unknown", "stem_image", 404), ("../../outside", "stem_image", 404),
                                   ("1", "exam_pdf", 400)):
            with self.subTest(key=key, field=field):
                self.assertEqual(self.upload_image(key=key, field=field).status_code, status)
                self.assertEqual(self.exam(), before)
                self.assertEqual(list((self.root / "uploads").rglob("*.png")), [])

    def test_question_key_cannot_be_used_as_an_upload_path(self):
        self.candidates[0]["key"] = "../../outside"
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(self.candidates),))
            db.commit()
        response = self.upload_image(key="../../outside")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("..", response.json["filename"])
        self.assertTrue((self.root / "uploads" / response.json["filename"]).is_file())

    def test_invalid_image_content_and_extension_are_rejected_before_writing(self):
        for filename, content in (("fake.png", b"not an image"), ("fake.png", synthetic_image("JPEG")),
                                  ("fake.pdf", synthetic_image())):
            with self.subTest(filename=filename):
                self.assertEqual(self.upload_image(filename=filename, content=content).status_code, 400)
                self.assertEqual(list((self.root / "uploads").rglob("*.png")), [])

    def test_supported_image_formats_and_size_limit(self):
        for ext, fmt in (("png", "PNG"), ("jpg", "JPEG"), ("jpeg", "JPEG"), ("gif", "GIF"), ("webp", "WEBP")):
            with self.subTest(extension=ext):
                response = self.upload_image(filename="合成截图." + ext, content=synthetic_image(fmt))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json["filename"].endswith("." + ext))
        settings = self.app.config["GRADELOGY_SETTINGS"]
        with mock.patch.dict(settings, {"MAX_UPLOAD_MB": 0}):
            response = self.upload_image()
        self.assertEqual(response.status_code, 413)
        self.assertIn("超过", response.text)

    def test_malformed_scope_does_not_write_image_or_block_pdf_access(self):
        for payload in ("not json", "{}", "[null]", '[{"key":"1","subquestions":3}]'):
            with self.subTest(payload=payload), self.app.app_context():
                db = a.get_db()
                db.execute("UPDATE exams SET scope_candidates=? WHERE id=20", (payload,))
                db.commit()
                self.assertEqual(self.upload_image().status_code, 500)
                self.assertEqual(list((self.root / "uploads").rglob("*.png")), [])
                self.assertEqual(self.client.get("/files/" + self.paper + "?meta=1").status_code, 200)

    def test_image_upload_requires_csrf(self):
        response = self.client.post("/exam/20/scope/upload-image", headers={"Accept": "application/json"}, data={
            "question_key": "1", "field": "stem_image", "file": (io.BytesIO(synthetic_image()), "screenshot.png")})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(list((self.root / "uploads").rglob("*.png")), [])


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 检查截图坐标计算")
class ExamCropGeometryTest(unittest.TestCase):
    def calculate(self, payload):
        script = Path(a.__file__).parent / "static/exam_workspace.js"
        runner = """
const fs = require('fs');
const crop = require(process.argv[1]);
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
if (data.pageTops) {
  process.stdout.write(JSON.stringify({page: crop.visiblePageAt(data.pageTops, data.anchor, data.atBottom)}));
} else {
  const rect = data.rect || crop.selectionRect(data.start, data.end);
  process.stdout.write(JSON.stringify({rect, bounds: crop.cropBounds(rect, data.width, data.height)}));
}
"""
        result = subprocess.run([shutil.which("node"), "-e", runner, str(script)], input=json.dumps(payload),
                                capture_output=True, text=True, check=True, timeout=10)
        return json.loads(result.stdout)

    def test_reverse_drag_and_zoom_use_natural_image_coordinates(self):
        for start, end in (({"x": .25, "y": .5}, {"x": .75, "y": .75}),
                           ({"x": .75, "y": .75}, {"x": .25, "y": .5})):
            with self.subTest(start=start):
                result = self.calculate({"start": start, "end": end, "width": 1200, "height": 1800})
                self.assertEqual(result["bounds"], {"x": 300, "y": 900, "width": 600, "height": 450})

    def test_outside_pointer_is_clamped_to_page_boundaries(self):
        result = self.calculate({"start": {"x": -.5, "y": -.1}, "end": {"x": 1.5, "y": 1.1},
                                 "width": 1200, "height": 1800})
        self.assertEqual(result["bounds"], {"x": 0, "y": 0, "width": 1200, "height": 1800})

    def test_zero_area_and_invalid_dimensions_do_not_generate_screenshot(self):
        for rect, width in (({"x": .1, "y": .2, "width": 0, "height": .2}, 1200),
                            ({"x": 0, "y": 0, "width": 1, "height": 1}, 0),
                            ({"x": 2, "y": 2, "width": .2, "height": .2}, 1200)):
            with self.subTest(rect=rect, width=width):
                self.assertIsNone(self.calculate({"rect": rect, "width": width, "height": 1800})["bounds"])

    def test_short_last_page_is_current_when_scrolled_to_bottom(self):
        payload = {"pageTops": [-250, 100, 450], "anchor": 120, "atBottom": False}
        self.assertEqual(self.calculate(payload)["page"], 2)
        payload["atBottom"] = True
        self.assertEqual(self.calculate(payload)["page"], 3)


if __name__ == "__main__":
    unittest.main()
