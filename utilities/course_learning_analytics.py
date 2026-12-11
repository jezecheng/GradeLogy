"""Published homework performance trends for a course and optional student."""


def _calculate_trend(values):
    valid = [value for value in values if value is not None]
    if len(valid) < 2:
        return "flat"
    recent = valid[-3:] if len(valid) >= 3 else valid
    count = len(recent)
    if count < 2:
        return "flat"
    x_mean = (count - 1) / 2
    y_mean = sum(recent) / count
    numerator = sum((index - x_mean) * (recent[index] - y_mean)
                    for index in range(count))
    denominator = sum((index - x_mean) ** 2 for index in range(count))
    if denominator == 0:
        return "flat"
    slope = numerator / denominator
    if slope > 0.03:
        return "up"
    if slope < -0.03:
        return "down"
    return "flat"


def course_trend(db, course_id, student_id=None):
    """Return correct-answer rates for published reports only."""
    lectures = db.execute("""
        SELECT h.id,h.title FROM lectures h
        WHERE h.course_id=? AND EXISTS (
          SELECT 1 FROM submissions s WHERE s.lecture_id=h.id AND s.report_published=1)
        ORDER BY h.title COLLATE NOCASE,h.id""", (course_id,)).fetchall()
    empty = {"lectures": [], "class_avg": [], "student": None, "trend": "flat"}
    if not lectures:
        return empty
    lecture_ids = [lecture["id"] for lecture in lectures]
    titles = [lecture["title"] for lecture in lectures]
    class_rates = []
    for lecture_id in lecture_ids:
        row = db.execute("""
            SELECT SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,COUNT(*) AS n_total
            FROM questions q JOIN submissions s ON s.id=q.submission_id
            WHERE s.lecture_id=? AND s.report_published=1""", (lecture_id,)).fetchone()
        class_rates.append(round(row["n_right"] / row["n_total"], 4)
                            if row and row["n_total"] and row["n_total"] > 0 else None)
    valid_indices = [index for index, rate in enumerate(class_rates) if rate is not None]
    if not valid_indices:
        return empty
    titles = [titles[index] for index in valid_indices]
    class_rates = [class_rates[index] for index in valid_indices]
    lecture_ids = [lecture_ids[index] for index in valid_indices]
    student_rates = None
    if student_id:
        student_rates = []
        for lecture_id in lecture_ids:
            row = db.execute("""
                SELECT SUM(CASE WHEN q.verdict='对' THEN 1 ELSE 0 END) AS n_right,COUNT(*) AS n_total
                FROM questions q JOIN submissions s ON s.id=q.submission_id
                WHERE s.lecture_id=? AND s.student_id=? AND s.report_published=1""",
                             (lecture_id, student_id)).fetchone()
            student_rates.append(round(row["n_right"] / row["n_total"], 4)
                                  if row and row["n_total"] and row["n_total"] > 0 else None)
    return {"lectures": titles, "class_avg": class_rates,
            "student": student_rates, "trend": _calculate_trend(class_rates)}


def course_radar(db, course_id, student_id=None):
    """Aggregate published homework verdicts by the first component of each tag."""
    rows = db.execute("""
        SELECT qt.tag,q.verdict,s.student_id
        FROM question_tags qt
        JOIN lectures l ON l.id=qt.lecture_id
        JOIN submissions s ON s.lecture_id=l.id AND s.report_published=1
        JOIN questions q ON q.submission_id=s.id
          AND (q.no=qt.question_no OR CAST(q.no AS TEXT)=CAST(qt.question_no AS TEXT)
            OR INSTR(qt.question_no,q.no)>0 OR INSTR(q.no,qt.question_no)>0)
        WHERE l.course_id=? AND q.verdict IN ('对','半对','错') AND TRIM(qt.tag)<>''
    """, (course_id,)).fetchall()
    empty = {"dimensions": [], "class_avg": [], "student": None, "student_name": None}
    if not rows:
        return empty
    modules = {}
    for row in rows:
        tag = str(row["tag"] or "").strip()
        if not tag:
            continue
        module = tag.split("/")[0].split("-")[0].split("·")[0].strip() or tag
        stats = modules.setdefault(module, {
            "class": {"right": 0, "total": 0}, "student": {"right": 0, "total": 0}})
        right = int(row["verdict"] == "对")
        stats["class"]["total"] += 1
        stats["class"]["right"] += right
        if student_id and row["student_id"] == student_id:
            stats["student"]["total"] += 1
            stats["student"]["right"] += right
    filtered = [(name, stats) for name, stats in modules.items()
                if stats["class"]["total"] >= 3]
    filtered.sort(key=lambda item: -item[1]["class"]["total"])
    if len(filtered) < 3:
        return empty
    filtered = filtered[:8]
    student_data = student_name = None
    if student_id:
        user = db.execute("SELECT display_name FROM users WHERE id=?", (student_id,)).fetchone()
        if user:
            student_name = user["display_name"]
            student_data = [
                round(stats["student"]["right"] / max(stats["student"]["total"], 1), 2)
                if stats["student"]["total"] else None
                for _name, stats in filtered]
    return {"dimensions": [name for name, _stats in filtered],
            "class_avg": [round(stats["class"]["right"] / max(stats["class"]["total"], 1), 2)
                          for _name, stats in filtered],
            "student": student_data, "student_name": student_name}
