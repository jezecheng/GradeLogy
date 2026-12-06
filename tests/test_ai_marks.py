# -*- coding: utf-8 -*-
"""AI 厂商/模型标记的单元测试：目录、归一化、增删、去重与旧考试回填。"""
import json
import sqlite3
import unittest
from pathlib import Path

from db import _backfill_exam_ai_marks
from utilities import ai_marks

PROJECT_ROOT = Path(ai_marks.__file__).resolve().parents[1]
LOGO_DIR = PROJECT_ROOT / "static" / "ai-logos"


class CatalogTest(unittest.TestCase):
    def test_vendor_catalog_is_complete_and_unique(self):
        ids = [vendor["id"] for vendor in ai_marks.AI_VENDORS]
        self.assertEqual(len(ids), len(set(ids)))
        for vendor in ai_marks.AI_VENDORS:
            self.assertTrue(vendor["name"], vendor["id"])
            self.assertTrue(vendor["models"], vendor["id"])
            self.assertTrue((LOGO_DIR / vendor["logo"]).is_file(), vendor["logo"])
        self.assertTrue((LOGO_DIR / "generic.svg").is_file())

    def test_vendor_id_maps_ids_aliases_and_model_hints(self):
        cases = {
            "openai": "openai", "GPT": "openai", "gpt-5": "openai",
            "anthropic": "anthropic", "Claude Sonnet 4.5": "anthropic",
            "Google": "google", "gemini-3-pro": "google",
            "deepseek": "deepseek", "DeepSeek V4": "deepseek",
            "通义千问": "alibaba", "qwen3-max": "alibaba",
            "kimi": "moonshot", "Kimi K3": "moonshot",
            "glm-5": "zhipu", "chatglm": "zhipu",
            "豆包": "bytedance", "doubao-1.5": "bytedance",
            "文心一言": "baidu", "ernie-5": "baidu",
            "混元": "tencent", "hunyuan": "tencent",
            "abab6.5": "minimax", "MiniMax M3": "minimax",
            "grok-4": "xai", "llama 4": "meta", "mixtral": "mistral",
            "unknown-model": "other", "": "",
        }
        for value, expected in cases.items():
            self.assertEqual(ai_marks.vendor_id(value), expected, value)


class MakeMarkTest(unittest.TestCase):
    def test_make_mark_fills_vendor_logo_and_time(self):
        mark = ai_marks.make_mark("google", "google/gemini-3-pro", by="  tester ")
        self.assertEqual(mark["vendor"], "google")
        self.assertEqual(mark["vendor_name"], "Google")
        self.assertEqual(mark["logo"], "gemini.svg")
        self.assertEqual(mark["model"], "gemini-3-pro")
        self.assertEqual(mark["source"], "manual")
        self.assertEqual(mark["by"], "tester")
        self.assertTrue(mark["at"])

    def test_make_mark_infers_vendor_and_defaults_unknown(self):
        self.assertEqual(ai_marks.make_mark(model="Gemini 3 Pro")["vendor"], "google")
        unknown = ai_marks.make_mark(model="神秘模型")
        self.assertEqual((unknown["vendor"], unknown["logo"]), ("other", "generic.svg"))
        self.assertEqual(ai_marks.make_mark("", "") , None)

    def test_make_mark_normalises_source(self):
        mark = ai_marks.make_mark("openai", "GPT-5", source="review")
        self.assertEqual(mark["source"], "review")
        self.assertEqual(ai_marks.make_mark("openai", "GPT-5", source="bogus")["source"], "manual")


