"""Post-attachment exam analysis: confidence gates, full images and safe writes."""
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

from PIL import Image

import app as a
import db as db_module
from utilities import exam_analysis as analysis, exam_images, exam_parse
from utilities.sessions import session_epoch


def result():
    return {"difficulty": 4, "difficulty_reason": "需要电路等效与多步推导", "solution": "1. 识别电路。\n2. 等效变换。\n3. 计算并检查单位。",
            "tags": ["欧姆定律"], "method": "通过等效变换建立电路模型", "method_tags": ["等效变换", "守恒建模"],
            "confidence": 96, "answer_consistent": True, "issues": []}


def ready_question():
    return {"key": "q0", "no": "1", "stem": "求电流", "answer": "2A", "stem_confidence": 96,
            "answer_confidence": 97, "needs_image": False, "answer_needs_image": False,
            "stem_image_meta": {"status": "not_needed"}, "answer_image_meta": {"status": "not_needed"}}


class ExamAnalysisTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-exam-analysis-unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, color in (("stem.png", "blue"), ("answer.png", "green"), ("shared.png", "red")):
            with Image.new("RGB", (60, 60), color) as image:
                image.save(self.root / name)
        self.question = ready_question()

    def test_invalid_confidence_is_unknown_and_not_a_default_high_score(self):
        for value in (None, True, "unknown", -1, 101, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertIsNone(analysis.confidence(value))
        self.assertEqual(analysis.confidence("95"), 95)
        self.assertEqual(analysis.confidence(.95), 95)

    def test_complete_text_question_passes_without_requiring_unnecessary_images(self):
        self.assertEqual(analysis.readiness(self.question, storage_dir=self.root), (True, ""))

    def test_each_text_confidence_is_required_not_the_old_combined_confidence(self):
        for field in ("stem_confidence", "answer_confidence"):
            for value in (None, 89, True, "invalid"):
                with self.subTest(field=field, value=value):
                    q = dict(self.question, confidence=100, **{field: value})
                    self.assertFalse(analysis.readiness(q, storage_dir=self.root)[0])

    def test_missing_answer_or_stem_text_blocks_analysis(self):
        """简化后的 readiness 只检查文字和信心，不检查配图状态"""
        for changes in ({"answer": ""}, {"stem": ""}):
            with self.subTest(changes=changes):
                self.assertFalse(analysis.readiness(dict(self.question, **changes), storage_dir=self.root)[0])

    def with_images(self):
        q = copy.deepcopy(self.question)
        for side, name in (("stem", "stem.png"), ("answer", "answer.png")):
            q[side + "_image"] = name
            q[side + "_image_source"] = "auto"
            q[side + "_image_meta"] = {"status": "attached", "confidence": 95}
        return q

    def test_images_with_valid_files_pass_readiness(self):
        """简化后的 readiness 只检查文件是否存在，不检查配图信心"""
        q = self.with_images()
        self.assertTrue(analysis.readiness(q, storage_dir=self.root)[0])
        # 文件缺失仍然阻塞
        for side in ("stem", "answer"):
            missing = dict(q, **{side + "_image": "missing.png"})
            self.assertFalse(analysis.readiness(missing, storage_dir=self.root)[0])

    def test_manual_confirmation_allows_low_text_confidence(self):
        """手动确认可以跳过信心检查，但缺失文件仍然阻塞"""
        q = self.with_images()
        q.update(stem_confidence=None, answer_confidence=None, inputs_confirmed=True)
        self.assertTrue(analysis.readiness(q, storage_dir=self.root)[0])
        q["stem_image"] = "missing.png"
        self.assertFalse(analysis.readiness(q, storage_dir=self.root)[0])

    def test_manual_confirmation_silences_low_confidence_review_reason(self):
        """人工确认后，答案 55% 也不应再提示复核或阻塞分析。"""
        q = dict(self.question, stem_confidence=96, answer_confidence=55)
        self.assertTrue(analysis.needs_review(q)[0])
        self.assertFalse(analysis.readiness(q, storage_dir=self.root)[0])
        q["inputs_confirmed"] = True
        self.assertFalse(analysis.needs_review(q)[0])
        self.assertTrue(analysis.readiness(q, storage_dir=self.root)[0])

    def test_child_inherits_common_stem_and_images_from_parent(self):
        parent = {"key": "p", "stem": "公共条件", "stem_confidence": 95, "stem_image": "shared.png",
                  "stem_image_meta": {"status": "attached", "confidence": 96},
                  "subquestions": [self.question, {"key": "sibling", "answer_image": "other.png"}]}
        q = dict(self.question, needs_image=True)
        self.assertTrue(analysis.readiness(q, parent, self.root)[0])
        self.assertEqual(analysis.attachments(q, parent), {"stem": ["shared.png"], "answer": []})
        # 母题信心不足仍然阻塞
        parent["stem_confidence"] = 85
        self.assertFalse(analysis.readiness(q, parent, self.root)[0])

    def test_attached_paths_cannot_read_outside_storage_or_follow_external_symlinks(self):
        q = self.with_images()
        for path in ("../outside.png", "/etc/passwd"):
            q["stem_image"] = path
            self.assertFalse(analysis.readiness(q, storage_dir=self.root)[0])
        with tempfile.TemporaryDirectory(prefix="gradelogy-exam-external-") as outside:
            external = Path(outside) / "outside.png"
            external.write_bytes((self.root / "stem.png").read_bytes())
            (self.root / "link.png").symlink_to(external)
            q["stem_image"] = "link.png"
            self.assertFalse(analysis.readiness(q, storage_dir=self.root)[0])

    def test_changed_image_bytes_invalidate_previously_generated_metadata(self):
        q = self.with_images()
        first = analysis.input_signature(q, storage_dir=self.root)
        with Image.new("RGB", (60, 60), "yellow") as image:
            image.save(self.root / "stem.png")
        self.assertNotEqual(first, analysis.input_signature(q, storage_dir=self.root))

    def test_model_receives_parent_conditions_and_all_stem_and_answer_images(self):
        q = self.with_images()
        parent = {"stem": "母题公共条件", "stem_confidence": 99, "stem_image": "shared.png",
                  "stem_image_meta": {"status": "attached", "confidence": 98}}
        wire = {"key": "q0", **result()}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question("q0", q, parent, "https://api.test/v1", "test-key", "model-test", self.root)
        self.assertEqual(error, "")
        self.assertEqual(data["method_tags"], ["等效变换", "守恒建模"])
        content = chat.call_args.args[3]
        self.assertEqual(json.loads(content[1]["text"])["parent_stem"], "母题公共条件")
        self.assertEqual(len([part for part in content if part["type"] == "image_url"]), 3)
        self.assertIn("难度 4-5", content[0]["text"])
        self.assertNotIn("thinking", chat.call_args.kwargs)
        self.assertEqual(chat.call_args.kwargs["max_tokens"], 32768)
        self.assertTrue(chat.call_args.kwargs["stage"].startswith("exam_analysis.question:"))

    def test_output_limit_is_configurable_and_truncation_points_to_setting(self):
        wire = {"key": "q0", **result()}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", self.question, None, "url", "key", "model", self.root, max_tokens=24576)
        self.assertEqual(error, "")
        self.assertEqual(chat.call_args.kwargs["max_tokens"], 24576)
        with mock.patch.object(analysis.llm, "chat", return_value=('{"key": "q0"', "length", "")):
            data, error = analysis.analyze_question(
                "q0", self.question, None, "url", "key", "model", self.root, max_tokens=24576)
        self.assertIsNone(data)
        self.assertIn("24576", error)
        self.assertIn("系统 AI 配置", error)

    def test_truncated_invalid_or_wrong_question_output_is_rejected(self):
        for change, finish in (({}, "length"), ({"key": "other"}, "stop"), ({"difficulty": True}, "stop"),
                               ({"method_tags": []}, "stop"), ({"confidence": None}, "stop"), ({"solution": ""}, "stop")):
            with self.subTest(change=change, finish=finish):
                wire = {"key": "q0", **result(), **change}
                with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), finish, "")):
                    data, error = analysis.analyze_question("q0", self.question, None, "url", "key", "model", self.root)
                self.assertIsNone(data)
                self.assertTrue(error)

    def test_low_output_confidence_still_writes_metadata_and_marks_review(self):
        """答案存疑时也要生成标签/难度/解题步骤，只把状态标成待复核。"""
        for changes in ({"confidence": 89}, {"answer_consistent": False, "issues": ["答案与图中条件矛盾"]}):
            with self.subTest(changes=changes):
                q = copy.deepcopy(self.question)
                signature = analysis.input_signature(q, storage_dir=self.root)
                status = analysis.apply_analysis([q], "q0", dict(q), signature, {**result(), **changes}, "", self.root)
                self.assertEqual(status, "needs_review")
                self.assertEqual(q["difficulty"], 4)
                self.assertEqual(q["tags"], ["欧姆定律"])
                self.assertEqual(q["method_tags"], ["等效变换", "守恒建模"])
                self.assertTrue(q["solution"].startswith("1. 识别电路"))
                self.assertEqual(q["analysis_status"], "needs_review")
                self.assertTrue(q["analysis_reason"])
                self.assertNotIn("analysis_suggestion", q)
                self.assertFalse(q["confirmed"])

    def test_low_output_confidence_does_not_overwrite_teacher_edited_fields(self):
        """待复核状态下，教师手改过的字段和发起分析后又被修改的字段都不能被覆盖。"""
        q = copy.deepcopy(self.question)
        q["solution"] = "老师已有步骤"
        analysis.mark_edited(q, "solution")
        signature = analysis.input_signature(q, storage_dir=self.root)
        status = analysis.apply_analysis([q], "q0", dict(q), signature, {**result(), "confidence": 89}, "", self.root)
        self.assertEqual(status, "needs_review")
        self.assertEqual(q["solution"], "老师已有步骤")
        self.assertEqual(q["tags"], ["欧姆定律"])

        changed = copy.deepcopy(self.question)
        reference = copy.deepcopy(changed)
        changed["method"] = "老师写的方法"
        signature = analysis.input_signature(changed, storage_dir=self.root)
        status = analysis.apply_analysis([changed], "q0", reference, signature,
                                         {**result(), "confidence": 89}, "", self.root)
        self.assertEqual(status, "needs_review")
        self.assertEqual(changed["method"], "老师写的方法")

    def test_concurrent_input_and_teacher_metadata_changes_are_preserved(self):
        q = copy.deepcopy(self.question)
        reference = copy.deepcopy(q)
        signature = analysis.input_signature(q, storage_dir=self.root)
        q["stem"] = "老师改了题干"
        self.assertEqual(analysis.apply_analysis([q], "q0", reference, signature, result(), "", self.root), "stale")
        self.assertNotIn("solution", q)
        q = copy.deepcopy(reference)
        q["solution"] = "手工步骤"
        analysis.mark_edited(q, "solution")
        self.assertEqual(analysis.apply_analysis([q], "q0", reference, signature, result(), "", self.root), "done")
        self.assertEqual(q["solution"], "手工步骤")

    def test_generated_fields_or_confirmation_do_not_retrigger_same_inputs(self):
        q = copy.deepcopy(self.question)
        signature = analysis.input_signature(q, storage_dir=self.root)
        analysis.apply_analysis([q], "q0", dict(q), signature, result(), "", self.root)
        q.update(confirmed=True, inputs_confirmed=True)
        self.assertEqual(analysis.input_signature(q, storage_dir=self.root), signature)
        self.assertEqual(analysis.pending_questions([q], self.root), ([], {}))
        self.assertEqual(len(analysis.pending_questions([q], self.root, force_keys=("q0",))[0]), 1)

    def test_legacy_confirmation_is_preserved_as_input_confirmation_not_output_confirmation(self):
        q = dict(self.question, confirmed=True, stem_confidence=None, answer_confidence=None)
        signature = analysis.input_signature(q, storage_dir=self.root)
        analysis.apply_analysis([q], "q0", dict(q), signature, result(), "", self.root)
        self.assertTrue(q["inputs_confirmed"])
        self.assertFalse(q["confirmed"])
        self.assertEqual(analysis.pending_questions([q], self.root), ([], {}))

    def test_editing_text_marks_needs_image_flag(self):
        """编辑题干添加"如图"会标记 needs_image，但不再阻塞 readiness"""
        q = dict(self.question, confirmed=True)
        analysis.mark_edited(q, "stem", "如图求电流")
        q.update(stem="如图求电流", inputs_confirmed=True)
        self.assertTrue(q["needs_image"])
        # 简化后的 readiness 不再检查 needs_image
        self.assertTrue(analysis.readiness(q, storage_dir=self.root)[0])

    def test_scope_and_answer_ocr_keep_separate_confidence_and_do_not_generate_metadata_early(self):
        with mock.patch.object(exam_parse, "_file_parts", return_value=([], "")), mock.patch.object(
                exam_parse.llm, "chat", return_value=(json.dumps({"questions": [{"no": "1", "stem": "求电流", "stem_confidence": 96}]}), "stop", "")):
            questions, error = exam_parse.exam_scope_parse("paper.pdf", "url", "key", "model")
        self.assertEqual(error, "")
        self.assertEqual(questions[0]["stem_confidence"], 96)
        wire = {"answers": [{"key": "q0", "answer": "2A", "answer_confidence": 97, "answer_needs_image": False}]}
        with mock.patch.object(exam_parse, "_file_parts", return_value=([], "")), mock.patch.object(
                exam_parse.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            answers, error = exam_parse.exam_answer_extract("answer.pdf", questions, "url", "key", "model")
        self.assertEqual(error, "")
        self.assertEqual(answers["q0"]["answer_confidence"], 97)
        self.assertNotIn("difficulty", answers["q0"])
        self.assertNotIn("solution", answers["q0"])

    def test_answer_extract_includes_scoring_points_and_grading_rules(self):
        """Verify scoring points and grading rules are extracted from answer PDF."""
        wire = {"answers": [{
            "key": "q0", "answer": "2A", "answer_confidence": 95, "answer_needs_image": False,
            "full_score": 10,
            "scoring_points": [
                {"point": "正确列出欧姆定律公式", "score": 3, "keywords": ["I=U/R", "欧姆定律"]},
                {"point": "代入数值计算", "score": 4, "keywords": ["4V", "2Ω"]},
                {"point": "得出正确答案", "score": 3, "keywords": ["2A"]}
            ],
            "grading_rules": {
                "partial_credit": "方法正确但计算错误扣3分",
                "common_errors": ["单位错误扣1分", "未写过程扣2分"],
                "equivalent_answers": ["2A", "2安培", "$2\\text{A}$"]
            }
        }]}
        questions = [{"key": "q0", "no": "1", "stem": "求电流"}]
        with mock.patch.object(exam_parse, "_file_parts", return_value=([], "")), mock.patch.object(
                exam_parse.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            answers, error = exam_parse.exam_answer_extract("answer.pdf", questions, "url", "key", "model")
        self.assertEqual(error, "")
        self.assertEqual(answers["q0"]["full_score"], 10)
        self.assertEqual(len(answers["q0"]["scoring_points"]), 3)
        self.assertEqual(answers["q0"]["scoring_points"][0]["point"], "正确列出欧姆定律公式")
        self.assertEqual(answers["q0"]["scoring_points"][0]["score"], 3)
        self.assertEqual(answers["q0"]["grading_rules"]["partial_credit"], "方法正确但计算错误扣3分")
        self.assertEqual(len(answers["q0"]["grading_rules"]["common_errors"]), 2)
        self.assertEqual(len(answers["q0"]["grading_rules"]["equivalent_answers"]), 3)

    def test_analysis_refines_scoring_points_when_original_is_missing(self):
        """AI analysis can suggest scoring points for questions without them."""
        q = copy.deepcopy(self.question)
        wire = {"key": "q0", **result(),
                "scoring_points_refined": [{"point": "关键步骤", "score": 5, "keywords": ["关键词"]}],
                "grading_rules_refined": {"partial_credit": "部分给分", "common_errors": ["常见错误"]}}
        signature = analysis.input_signature(q, storage_dir=self.root)
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            data, error = analysis.analyze_question("q0", q, None, "url", "key", "model", self.root)
        self.assertEqual(error, "")
        self.assertEqual(data["scoring_points_refined"][0]["point"], "关键步骤")
        # Apply and verify scoring is populated
        status = analysis.apply_analysis([q], "q0", dict(q), signature, data, "", self.root)
        self.assertEqual(status, "done")
        self.assertEqual(q["scoring_points"][0]["point"], "关键步骤")
        self.assertEqual(q["grading_rules"]["partial_credit"], "部分给分")

    def test_analysis_does_not_overwrite_manual_scoring_edits(self):
        """Teacher-edited scoring points are protected from AI overwrite."""
        q = copy.deepcopy(self.question)
        q["scoring_points"] = [{"point": "教师评分点", "score": 10, "keywords": []}]
        analysis.mark_edited(q, "scoring_points")
        wire = {"key": "q0", **result(),
                "scoring_points_refined": [{"point": "AI评分点", "score": 5, "keywords": []}]}
        signature = analysis.input_signature(q, storage_dir=self.root)
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            data, error = analysis.analyze_question("q0", q, None, "url", "key", "model", self.root)
        status = analysis.apply_analysis([q], "q0", dict(q), signature, data, "", self.root)
        self.assertEqual(status, "done")
        self.assertEqual(q["scoring_points"][0]["point"], "教师评分点")

    def test_answer_review_suspicious_triggers_needs_review(self):
        """AI flagging suspicious answer should trigger human review."""
        q = copy.deepcopy(self.question)
        wire = {"key": "q0", **result(), "confidence": 95,
                "answer_review": {"status": "suspicious", "verified_answer": "3A",
                                   "discrepancy": "标准答案 2A，推导结果 3A",
                                   "reasoning": "根据 I=U/R=6/2=3A", "suggestion": "请核实电压值"}}
        signature = analysis.input_signature(q, storage_dir=self.root)
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            data, error = analysis.analyze_question("q0", q, None, "url", "key", "model", self.root)
        self.assertEqual(error, "")
        self.assertEqual(data["answer_review"]["status"], "suspicious")
        status = analysis.apply_analysis([q], "q0", dict(q), signature, data, "", self.root)
        self.assertEqual(status, "needs_review")
        self.assertIn("answer_review", q)
        self.assertEqual(q["answer_review"]["verified_answer"], "3A")

    def test_answer_review_wrong_sets_inconsistent_flag(self):
        """AI flagging wrong answer should set answer_consistent=False."""
        q = copy.deepcopy(self.question)
        wire = {"key": "q0", **result(), "answer_consistent": True,
                "answer_review": {"status": "wrong", "verified_answer": "5A",
                                   "discrepancy": "计算错误", "reasoning": "...", "suggestion": "..."}}
        signature = analysis.input_signature(q, storage_dir=self.root)
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            data, error = analysis.analyze_question("q0", q, None, "url", "key", "model", self.root)
        # answer_consistent should be overridden to False for wrong answers
        self.assertFalse(data["answer_consistent"])
        self.assertIn("答案存疑", data["issues"][0])

    def test_answer_review_correct_does_not_block(self):
        """AI confirming correct answer should not block auto-apply."""
        q = copy.deepcopy(self.question)
        wire = {"key": "q0", **result(),
                "answer_review": {"status": "correct", "verified_answer": "2A",
                                   "discrepancy": "", "reasoning": "计算验证正确", "suggestion": ""}}
        signature = analysis.input_signature(q, storage_dir=self.root)
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")):
            data, error = analysis.analyze_question("q0", q, None, "url", "key", "model", self.root)
        self.assertEqual(data["answer_review"]["status"], "correct")
        status = analysis.apply_analysis([q], "q0", dict(q), signature, data, "", self.root)
        self.assertEqual(status, "done")  # Should auto-apply without review

    def test_chinese_analysis_prompt_treats_parent_as_corpus_and_reverses_from_answer(self):
        q = dict(self.question, stem="分析第③段画线句的表达效果", answer="运用比喻，生动形象地写出……")
        wire = {"key": "q0", **result(),
                "answer_review": {"status": "correct", "verified_answer": q["answer"],
                                  "discrepancy": "", "reasoning": "回扣原文验证", "suggestion": ""}}
        parent = {"stem": "阅读下文，完成第8-12题。\\n母爱，渗透在米囤与圌里……"}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", q, parent, "url", "key", "model", self.root, subject="语文")
        self.assertEqual(error, "")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("语料", prompt)
        self.assertIn("回到语料哪一处", prompt)
        self.assertIn("根据答案反推解题思路", prompt)
        self.assertIn("审题", prompt)

    def test_chinese_composition_auto_answer_requires_two_or_three_review_levels(self):
        q = dict(self.question, stem="请以《竟然还有一条路》为题，写一篇600字左右的文章。", answer="")
        wire = {"key": "q0", **result(),
                "verified_answer": "层次一：抓“竟然”“还有”“路”……\\n层次二：由实入虚……\\n层次三：思辨转折……",
                "scoring_points": [{"point": "审题立意", "score": 10, "keywords": ["竟然", "还有", "路"]}],
                "grading_rules": {"partial_credit": "略", "common_errors": ["偏题"], "equivalent_answers": []}}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", q, None, "url", "key", "model", self.root, subject="语文", auto_answer=True)
        self.assertEqual(error, "")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("上海中考", prompt)
        self.assertIn("审题", prompt)
        self.assertIn("2-3 个层次", prompt)
        self.assertIn("不要写完整范文", prompt)
        self.assertIn("层次一", prompt)
        self.assertIn("层次三", prompt)
        self.assertTrue(data["verified_answer"])

    def test_chinese_batch_analysis_uses_corpus_batch_prompt(self):
        parent = {"key": "p", "stem": "阅读下文，完成第8-12题。\\n材料一……材料二……"}
        child = dict(self.question, key="q0", stem="第⑧段引用梁启超的话有什么作用？")
        wire = {"results": [{"key": "q0", **result()}]}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            results = analysis.analyze_question_batch(
                parent, [("q0", child)], "url", "key", "model", self.root, subject="语文")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("共享语料", prompt)
        self.assertIn("results", prompt)
        self.assertIn("附着", prompt)
        self.assertEqual(results["q0"][1], "")

    def test_chinese_batch_auto_answer_generates_verified_answer_per_question(self):
        parent = {"key": "p", "stem": "阅读下文，完成第13-16题。\\n母爱，渗透在米囤与圌里……"}
        child = dict(self.question, key="q0", stem="第⑬段画线句有什么表达效果？", answer="")
        wire = {"results": [{"key": "q0", **result(), "verified_answer": "运用细节描写……"}]}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            results = analysis.analyze_question_batch(
                parent, [("q0", child)], "url", "key", "model", self.root, subject="语文", auto_answer=True)
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("verified_answer", prompt)
        self.assertIn("2-3 个层次", prompt)
        self.assertEqual(results["q0"][1], "")
        self.assertEqual(results["q0"][0]["verified_answer"], "运用细节描写……")

    def test_non_chinese_subject_keeps_generic_analysis_prompt(self):
        wire = {"key": "q0", **result()}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", self.question, None, "url", "key", "model", self.root, subject="物理")
        self.assertEqual(error, "")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("数学式", prompt)
        self.assertNotIn("共享语料", prompt)

    def test_chinese_prompt_catalog_returns_chinese_variants(self):
        from utilities import prompts_catalog
        self.assertIn("语料", prompts_catalog.get_prompt_content("exam_analysis_prompt", "语文"))
        self.assertIn("审题", prompts_catalog.get_prompt_content("exam_auto_answer_prompt", "语文"))
        self.assertIn("共享语料", prompts_catalog.get_prompt_content("exam_batch_analysis_prompt", "语文"))
        self.assertIn("共享语料", prompts_catalog.get_prompt_content("exam_batch_auto_answer_prompt", "语文"))
        self.assertIn("数学式", prompts_catalog.get_prompt_content("exam_analysis_prompt", "物理"))

    def test_cross_subject_analysis_prompt_uses_case_material_and_score_dimensions(self):
        q = dict(self.question, stem="结合图1和表1，分析甲、乙两地茭白产量差异的原因。",
                 answer="甲地地势低、气温高，有利于菰黑粉菌繁殖。")
        wire = {"key": "q0", **result(),
                "answer_review": {"status": "correct", "verified_answer": q["answer"],
                                  "discrepancy": "", "reasoning": "按角度与理由匹配得分点",
                                  "suggestion": ""}}
        parent = {"stem": "阅读下列资料，回答第42~48题。\\n德宏州引种茭白……"}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", q, parent, "url", "key", "model", self.root, subject="跨学科")
        self.assertEqual(error, "")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("案例材料", prompt)
        self.assertIn("信息提取与处理", prompt)
        self.assertIn("问题分析与质疑", prompt)
        self.assertIn("结论阐释与创新", prompt)
        self.assertIn("根据答案反推解题思路", prompt)
        self.assertIn("结合教师标准答案", prompt)
        self.assertIn("初中阶段", prompt)

    def test_cross_subject_batch_prompt_treats_parent_as_shared_material(self):
        parent = {"key": "p", "stem": "阅读下列资料，回答第42~48题。\\n茭白生长适温是10~30℃……"}
        child = dict(self.question, key="q0", stem="甲地一月均温约____℃，原因是____。")
        wire = {"results": [{"key": "q0", **result()}]}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            results = analysis.analyze_question_batch(
                parent, [("q0", child)], "url", "key", "model", self.root, subject="跨学科")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("共享材料", prompt)
        self.assertIn("results", prompt)
        self.assertIn("附着", prompt)
        self.assertIn("结合教师标准答案", prompt)
        self.assertIn("初中阶段", prompt)
        self.assertEqual(results["q0"][1], "")

    def test_cross_subject_batch_auto_answer_generates_verified_answer(self):
        parent = {"key": "p", "stem": "阅读下列资料，回答第42~47题。\\n黄芪根富含多糖、皂苷……"}
        child = dict(self.question, key="q0", stem="乙、丙两地黄芪根药效成分差异的原因。", answer="")
        wire = {"results": [{"key": "q0", **result(),
                             "verified_answer": "丙地降水多、气温高，有利于黄芪生长。"}]}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            results = analysis.analyze_question_batch(
                parent, [("q0", child)], "url", "key", "model", self.root,
                subject="跨学科", auto_answer=True)
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("verified_answer", prompt)
        self.assertIn("信息提取与处理", prompt)
        self.assertIn("初中阶段", prompt)
        self.assertEqual(results["q0"][1], "")
        self.assertEqual(results["q0"][0]["verified_answer"], "丙地降水多、气温高，有利于黄芪生长。")

    def test_cross_subject_prompt_catalog_returns_cross_variants(self):
        from utilities import prompts_catalog
        self.assertIn("案例材料", prompts_catalog.get_prompt_content("exam_analysis_prompt", "跨学科"))
        self.assertIn("信息提取与处理", prompts_catalog.get_prompt_content("exam_auto_answer_prompt", "跨学科"))
        self.assertIn("共享材料", prompts_catalog.get_prompt_content("exam_batch_analysis_prompt", "跨学科"))
        self.assertIn("共享材料", prompts_catalog.get_prompt_content("exam_batch_auto_answer_prompt", "跨学科"))
        self.assertIn("数学式", prompts_catalog.get_prompt_content("exam_analysis_prompt", "物理"))

    def test_daofa_analysis_prompt_uses_textbook_and_reverses_from_answer(self):
        q = dict(self.question, stem="有同学认为，以上法律保障和实现了人民民主。请从“民主与法治”角度对此观点作出解释。",
                 answer="观点正确。法治是民主的保障，民主与法治相辅相成。")
        wire = {"key": "q0", **result()}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", q, None, "url", "key", "model", self.root, subject="道法")
        self.assertEqual(error, "")
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("沪教版", prompt)
        self.assertIn("六至九年级", prompt)
        self.assertIn("教材", prompt)
        self.assertIn("根据答案反推解题思路", prompt)
        self.assertIn("结合教师标准答案", prompt)
        self.assertIn("辨析", prompt)
        self.assertIn("不得使用高中", prompt)

    def test_daofa_alias_subject_dispatches_same_prompt(self):
        q = dict(self.question, stem="《指南》限制了我们使用人工智能的自由吗？", answer="不赞同。")
        wire = {"key": "q0", **result()}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            data, error = analysis.analyze_question(
                "q0", q, None, "url", "key", "model", self.root, subject="道德与法治")
        self.assertEqual(error, "")
        self.assertIn("沪教版", chat.call_args.args[3][0]["text"])

    def test_daofa_batch_auto_answer_generates_verified_answer(self):
        parent = {"key": "p", "stem": "发展社会主义民主。扬帆小组探究了中国共产党带领人民探索民主的伟大进程。"}
        child = dict(self.question, key="q0", stem="中国共产党始终以争取和实现____为己任。", answer="")
        wire = {"results": [{"key": "q0", **result(),
                             "verified_answer": "民族独立和人民解放、国家富强和人民幸福。"}]}
        with mock.patch.object(analysis.llm, "chat", return_value=(json.dumps(wire), "stop", "")) as chat:
            results = analysis.analyze_question_batch(
                parent, [("q0", child)], "url", "key", "model", self.root,
                subject="道法", auto_answer=True)
        prompt = chat.call_args.args[3][0]["text"]
        self.assertIn("沪教版", prompt)
        self.assertIn("六至九年级", prompt)
        self.assertIn("verified_answer", prompt)
        self.assertIn("results", prompt)
        self.assertEqual(results["q0"][1], "")
        self.assertEqual(results["q0"][0]["verified_answer"], "民族独立和人民解放、国家富强和人民幸福。")

    def test_daofa_prompt_catalog_returns_daofa_variants(self):
        from utilities import prompts_catalog
        self.assertIn("沪教版", prompts_catalog.get_prompt_content("exam_analysis_prompt", "道法"))
        self.assertIn("六至九年级", prompts_catalog.get_prompt_content("exam_auto_answer_prompt", "道法"))
        self.assertIn("沪教版", prompts_catalog.get_prompt_content("exam_batch_analysis_prompt", "道法"))
        self.assertIn("沪教版", prompts_catalog.get_prompt_content("exam_batch_auto_answer_prompt", "道德与法治"))
        self.assertIn("数学式", prompts_catalog.get_prompt_content("exam_analysis_prompt", "物理"))


class ExamAnalysisWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gradelogy-exam-analysis-workflow-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = a.create_app({"DATA_DIR": str(self.root), "SECRET_KEY": "analysis-test", "TESTING": True,
                                 "AUTO_BACKUP": False, "AUTO_GRADE": False, "AUTO_MODEL_SYNC": False,
                                 "TEMPORARY_GLOBAL_TEACHER_ACCESS": False})
        a.initialize_app(self.app, start_workers=False)
        self.question = ready_question()
        for side in ("stem", "answer"):
            with Image.new("RGB", (80, 80), "white") as image:
                image.save(self.root / "uploads" / (side + ".png"))
        for name in ("paper.pdf", "answers.pdf"):
            (self.root / "uploads" / name).write_bytes(b"%PDF-1.4\nsynthetic source\n%%EOF")
        with self.app.app_context():
            db = a.get_db()
            db.executemany("INSERT INTO users(id,username,password_hash,display_name,role,active,must_change_password) "
                           "VALUES(?,?,'x',?,?,1,0)", [(2, "teacher", "老师", "teacher"), (3, "student", "学生", "student")])
            db.execute("INSERT INTO courses(id,name,teacher_id,workspace_owner_id,subject) VALUES(10,'物理工作台',2,2,'物理')")
            db.execute("INSERT INTO course_teachers(course_id,teacher_id) VALUES(10,2)")
            db.execute("INSERT INTO exams(id,course_id,title,exam_pdf,answer_pdf,scope_candidates,parse_status,"
                       "workspace_stage,workspace_mode) VALUES(20,10,'考试','paper.pdf','answers.pdf',?,'structure_review',"
                       "'structure_review','split')", (json.dumps([self.question]),))
            db.execute("INSERT INTO exam_scores(exam_id,student_id,score,comment,status) VALUES(20,3,'88','保留成绩','recorded')")
            db.executemany("INSERT INTO system_ai_settings(key,value,updated_by) VALUES(?,?,1)",
                           [('ai_api_url', 'https://api.test/v1'), ('ai_api_key', 'test-key'), ('ai_model', 'model-test')])
            db.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess.update(uid=2, auth_epoch=session_epoch(str(self.root)), _csrf="analysis-token")

    def saved(self):
        with self.app.app_context():
            return json.loads(a.get_db().execute("SELECT scope_candidates FROM exams WHERE id=20").fetchone()[0])

    def save(self, questions):
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET scope_candidates=? WHERE id=20", (json.dumps(questions),))
            db.commit()

    def edit(self, field, value):
        return self.client.post("/exam/20/scope/edit", json={"question_key": "q0", "field": field, "value": value},
                                headers={"X-CSRF-Token": "analysis-token"})

    def test_deconstruction_waits_for_teacher_before_answer_images_or_analysis(self):
        order = []
        initial = {"key": "q0", "no": "1", "stem": "如图求电流", "stem_confidence": 96, "needs_image": True}
        def scope(*args, **kwargs):
            order.append("scope")
            return [copy.deepcopy(initial)], ""
        def answers(*args, **kwargs):
            order.append("answers")
            return {"q0": {"answer": "2A", "answer_confidence": 97, "answer_needs_image": True}}, ""
        def locate(path, questions, *args, side, **kwargs):
            order.append(side + "_images")
            q = questions[0]
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            return {"side": side, "source_sha256": digest, "candidate_count": 1, "native_image_count": 1,
                    "ignored_formula_count": 0, "rejected_count": 0, "warnings": [], "request_count": 1,
                    "matches": [{"key": "q0", "status": "matched", "confidence": 95, "kind": "diagram", "evidence": "合成图",
                                 "candidate_ids": ["p1_f1"],
                                 "regions": [{"page": 1, "box": [0, 0, 1, 1]}],
                                 "context_signature": exam_images.context_signature(q, None, side)}]}, ""
        def analyze(key, q, parent, *args, **kwargs):
            order.append("analysis")
            self.assertEqual((q["stem_image"], q["answer_image"]), ("stem.png", "answer.png"))
            return result(), ""
        with self.app.app_context(), mock.patch.object(exam_parse, "exam_scope_parse", side_effect=scope), \
                mock.patch.object(exam_parse, "exam_answer_extract", side_effect=answers) as answer_call, \
                mock.patch.object(exam_images, "locate_question_images", side_effect=locate) as image_call, \
                mock.patch.object(exam_images, "_save_crop", side_effect=["stem.png", "answer.png"]), \
                mock.patch.object(analysis, "analyze_question", side_effect=analyze) as analyze_call, \
                mock.patch("utilities.pdfgrade.pdf_page_count", return_value=1):
            db = a.get_db()
            op = a._start_ai_operation(2, "exam_scope", "model-test", resource_key="exam:20")
            a._exam_scope_runner(db, op, 20, "split", "paper.pdf", "answers.pdf", ("url", "test-key", "model-test"))
            self.assertEqual(db.execute("SELECT status FROM ai_operations WHERE id=?", (op["id"],)).fetchone()[0], "success")
            self.assertEqual(tuple(db.execute("SELECT score,comment,status FROM exam_scores WHERE exam_id=20").fetchone()),
                             ("88", "保留成绩", "recorded"))
            stage = db.execute("SELECT parse_status,workspace_stage FROM exams WHERE id=20").fetchone()
            self.assertEqual(tuple(stage), ("structure_review", "structure_review"))
        answer_call.assert_not_called()
        image_call.assert_not_called()
        analyze_call.assert_not_called()
        self.assertEqual(order, ["scope"])
        q = self.saved()[0]
        self.assertNotIn("answer", q)
        self.assertNotIn("analysis_status", q)

    def test_incomplete_question_does_not_call_model(self):
        self.question["stem_confidence"] = None
        self.save([self.question])
        with self.app.app_context(), mock.patch.object(analysis, "analyze_question") as model:
            db = a.get_db()
            op = a._start_ai_operation(2, "exam_analysis", "model-test", resource_key="exam:20")
            db.execute("UPDATE ai_operations SET exam_id=20 WHERE id=?", (op["id"],))
            db.commit()
            summary = a._exam_analyze_ready(db, op, 20, "paper.pdf", "answers.pdf", ("url", "test-key", "model-test"))
        model.assert_not_called()
        self.assertEqual(summary["waiting"], 1)
        self.assertEqual(self.saved()[0]["analysis_status"], "waiting")

    def test_per_question_confirmation_only_records_review_before_explicit_structure_gate(self):
        with self.app.app_context():
            self.assertEqual(a.get_db().execute("SELECT workspace_stage FROM exams WHERE id=20").fetchone()[0],
                             "structure_review")
        self.question.update(stem_confidence=None, answer_confidence=None)
        self.save([self.question])
        with mock.patch.object(analysis, "analyze_question", return_value=(result(), "")) as model:
            response = self.edit("confirmed", True)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json["analysis_queued"])
            model.assert_not_called()
            q = self.saved()[0]
            self.assertTrue(q["inputs_confirmed"])
            self.assertTrue(q["confirmed"])
            self.assertNotEqual(q.get("analysis_status"), "done")
            self.edit("confirmed", True)
            model.assert_not_called()

        with mock.patch.object(a, "_ai_endpoint", return_value=("https://offline.example/v1", "synthetic", "model-test", "")), \
                mock.patch.object(self.app.extensions["ai_task_queue"], "submit",
                                  return_value=({"id": 8123, "status": "queued"}, "")) as submit:
            response = self.client.post("/exam-workspace/20/confirm-structure",
                                        headers={"X-CSRF-Token": "analysis-token"})
        self.assertEqual(response.status_code, 302)
        submit.assert_called_once()
        with self.app.app_context():
            stage = a.get_db().execute("SELECT workspace_stage,parse_status FROM exams WHERE id=20").fetchone()
            self.assertEqual(tuple(stage), ("generating", "queued"))

    def test_batch_question_confirm_only_records_inputs(self):
        second = dict(self.question, key="q1", no="2")
        for item in (self.question, second):
            item.update(stem_confidence=96, answer_confidence=55,
                        inputs_confirmed=False, confirmed=False)
        self.save([self.question, second])
        with mock.patch.object(analysis, "analyze_question", return_value=(result(), "")) as model:
            response = self.client.post("/exam/20/scope/confirm",
                                        json={"question_keys": ["q0", "q1"]},
                                        headers={"X-CSRF-Token": "analysis-token"})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json["analysis_queued"])
            model.assert_not_called()
        self.assertTrue(all(q["inputs_confirmed"] for q in self.saved()))

    def bounded_source_check(self):
        """Turn a repeated-input loop into a deterministic regression failure."""
        original = a._exam_source_current
        calls = 0

        def check(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 30:
                raise AssertionError("Analysis repeatedly revisited the same failed inputs")
            return original(*args, **kwargs)

        return check

    def test_parallel_groups_keep_app_storage_usage_and_main_thread_progress(self):
        import threading
        from flask import current_app
        from utilities.exam_eta import ExamStageTracker, STAGES

        self.app.config["GRADELOGY_SETTINGS"]["EXAM_ANALYSIS_AUTO_CONFIDENCE"] = 73
        self.question["stem_image"] = "stem.png"
        second = dict(self.question, key="q1", no="2")
        self.save([self.question, second])
        owner_thread = threading.get_ident()
        together = threading.Barrier(2)
        connections = []
        progress_threads = []

        def progress(operation, message, metadata):
            progress_threads.append(threading.get_ident())
            self.assertEqual(threading.get_ident(), owner_thread)
            a._log_ai_progress(operation, message, metadata)

        def chat(api_url, api_key, model, content, **kwargs):
            self.assertIs(current_app._get_current_object(), self.app)
            self.assertEqual(analysis.threshold(), 73)
            self.assertEqual(a._upload_dir(), str(self.root / "uploads"))
            self.assertEqual(sum(part["type"] == "image_url" for part in content), 1)
            key = json.loads(content[1]["text"])["key"]
            worker_db = a.get_db()
            connections.append(worker_db)
            self.assertEqual(Path(worker_db.execute("PRAGMA database_list").fetchone()[2]).resolve(),
                             Path(self.app.config["DB_PATH"]).resolve())
            event = {"call_key": key, "model": model, "attempt": 1,
                     "stage": kwargs["stage"], "request_kind": "chat_completion"}
            event_id = kwargs["usage_hook"]({**event, "status": "running"})
            # A bounded rendezvous proves two groups still execute concurrently.
            together.wait(timeout=3)
            kwargs["usage_hook"]({**event, "status": "success", "usage_event_id": event_id,
                                   "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12})
            return json.dumps({"key": key, **result(), "confidence": 75}), "stop", ""

        with self.app.app_context(), mock.patch.object(analysis.llm, "chat", side_effect=chat) as model:
            db = a.get_db()
            operation = a._start_ai_operation(2, "exam_analysis", "model-test", resource_key="exam:20")
            tracker = ExamStageTracker(operation, [{"key": "analysis", "label": STAGES["analysis"][0],
                                                    "history_type": STAGES["analysis"][1],
                                                    "pages": 2, "status": "pending"}],
                                       "物理", "model-test", progress, a._record_eta_history)
            summary = a._exam_analyze_ready(db, operation, 20, "paper.pdf", "answers.pdf",
                                            ("url", "test-key", "model-test"), "物理", tracker, max_parallel=2)
            self.assertEqual((summary["done"], summary["failed"], summary["attempted"]), (2, 0, 2))
            self.assertEqual(model.call_count, 2)
            self.assertEqual(len({id(connection) for connection in connections}), 2)
            self.assertTrue(all(connection is not db for connection in connections))
            events = db.execute("SELECT status,call_index FROM ai_usage_events WHERE operation_id=?",
                                (operation["id"],)).fetchall()
            self.assertEqual(len(events), 2)
            self.assertTrue(all(event["status"] == "success" for event in events))
            self.assertEqual({event["call_index"] for event in events}, {1, 2})
            log = db.execute("SELECT progress_log FROM ai_operations WHERE id=?", (operation["id"],)).fetchone()[0]
            self.assertIn("正在分析题目 1", log)
            self.assertIn("正在分析题目 2", log)
            self.assertTrue(progress_threads and all(thread == owner_thread for thread in progress_threads))

    def test_unexpected_future_failure_preserves_metadata_and_does_not_retry_forced_input(self):
        from concurrent.futures import Future, ThreadPoolExecutor

        self.question["solution"] = "原有解题步骤"
        self.save([self.question, dict(ready_question(), key="q1", no="2")])
        submitted = []

        class FailingPool(ThreadPoolExecutor):
            def submit(pool, fn, parent_key, subgroup):
                submitted.append(parent_key)
                if parent_key == "q0":
                    future = Future()
                    future.set_exception(RuntimeError("synthetic worker failure"))
                    return future
                return super().submit(fn, parent_key, subgroup)

        with self.app.app_context(), mock.patch("concurrent.futures.ThreadPoolExecutor", FailingPool), \
                mock.patch.object(a, "_exam_source_current", side_effect=self.bounded_source_check()), \
                mock.patch.object(analysis, "analyze_question", return_value=(result(), "")) as model:
            db = a.get_db()
            operation = a._start_ai_operation(2, "exam_analysis", "model-test", resource_key="exam:20")
            summary = a._exam_analyze_ready(db, operation, 20, "paper.pdf", "answers.pdf",
                                            ("url", "test-key", "model-test"), force_keys=("q0", "q1"))
        self.assertCountEqual(submitted, ["q0", "q1"])
        self.assertEqual(model.call_count, 1)
        self.assertEqual((summary["done"], summary["failed"], summary["attempted"]), (1, 1, 2))
        first, second = self.saved()
        self.assertEqual(first["analysis_status"], "failed")
        self.assertEqual(first["solution"], "原有解题步骤")
        self.assertIn("分析异常", first["analysis_reason"])
        self.assertEqual(second["analysis_status"], "done")

    def test_question_confirms_cannot_bypass_the_workbench_gate(self):
        self.save([self.question, dict(self.question, key="q1", no="2")])
        with mock.patch.object(a, "_ai_task_queue") as queue, \
                mock.patch.object(analysis, "analyze_question") as model:
            response = self.client.post("/exam/20/scope/confirm", json={"question_keys": ["q0", "q1"]},
                                        headers={"X-CSRF-Token": "analysis-token"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["analysis_queued"])
        queue.submit.assert_not_called()
        model.assert_not_called()

    def test_malformed_batch_result_marks_each_child_failed_once(self):
        mother = {"key": "p", "no": "1", "stem": "公共条件", "stem_confidence": 96,
                  "subquestions": [dict(self.question, key="p.1"), dict(self.question, key="p.2", no="2")]}
        self.save([mother])
        with self.app.app_context(), mock.patch.object(analysis, "analyze_question_batch", return_value=None) as model, \
                mock.patch.object(a, "_exam_source_current", side_effect=self.bounded_source_check()):
            db = a.get_db()
            operation = a._start_ai_operation(2, "exam_analysis", "model-test", resource_key="exam:20")
            summary = a._exam_analyze_ready(db, operation, 20, "paper.pdf", "answers.pdf",
                                            ("url", "test-key", "model-test"), force_keys=("p.1", "p.2"))
        self.assertEqual(model.call_count, 1)
        self.assertEqual((summary["failed"], summary["attempted"]), (2, 2))
        self.assertTrue(all(question["analysis_status"] == "failed" for question in self.saved()[0]["subquestions"]))

    def test_text_edits_invalidate_confidence_and_manual_metadata_is_protected(self):
        self.question.update(confirmed=True, inputs_confirmed=True, analysis_status="done")
        self.save([self.question])
        with mock.patch.object(a, "_ai_task_queue") as queue:
            self.assertEqual(self.edit("stem", "老师修正题干").status_code, 200)
        q = self.saved()[0]
        self.assertNotIn("stem_confidence", q)
        self.assertFalse(q["confirmed"])
        self.assertFalse(q["inputs_confirmed"])
        queue.submit.assert_not_called()
        self.assertEqual(self.edit("method_tags", ["分类讨论", "分类讨论"]).status_code, 200)
        q = self.saved()[0]
        self.assertEqual(q["method_tags"], ["分类讨论"])
        self.assertIn("method_tags", q["manual_metadata_fields"])

    def test_regeneration_cannot_bypass_missing_confidence(self):
        self.question.pop("answer_confidence")
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET scope_candidates=?,workspace_stage='content_review' WHERE id=20",
                       (json.dumps([self.question]),))
            db.commit()
        with mock.patch.object(a, "_ai_task_queue") as queue:
            response = self.client.post("/exam/20/scope/regenerate", json={"question_key": "q0"},
                                        headers={"X-CSRF-Token": "analysis-token"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("补齐", response.json["error"])
        queue.submit.assert_not_called()

    def test_batch_regeneration_expands_mother_into_subquestions(self):
        from tests import patch_sync_queue
        patch_sync_queue(self)
        mother = {"key": "q1", "no": "2", "stem": "阅读材料", "stem_confidence": 96,
                  "subquestions": [dict(self.question, key="q1.1", no="(1)"),
                                   dict(self.question, key="q1.2", no="(2)")]}
        with self.app.app_context():
            db = a.get_db()
            db.execute("UPDATE exams SET scope_candidates=?,workspace_stage='content_review' WHERE id=20",
                       (json.dumps([mother]),))
            db.commit()
        results = {"q1.1": (result(), ""), "q1.2": (result(), "")}
        with mock.patch.object(analysis, "analyze_question_batch", return_value=results) as batch:
            response = self.client.post("/exam/20/scope/regenerate", json={"question_keys": ["q1"]},
                                        headers={"X-CSRF-Token": "analysis-token"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(batch.call_count, 1)
        self.assertEqual([key for key, _ in batch.call_args.args[1]], ["q1.1", "q1.2"])

    def test_a_string_confirmation_cannot_accidentally_certify_inputs(self):
        with mock.patch.object(a, "_ai_task_queue") as queue:
            response = self.edit("confirmed", "false")
        self.assertEqual(response.status_code, 400)
        queue.submit.assert_not_called()
        self.assertNotIn("inputs_confirmed", self.saved()[0])

    def test_slow_analysis_does_not_overwrite_a_concurrent_answer_edit(self):
        def changing_answer(*args, **kwargs):
            q = self.saved()[0]
            q["answer"] = "老师修正后的答案"
            analysis.mark_edited(q, "answer")
            self.save([q])
            return result(), ""
        with self.app.app_context(), mock.patch.object(analysis, "analyze_question", side_effect=changing_answer):
            db = a.get_db()
            op = a._start_ai_operation(2, "exam_analysis", "model-test", resource_key="exam:20")
            db.execute("UPDATE ai_operations SET exam_id=20 WHERE id=?", (op["id"],))
            db.commit()
            summary = a._exam_analyze_ready(db, op, 20, "paper.pdf", "answers.pdf", ("url", "test-key", "model-test"))
        self.assertEqual(summary["stale"], 1)
        q = self.saved()[0]
        self.assertEqual(q["answer"], "老师修正后的答案")
        self.assertNotIn("solution", q)
        self.assertNotIn("answer_confidence", q)

    def test_live_status_and_template_show_both_tag_categories_and_separate_confidence(self):
        self.question.update(**result(), analysis_status="done", analysis_confidence=96)
        self.save([self.question])
        status = self.client.get("/exam/20/scope/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json["analysis_updates"][0]["method_tags"], ["等效变换", "守恒建模"])
        html = self.client.get("/exam/20").text
        self.assertIn('data-field="method_tags"', html)
        self.assertIn("核心方法论", html)
        self.assertIn("exam_analysis.js", html)
        self.assertIn("题干 96%", html)
        self.assertIn("答案 97%", html)


class ExamRecoveryTest(unittest.TestCase):
    """Test automatic recovery of interrupted exam tasks on service restart."""

    @classmethod
    def setUpClass(cls):
        """Save original paths before any test modifies them."""
        import config as cfg
        cls._orig_cfg_data_dir = cfg.DATA_DIR
        cls._orig_cfg_db_path = cfg.DB_PATH
        cls._orig_app_db_path = a.app.config.get("DB_PATH")
        cls._orig_db_module_path = db_module.DB_PATH

    @classmethod
    def tearDownClass(cls):
        """Restore original paths after all tests."""
        import config as cfg
        cfg.DATA_DIR = cls._orig_cfg_data_dir
        cfg.DB_PATH = cls._orig_cfg_db_path
        if cls._orig_app_db_path is not None:
            a.app.config["DB_PATH"] = cls._orig_app_db_path
        else:
            a.app.config.pop("DB_PATH", None)
        db_module.DB_PATH = cls._orig_db_module_path

    def test_interrupted_exam_scope_task_is_marked_for_recovery(self):
        """Verify that interrupted exam_scope tasks get status='interrupted'."""
        import config as cfg
        root = Path(tempfile.mkdtemp(prefix="gradelogy-exam-recovery-scope-"))
        db_path = str(root / "data.sqlite")
        cfg.DATA_DIR = str(root)
        cfg.DB_PATH = db_path
        a.app.config["DB_PATH"] = db_path
        db_module.DB_PATH = db_path
        a.app.config["TESTING"] = True
        a.app.config["UPLOAD_FOLDER"] = str(root / "uploads")
        try:
            with a.app.app_context():
                a.init_db(recover_interrupted=False)
                db = a.get_db()
                db.execute("INSERT INTO users(id,username,password_hash,role,display_name) VALUES(2,'t','x','teacher','T')")
                db.execute("INSERT INTO courses(id,name,teacher_id) VALUES(10,'C',2)")
                db.execute("INSERT INTO exams(id,course_id,title) VALUES(20,10,'E')")
                db.execute("INSERT INTO ai_operations(id,teacher_id,operation_type,exam_id,status,started_at) "
                           "VALUES(100,2,'exam_scope',20,'running',datetime('now'))")
                db.commit()
                a.close_db()

            # Simulate restart with recovery
            a.init_db(recover_interrupted=True)

            with a.app.app_context():
                db = a.get_db()
                row = db.execute("SELECT status,error FROM ai_operations WHERE id=100").fetchone()
                self.assertEqual(row["status"], "interrupted")
                self.assertIn("正在自动恢复", row["error"])
                a.close_db()
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_interrupted_exam_analysis_task_is_marked_for_recovery(self):
        """Verify that interrupted exam_analysis tasks get status='interrupted'."""
        import config as cfg
        root = Path(tempfile.mkdtemp(prefix="gradelogy-exam-recovery-analysis-"))
        db_path = str(root / "data.sqlite")
        cfg.DATA_DIR = str(root)
        cfg.DB_PATH = db_path
        a.app.config["DB_PATH"] = db_path
        db_module.DB_PATH = db_path
        a.app.config["TESTING"] = True
        a.app.config["UPLOAD_FOLDER"] = str(root / "uploads")
        try:
            with a.app.app_context():
                a.init_db(recover_interrupted=False)
                db = a.get_db()
                db.execute("INSERT INTO users(id,username,password_hash,role,display_name) VALUES(2,'t','x','teacher','T')")
                db.execute("INSERT INTO courses(id,name,teacher_id) VALUES(10,'C',2)")
                db.execute("INSERT INTO exams(id,course_id,title) VALUES(20,10,'E')")
                db.execute("INSERT INTO ai_operations(id,teacher_id,operation_type,exam_id,status,started_at) "
                           "VALUES(101,2,'exam_analysis',20,'queued',datetime('now'))")
                db.commit()
                a.close_db()

            a.init_db(recover_interrupted=True)

            with a.app.app_context():
                db = a.get_db()
                row = db.execute("SELECT status,error FROM ai_operations WHERE id=101").fetchone()
                self.assertEqual(row["status"], "interrupted")
                self.assertIn("正在自动恢复", row["error"])
                a.close_db()
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_other_tasks_still_marked_failed(self):
        """Verify that non-exam tasks are still marked as failed."""
        import config as cfg
        root = Path(tempfile.mkdtemp(prefix="gradelogy-exam-recovery-other-"))
        db_path = str(root / "data.sqlite")
        cfg.DATA_DIR = str(root)
        cfg.DB_PATH = db_path
        a.app.config["DB_PATH"] = db_path
        db_module.DB_PATH = db_path
        a.app.config["TESTING"] = True
        a.app.config["UPLOAD_FOLDER"] = str(root / "uploads")
        try:
            with a.app.app_context():
                a.init_db(recover_interrupted=False)
                db = a.get_db()
                db.execute("INSERT INTO users(id,username,password_hash,role,display_name) VALUES(2,'t','x','teacher','T')")
                db.execute("INSERT INTO ai_operations(id,teacher_id,operation_type,submission_id,status,started_at) "
                           "VALUES(102,2,'grade',999,'running',datetime('now'))")
                db.commit()
                a.close_db()

            a.init_db(recover_interrupted=True)

            with a.app.app_context():
                db = a.get_db()
                row = db.execute("SELECT status,error FROM ai_operations WHERE id=102").fetchone()
                self.assertEqual(row["status"], "failed")
                self.assertIn("重新提交", row["error"])
                a.close_db()
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
