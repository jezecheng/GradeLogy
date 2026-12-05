"""Synthetic-image tests; model calls are always mocked."""
import json
from unittest import mock

import pytest
from PIL import Image

from utilities import exam_grading as grading
import app as a


@pytest.fixture
def questions():
    return [{"key": "q0", "no": "1", "source_no": "4", "stem": "母题公共条件",
             "subquestions": [
                 {"key": "q0.1", "no": "1.1", "stem": "第一问", "answer": "甲", "full_score": 2},
                 {"key": "q0.2", "no": "1.2", "stem": "第二问", "answer": "乙", "full_score": 3},
             ]},
            {"key": "q1", "no": "2", "stem": "独立题", "answer": "丙", "full_score": 5}]


def test_handwriting_preprocessing_preserves_dimensions_and_input():
    image = Image.new("RGB", (24, 24), "white")
    image.putpixel((12, 12), (220, 40, 40))
    original = image.tobytes()
    processed = grading.remove_colored_marks_pil([image])[0]
    assert processed.size == image.size
    assert processed.mode == "RGB"
    assert processed.tobytes() != original
    assert image.tobytes() == original
    assert grading.enhance_handwriting([processed])[0].size == image.size


def test_load_image_answer_sheet(tmp_path):
    path = tmp_path / "answer.png"
    Image.new("RGB", (24, 16), "white").save(path)
    images = grading.load_answer_sheet(str(path))
    assert len(images) == 1
    assert images[0].size == (24, 16)


def test_crop_box_clips_padding_and_rejects_missing_box():
    image = Image.new("RGB", (100, 100), "white")
    assert grading._crop_box(image, [0, 0, 100, 100]).size == (100, 100)
    assert grading._crop_box(image, None) is None
    assert grading._crop_box(image, [1, 2, 3]) is None


def test_flattening_uses_independent_questions_and_preserves_parent_keys(questions):
    flat = grading._flatten_questions(questions)
    assert [q["key"] for q in flat] == ["q0.1", "q0.2", "q1"]
    assert [q["parent_key"] for q in flat] == ["q0", "q0", None]


def test_report_preserves_student_answers_and_independent_result_counts(questions):
    result = {"results": [
        {"question_key": "q0.1", "score": 2, "is_correct": True},
        {"question_key": "q0.2", "score": 1, "is_partial": True},
        {"question_key": "q1", "score": 0},
    ], "total_score": 3, "total_max": 10, "overall_comment": "合成评价"}
    report = grading.generate_grading_report(
        {"id": 50, "title": "合成考试"}, {"id": 3, "display_name": "合成学生"},
        questions, result, {"regions": [{"question_key": "q0.1", "student_answer": "甲"}]},
    )
    assert (report["correct_count"], report["partial_count"], report["wrong_count"]) == (1, 1, 1)
    assert report["total_questions"] == 3
    assert report["score_percentage"] == 30.0
    assert report["question_details"][0]["subquestions"][0]["student_answer"] == "甲"


@pytest.mark.parametrize("images,error", [([], "答卷文件为空"), (None, "加载答卷失败")])
def test_load_failure_does_not_call_models(questions, images, error):
    effect = ValueError("unreadable") if images is None else None
    with mock.patch.object(grading, "load_answer_sheet", return_value=images, side_effect=effect), \
            mock.patch.object(grading.llm, "chat") as chat:
        report, message = grading.run_grading_pipeline({}, {}, questions, "unused", "url", "key", "model")
    assert report is None
    assert error in message
    chat.assert_not_called()


def test_pipeline_flattens_parent_context_and_ignores_unfound_answers(questions):
    regions = {"regions": [
        {"question_key": "q0.1", "found": True, "student_answer": "甲"},
        {"question_key": "q0.2", "found": False, "student_answer": "不得当作已识别答案"},
    ]}
    with mock.patch.object(grading, "load_answer_sheet", return_value=[Image.new("RGB", (24, 24))]), \
            mock.patch.object(grading, "detect_grading_marks", return_value={"has_marks": False}), \
            mock.patch.object(grading, "identify_answer_regions", return_value=regions), \
            mock.patch.object(grading, "grade_questions_batch", return_value={"results": [], "total_score": 0, "total_max": 10}) as batch:
        report, error = grading.run_grading_pipeline(
            {"id": 50}, {"id": 3}, questions, "unused", "url", "key", "model")
    assert error is None
    flat, answers = batch.call_args.args[:2]
    assert "母题公共条件" in flat[0]["stem"]
    assert [q["key"] for q in flat] == ["q0.1", "q0.2", "q1"]
    assert answers == {"q0.1": "甲"}
    assert report["marks_detected"] is False