class NormalizeTest(unittest.TestCase):
    def test_empty_and_invalid_inputs(self):
        for raw in (None, "", "   ", "not json", "{}", {"model": "GPT-5"}, 42):
            self.assertEqual(ai_marks.normalize(raw), [], raw)

    def test_normalize_dedupes_and_accepts_legacy_items(self):
        raw = [
            {"vendor": "google", "model": "Gemini 3 Pro", "source": "review", "by": "bot"},
            {"vendor": "google", "model": "gemini-3-pro"},          # 与上一条同模型
            "gemini-3-flash",                                        # 旧格式
            None,                                                    # 跳过
            {"vendor": "openai"},                                    # 无模型，跳过
        ]
        marks = ai_marks.normalize(raw)
        self.assertEqual([mark["model"] for mark in marks], ["Gemini 3 Pro", "gemini-3-flash"])
        self.assertEqual(marks[0]["source"], "review")
        self.assertEqual(marks[0]["by"], "bot")
        self.assertEqual(marks[1]["vendor"], "google")

    def test_normalize_accepts_json_text_and_tuple(self):
        text = ai_marks.dump([ai_marks.make_mark("anthropic", "Claude Opus 4.5")])
        self.assertEqual(ai_marks.normalize(text)[0]["vendor"], "anthropic")
        self.assertEqual(ai_marks.normalize(("grok-4",))[0]["vendor"], "xai")

    def test_dump_round_trips_without_escaping_chinese(self):
        marks = ai_marks.normalize([{"vendor": "baidu", "model": "ERNIE 5.0"}])
        text = ai_marks.dump(marks)
        self.assertIn("ERNIE 5.0", text)
        self.assertEqual(ai_marks.normalize(text), marks)


class AddRemoveTest(unittest.TestCase):
    def test_add_appends_and_marks_source(self):
        marks, changed = ai_marks.add([], vendor="anthropic", model="Claude Opus 4.5",
                                      source="review", by="gemini")
        self.assertTrue(changed)
        self.assertEqual(marks[0]["source"], "review")
        self.assertEqual(marks[0]["by"], "gemini")

    def test_add_keeps_multiple_models_of_one_vendor(self):
        marks, _ = ai_marks.add([], vendor="google", model="Gemini 3 Pro")
        marks, changed = ai_marks.add(marks, vendor="google", model="Gemini 3 Flash")
        self.assertTrue(changed)
        self.assertEqual(len(marks), 2)

    def test_add_dedupes_ignoring_case_space_and_hyphen(self):
        marks, _ = ai_marks.add([], vendor="google", model="Gemini 3 Pro")
        again, changed = ai_marks.add(marks, vendor="google", model="gemini-3-pro")
        self.assertFalse(changed)
        self.assertEqual(again, marks)

    def test_add_same_model_name_under_different_vendors(self):
        marks, _ = ai_marks.add([], vendor="openai", model="shared-model")
        marks, changed = ai_marks.add(marks, vendor="google", model="shared-model")
        self.assertTrue(changed)
        self.assertEqual(len(marks), 2)

    def test_add_without_model_is_noop(self):
        marks, changed = ai_marks.add([], vendor="openai", model="")
        self.assertFalse(changed)
        self.assertEqual(marks, [])

    def test_remove_by_exact_prefix_and_model_only(self):
        marks = ai_marks.normalize([
            {"vendor": "google", "model": "Gemini 3 Pro"},
            {"vendor": "google", "model": "Gemini 3 Flash"},
            {"vendor": "openai", "model": "GPT-5"},
        ])
        kept, removed = ai_marks.remove(marks, vendor="google", model="google/gemini-3-pro")
        self.assertTrue(removed)
        self.assertEqual([mark["model"] for mark in kept], ["Gemini 3 Flash", "GPT-5"])
        kept, removed = ai_marks.remove(kept, model="gemini 3 flash")
        self.assertTrue(removed)
        self.assertEqual([mark["model"] for mark in kept], ["GPT-5"])

    def test_remove_missing_is_false(self):
        marks = ai_marks.normalize([{"vendor": "openai", "model": "GPT-5"}])
        kept, removed = ai_marks.remove(marks, vendor="openai", model="GPT-4o")
        self.assertFalse(removed)
        self.assertEqual(kept, marks)
        self.assertEqual(ai_marks.remove("not json", model="GPT-5"), ([], False))


