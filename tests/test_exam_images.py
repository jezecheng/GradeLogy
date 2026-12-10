"""Automatic exam/answer figures: confidence, safe merging, ETA and manual replacement."""
import copy
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

import pypdfium2 as pdfium
from PIL import Image, ImageDraw

import app as a
from utilities import exam_images as images
from utilities.exam_eta import STAGES, remaining_eta, stage_plan
from utilities.pdfium_runtime import PDFIUM_LOCK
from utilities.sessions import session_epoch


def native_pdf(path, pages=1):
    """A real, small embedded figure, not a full-page scan."""
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument.new()
        for _ in range(pages):
            page = doc.new_page(240, 320)
            source = io.BytesIO()
            picture = Image.new("RGB", (120, 90), "white")
            ImageDraw.Draw(picture).rectangle((12, 12, 100, 75), outline="blue", width=3)
            picture.save(source, format="JPEG")
            source.seek(0)
            figure = pdfium.PdfImage.new(doc)
            figure.load_jpeg(source)
            figure.set_matrix(pdfium.PdfMatrix(120, 0, 0, 90, 30, 120))
            page.insert_obj(figure)
            page.gen_content()
        doc.save(str(path))
        doc.close()


QUESTIONS = [{"key": "q0", "no": "1", "source_no": "1", "stem": "如图所示的公共条件", "stem_confidence": 98,
              "needs_image": True, "subquestions": [
                  {"key": "q0.1", "no": "1.1", "source_no": "(1)", "stem": "求第一个量", "stem_confidence": 98},
                  {"key": "q0.2", "no": "1.2", "source_no": "(2)", "stem": "求第二个量", "stem_confidence": 98},
              ]}]


def match_result(path, questions, side="stem", key="q0", confidence=95, status="matched", pages=(1,)):
    question, parent = images.question_index(questions)[key]
    return {"side": side, "source_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            "candidate_count": len(pages), "native_image_count": len(pages), "request_count": 1,
            "input_pages": len(pages), "ignored_formula_count": 0, "rejected_count": 0,
            "warnings": [], "not_needed_keys": [], "matches": [
                {"key": key, "status": status, "confidence": confidence, "kind": "diagram",
                 "candidate_ids": [f"p{page}_f1" for page in pages],
                 "regions": [{"page": page, "box": [.12, .34, .51, .29]} for page in pages],
                 "evidence": "合成图的题号与位置对应", "context_signature": images.context_signature(question, parent, side)}]}


class ExamImageUnitTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-image-unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paper = self.root / "paper.pdf"
        native_pdf(self.paper, 2)
        self.questions = copy.deepcopy(QUESTIONS)

    def apply(self, result, current=None, reference=None, relative_dir="generated"):
        current = self.questions if current is None else current
        return images.apply_image_matches(current, reference or copy.deepcopy(self.questions), result,
                                          str(self.paper), str(self.root / "uploads"), relative_dir, threshold=90)

    def locate(self, reply, side="stem"):
        with mock.patch.object(images.llm, "chat", return_value=(json.dumps(reply), "stop", "")) as chat:
            result, error = images.locate_question_images(str(self.paper), self.questions,
                                                          "https://api.test/v1", "test-key", "test-model", side=side)
        self.assertEqual(error, "")
        return result, chat

    def test_native_candidates_use_real_pdf_geometry_and_explicit_page_labels(self):
        prepared, error = images.prepare_pdf_images(str(self.paper), self.questions)
        self.assertEqual(error, "")
        self.assertEqual((prepared["native_image_count"], len(prepared["candidates"])), (2, 2))
        self.assertEqual(prepared["candidates"][0]["bbox_px"], [60.0, 220.0, 300.0, 400.0])
        result, chat = self.locate({"matches": [], "not_needed_keys": [], "ignored_candidates": []})
        text = "\n".join(part["text"] for part in chat.call_args.args[3] if part["type"] == "text")
        self.assertIn("原 PDF 第 2 页", text)
        self.assertEqual(result["input_pages"], 2)

    def test_high_confidence_attaches_real_jpeg_and_preserves_text(self):
        before = copy.deepcopy(self.questions)
        summary = self.apply(match_result(self.paper, self.questions))
        self.assertEqual(summary["attached"], 1)
        q = self.questions[0]
        self.assertEqual(q["stem"], before[0]["stem"])
        self.assertEqual(q["stem_image_source"], "auto")
        self.assertEqual(q["stem_image_meta"]["confidence"], 95)
        with Image.open(self.root / "uploads" / q["stem_image"]) as image:
            self.assertEqual(image.format, "JPEG")

    def test_below_threshold_does_not_save_or_attach(self):
        summary = self.apply(match_result(self.paper, self.questions, confidence=89))
        self.assertEqual(summary["pending"], 1)
        self.assertNotIn("stem_image", self.questions[0])
        self.assertEqual(self.questions[0]["stem_image_meta"]["status"], "low_confidence")
        self.assertFalse((self.root / "uploads").exists())

    def test_uncertain_does_not_attach_even_when_score_is_high(self):
        summary = self.apply(match_result(self.paper, self.questions, confidence=99, status="uncertain"))
        self.assertEqual(summary["pending"], 1)
        self.assertNotIn("stem_image", self.questions[0])

    def test_manual_picture_is_preserved_including_legacy_without_source_flag(self):
        self.questions[0]["stem_image"] = "teacher-picture.jpg"
        summary = self.apply(match_result(self.paper, self.questions))
        self.assertEqual(summary["manual_preserved"], 1)
        self.assertEqual(self.questions[0]["stem_image"], "teacher-picture.jpg")
        self.assertNotIn("stem_image_source", self.questions[0])

    def test_changed_teacher_text_skips_late_image(self):
        reference = copy.deepcopy(self.questions)
        result = match_result(self.paper, reference, key="q0.1")
        self.questions[0]["subquestions"][0]["stem"] = "老师修改后的条件"
        summary = self.apply(result, reference=reference)
        self.assertEqual(summary["stale_skipped"], 1)
        self.assertNotIn("stem_image", self.questions[0]["subquestions"][0])

    def test_changed_answer_skips_late_answer_image(self):
        """老师修改子题 stem 后，迟到的 answer 图片应因 context_signature 不匹配而跳过。"""
        reference = copy.deepcopy(self.questions)
        result = match_result(self.paper, reference, side="answer", key="q0.1")
        self.questions[0]["subquestions"][0]["stem"] = "老师修改后的子题条件"
        summary = self.apply(result, reference=reference)
        self.assertEqual(summary["stale_skipped"], 1)
        self.assertNotIn("answer_image", self.questions[0]["subquestions"][0])

    def test_changed_pdf_digest_skips_old_regions(self):
        result = match_result(self.paper, self.questions)
        self.paper.write_bytes(self.paper.read_bytes() + b"\n% changed source\n")
        summary = self.apply(result)
        self.assertEqual(summary["stale_skipped"], 1)
        self.assertNotIn("stem_image", self.questions[0])

    def test_missing_pdf_does_not_destroy_question_data(self):
        result = match_result(self.paper, self.questions)
        self.paper.unlink()
        summary = self.apply(result)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(self.questions[0]["stem"], QUESTIONS[0]["stem"])

    def test_shared_crop_cache_reuses_one_file(self):
        self.apply(match_result(self.paper, self.questions))
        self.apply(match_result(self.paper, self.questions, key="q0.1"))
        self.assertEqual(self.questions[0]["stem_image"], self.questions[0]["subquestions"][0]["stem_image"])
        self.assertEqual(len(list((self.root / "uploads").rglob("*.jpg"))), 1)

    def test_corrupt_existing_cache_is_not_overwritten(self):
        self.apply(match_result(self.paper, self.questions))
        path = self.root / "uploads" / self.questions[0]["stem_image"]
        path.write_bytes(b"existing altered file")
        summary = self.apply(match_result(self.paper, self.questions))
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(path.read_bytes(), b"existing altered file")

    def test_multi_page_figures_use_list_and_compatible_primary_field(self):
        self.apply(match_result(self.paper, self.questions, pages=(1, 2)))
        q = self.questions[0]
        self.assertEqual(len(q["stem_images"]), 2)
        self.assertEqual(q["stem_image"], q["stem_images"][0])
        self.assertTrue(all((self.root / "uploads" / path).is_file() for path in q["stem_images"]))

    def test_crop_directory_cannot_escape_storage_root(self):
        summary = self.apply(match_result(self.paper, self.questions), relative_dir="../outside")
        self.assertEqual(summary["failed"], 1)
        self.assertFalse((self.root / "outside").exists())

    def test_formula_and_unknown_ids_are_rejected_despite_high_confidence(self):
        entries = [
            {"key": "q0", "candidate_ids": ["invented"], "kind": "diagram"},
            {"key": "q0.1", "candidate_ids": ["p1_f1"], "kind": "formula"},
            {"key": "q0.2", "candidate_ids": ["p2_f1"], "kind": "diagram"},
        ]
        for entry in entries:
            entry.update(caption_ids=[], status="matched", confidence=99)
        result, _ = self.locate({"matches": entries, "ignored_candidates": [{"id": "p2_f1", "kind": "formula"}]})
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["rejected_count"], 3)
        self.assertEqual(result["ignored_formula_count"], 1)

    def test_answer_cannot_be_bound_to_non_scoring_parent(self):
        result, _ = self.locate({"matches": [{"key": "q0", "candidate_ids": ["p1_f1"], "caption_ids": [],
                                               "kind": "plot", "status": "matched", "confidence": 99}]}, side="answer")
        self.assertEqual(result["matches"], [])

    def test_no_figure_answer_does_not_clear_stem_figure_requirement(self):
        self.questions[0]["subquestions"][0]["needs_image"] = True
        result = match_result(self.paper, self.questions, side="answer", key="q0.1")
        result.update(matches=[], not_needed_keys=["q0.1"])
        self.apply(result)
        q = self.questions[0]["subquestions"][0]
        self.assertTrue(q["needs_image"])
        self.assertEqual(q["answer_image_meta"]["status"], "not_needed")

    def test_malformed_confidence_stays_unknown(self):
        for value in (None, True, "nan", float("inf"), -1, 101):
            self.assertIsNone(images._confidence(value))
        self.assertEqual(images._confidence(.95), 95)
        self.assertEqual(images._confidence(89.9), 89)
        self.assertEqual(images._confidence(.899), 89)


class ExamImageFlowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-image-flow-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = a.create_app({"DATA_DIR": str(self.root), "SECRET_KEY": "image-flow-test", "TESTING": True,
                                 "AUTO_BACKUP": False, "AUTO_MODEL_SYNC": False, "AUTO_GRADE": False})
        a.initialize_app(self.app, start_workers=False)
        self.paper_name = "course_10/exams/exam_20/paper.pdf"
        self.answer_name = "course_10/exams/exam_20/answer.pdf"
        self.paper = self.root / "uploads" / self.paper_name
        self.paper.parent.mkdir(parents=True)
        native_pdf(self.paper)
        native_pdf(self.root / "uploads" / self.answer_name)
        with self.app.app_context():
            db = a.get_db()
            db.execute("INSERT INTO users(id,username,password_hash,display_name,role,active) VALUES(2,'image_teacher','x','配图老师','teacher',1)")
            db.execute("INSERT INTO users(id,username,password_hash,display_name,role,active) VALUES(3,'image_student','x','合成学生','student',1)")
            db.execute("INSERT INTO courses(id,name,teacher_id,workspace_owner_id,subject) VALUES(10,'合成物理工作台',2,2,'物理')")
            db.execute("INSERT INTO course_teachers(course_id,teacher_id) VALUES(10,2)")
            db.execute("INSERT INTO exams(id,course_id,title,exam_pdf,answer_pdf,scope_candidates) VALUES(20,10,'配图测试',?,?,?)",
                       (self.paper_name, self.answer_name, json.dumps(QUESTIONS, ensure_ascii=False)))
            db.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session.update(uid=2, auth_epoch=session_epoch(str(self.root)), _csrf="image-flow-csrf")

    def exam(self):
        return dict(a.get_db().execute("SELECT * FROM exams WHERE id=20").fetchone())

    def run_pipeline(self, locator=None, answer_extractor=None):
        from utilities import exam_parse
        def default_answers(*args, **kwargs):
            return {"q0.1": {"answer": "标准答案一", "answer_confidence": 98},
                    "q0.2": {"answer": "标准答案二", "answer_confidence": 98}}, ""
        def default_locator(path, questions, *args, side="stem", **kwargs):
            result = match_result(path, questions, side, "q0" if side == "stem" else "q0.1")
            if side == "answer":
                result["not_needed_keys"] = ["q0.2"]
            return result, ""
        def skip_analysis(*args, **kwargs):
            tracker = args[7] if len(args) > 7 else kwargs.get("tracker")
            if tracker and any(stage["key"] == "analysis" for stage in tracker.stages):
                tracker.start("analysis")
                tracker.finish("analysis", "skipped", record=False)
            return {"attempted": 0, "done": 0, "waiting": 0, "failed": 0}
        operation = a._start_ai_operation(2, "exam_scope", "deepseek-v4.1-flash-1017", course_id=10, resource_key="exam:20")
        with mock.patch.object(exam_parse, "exam_scope_parse", return_value=(copy.deepcopy(QUESTIONS), "")), \
             mock.patch.object(exam_parse, "exam_answer_extract", side_effect=answer_extractor or default_answers), \
             mock.patch.object(images, "locate_question_images", side_effect=locator or default_locator), \
             mock.patch.object(a, "_exam_analyze_ready", side_effect=skip_analysis):
            a._exam_scope_runner(a.get_db(), operation, 20, "split", self.paper_name, self.answer_name,
                                  ai_endpoint=("https://api.test/v1", "test-key", "deepseek-v4.1-flash-1017"))
        return operation

    def test_deconstruction_stops_for_human_review_before_answer_or_image_ai(self):
        with self.app.app_context():
            from utilities import exam_parse
            answer = mock.Mock(return_value=({}, ""))
            locator = mock.Mock(return_value=(None, "should not be called"))
            with mock.patch.object(exam_parse, "exam_answer_extract", answer), \
                    mock.patch.object(images, "locate_question_images", locator):
                operation = self.run_pipeline(answer_extractor=answer, locator=locator)
            exam = self.exam()
            q = json.loads(exam["scope_candidates"])[0]
            self.assertEqual((exam["parse_status"], exam["workspace_stage"]),
                             ("structure_review", "structure_review"))
            self.assertNotIn("answer", q["subquestions"][0])
            answer.assert_not_called()
            locator.assert_not_called()
            op = dict(a.get_db().execute("SELECT * FROM ai_operations WHERE id=?", (operation["id"],)).fetchone())
            self.assertEqual(op["status"], "success")
            self.assertIn("等待教师确认", op["progress_log"])
            stages = json.loads(op["metadata_json"])["eta_stages"]
            self.assertEqual([stage["key"] for stage in stages], ["scope"])
            self.assertEqual(stages[0]["status"], "done")

    def test_image_provider_is_not_called_before_teacher_confirms_structure(self):
        with self.app.app_context():
            from utilities import exam_parse
            answer = mock.Mock(return_value=({"q0.1": {"answer": "should not exist"}}, ""))
            locator = mock.Mock(return_value=(None, "HTTP 402 synthetic"))
            with mock.patch.object(exam_parse, "exam_answer_extract", answer), \
                    mock.patch.object(images, "locate_question_images", locator):
                self.run_pipeline(locator=locator, answer_extractor=answer)
            exam = self.exam()
            self.assertEqual(exam["parse_status"], "structure_review")
            self.assertNotIn("answer", json.loads(exam["scope_candidates"])[0]["subquestions"][0])
            answer.assert_not_called()
            locator.assert_not_called()

    def test_answer_extraction_cannot_start_before_human_confirmation(self):
        from utilities import exam_parse
        def extractor(*args, **kwargs):
            current = json.loads(self.exam()["scope_candidates"])
            current[0]["subquestions"][0]["answer"] = "老师即时修改"
            a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(current),))
            a.get_db().commit()
            return {"q0.1": {"answer": "迟到的模型答案", "answer_confidence": 99}}, ""
        with self.app.app_context():
            answer = mock.Mock(side_effect=extractor)
            with mock.patch.object(exam_parse, "exam_answer_extract", answer):
                self.run_pipeline(answer_extractor=answer)
            item = json.loads(self.exam()["scope_candidates"])[0]["subquestions"][0]
            self.assertNotIn("answer", item)
            answer.assert_not_called()

    def test_figure_matching_cannot_start_before_human_confirmation(self):
        def locator(path, questions, *args, side="stem", **kwargs):
            result = match_result(path, questions, side, "q0.1")
            if side == "stem":
                current = json.loads(self.exam()["scope_candidates"])
                current[0]["subquestions"][0]["stem_image"] = "teacher-added.jpg"
                a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(current),))
                a.get_db().commit()
            return result, ""
        with self.app.app_context():
            matcher = mock.Mock(side_effect=locator)
            with mock.patch.object(images, "locate_question_images", matcher):
                self.run_pipeline(locator=matcher)
            matcher.assert_not_called()
            self.assertEqual(self.exam()["workspace_stage"], "structure_review")

    def test_optimistic_merge_retries_without_overwriting_concurrent_text(self):
        with self.app.app_context():
            operation = a._start_ai_operation(2, "exam_scope", "test", resource_key="exam:20")
            a.get_db().execute("UPDATE ai_operations SET exam_id=20 WHERE id=?", (operation["id"],))
            a.get_db().commit()
            calls = []
            def updater(current):
                if not calls:
                    edited = copy.deepcopy(current)
                    edited[0]["stem"] = "并发教师修改"
                    a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(edited),))
                    a.get_db().commit()
                calls.append(1)
                current[0]["stem_image_meta"] = {"status": "not_needed"}
                return current, None
            saved, current, _ = a._exam_update_scope(a.get_db(), operation, 20, self.paper_name, self.answer_name, updater)
            self.assertTrue(saved)
            self.assertEqual(len(calls), 2)
            self.assertEqual(current[0]["stem"], "并发教师修改")

    def test_old_pdf_task_cannot_update_new_source(self):
        with self.app.app_context():
            operation = a._start_ai_operation(2, "exam_scope", "test", resource_key="exam:20")
            a.get_db().execute("UPDATE exams SET exam_pdf='new.pdf' WHERE id=20")
            a.get_db().commit()
            saved, _, _ = a._exam_update_scope(a.get_db(), operation, 20, self.paper_name, self.answer_name,
                                               lambda current: ([], None))
            self.assertFalse(saved)
            self.assertEqual(self.exam()["exam_pdf"], "new.pdf")

    def test_manual_replacement_clears_auto_confidence_and_multi_page_set(self):
        with self.app.app_context():
            current = copy.deepcopy(QUESTIONS)
            current[0].update(stem_image="old.jpg", stem_images=["old.jpg", "old-second.jpg"],
                              stem_image_source="auto", stem_image_meta={"status": "attached", "confidence": 96})
            a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(current),))
            a.get_db().commit()
        data = io.BytesIO()
        Image.new("RGB", (40, 40), "white").save(data, format="PNG")
        data.seek(0)
        response = self.client.post("/exam/20/scope/upload-image", headers={"X-CSRF-Token": "image-flow-csrf"},
                                    data={"question_key": "q0", "field": "stem_image", "file": (data, "new.png")})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            current = json.loads(self.exam()["scope_candidates"])[0]
            self.assertEqual(current["stem_image_source"], "manual")
            self.assertEqual(current["stem_image_meta"], {"status": "manual"})
            self.assertNotIn("stem_images", current)

    def test_replacing_shared_stem_image_invalidates_child_confirmation_not_child_image(self):
        with self.app.app_context():
            current = copy.deepcopy(QUESTIONS)
            current[0]["subquestions"][0].update(confirmed=True, inputs_confirmed=True,
                                                   stem_image="independent-child.jpg", stem_image_source="auto")
            a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(current),))
            a.get_db().commit()
        content = io.BytesIO()
        Image.new("RGB", (40, 40), "white").save(content, format="PNG")
        content.seek(0)
        response = self.client.post("/exam/20/scope/upload-image", headers={"X-CSRF-Token": "image-flow-csrf"},
                                    data={"question_key": "q0", "field": "stem_image", "file": (content, "replace.png")})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            child = json.loads(self.exam()["scope_candidates"])[0]["subquestions"][0]
            self.assertFalse(child["confirmed"])
            self.assertFalse(child["inputs_confirmed"])
            self.assertEqual(child["stem_image"], "independent-child.jpg")
            self.assertEqual(child["stem_image_source"], "auto")

    def test_all_registered_multi_page_crops_are_private_teacher_files(self):
        second = self.paper.parent / "second.jpg"
        Image.new("RGB", (40, 40), "white").save(second)
        with self.app.app_context():
            current = copy.deepcopy(QUESTIONS)
            relative = str(second.relative_to(self.root / "uploads"))
            current[0].update(stem_image=relative, stem_images=[relative], stem_image_source="auto")
            a.get_db().execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(current),))
            a.get_db().commit()
        response = self.client.get("/files/" + relative)
        self.assertEqual(response.status_code, 200)
        response.close()
        student = self.app.test_client()
        with student.session_transaction() as session:
            session.update(uid=3, auth_epoch=session_epoch(str(self.root)), _csrf="image-flow-csrf")
        response = student.get("/files/" + relative)
        self.assertEqual(response.status_code, 403)
        response.close()

    def test_status_uses_current_stage_not_queue_age(self):
        with self.app.app_context():
            operation = a._start_ai_operation(2, "exam_scope", "test", resource_key="exam:20")
            stages = stage_plan(5, 0)
            stages[0].update(status="done")
            stages[1].update(status="running", started_at_epoch=time.time() - 5)
            a.get_db().execute("UPDATE exams SET parse_status='running' WHERE id=20")
            a.get_db().execute("UPDATE ai_operations SET exam_id=20,started_at='2000-01-01 00:00:00',metadata_json=? WHERE id=?",
                              (json.dumps({"eta_stages": stages}), operation["id"]))
            a.get_db().commit()
        with mock.patch.object(a, "_estimate_eta", return_value=(30, "high")):
            response = self.client.get("/exam/20/scope/status")
        self.assertTrue(24 <= response.json["eta_seconds"] <= 25)
        self.assertEqual(response.json["current_stage"], "匹配试卷附图")