def test_region_failure_stops_before_scoring(questions):
    with mock.patch.object(grading, "load_answer_sheet", return_value=[Image.new("RGB", (24, 24))]), \
            mock.patch.object(grading, "detect_grading_marks", return_value={"has_marks": False}), \
            mock.patch.object(grading, "identify_answer_regions", return_value={"error": "mock OCR error"}), \
            mock.patch.object(grading, "grade_questions_batch") as batch:
        report, error = grading.run_grading_pipeline({}, {}, questions, "unused", "url", "key", "model")
    assert report is None
    assert "mock OCR error" in error
    batch.assert_not_called()


def test_no_boxes_falls_back_to_whole_page_recognition(questions):
    replies = [(json.dumps({"pages": []}), "stop", ""),
               (json.dumps({"regions": [{"question_key": "q0.1", "found": False}]}), "stop", "")]
    with mock.patch.object(grading, "prescan_and_split", return_value=None), \
            mock.patch.object(grading.llm, "chat", side_effect=replies) as chat:
        result = grading.identify_answer_regions([Image.new("RGB", (24, 24))], questions, "url", "key", "model")
    assert result["regions"][0]["found"] is False
    assert chat.call_args.kwargs["stage"] == "grading.identify_regions_fallback"


@pytest.mark.audit_regression("AUD-06")
def test_prescan_split_recognition_returns_success_without_unbound_local():
    image = Image.new("RGB", (40, 40), "white")
    split = {"image": image, "offset_x": 0, "offset_y": 0, "scale": 1,
             "page_index": 0, "column": "single"}
    replies = [(json.dumps({"pages": [{"boxes": [{"question_key": "q0", "question_no": "1", "bbox": [2, 2, 20, 20]}]}]}), "stop", ""),
               (json.dumps({"regions": [{"question_key": "q0", "found": True, "student_answer": "甲"}]}), "stop", "")]
    with mock.patch.object(grading, "prescan_and_split", return_value=[split]), \
            mock.patch.object(grading.llm, "chat", side_effect=replies):
        result = grading.identify_answer_regions([image], [{"key": "q0", "no": "1"}], "url", "key", "model")
    assert result["regions"][0]["student_answer"] == "甲"


@pytest.mark.audit_regression("AUD-11")
def test_fast_grading_completion_is_not_overwritten_as_queued(teaching_app, client_for, tmp_path):
    answer_path = tmp_path / "uploads" / "answer.png"
    Image.new("RGB", (24, 24), "white").save(answer_path)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,answer_sheet) VALUES(50,3,'answer.png')")
        db.commit()

    class ImmediateQueue:
        def submit(self, teacher_id, operation_type, *, model, runner, **values):
            operation = a._start_ai_operation(teacher_id, operation_type, model,
                                             course_id=values.get("course_id"), status="queued")
            runner(a.get_db(), operation)
            return operation, None

    with mock.patch.object(a, "_ai_task_queue", ImmediateQueue()), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")), \
            mock.patch.object(grading, "run_grading_pipeline", return_value=({"total_score": 2, "total_max": 2}, None)):
        response = client_for(2).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT grading_status,score FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()
        assert row["score"] == "2"
        assert row["grading_status"] == "done"


def prepare_saved_answer(application, tmp_path, status="done"):
    path = tmp_path / "uploads" / "answer.png"
    Image.new("RGB", (24, 24), "white").save(path)
    with application.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,answer_sheet,score,grading_status,grading_report) "
                   "VALUES(50,3,'answer.png','1',?,'old report')", (status,))
        db.commit()