class SelectionTest(unittest.TestCase):
    def test_split_selection(self):
        self.assertEqual(ai_marks.split_selection("openai|GPT-5"), ("openai", "GPT-5"))
        self.assertEqual(ai_marks.split_selection(" openai | GPT-5 "), ("openai", "GPT-5"))
        self.assertEqual(ai_marks.split_selection("openai"), ("openai", ""))
        self.assertEqual(ai_marks.split_selection(None), ("", ""))

    def test_is_catalog_model_accepts_aliases_and_case(self):
        self.assertTrue(ai_marks.is_catalog_model("google", "Gemini 3 Pro"))
        self.assertTrue(ai_marks.is_catalog_model("google", "gemini 3 pro"))
        self.assertTrue(ai_marks.is_catalog_model("Claude", "claude opus 4.5"))
        self.assertFalse(ai_marks.is_catalog_model("google", "拼错的模型"))
        self.assertFalse(ai_marks.is_catalog_model("unknown", "GPT-5"))
        self.assertFalse(ai_marks.is_catalog_model("google", ""))

    def test_source_label(self):
        self.assertEqual(ai_marks.source_label({"source": "manual"}), "手动标记")
        self.assertEqual(ai_marks.source_label({"source": "review"}), "答案核对")
        self.assertEqual(ai_marks.source_label({}), "标记")


class ExamBackfillTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE exams(id INTEGER PRIMARY KEY, scope_candidates TEXT)")
        self.addCleanup(self.con.close)

    def _insert(self, row_id, raw):
        payload = raw if isinstance(raw, str) or raw is None else json.dumps(raw, ensure_ascii=False)
        self.con.execute("INSERT INTO exams(id,scope_candidates) VALUES(?,?)", (row_id, payload))

    def test_backfills_mother_and_subquestion_without_touching_other_fields(self):
        self._insert(1, [
            {"key": "q1", "no": "1", "stem": "题干", "tags": ["力学"],
             "subquestions": [{"key": "q1.1", "no": "(1)", "stem": "小问"}]},
            {"key": "q2", "no": "2", "ai_marks": [{"vendor": "google", "model": "Gemini 3 Pro"}]},
            "not-a-dict",
        ])
        _backfill_exam_ai_marks(self.con)
        row = json.loads(self.con.execute(
            "SELECT scope_candidates FROM exams WHERE id=1").fetchone()[0])
        self.assertEqual(row[0]["ai_marks"], [])
        self.assertEqual(row[0]["subquestions"][0]["ai_marks"], [])
        self.assertEqual(row[0]["tags"], ["力学"])
        self.assertEqual(row[1]["ai_marks"], [{"vendor": "google", "model": "Gemini 3 Pro"}])
        self.assertEqual(row[2], "not-a-dict")

    def test_bad_json_is_left_untouched(self):
        self._insert(1, "not json")
        self._insert(2, "{}")
        self._insert(3, None)
        _backfill_exam_ai_marks(self.con)
        rows = dict(self.con.execute("SELECT id, scope_candidates FROM exams").fetchall())
        self.assertEqual(rows[1], "not json")
        self.assertEqual(rows[2], "{}")
        self.assertIsNone(rows[3])

    def test_idempotent_once_all_questions_are_filled(self):
        self._insert(1, [{"key": "q1", "no": "1", "ai_marks": [],
                          "subquestions": [{"key": "q1.1", "no": "(1)", "ai_marks": []}]}])
        _backfill_exam_ai_marks(self.con)
        first = self.con.execute("SELECT scope_candidates FROM exams WHERE id=1").fetchone()[0]
        _backfill_exam_ai_marks(self.con)
        second = self.con.execute("SELECT scope_candidates FROM exams WHERE id=1").fetchone()[0]
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
