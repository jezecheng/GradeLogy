"""Canonical-tag tables are additive and keep raw source assignments intact."""
import json
import sqlite3
from unittest import mock

import pytest

from utilities.schema_migrations import MIGRATIONS, apply_pending
from utilities import english_tag_catalog, english_tag_review


def _migration(version):
    return next(item for item in MIGRATIONS if item.version == version)


def _legacy_db():
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY,role TEXT NOT NULL,active INTEGER NOT NULL);
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY,subject TEXT NOT NULL,content_hash TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',year INTEGER NOT NULL DEFAULT 2026,
            exam_type TEXT NOT NULL DEFAULT '',workflow_status TEXT NOT NULL DEFAULT 'ready');
        CREATE TABLE system_bank_questions(
            id INTEGER PRIMARY KEY,paper_id INTEGER NOT NULL,source_key TEXT NOT NULL,
            ordinal INTEGER NOT NULL DEFAULT 1,question_no TEXT NOT NULL DEFAULT '',question_json TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY(paper_id) REFERENCES system_bank_papers(id));
        CREATE TABLE system_bank_question_tags(
            question_id INTEGER,part_key TEXT,tag TEXT,category TEXT,
        PRIMARY KEY(question_id,part_key,tag));
        INSERT INTO system_bank_question_tags VALUES(101,'q0.1','词形转换','');
        INSERT INTO users VALUES(1,'admin',1);
        INSERT INTO system_bank_papers(id,subject,content_hash,title,year,exam_type,workflow_status)
            VALUES(10,'英语','sha256:source-v1','合成英语一模',2026,'一模','ready');
        INSERT INTO system_bank_questions(id,paper_id,source_key,ordinal,question_no,question_json)
            VALUES(101,10,'q0',1,'IV',
            '{"key":"q0","no":"IV","stem":"Complete the sentences with the given words in suitable forms.","tags":["词性转换"],"subquestions":[{"key":"q0.1","no":"44","source_no":"44","stem":"Several ________ were used as evidence. (proof)","answer":"proofs","solution":"Several 后用复数。","tags":["名词复数","词形转换"],"method_tags":[],"subquestions":[]},{"key":"q0.2","no":"45","source_no":"45","stem":"The bridge ________ yesterday. (build)","answer":"was built","solution":"一般过去时被动语态。","tags":["被动语态"],"method_tags":[],"subquestions":[]}]}');
    """)
    return db


def _seed_draft_catalog(db):
    db.execute("INSERT INTO canonical_tag_catalog_versions(subject,version,status) "
               "VALUES('英语','en-v1','draft')")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,score_eligible,catalog_version)
        VALUES('en.format.given_word_form_fill','英语','question_format','给词适当形式填空',0,'en-v1')""")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,parent_id,score_eligible,catalog_version)
        VALUES('en.concept.morphology','英语','concept','英语词汇形态变化',NULL,0,'en-v1')""")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,parent_id,score_eligible,catalog_version)
        VALUES('en.concept.morphology.noun_plural','英语','concept','名词复数',
               'en.concept.morphology',1,'en-v1')""")
    db.commit()


