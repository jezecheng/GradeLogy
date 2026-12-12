"""Teacher English-tag review UI is explicit, role-gated and never rewrites raw tags."""
import json
from unittest import mock

import app as a
from ai_usage import AI_OPERATION_LABEL
from utilities import english_tag_review, english_tag_generation


def test_teacher_can_open_review_workspace_without_sync_or_ai_calls(teaching_app, client_for):
    with teaching_app.app_context():
        db=a.get_db()
        raw_before=db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]
        assignment_before=db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]
        ai_before=db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]
    teacher=client_for(2)
    response=teacher.get("/system-bank/english-tags/bulk")
    assert response.status_code==200
    assert "英语批量标签与查重" in response.text
    assert "不逐题待审" in response.text
    assert "听力和作文小题跳过" in response.text
    bank_home=teacher.get("/system-bank")
    assert bank_home.status_code==200 and "英语批量标签与查重" in bank_home.text
    with teaching_app.app_context():
        db=a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]==raw_before
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==assignment_before
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]==ai_before

    student=client_for(3)
    assert student.get("/system-bank/english-tags/bulk").status_code==403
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


def test_legacy_question_level_review_actions_are_disabled(teaching_app,client_for,monkeypatch):
    client=client_for(2)
    with teaching_app.app_context():
        db=a.get_db()
        raw_before=db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]
        assignment_before=db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]
        suggestion_before=db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_suggestions").fetchone()[0]
        usage_before=db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]
    monkeypatch.setattr(a,"_ai_endpoint",lambda _uid:(_ for _ in ()).throw(
        AssertionError("legacy route must not call AI")))
    with mock.patch.object(english_tag_review.llm,"chat") as chat:
        generated=client.post("/system-bank/english-tags/suggest",
            data={"_csrf":"regression-token","assignment_ids":"123"},
            headers={"X-CSRF-Token":"regression-token"})
    assert generated.status_code==302 and "/system-bank/english-tags/bulk" in generated.location
    chat.assert_not_called()
    assert client.get("/system-bank/english-tags/review").location.endswith("/system-bank/english-tags/bulk")
    decision=client.post("/system-bank/english-tags/decision",
        data={"_csrf":"regression-token","assignment_id":"123","decision":"approve"},
        headers={"X-CSRF-Token":"regression-token"})
    assert decision.status_code==302
    with teaching_app.app_context():
        db=a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_question_tags").fetchone()[0]==raw_before
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==assignment_before
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_suggestions").fetchone()[0]==suggestion_before
        assert db.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0]==usage_before


