"""Presentation-ready cards for the student's unified wrong-question notebook."""

import json

from flask import url_for

from utilities import student_question_parts as question_parts
from utilities import tags as tag_utils


def _structured_content(data, review, bank_service, selection_service):
    """Return selected leaves as targets; keep mother prose in reference-only context."""
    scope = selection_service.selected_leaf_payload({"data": data}, review)
    parts_by_key = {part.get("key"): part for part in bank_service.walk_parts(data)}
    image_names = []
    for part in scope["target_parts"]:
        image_names.extend((parts_by_key.get(part["part_key"]) or {}).get("stem_images") or [])
    for part in scope["mother_context"]["parts"]:
        image_names.extend((parts_by_key.get(part["part_key"]) or {}).get("stem_images") or [])
    stem = "\n".join(filter(None, [scope["mother_context"]["stem"], scope["target_stem"]]))
    return {
        "stem": stem,
        "target_stem": scope["target_stem"],
        "target_parts": scope["target_parts"],
        "selected_part_keys": scope["selected_part_keys"],
        "mother_context": scope["mother_context"],
        "answer": scope["target_answer"],
        "solution": scope["target_solution"],
        "tags": scope["target_tags"],
        "target_tags": scope["target_tags"],
        "target_method_tags": scope["target_method_tags"],
        "image_name": next(iter(dict.fromkeys(image_names)), ""),
    }