def test_v20_adds_empty_canonical_review_tables_without_backfill_or_raw_tag_changes():
    db = _legacy_db()
    before = db.execute("SELECT * FROM system_bank_question_tags").fetchall()
    migration = _migration(20)

    assert migration.version == 20
    assert apply_pending(db, (migration,)) == [20]
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"canonical_tag_catalog_versions", "canonical_tag_entries",
            "canonical_tag_aliases", "system_bank_canonical_tag_assignments"} <= tables
    assert db.execute("SELECT * FROM system_bank_question_tags").fetchall() == before
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_catalog_versions").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_entries").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_aliases").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0] == 0
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_relation_keeps_tag_role_and_source_revision_distinct():
    db = _legacy_db()
    apply_pending(db, (_migration(20),))
    _seed_draft_catalog(db)
    base = ("英语",101,"q0","q0.1","词形转换","",None,"en-v1","sha256:source-v1")
    db.executemany("""INSERT INTO system_bank_canonical_tag_assignments
        (subject,question_id,source_key,part_key,raw_tag,raw_category,tag_role,
         canonical_id,catalog_version,source_revision,state)
        VALUES(?,?,?,?,?,?,?,?,?,?, 'pending_review')""", [
            (*base[:6],"question_format","en.format.given_word_form_fill",*base[7:]),
            (*base[:6],"concept","en.concept.morphology.noun_plural",*base[7:]),
        ])
    db.commit()
    rows = db.execute(
        "SELECT raw_tag,tag_role,canonical_id,source_revision,state "
        "FROM system_bank_canonical_tag_assignments ORDER BY tag_role").fetchall()
    assert rows == [
        ("词形转换","concept","en.concept.morphology.noun_plural","sha256:source-v1","pending_review"),
        ("词形转换","question_format","en.format.given_word_form_fill","sha256:source-v1","pending_review"),
    ]
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_reviewed_concept_assignments").fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO system_bank_canonical_tag_assignments
            (subject,question_id,source_key,part_key,raw_tag,raw_category,tag_role,
             canonical_id,catalog_version,source_revision,state)
            VALUES('英语',101,'q0','q0.1','词形转换','','concept',
                   'en.concept.morphology.noun_plural','en-v1','sha256:source-v1','pending_review')""")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO system_bank_canonical_tag_assignments
            (subject,question_id,source_key,part_key,raw_tag,tag_role,catalog_version,
             source_revision,state)
            VALUES('英语',101,'q0','q0.1','词形转换','concept','en-v1','sha256:source-v1','approved')""")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""UPDATE system_bank_canonical_tag_assignments
            SET state='approved',reviewer_id=1,reviewed_at='2026-12-12',
                evidence_quote='proof → proofs'
            WHERE tag_role='concept'""")
    db.execute("""UPDATE canonical_tag_catalog_versions SET status='approved',approved_by=1,
        approved_at='2026-12-12' WHERE subject='英语' AND version='en-v1'""")
    db.execute("UPDATE canonical_tag_entries SET status='approved' WHERE catalog_version='en-v1'")
    db.execute("""UPDATE system_bank_canonical_tag_assignments
        SET state='approved',reviewer_id=1,reviewed_at='2026-12-12',
            evidence_quote='proof → proofs'
        WHERE tag_role='concept'""")
    assert db.execute(
        "SELECT canonical_id,tag_role,source_revision FROM canonical_tag_reviewed_concept_assignments"
    ).fetchall() == [("en.concept.morphology.noun_plural","concept","sha256:source-v1")]
    db.close()


def test_approved_aliases_require_reviewer_and_cannot_conflict_within_dimension():
    db = _legacy_db()
    apply_pending(db, (_migration(20),))
    _seed_draft_catalog(db)
    pending = db.execute("""INSERT INTO canonical_tag_aliases
        (subject,dimension,alias,normalized_alias,canonical_id,catalog_version)
        VALUES('英语','concept','名词复数变化','mingcifushu',
               'en.concept.morphology.noun_plural','en-v1')""")
    alias_id = pending.lastrowid
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE canonical_tag_aliases SET status='approved' WHERE id=?", (alias_id,))
    db.rollback()
    db.execute("""UPDATE canonical_tag_catalog_versions SET status='approved',approved_by=1,
        approved_at='2026-12-12' WHERE subject='英语' AND version='en-v1'""")
    db.execute("UPDATE canonical_tag_entries SET status='approved' WHERE catalog_version='en-v1'")
    db.execute("""INSERT INTO canonical_tag_aliases
        (subject,dimension,alias,normalized_alias,canonical_id,catalog_version,
         status,evidence,reviewer_id,reviewed_at)
        VALUES('英语','concept','名词复数变化','mingcifushu',
               'en.concept.morphology.noun_plural','en-v1','approved','审核确认同义表达',1,'2026-12-12 10:00:00')""")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO canonical_tag_aliases
            (subject,dimension,alias,normalized_alias,canonical_id,catalog_version,
             status,evidence,reviewer_id,reviewed_at)
            VALUES('英语','concept','名词复数的变化','mingcifushu',
                   'en.concept.morphology.noun_plural','en-v1','approved','另一个表达',1,'2026-12-12 10:00:00')""")
    db.close()