def test_bulk_tag_route_queues_one_background_job_without_question_level_gate(
        teaching_app,client_for,monkeypatch):
    with teaching_app.app_context():
        db=a.get_db()
        paper_id=db.execute("""INSERT INTO system_bank_papers
            (title,subject,year,exam_type,question_count,source_type,storage_key,package_name,
             package_sha256,content_hash,imported_by)
            VALUES('批量标签合成试卷','英语',2026,'一模',1,'zip','bulk-sample',
                   'bulk-sample.zip','bulk-package-hash','sha256:bulk-v1',2)""").lastrowid
        question={"key":"q0","no":"IV","stem":"Grammar exercises", "subquestions":[
            {"key":"q0.1","no":"44","stem":"Several ________ were found. (proof)",
             "answer":"proofs","solution":"several 后使用复数。","tags":["词形转换"],
             "method_tags":[],"subquestions":[]}]}
        question_id=db.execute("""INSERT INTO system_bank_questions
            (paper_id,source_key,ordinal,question_no,stem,answer,question_json)
            VALUES(?,?,?,?,?,?,?)""",
            (paper_id,"q0",1,"IV",question["stem"],"",json.dumps(question,ensure_ascii=False))).lastrowid
        db.commit()
    client=client_for(2)
    published=client.post("/system-bank/english-tags/publish-catalog",
        data={"_csrf":"regression-token"},headers={"X-CSRF-Token":"regression-token"})
    assert published.status_code==302
    monkeypatch.setattr(a,"_ai_endpoint",lambda _uid:(
        "https://offline.example/v1","dummy-key","bulk-mock",""))
    monkeypatch.setattr(a,"_offpeak_block_if_enabled",lambda _uid:None)
    submitted={}
    def fake_submit(teacher_id,operation_type,**kwargs):
        submitted.update(teacher_id=teacher_id,operation_type=operation_type,**kwargs)
        return {"id":991},None
    with teaching_app.app_context():
        queue=a._ai_task_queue._get_current_object()
    monkeypatch.setattr(queue,"submit",fake_submit)

    response=client.post("/system-bank/english-tags/bulk/generate",
        data={"_csrf":"regression-token","paper_id":str(paper_id)},
        headers={"X-CSRF-Token":"regression-token"},
        follow_redirects=True)
    assert response.status_code==200
    assert "1 个母题、1 个小问" in response.text
    assert "批量标签合成试卷" in response.text
    assert submitted["operation_type"]=="english_bulk_tag_generation"
    assert AI_OPERATION_LABEL[submitted["operation_type"]]=="英语母题批量考点/句型标签生成"
    assert submitted["resource_key"].startswith(
        "english-tags:en-tag-catalog-v1:paper:"+str(paper_id)+":batch:")
    with teaching_app.app_context():
        db=a.get_db()
        batch=db.execute("SELECT status,total_parts FROM english_tag_generation_batches "
                         "ORDER BY id DESC LIMIT 1").fetchone()
        assert tuple(batch)==("queued",1)
        assert db.execute("SELECT COUNT(*) FROM english_generated_tag_parts").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM system_bank_canonical_tag_assignments").fetchone()[0]==0
        assert db.execute("SELECT question_id,part_key,tag FROM system_bank_question_tags "
                          "WHERE question_id=?",(question_id,)).fetchall()==[]


def test_ai_activity_status_exposes_batch_progress_log(teaching_app,client_for):
    with teaching_app.app_context():
        db=a.get_db()
        operation_id=db.execute("""INSERT INTO ai_operations
            (teacher_id,operation_type,model,status,started_at,progress_log)
            VALUES(2,'english_bulk_tag_generation','progress-mock','running',
                   '2026-12-12 12:00:00','[12:00:01] 母题 1/120：已生成 8/1007 个小问标签；失败母题 0')""").lastrowid
        db.commit()
    response=client_for(2).get(f"/ai-operations/{operation_id}/status")
    assert response.status_code==200
    assert response.json["status"]=="running"
    assert "母题 1/120" in response.json["progress_log"]


def test_bulk_workspace_displays_and_polls_ai_activity_log(teaching_app,client_for):
    with teaching_app.app_context():
        db=a.get_db()
        db.execute("""INSERT OR IGNORE INTO canonical_tag_catalog_versions
            (subject,version,catalog_sha256,status,created_by,approved_by,approved_at)
            VALUES('英语','en-tag-catalog-v1','test-hash','approved',2,2,'2026-12-12')""")
        batch_id=db.execute("""INSERT INTO english_tag_generation_batches
            (catalog_version,status,model,prompt_version,created_by,total_parts,processed_parts)
            VALUES('en-tag-catalog-v1','running','progress-mock',
                   'system_bank.english_tag_generate_batch_v1',2,1007,21)""").lastrowid
        operation_id=db.execute("""INSERT INTO ai_operations
            (teacher_id,operation_type,resource_key,model,status,started_at,progress_log)
            VALUES(2,'english_bulk_tag_generation','english-tags:en-tag-catalog-v1',
                   'progress-mock','running','2026-12-12 12:00:00',
                    '[12:00:01] 母题 18/120：已生成 21/1007 个小问标签；失败母题 1')""").lastrowid
        db.commit()
        stats=english_tag_generation.generated_tag_stats(
            db,"en-tag-catalog-v1",viewer_id=2,is_admin=False)
        assert stats["latest_operation"],stats
    client=client_for(2)
    page=client.get("/system-bank/english-tags/bulk")
    assert page.status_code==200
    assert "AI 活动 #1" in page.text and "母题 18/120" in page.text, \
        page.text[page.text.find("最近批次")-200:page.text.find("词条状态")]
    assert f"/ai-operations/{operation_id}/status" in page.text
    assert "data-english-bulk-progress" in page.text
    assert batch_id>0
