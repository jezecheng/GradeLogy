"""Persistence operations for teacher-managed courses and lecture records."""


def create_course(db, teacher_id, name, subject, description):
    cursor = db.execute(
        "INSERT INTO courses(name,subject,description,teacher_id) VALUES(?,?,?,?)",
        (name, subject, description, teacher_id))
    course_id = cursor.lastrowid
    db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
               (course_id, teacher_id))
    db.commit()
    return course_id


def update_course(db, course, name, description, subject):
    course_id = course["id"]
    old_subject = course["subject"]
    db.execute("UPDATE courses SET name=?, description=?, subject=? WHERE id=?",
               (name, description, subject, course_id))
    changed_subject = subject != old_subject
    if changed_subject:
        db.execute("""
            DELETE FROM course_knowledge_graphs WHERE course_id=? AND graph_id IN (
              SELECT g.id FROM knowledge_graphs g
              WHERE g.id IN (SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?)
                AND g.subject != ?)""", (course_id, course_id, subject))
    db.commit()
    return old_subject, changed_subject


def create_lecture(db, course_id, title, description, deadline, attachments, save_upload):
    """Create the record before writing attached course files, matching legacy ID layout."""
    lecture_id = db.execute(
        "INSERT INTO lectures(course_id,title,description,deadline) VALUES(?,?,?,?)",
        (course_id, title, description, deadline)).lastrowid
    paths = {"answer_pdf": "", "student_pdf": ""}
    for field, (upload, filename) in attachments.items():
        paths[field] = save_upload(upload, course_id, lecture_id, filename=filename)
    db.execute("UPDATE lectures SET answer_pdf=?, student_pdf=? WHERE id=?",
               (paths["answer_pdf"], paths["student_pdf"], lecture_id))
    db.commit()
    return lecture_id


def update_lecture(db, lecture_id, title, description, deadline):
    if not title:
        return False
    db.execute("UPDATE lectures SET title=?, description=?, deadline=? WHERE id=?",
               (title, description, deadline, lecture_id))
    db.commit()
    return True


def add_course_teacher(db, course_id, teacher_id):
    target = db.execute("SELECT id,display_name FROM users WHERE id=? AND role='teacher'",
                        (teacher_id,)).fetchone()
    if not target:
        return None
    db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
               (course_id, target["id"]))
    db.commit()
    return target


def remove_course_teacher(db, course_id, teacher_id, owner_id):
    if int(teacher_id) == owner_id:
        return False
    db.execute("DELETE FROM course_teachers WHERE course_id=? AND teacher_id=?",
               (course_id, teacher_id))
    db.commit()
    return True


def batch_enroll_students(db, course_id, student_ids, authorize_course):
    """Revalidate every active student and update membership as one serialized batch."""
    added = already_enrolled = unavailable = 0
    db.execute("BEGIN IMMEDIATE")
    authorize_course(course_id)
    for raw_id in student_ids:
        try:
            student_id = int(raw_id)
        except (TypeError, ValueError):
            unavailable += 1
            continue
        target = db.execute(
            "SELECT 1 FROM users WHERE id=? AND role='student' AND active=1",
            (student_id,)).fetchone()
        if not target:
            unavailable += 1
            continue
        if db.execute("SELECT 1 FROM enrollments WHERE course_id=? AND student_id=?",
                      (course_id, student_id)).fetchone():
            already_enrolled += 1
            continue
        inserted = db.execute(
            "INSERT OR IGNORE INTO enrollments(course_id,student_id) VALUES(?,?)",
            (course_id, student_id)).rowcount
        if inserted:
            added += 1
        else:
            already_enrolled += 1
    db.commit()
    return {"added": added, "already_enrolled": already_enrolled,
            "unavailable": unavailable}


def update_tolerance(db, course_id, tolerance):
    db.execute("UPDATE courses SET calc_tolerance=? WHERE id=?", (tolerance, course_id))
    db.commit()


def replace_course_graphs(db, course_id, graph_ids):
    chosen = sorted(set(graph_ids))
    db.execute("DELETE FROM course_knowledge_graphs WHERE course_id=?", (course_id,))
    db.executemany("INSERT INTO course_knowledge_graphs(course_id,graph_id) VALUES(?,?)",
                   [(course_id, graph_id) for graph_id in chosen])
    db.commit()
    return chosen