def test_canonical_ids_can_be_snapshotted_across_catalog_versions():
    db = _legacy_db()
    apply_pending(db, (_migration(20),))
    _seed_draft_catalog(db)
    db.execute("INSERT INTO canonical_tag_catalog_versions(subject,version) VALUES('英语','en-v2')")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,score_eligible,catalog_version)
        VALUES('en.concept.morphology','英语','concept','英语词汇形态变化',0,'en-v2')""")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,parent_id,score_eligible,catalog_version)
        VALUES('en.concept.morphology.noun_plural','英语','concept','名词复数',
               'en.concept.morphology',1,'en-v2')""")
    db.execute("""INSERT INTO canonical_tag_entries
        (canonical_id,subject,dimension,label,score_eligible,catalog_version)
        VALUES('en.concept.v2_only','英语','concept','仅 v2 概念',0,'en-v2')""")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO system_bank_canonical_tag_assignments
            (subject,question_id,source_key,part_key,raw_tag,tag_role,canonical_id,
             catalog_version,source_revision)
            VALUES('英语',101,'q0','q0.1','新标签','concept','en.concept.v2_only',
                   'en-v1','sha256:source-v1')""")
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_entries WHERE canonical_id=?",
                      ("en.concept.morphology.noun_plural",)).fetchone()[0] == 2
    db.close()


def test_v21_adds_model_suggestions_and_teacher_review_events_without_backfill():
    db = _legacy_db()
    assert apply_pending(db, (_migration(20), _migration(21))) == [20,21]
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_suggestions").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_assignment_reviews").fetchone()[0] == 0
    assert apply_pending(db, (_migration(21),)) == []
    db.close()


def test_model_suggestions_are_candidates_until_teacher_decision():
    db = _legacy_db()
    apply_pending(db, (_migration(20),_migration(21)))
    _seed_draft_catalog(db)
    assignment_id=db.execute("""INSERT INTO system_bank_canonical_tag_assignments
        (subject,question_id,source_key,part_key,raw_tag,raw_category,tag_role,
         canonical_id,catalog_version,source_revision,state)
        VALUES('英语',101,'q0','q0.1','名词复数','','concept',NULL,'en-v1',
               'sha256:source-v1','pending_review')""").lastrowid
    suggestion_id=db.execute("""INSERT INTO system_bank_canonical_tag_suggestions
        (assignment_id,subject,catalog_version,candidate_id,candidate_dimension,
         confidence,evidence_quote,rationale,model,prompt_version,generated_by)
        VALUES(?, '英语','en-v1','en.concept.morphology.noun_plural','concept',
               0.93,'proof → proofs','答案表明复数形式','mock-model','en-tag-suggest-v1',1)""",
        (assignment_id,)).lastrowid
    db.commit()
    assert db.execute("SELECT state,canonical_id FROM system_bank_canonical_tag_assignments")\
        .fetchone() == ("pending_review",None)
    assert db.execute("SELECT status,candidate_id FROM system_bank_canonical_tag_suggestions")\
        .fetchone() == ("pending","en.concept.morphology.noun_plural")

    db.execute("""UPDATE canonical_tag_catalog_versions SET status='approved',approved_by=1,
        approved_at='2026-12-12' WHERE subject='英语' AND version='en-v1'""")
    db.execute("UPDATE canonical_tag_entries SET status='approved' WHERE catalog_version='en-v1'")
    db.execute("""UPDATE system_bank_canonical_tag_assignments SET
        state='approved',canonical_id='en.concept.morphology.noun_plural',reviewer_id=1,
        reviewed_at='2026-12-12',evidence_quote='proof → proofs' WHERE id=?""", (assignment_id,))
    db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='accepted',
        reviewer_id=1,reviewed_at='2026-12-12' WHERE id=?""", (suggestion_id,))
    db.execute("""INSERT INTO canonical_tag_assignment_reviews
        (assignment_id,suggestion_id,reviewer_id,decision,target_id,target_dimension,
         evidence_quote,note)
        VALUES(?,?,1,'approve','en.concept.morphology.noun_plural','concept',
               'proof → proofs','教师确认候选')""", (assignment_id,suggestion_id))
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments "
                      "WHERE state='approved'").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_suggestions "
                      "WHERE status='accepted'").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_assignment_reviews "
                      "WHERE decision='approve'").fetchone()[0] == 1
    assert db.execute("SELECT tag FROM system_bank_question_tags").fetchone()[0] == "词形转换"
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_reviewed_concept_assignments").fetchone()[0] == 1
    db.close()


def test_user_approved_catalog_publishes_once_without_creating_aliases_or_assignments():
    db=_legacy_db()
    apply_pending(db,(_migration(20),_migration(21)))
    catalog=english_tag_catalog.load_catalog()
    assert catalog["status"]=="approved"
    published=english_tag_review.publish_approved_catalog(db,catalog,reviewer_id=1)
    db.commit()
    assert published["version"]==catalog["version"]
    assert published["entry_count"]==30 and published["alias_count"]==0
    assert db.execute("SELECT status,approved_by FROM canonical_tag_catalog_versions "
                      "WHERE subject='英语' AND version=?",(catalog["version"],)).fetchone()==("approved",1)
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_entries WHERE subject='英语' "
                      "AND catalog_version=? AND status='approved'",(catalog["version"],)).fetchone()[0]==30
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_aliases").fetchone()[0]==0
    assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==0
    second=english_tag_review.publish_approved_catalog(db,catalog,reviewer_id=1)
    assert second["already_installed"] is True
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_entries").fetchone()[0]==30
    db.close()