class ImmediateGradingQueue:
    def submit(self, teacher_id, operation_type, *, model, runner, **values):
        operation = a._start_ai_operation(teacher_id, operation_type, model,
                                         course_id=values.get("course_id"), status="queued")
        runner(a.get_db(), operation)
        return operation, None


@pytest.mark.parametrize("effect", [RuntimeError("mock OCR failure"), (None, "mock grading error"),
                                   ({"total_score": float("nan"), "total_max": 2}, None)])
def test_worker_failures_do_not_overwrite_prior_score_or_leave_running(teaching_app, client_for, tmp_path, effect):
    prepare_saved_answer(teaching_app, tmp_path)
    with mock.patch.object(a, "_ai_task_queue", ImmediateGradingQueue()), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")), \
            mock.patch.object(grading, "run_grading_pipeline", side_effect=effect if isinstance(effect, Exception) else None,
                              return_value=effect if not isinstance(effect, Exception) else None):
        response = client_for(6).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT score,grading_report,grading_status FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()
        assert tuple(row) == ("1", "old report", "failed")
        assert db.execute("SELECT status FROM ai_operations ORDER BY id DESC LIMIT 1").fetchone()[0] == "failed"


@pytest.mark.parametrize("raises", [False, True])
def test_queue_submission_failure_restores_previous_status(teaching_app, client_for, tmp_path, raises):
    prepare_saved_answer(teaching_app, tmp_path)
    queue = mock.Mock()
    queue.submit.return_value = (None, "mock queue failure")
    if raises:
        queue.submit.side_effect = RuntimeError("mock submit exception")
    with mock.patch.object(a, "_ai_task_queue", queue), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")):
        response = client_for(2).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 500
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT grading_status FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()[0] == "done"


class HeldGradingQueue:
    def __init__(self):
        self.calls = 0

    def submit(self, teacher_id, operation_type, *, model, runner, **values):
        self.calls += 1
        self.operation = a._start_ai_operation(teacher_id, operation_type, model,
                                              course_id=values.get("course_id"), status="queued")
        self.runner = runner
        return self.operation, None


def test_queued_job_blocks_second_teacher_and_answer_replacement(teaching_app, client_for, tmp_path):
    prepare_saved_answer(teaching_app, tmp_path)
    queue = HeldGradingQueue()
    with mock.patch.object(a, "_ai_task_queue", queue), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")):
        assert client_for(2).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"}).status_code == 200
        assert client_for(6).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"}).status_code == 400
        assert client_for(6).post("/exam/50/student/3/upload-answer", headers={"X-CSRF-Token": "regression-token"}).status_code == 400
    assert queue.calls == 1


def test_student_removed_while_queued_is_not_sent_to_model(teaching_app, client_for, tmp_path):
    prepare_saved_answer(teaching_app, tmp_path)
    queue = HeldGradingQueue()
    with mock.patch.object(a, "_ai_task_queue", queue), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")):
        client_for(2).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"})
    with teaching_app.app_context(), mock.patch.object(grading, "run_grading_pipeline") as pipeline:
        db = a.get_db()
        db.execute("DELETE FROM enrollments WHERE course_id=10 AND student_id=3")
        db.commit()
        queue.runner(db, queue.operation)
        assert db.execute("SELECT grading_status FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()[0] == "failed"
    pipeline.assert_not_called()


def test_success_state_failure_rolls_back_new_score_before_marking_failed(teaching_app, client_for, tmp_path):
    prepare_saved_answer(teaching_app, tmp_path)
    real_finish = a._finish_ai_operation

    def finish(operation, status, *args, **kwargs):
        if status == "success":
            raise RuntimeError("synthetic operation write failure")
        return real_finish(operation, status, *args, **kwargs)

    with mock.patch.object(a, "_ai_task_queue", ImmediateGradingQueue()), \
            mock.patch.object(a, "_ai_endpoint", return_value=("url", "key", "model", "")), \
            mock.patch.object(grading, "run_grading_pipeline", return_value=({"total_score": 2, "total_max": 2}, None)), \
            mock.patch.object(a, "_finish_ai_operation", side_effect=finish):
        response = client_for(2).post("/exam/50/student/3/grade", headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT score,grading_status FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()
        assert tuple(row) == ("1", "failed")