class ExamImageEtaTest(unittest.TestCase):
    def test_plan_includes_stem_and_answer_image_stages(self):
        keys = [stage["key"] for stage in stage_plan(5, 3)]
        self.assertTrue({"scope", "answers", "stem_images", "answer_images"} <= set(keys))
        self.assertEqual([stage["key"] for stage in stage_plan(5, 0)], ["scope", "stem_images"])

    def test_queued_stage_time_is_not_decremented(self):
        stages = stage_plan(5, 0)
        estimate = remaining_eta(stages, lambda *args: (30, "high"), now=1000)
        self.assertEqual(estimate["eta_seconds"], 60)

    def test_overrun_is_not_a_false_zero_second_countdown(self):
        stages = stage_plan(5, 0)
        stages[0].update(status="done")
        stages[1].update(status="running", started_at_epoch=100)
        estimate = remaining_eta(stages, lambda *args: (20, "high"), now=130)
        self.assertIsNone(estimate["eta_seconds"])
        self.assertTrue(estimate["eta_overdue"])


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 验证非破坏式刷新")
class ExamImageRefreshTest(unittest.TestCase):
    def run_poll(self, pending_save=False, dirty_info=False):
        template = Path(a.__file__).parent / "templates/exam.html"
        text = template.read_text()
        script = re.search(r"// ============ 上传后自动轮询 scope 状态 ============.*?^\}\)\(\);",
                           text, re.S | re.M).group(0)
        runner = r"""
const fs = require('fs'), vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const result = {reloads:0, buttons:0, imageEvents:0};
const plain = () => ({textContent:'', scrollHeight:0, remove(){}});
const info = input.dirty ? {dataset:{dirty:'1'},addEventListener(){}} : null;
const status = {
  dataset:{examStatus:'20',scopeCount:'1'},classList:{add(){},remove(){}},
  querySelector(selector){return selector === '[data-scope-refresh]' ? null : plain();},
  appendChild(){result.buttons++;}
};
const document = {
  querySelector(selector){
    if (selector.startsWith('.exam-parse-status')) return status;
    if (selector === '#exam-edit-dialog form') return info;
    if (selector.includes('data-saving') && input.pending) return {};
    return null;
  },
  createElement(){return {dataset:{},addEventListener(){}};},
  dispatchEvent(event){if(event.type==='exam:image-updates') result.imageEvents++;}
};
vm.runInNewContext(input.script, {
  document, window:{}, location:{reload(){result.reloads++;}},
  CustomEvent:class {constructor(type,opts){this.type=type;this.detail=opts.detail;}},
  fetch:()=>Promise.resolve({ok:true,json:()=>Promise.resolve({parse_status:'done',questions_count:1,elapsed_seconds:10,image_updates:[]})}),
  setTimeout:callback=>callback(), confirm:()=>false
});
setImmediate(()=>process.stdout.write(JSON.stringify(result)));
"""
        completed = subprocess.run([shutil.which("node"), "-e", runner],
                                    input=json.dumps({"script": script, "pending": pending_save, "dirty": dirty_info}),
                                    capture_output=True, text=True, check=True, timeout=10)
        return json.loads(completed.stdout)

    def test_completed_images_do_not_reload_pending_text_save(self):
        result = self.run_poll(pending_save=True)
        self.assertEqual(result, {"reloads": 0, "buttons": 1, "imageEvents": 1})

    def test_completed_images_do_not_discard_unsaved_paper_information(self):
        result = self.run_poll(dirty_info=True)
        self.assertEqual(result["reloads"], 0)
        self.assertEqual(result["buttons"], 1)

    def test_safe_completion_can_refresh(self):
        self.assertEqual(self.run_poll()["reloads"], 1)


if __name__ == "__main__":
    unittest.main()