def test_sync_builds_pending_leaf_assignments_without_rewriting_raw_tags():
    db=_legacy_db()
    apply_pending(db,(_migration(20),_migration(21)))
    catalog=english_tag_catalog.load_catalog()
    english_tag_review.publish_approved_catalog(db,catalog,reviewer_id=1)
    db.executemany("INSERT INTO system_bank_question_tags VALUES(101,?,?,?)",[
        ("q0","词性转换",""),("q0.2","被动语态","knowledge")])
    raw_before=db.execute("SELECT * FROM system_bank_question_tags ORDER BY part_key,tag").fetchall()

    first=english_tag_review.sync_english_assignments(db,catalog["version"])
    second=english_tag_review.sync_english_assignments(db,catalog["version"])
    db.commit()
    assert first=={"source_assignment_count":3,"inserted_count":3,"existing_count":0}
    assert second=={"source_assignment_count":3,"inserted_count":0,"existing_count":3}
    assert db.execute("SELECT * FROM system_bank_question_tags ORDER BY part_key,tag").fetchall()==raw_before
    child_id=db.execute("SELECT id FROM system_bank_canonical_tag_assignments WHERE part_key='q0.1'").fetchone()[0]
    page=english_tag_review.list_review_queue(db,state="pending_review",catalog_version=catalog["version"])
    child=next(item for item in page["items"] if item["id"]==child_id)
    assert child["target_part"]["tags"]==["名词复数","词形转换"]
    assert child["mother_context"]["role"]=="reference_only"
    assert "词性转换" not in json.dumps(child["mother_context"],ensure_ascii=False)
    assert "被动语态" not in json.dumps(child["target_part"],ensure_ascii=False)
    db.close()


def test_ai_suggestions_are_candidate_only_until_teacher_accepts_them(monkeypatch):
    db=_legacy_db()
    apply_pending(db,(_migration(20),_migration(21)))
    catalog=english_tag_catalog.load_catalog()
    english_tag_review.publish_approved_catalog(db,catalog,reviewer_id=1)
    english_tag_review.sync_english_assignments(db,catalog["version"])
    db.commit()
    assignment_id=db.execute("SELECT id FROM system_bank_canonical_tag_assignments "
                             "WHERE part_key='q0.1'").fetchone()[0]
    captured={}
    output={"items":[{"assignment_id":assignment_id,"suggestions":[{
        "canonical_id":"en.concept.morphology.noun_plural","dimension":"concept",
        "confidence":0.94,"evidence_quote":"proofs","rationale":"several 要求可数名词复数"}],
        "new_concept_proposal":None,"no_match_reason":"","uncertainties":[]}]}
    def fake_chat(*args,**kwargs):
        captured["prompt"]=args[3][0]["text"]
        return json.dumps(output,ensure_ascii=False),"stop",""
    monkeypatch.setattr(english_tag_review.llm,"chat",fake_chat)

    generated=english_tag_review.generate_candidate_suggestions(
        db,[assignment_id],catalog_version=catalog["version"],
        endpoint=("https://offline.example/v1","unused","mock-model"),generated_by=1)
    db.commit()
    assert generated=={"assignment_count":1,"suggestion_count":1,"model":"mock-model"}
    assert "reference_only" in captured["prompt"]
    assert "被动语态" not in captured["prompt"]
    assert db.execute("SELECT state,canonical_id FROM system_bank_canonical_tag_assignments "
                      "WHERE id=?",(assignment_id,)).fetchone()==("pending_review",None)
    suggestion=db.execute("SELECT id,status,candidate_id FROM system_bank_canonical_tag_suggestions "
                          "WHERE assignment_id=?",(assignment_id,)).fetchone()
    assert suggestion[1:]==("pending","en.concept.morphology.noun_plural")
    assert english_tag_review.record_teacher_decision(
        db,assignment_id=assignment_id,suggestion_id=suggestion[0],reviewer_id=1,
        action="approve",note="核对题干和答案")=={
            "assignment_id":assignment_id,"action":"approve",
            "canonical_id":"en.concept.morphology.noun_plural","tag_role":"concept"}
    db.commit()
    assert db.execute("SELECT state,canonical_id FROM system_bank_canonical_tag_assignments "
                      "WHERE id=?",(assignment_id,)).fetchone()==(
                          "approved","en.concept.morphology.noun_plural")
    assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags "
                      "WHERE tag='词形转换'").fetchone()[0]==1
    assert db.execute("SELECT COUNT(*) FROM canonical_tag_assignment_reviews "
                      "WHERE assignment_id=? AND decision='approve'",(assignment_id,)).fetchone()[0]==1
    db.close()