def build_cards(student_id, by_course, *, get_db, get_note, note_payload,
                infer_figure_complexity, source_filter="all", review_filter="",
                tag_filter=None, verdict_filter="", course_filter=0,
                subject_filter="", search=""):
    """Combine homework, bank, school-exam and manually entered question sources."""
    from utilities import student_school_exams as school_service
    from utilities import system_bank as bank_service
    from utilities import student_bank as student_bank_service

    student_id = int(student_id)
    tag_filter = set(tag_filter or [])
    cards = []
    for group in by_course:
        for lecture in group["lectures"]:
            for question in lecture["questions"]:
                text = " ".join(str(question.get(key) or "")
                                for key in ("stem", "ocr_text", "ai_comment"))
                if search and any(word.lower() not in text.lower() for word in search.split()):
                    continue
                cards.append({
                    "record_id": question["id"], "qid": question["id"], "source_type": "homework",
                    "source_label": "作业错题", "subject": question.get("subject") or "作业",
                    "context": f"{group['name']} · {lecture['title']}", "no": question["no"],
                    "verdict": question["verdict"], "status": question.get("student_status", "open"),
                    "date": question.get("submitted_at") or "", "stem": question.get("stem") or question.get("ocr_text") or "",
                    "tags": question.get("tags") or [], "target_tags": question.get("tags") or [],
                    "target_stem": question.get("stem") or question.get("ocr_text") or "",
                    "target_parts": [{"part_key": str(question.get("no") or ""),
                                      "stem": question.get("stem") or question.get("ocr_text") or "",
                                      "tags": question.get("tags") or []}],
                    "mother_context": {"role": "reference_only", "parts": [], "stem": "", "tags": []},
                    "image_url": question.get("source_page_url", ""),
                    "image_title": f"第 {question['no']} 题原始试卷页",
                    "detail_url": url_for("student_lecture_page", hid=lecture["id"]) + f"#question-{question['id']}",
                    "source_url": question.get("source_pdf_url", ""), "source_page_no": question.get("source_page_no"),
                    "source_is_pdf": question.get("source_is_pdf", False), "ocr_text": question.get("ocr_text", ""),
                    "ai_comment": question.get("ai_comment") or question.get("note", ""),
                    "answer": question.get("standard_answer", ""), "correction_id": question["id"],
                    "solution": question.get("ai_comment") or question.get("note", ""),
                    "course_id": group["id"],
                })

    db = get_db()
    bank_result = student_bank_service.notebook(
        db, student_id, subject=subject_filter, q=search, page=1, per_page=30)
    for question in bank_result["rows"]:
        review = question.get("review") or {}
        content = _structured_content(question["data"], review, bank_service, student_bank_service)
        image_url = (url_for("student_bank_file", pid=question["paper_id"],
                             filename=content["image_name"]) if content["image_name"] else "")
        cards.append({
            "record_id": review.get("id"), "qid": question["id"], "source_type": "bank",
            "source_label": "题库收录", "subject": question.get("subject") or "",
            "context": " · ".join(filter(None, [question.get("paper_title"), str(question.get("year") or "")])),
            "no": question.get("question_no") or question.get("source_key"), "verdict": "自主收录",
            "status": review.get("status", "open"), "date": review.get("created_at") or "",
            "stem": content["stem"], "tags": content["tags"], "target_tags": content["target_tags"],
            "target_stem": content["target_stem"], "target_parts": content["target_parts"],
            "selected_part_keys": content["selected_part_keys"], "mother_context": content["mother_context"],
            "image_url": image_url,
            "image_title": "题库试题图片", "detail_url": url_for("student_bank_question", qid=question["id"]),
            "source_url": "", "answer": content["answer"], "solution": content["solution"],
        })

    school_result = school_service.notebook(
        db, student_id, subject=subject_filter, q=search, page=1, per_page=30)
    for question in school_result["rows"]:
        review, publication = question.get("review") or {}, question["publication"]
        content = _structured_content(question["data"], review, bank_service, student_bank_service)
        image_url = (url_for("student_school_file", pid=publication["id"],
                             filename=content["image_name"]) if content["image_name"] else "")
        cards.append({
            "record_id": review.get("id"), "qid": question["id"], "source_type": "school",
            "source_label": "校内真题", "subject": publication.get("subject", ""),
            "context": publication.get("title", "校内考试"),
            "no": question.get("question_no") or question.get("ordinal"),
            "verdict": "自主收录", "status": review.get("status", "open"),
            "date": review.get("created_at") or "", "stem": content["stem"],
            "tags": content["tags"], "target_tags": content["target_tags"],
            "target_stem": content["target_stem"], "target_parts": content["target_parts"],
            "selected_part_keys": content["selected_part_keys"], "mother_context": content["mother_context"],
            "image_url": image_url, "image_title": "校内真题图片",
            "detail_url": url_for("student_school_question", pid=publication["id"], key=question["source_key"]),
            "source_url": "", "answer": content["answer"], "solution": content["solution"],
            "paper_title": publication.get("title", ""), "course_id": publication.get("course_id"),
        })

    manual_sql = ("SELECT q.*,COALESCE(c.name,'个人错题本') AS course_name "
                  "FROM student_manual_wrong_questions q "
                  "LEFT JOIN courses c ON c.id=q.course_id "
                  "LEFT JOIN enrollments e ON e.course_id=q.course_id AND e.student_id=q.student_id "
                  f"WHERE q.student_id=? AND q.dismissed=0 "
                  "AND (q.course_id IS NULL OR e.student_id=q.student_id) "
                  f"AND {tag_utils.ACTIVE_MANUAL_SOURCE_SQL}")
    manual_params = [student_id]
    if subject_filter:
        manual_sql += " AND q.subject=?"
        manual_params.append(subject_filter)
    for word in search.split():
        manual_sql += " AND instr(lower(q.stem || char(10) || q.answer || char(10) || q.solution " \
                      "|| char(10) || q.knowledge_tags_json || char(10) || q.method_tags_json),lower(?))>0"
        manual_params.append(word)
    manual_total = db.execute(f"SELECT COUNT(*) FROM ({manual_sql})", manual_params).fetchone()[0]
    manual_rows = db.execute(manual_sql + " ORDER BY q.created_at DESC,q.id DESC LIMIT 30",
                             manual_params).fetchall()
    for question in manual_rows:
        manual_is_pdf = str(question["image_path"]).lower().endswith(".pdf")
        manual_image_url = url_for("uploaded_file", filename=question["image_path"], page=1) if manual_is_pdf else (
            url_for("uploaded_file", filename=question["image_path"]) if question["image_path"] else "")
        node_tags = [row[0] for row in db.execute(
            "SELECT n.name FROM student_manual_question_nodes qn JOIN kg_nodes n "
            "ON n.id=qn.node_id AND n.graph_id=qn.graph_id WHERE qn.question_id=? "
            "ORDER BY qn.relevance DESC,n.name", (question["id"],))]
        try:
            stored_tags = json.loads(question["knowledge_tags_json"] or "[]")
        except (TypeError, ValueError):
            stored_tags = []
        if not isinstance(stored_tags, list):
            stored_tags = []
        tags = list(dict.fromkeys(
            [str(tag).strip() for tag in stored_tags + node_tags
             if isinstance(tag, str) and str(tag).strip()]))
        try:
            method_tags = json.loads(question["method_tags_json"] or "[]")
        except (TypeError, ValueError):
            method_tags = []
        if not isinstance(method_tags, list):
            method_tags = []
        method_tags = list(dict.fromkeys(
            str(tag).strip() for tag in method_tags
            if isinstance(tag, str) and str(tag).strip()))
        # 母题下的小问结构与逐问标记，错题列表与沉浸式详情共用。
        subquestions = question_parts.parse_parts(
            question["subquestions_json"] if "subquestions_json" in question.keys() else "[]")
        cards.append({
            "record_id": question["id"], "qid": question["id"], "source_type": "manual",
            "source_label": "自主录题", "subject": question["subject"],
            "context": question["course_name"], "no": question["source_no"] or question["id"],
            "verdict": "自主录入", "status": question["status"], "date": question["created_at"],
            "stem": question["stem"], "tags": tags, "target_tags": tags,
            "target_stem": question["stem"],
            "subquestions": subquestions,
            "parts_summary": question_parts.summarize(subquestions),
            "target_parts": [{"part_key": str(question["source_no"] or question["id"]),
                              "stem": question["stem"], "tags": tags}],
            "selected_part_keys": [str(question["source_no"] or question["id"])],
            "mother_context": {"role": "reference_only", "parts": [], "stem": "", "tags": []},
            "image_url": manual_image_url,
            "image_title": "自主上传题图",
            "detail_url": url_for("student_wrong_questions", source="manual") + f"#manual-{question['id']}",
            "source_url": url_for("uploaded_file", filename=question["image_path"]) if manual_is_pdf else "",
            "source_is_pdf": manual_is_pdf, "answer": question["answer"], "solution": question["solution"],
            "answer_unverified": True, "course_id": question["course_id"],
            "difficulty": question["difficulty"], "knowledge_tags": tags,
            "method_tags": method_tags, "core_method": question["core_method"],
            "student_work": question["student_work"],
            "work_assessment": question["work_assessment"],
            "assessment_note": question["assessment_note"],
        })

    # Source queries enforce access before these display filters run.
    if subject_filter:
        cards = [card for card in cards if card["subject"] == subject_filter]
    if tag_filter:
        cards = [card for card in cards if tag_filter.intersection(card["tags"])]
    if verdict_filter:
        cards = [card for card in cards if card["source_type"] == "homework" and card["verdict"] == verdict_filter]
    if course_filter:
        cards = [card for card in cards if card.get("course_id") == course_filter]
    source_counts = {source: sum(card["source_type"] == source for card in cards)
                     for source in ("homework", "bank", "school", "manual")}
    if not tag_filter and not verdict_filter and not course_filter:
        source_counts["bank"] = bank_result["total"]
        source_counts["school"] = school_result["total"]
        source_counts["manual"] = manual_total
    if source_filter != "all":
        cards = [card for card in cards if card["source_type"] == source_filter]
    counts = {"all": len(cards), "wrong": sum(card["verdict"] == "错" for card in cards),
              "partial": sum(card["verdict"] == "半对" for card in cards),
              "open": sum(card["status"] == "open" for card in cards),
              "reviewed": sum(card["status"] == "reviewed" for card in cards),
              "mastered": sum(card["status"] == "mastered" for card in cards)}
    if review_filter:
        cards = [card for card in cards if card["status"] == review_filter]
    cards.sort(key=lambda card: str(card.get("date") or ""), reverse=True)
    for card in cards:
        card["detail_page_url"] = url_for(
            "student_wrong_question_detail", source_type=card["source_type"],
            record_id=card["record_id"])
        qid = card.get("qid") or card["record_id"]
        note = get_note(db, student_id, card["source_type"], qid)
        note_data = note_payload(note)
        card["has_answer_note"] = bool(note_data)
        card["answer_note"] = note_data
        card["figure_complexity"] = ((note_data or {}).get("figure_complexity")
                                      or infer_figure_complexity(
                                          card.get("subject"), card.get("tags"), card.get("stem")))
    return cards, counts, source_counts
