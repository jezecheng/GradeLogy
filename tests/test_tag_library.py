"""Semantic tag reuse is candidate-constrained and never mutates drafts."""
import json
from unittest import mock

import app as a
from utilities import llm, tag_library


def test_exact_label_reuses_existing_canonical_without_model(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO tags(tag,category,ref_count) VALUES('现在完成时','knowledge',3)")
        db.commit()
        with mock.patch.object(llm, "chat") as chat:
            tags, methods, resolution = tag_library.resolve_tags(
                db, ["现在完成时"], ["语境推断"], "英语",
                ("https://offline.example/v1", "synthetic", "mock-model"))
        assert tags == ["现在完成时"]
        assert methods == ["语境推断"]
        assert resolution[0]["status"] == "matched" and resolution[0]["tag_id"] > 0
        assert resolution[1]["status"] == "new"
        assert db.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 1
        chat.assert_not_called()


def test_semantic_candidate_match_accepts_only_a_candidate_id_and_does_not_persist_draft(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        tag_id = db.execute("INSERT INTO tags(tag,category,ref_count) VALUES('现在完成时','knowledge',2)").lastrowid
        db.commit()
        response = {"matches": [{"proposal_key": "knowledge:0", "decision": "reuse",
                                 "canonical_id": tag_id, "canonical_label": "现在完成时",
                                 "confidence": 96, "reason": "表达的时态概念相同"}]}
        with mock.patch.object(llm, "chat", return_value=(json.dumps(response), "stop", "")) as chat:
            tags, _methods, resolution = tag_library.resolve_tags(
                db, ["现在完成时态"], [], "英语",
                ("https://offline.example/v1", "synthetic", "mock-model"))
        assert tags == ["现在完成时"]
        assert resolution[0]["status"] == "matched" and resolution[0]["raw"] == "现在完成时态"
        payload = json.loads(chat.call_args.args[3][1]["text"])
        candidate_ids = [item["id"] for item in payload["proposals"][0]["candidates"]]
        assert tag_id in candidate_ids
        assert db.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM tag_aliases").fetchone()[0] == 0


def test_model_cannot_return_an_out_of_set_tag_id(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        tag_id = db.execute("INSERT INTO tags(tag,category,ref_count) VALUES('现在完成时','knowledge',2)").lastrowid
        db.commit()
        response = {"matches": [{"proposal_key": "knowledge:0", "decision": "reuse",
                                 "canonical_id": tag_id + 999, "confidence": 99,
                                 "reason": "untrusted ID"}]}
        with mock.patch.object(llm, "chat", return_value=(json.dumps(response), "stop", "")):
            tags, _methods, resolution = tag_library.resolve_tags(
                db, ["时态持续"], [], "英语",
                ("https://offline.example/v1", "synthetic", "mock-model"))
        assert tags == ["时态持续"]
        assert resolution[0]["status"] == "new" and resolution[0]["tag_id"] is None


def test_published_alias_lookup_is_subject_and_category_scoped(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        tag_id = db.execute("INSERT INTO tags(tag,category,ref_count) VALUES('现在完成时','knowledge',2)").lastrowid
        db.execute("INSERT INTO tag_aliases(alias,tag_id,category,subject) VALUES('持续时态',?,'knowledge','英语')",
                   (tag_id,))
        db.commit()
        with mock.patch.object(llm, "chat") as chat:
            english, _, _ = tag_library.resolve_tags(db, ["持续时态"], [], "英语", ("", "", ""))
            physics, _, physics_resolution = tag_library.resolve_tags(
                db, ["持续时态"], [], "物理", ("", "", ""))
        assert english == ["现在完成时"]
        assert physics == ["持续时态"] and physics_resolution[0]["status"] == "new"
        chat.assert_not_called()
