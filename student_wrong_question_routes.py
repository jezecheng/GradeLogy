"""HTTP adapters for changing review state in the unified student notebook."""

from utilities import student_wrong_question_state


def register(registry, role_required, *, get_db, get_student_id, payload,
             normalize_items, item_exists, question_id, get_note,
             sync_manual_status, response):
    dependencies = {
        "item_exists": item_exists,
        "question_id": question_id,
        "get_note": get_note,
        "sync_manual_status": sync_manual_status,
    }

    @registry.route("/student/wrong-questions/status", methods=["POST"])
    @role_required("student")
    def student_wrong_question_status():
        data = payload()
        items = normalize_items([{
            "source_type": data.get("source_type"),
            "id": data.get("record_id", data.get("id")),
        }])
        status = data.get("status")
        if not items or status not in student_wrong_question_state.VALID_STATUSES:
            return response(False, 400, error="错题或掌握状态无效")
        status_code, result = student_wrong_question_state.set_status(
            get_db(), get_student_id(), items[0], status, **dependencies)
        return response(status_code == 200, status_code, **result)

    @registry.route("/student/wrong-questions/batch-status", methods=["POST"])
    @role_required("student")
    def student_wrong_questions_batch_status():
        data = payload()
        items = normalize_items(data.get("items"))
        status = data.get("status")
        if not items or status not in student_wrong_question_state.VALID_STATUSES:
            return response(False, 400, error="错题列表或掌握状态无效")
        status_code, result = student_wrong_question_state.set_batch_status(
            get_db(), get_student_id(), items, status, **dependencies)
        return response(status_code == 200, status_code, **result)
