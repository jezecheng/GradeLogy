"""Teacher English-tag review UI is explicit, role-gated and never rewrites raw tags."""
import json
from unittest import mock

import app as a
from utilities import english_tag_review


def test_teacher_can_open_review_workspace_without_sync_or_ai_calls(teaching_app, client_for):
    with teaching_app.app_context():
        db=a.get_db()
        raw_before=db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]
        assignment_before=db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]
        ai_before=db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]
    teacher=client_for(2)
    response=teacher.get("/system-bank/english-tags/review")
    assert response.status_code==200
    assert "英语标签审核工作台" in response.text
    assert "学生变式生成也不等待此审核流程" in response.text
    bank_home=teacher.get("/system-bank")
    assert bank_home.status_code==200 and "英语标签审核" in bank_home.text
    with teaching_app.app_context():
        db=a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]==raw_before
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==assignment_before
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]==ai_before

    student=client_for(3)
    assert student.get("/system-bank/english-tags/review").status_code==403
    assert student.post("/system-bank/english-tags/sync",data={"_csrf":"regression-token"},
                        headers={"X-CSRF-Token":"regression-token"}).status_code==403


def test_teacher_explicitly_publishes_approved_catalog_without_mapping_raw_tags(
        teaching_app,client_for):
    client=client_for(2)
    response=client.post("/system-bank/english-tags/publish-catalog",
        data={"_csrf":"regression-token"},headers={"X-CSRF-Token":"regression-token"})
    assert response.status_code==302
    with teaching_app.app_context():
        db=a.get_db()
        version=db.execute("SELECT status,approved_by FROM canonical_tag_catalog_versions "
                           "WHERE subject='英语' AND version='en-tag-catalog-v1'").fetchone()
        assert tuple(version)==("approved",2)
        assert db.execute("SELECT COUNT(*) FROM canonical_tag_entries "
                          "WHERE subject='英语' AND catalog_version='en-tag-catalog-v1' "
                          "AND status='approved'").fetchone()[0]==30
        assert db.execute("SELECT COUNT(*) FROM canonical_tag_aliases "
                          "WHERE subject='英语' AND catalog_version='en-tag-catalog-v1'").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==0


def test_teacher_requests_ai_candidates_but_raw_tag_stays_pending(teaching_app,client_for,monkeypatch):
    with teaching_app.app_context():
        db=a.get_db()
        paper_id=db.execute("""INSERT INTO system_bank_papers
            (title,subject,year,exam_type,question_count,source_type,storage_key,package_name,
             package_sha256,content_hash,imported_by)
            VALUES('审核工作台合成试卷','英语',2026,'一模',1,'zip','review-sample',
                   'review-sample.zip','review-package-hash','sha256:review-v1',2)""").lastrowid
        question_json={"key":"q0","no":"1","source_no":"1",
            "stem":"There are several ________. (proof)","answer":"proofs",
            "solution":"Several 后使用名词复数。","tags":["名词复数"],"method_tags":[],
            "subquestions":[]}
        question_id=db.execute("""INSERT INTO system_bank_questions
            (paper_id,source_key,ordinal,question_no,stem,answer,question_json)
            VALUES(?,?,?,?,?,?,?)""",
            (paper_id,"q0",1,"1",question_json["stem"],question_json["answer"],
             json.dumps(question_json,ensure_ascii=False))).lastrowid
        db.execute("INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) "
                   "VALUES(?,?,?,'knowledge')",(question_id,"q0","名词复数"))
        db.commit()

    client=client_for(2)
    published=client.post("/system-bank/english-tags/publish-catalog",
        data={"_csrf":"regression-token"},headers={"X-CSRF-Token":"regression-token"})
    assert published.status_code==302
    synced=client.post("/system-bank/english-tags/sync",
        data={"_csrf":"regression-token"},headers={"X-CSRF-Token":"regression-token"})
    assert synced.status_code==302
    with teaching_app.app_context():
        db=a.get_db()
        assignment_id=db.execute("SELECT id FROM system_bank_canonical_tag_assignments "
                                 "WHERE question_id=? AND part_key='q0'",(question_id,)).fetchone()[0]

    response_data={"items":[{"assignment_id":assignment_id,"suggestions":[{
        "canonical_id":"en.concept.morphology.noun_plural","dimension":"concept",
        "confidence":0.96,"evidence_quote":"several","rationale":"several 表明需要名词复数。"}],
        "new_concept_proposal":None,"no_match_reason":"","uncertainties":[]}]}
    monkeypatch.setattr(a,"_ai_endpoint",lambda _uid:(
        "https://offline.example/v1","dummy-key","review-mock",""))
    monkeypatch.setattr(a,"_start_ai_operation",lambda *args,**kwargs:{"usage_hook":None})
    monkeypatch.setattr(a,"_finish_ai_operation",lambda *args,**kwargs:None)
    with mock.patch.object(english_tag_review.llm,"chat",
                           return_value=(json.dumps(response_data,ensure_ascii=False),"stop","")) as chat:
        generated=client.post("/system-bank/english-tags/suggest",
            data={"_csrf":"regression-token","assignment_ids":str(assignment_id)},
            headers={"X-CSRF-Token":"regression-token"})
    assert generated.status_code==302
    chat.assert_called_once()
    with teaching_app.app_context():
        db=a.get_db()
        assignment=db.execute("SELECT raw_tag,state,canonical_id FROM "
            "system_bank_canonical_tag_assignments WHERE id=?",(assignment_id,)).fetchone()
        assert tuple(assignment)==("名词复数","pending_review",None)
        suggestion=db.execute("SELECT status,candidate_id FROM system_bank_canonical_tag_suggestions "
            "WHERE assignment_id=?",(assignment_id,)).fetchone()
        assert tuple(suggestion)==("pending","en.concept.morphology.noun_plural")
        assert db.execute("SELECT tag FROM system_bank_question_tags WHERE question_id=?",
                          (question_id,)).fetchone()[0]=="名词复数"
    page=client.get("/system-bank/english-tags/review")
    assert page.status_code==200 and "名词复数" in page.text and "确认映射" in page.text
