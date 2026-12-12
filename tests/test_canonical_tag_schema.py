"""Canonical-tag tables are additive and keep raw source assignments intact."""
import sqlite3

import pytest

from utilities.schema_migrations import MIGRATIONS, apply_pending


def _legacy_db():
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE system_bank_papers(
            id INTEGER PRIMARY KEY,subject TEXT NOT NULL,content_hash TEXT NOT NULL);
        CREATE TABLE system_bank_questions(
            id INTEGER PRIMARY KEY,paper_id INTEGER NOT NULL,source_key TEXT NOT NULL,
            FOREIGN KEY(paper_id) REFERENCES system_bank_papers(id));
        CREATE TABLE system_bank_question_tags(
            question_id INTEGER,part_key TEXT,tag TEXT,category TEXT,
            PRIMARY KEY(question_id,part_key,tag));
        INSERT INTO system_bank_question_tags VALUES(101,'q0.1','词形转换','');
        INSERT INTO users VALUES(1);
        INSERT INTO system_bank_papers VALUES(10,'英语','sha256:source-v1');
        INSERT INTO system_bank_questions VALUES(101,10,'q0');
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
    migration = MIGRATIONS[-1]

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
    apply_pending(db, (MIGRATIONS[-1],))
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
    apply_pending(db, (MIGRATIONS[-1],))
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
    db.close()


def test_canonical_ids_can_be_snapshotted_across_catalog_versions():
    db = _legacy_db()
    apply_pending(db, (MIGRATIONS[-1],))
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
