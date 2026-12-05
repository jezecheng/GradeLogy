"""HTML/Markdown publication authorization must enforce the same visibility."""
import pytest

import app as a


@pytest.fixture
def publication(teaching_app):
    def create(visibility):
        with teaching_app.app_context():
            db = a.get_db()
            cursor = db.execute(
                "INSERT INTO exam_publications(exam_id,teacher_id,md_content,html_content,content_hash,visibility) "
                "VALUES(50,2,'合成试卷内容','<p>合成试卷内容</p>','synthetic-hash',?)", (visibility,),
            )
            db.commit()
            return cursor.lastrowid
    return create


def test_enrolled_student_can_read_student_publication_html_and_markdown(publication, client_for):
    pid = publication("students")
    for suffix in ("", "/md"):
        response = client_for(3).get(f"/exam/publication/{pid}{suffix}")
        assert response.status_code == 200
        assert "合成试卷内容" in response.text


def test_student_cannot_read_teacher_publication(publication, client_for):
    pid = publication("teacher")
    assert client_for(3).get(f"/exam/publication/{pid}").status_code == 403
    assert client_for(3).get(f"/exam/publication/{pid}/md").status_code == 403


@pytest.mark.parametrize("visibility,user_id", [
    ("students", None), ("students", 5), ("admin", 3), ("teacher", None), ("admin", None),
])
@pytest.mark.audit_regression("AUD-07")
def test_markdown_does_not_bypass_publication_visibility(teaching_app, publication, client_for, visibility, user_id):
    pid = publication(visibility)
    client = teaching_app.test_client() if user_id is None else client_for(user_id)
    assert client.get(f"/exam/publication/{pid}").status_code == 403
    response = client.get(f"/exam/publication/{pid}/md")
    assert response.status_code == 403


@pytest.mark.parametrize("visibility", ["students", "teacher", "admin"])
@pytest.mark.parametrize("teacher_id", [2, 6])
def test_all_teachers_can_read_all_teaching_publications(publication, client_for, visibility, teacher_id):
    pid = publication(visibility)
    for suffix in ("", "/md"):
        assert client_for(teacher_id).get(f"/exam/publication/{pid}{suffix}").status_code == 200
