"""Authorized homework-source queries and grouping for the student wrong-question notebook."""

import json
import re


def _tags_for_question(tag_map, number):
    """Match labels by exact number or the legacy first-number convention."""
    key = str(number or "").strip()
    tags = tag_map.get(key)
    if tags:
        return tags
    match = re.match(r"\s*(?:第\s*)?(\d+)", key)
    if not match:
        return []
    for tag_number, values in tag_map.items():
        other = re.match(r"\s*(?:第\s*)?(\d+)", str(tag_number or ""))
        if other and other.group(1) == match.group(1):
            return values
    return []


def get_homework_wrong_questions(db, student_id, course_filter=0, tag_filter=None,
                                 verdict_filter="", review_filter="", *,
                                 lecture_tags_by_key, scope_items, file_list,
                                 resolve_student_page, uploaded_file_url,
                                 include_source=True):
    """Build the published, latest-attempt homework slice of the notebook."""
    tag_filter = tag_filter or []
    rows = db.execute(
        "SELECT q.*, s.created_at AS submitted_at, s.lecture_id, s.file_path, "
        "l.title AS lecture_title, l.course_id, c.name AS course_name, "
        "l.scope_candidates, l.scope_selected, c.subject AS course_subject, "
        "COALESCE(r.status,'open') AS student_status, "
        "CASE WHEN r.status IN ('reviewed','mastered') THEN 1 ELSE 0 END AS student_reviewed "
        "FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "JOIN courses c ON c.id=l.course_id "
        "JOIN enrollments en ON en.course_id=l.course_id AND en.student_id=s.student_id "
        "LEFT JOIN student_question_reviews r "
        "  ON r.question_id=q.id AND r.student_id=s.student_id "
        "WHERE s.student_id=? AND q.verdict IN ('错','半对') "
        "AND COALESCE(r.dismissed,0)=0 "
        "AND s.id=(SELECT MAX(s2.id) FROM submissions s2 "
        "  WHERE s2.lecture_id=s.lecture_id AND s2.student_id=s.student_id) "
        "AND s.report_published=1 "
        "ORDER BY c.name, l.id DESC, q.id", (student_id,)).fetchall()
    tag_maps, tagged = {}, []
    for row in rows:
        tag_map = tag_maps.get(row["lecture_id"])
        if tag_map is None:
            tag_map = lecture_tags_by_key(db, row["lecture_id"])
            tag_maps[row["lecture_id"]] = tag_map
        tags = _tags_for_question(tag_map, row["no"])
        if tag_filter and not set(tags) & set(tag_filter):
            continue
        tagged.append((row, tags))

    courses = {}
    for row, _tags in tagged:
        course = courses.setdefault(row["course_id"], {
            "id": row["course_id"], "name": row["course_name"], "count": 0})
        course["count"] += 1
    counts = {key: 0 for key in ("all", "wrong", "partial", "open", "reviewed", "mastered")}
    by_course, stems_cache, files_cache, page_cache = {}, {}, {}, {}
    course_name = ""

    def stem_for(row):
        if row["lecture_id"] not in stems_cache:
            try:
                candidates = json.loads(row["scope_candidates"] or "[]")
                selected = json.loads(row["scope_selected"] or "[]")
            except (TypeError, ValueError):
                candidates, selected = [], []
            stems_cache[row["lecture_id"]] = {
                str(item["no"]): str(item.get("combined_stem") or item.get("stem") or "")
                for item in scope_items(candidates, selected)}
        return stems_cache[row["lecture_id"]].get(str(row["no"]), "")

    def source_for(row):
        key = (row["file_path"], int(row["page_no"] or 0))
        if key not in page_cache:
            files = files_cache.get(row["file_path"])
            if files is None:
                files = file_list(row["file_path"])
                files_cache[row["file_path"]] = files
            file_name, page_no = resolve_student_page(files, key[1])
            if not file_name and files:
                file_name = files[0]
            page_cache[key] = (file_name, page_no)
        return page_cache[key]

    for row, tags in tagged:
        if course_filter and row["course_id"] != course_filter:
            continue
        counts["all"] += 1
        counts["wrong" if row["verdict"] == "错" else "partial"] += 1
        status = row["student_status"] if row["student_status"] in ("open", "reviewed", "mastered") else "open"
        counts[status] += 1
        if verdict_filter and row["verdict"] != verdict_filter:
            continue
        if review_filter in ("open", "reviewed", "mastered") and status != review_filter:
            continue
        course = by_course.setdefault(row["course_id"], {
            "id": row["course_id"], "name": row["course_name"], "lectures": {}, "count": 0})
        if course_filter and row["course_id"] == course_filter:
            course_name = row["course_name"]
        lecture = course["lectures"].setdefault(row["lecture_id"], {
            "id": row["lecture_id"], "title": row["lecture_title"],
            "submitted_at": row["submitted_at"], "questions": []})
        item = {key: row[key] for key in row.keys()}
        item.update(tags=tags, reviewed=bool(row["student_reviewed"]), subject=row["course_subject"])
        stem = stem_for(row)
        if stem:
            item["stem"] = stem
        if include_source:
            source_file, source_page = source_for(row)
            if source_file:
                item["source_pdf_url"] = uploaded_file_url(source_file)
                item["source_is_pdf"] = str(source_file).lower().endswith(".pdf")
                if source_page:
                    item["source_page_no"] = source_page
                    item["source_page_url"] = uploaded_file_url(source_file, source_page)
        lecture["questions"].append(item)
        course["count"] += 1
    for course in by_course.values():
        course["lectures"] = list(course["lectures"].values())
    filters = {key: value for key, value in (
        ("course", course_filter or ""), ("tags", ",".join(tag_filter)),
        ("verdict", verdict_filter), ("review", review_filter)) if value}
    return list(by_course.values()), list(courses.values()), counts, filters, course_name
