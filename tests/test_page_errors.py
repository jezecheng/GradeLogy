# -*- coding: utf-8 -*-
"""测试所有页面是否会产生 Internal Server Error。

运行: python -m pytest tests/test_page_errors.py -v
"""

import json
import os
import sys
import tempfile

import pytest

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def app():
    """创建测试应用。"""
    import app as main_app
    import db as db_module
    import config as cfg_module

    # 保存原值，yield 后恢复，避免污染其他测试
    orig_config_db = main_app.app.config.get('DB_PATH')
    orig_db_module = db_module.DB_PATH
    orig_temp_access = getattr(cfg_module, 'TEMPORARY_GLOBAL_TEACHER_ACCESS', False)

    # 使用临时数据库
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)

    main_app.app.config['TESTING'] = True
    main_app.app.config['DB_PATH'] = db_path
    main_app.app.config['WTF_CSRF_ENABLED'] = False
    # 全局临时开放 —— 让所有老师可以访问任何课程（测试方便）
    try:
        cfg_module.TEMPORARY_GLOBAL_TEACHER_ACCESS = True
    except Exception:
        pass

    with main_app.app.app_context():
        import db
        db.init_db()  # db_path 已通过 app.config['DB_PATH'] 注入；upload_migrator=None 跳过
        # init_db 会自动创建 admin 用户，这里只补 teacher 和 student

        # 创建测试用户
        # 创建测试用户
        conn = db.get_db()
        from werkzeug.security import generate_password_hash

        # admin 可能由 init_db 自动创建，标记为无需强制改密码
        conn.execute("UPDATE users SET must_change_password=0")
        admin_row = conn.execute("SELECT id FROM users WHERE username='admin' LIMIT 1").fetchone()
        admin_id = admin_row["id"] if admin_row else 1

        # 教师
        conn.execute(
            "INSERT INTO users(username, password_hash, role, display_name, active) VALUES(?,?,?,?,?)",
            ("teacher", generate_password_hash("teacher123"), "teacher", "测试教师", 1)
        )
        teacher_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        # 学生
        conn.execute(
            "INSERT INTO users(username, password_hash, role, display_name, active) VALUES(?,?,?,?,?)",
            ("student", generate_password_hash("student123"), "student", "测试学生", 1)
        )
        student_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 创建测试课程
        conn.execute(
            "INSERT INTO courses(name, subject, description, teacher_id) VALUES(?,?,?,?)",
            ("测试课程", "物理", "用于测试的课程", teacher_id)
        )
        course_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 关联教师和课程
        conn.execute(
            "INSERT INTO course_teachers(course_id, teacher_id) VALUES(?,?)",
            (course_id, teacher_id)
        )

        # 注册学生到课程
        conn.execute(
            "INSERT INTO enrollments(course_id, student_id) VALUES(?,?)",
            (course_id, student_id)
        )

        # 创建测试作业
        conn.execute(
            "INSERT INTO lectures(course_id, title, description) VALUES(?,?,?)",
            (course_id, "测试作业", "测试作业描述")
        )
        lecture_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 创建测试考试
        conn.execute(
            "INSERT INTO exams(course_id, title, description, full_score) VALUES(?,?,?,?)",
            (course_id, "测试考试", "测试考试描述", 100)
        )
        exam_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 添加考试题目数据
        questions = [
            {"key": "1", "no": "1", "stem": "测试题干1", "answer": "测试答案1"},
            {"key": "2", "no": "2", "stem": "测试题干2", "answer": "测试答案2",
             "subquestions": [
                 {"key": "2.1", "no": "1", "stem": "小问1", "answer": "A"},
                 {"key": "2.2", "no": "2", "stem": "小问2", "answer": "B"},
             ]},
        ]
        conn.execute(
            "UPDATE exams SET scope_candidates=?, scope_selected=?, parse_status='done' WHERE id=?",
            (json.dumps(questions), json.dumps(["1", "2"]), exam_id)
        )

        conn.commit()

        # 把所有 ID 存到 app config 里，供测试方法访问
        main_app.app.config["TEST_ADMIN_UID"] = admin_id
        main_app.app.config["TEST_TEACHER_UID"] = teacher_id
        main_app.app.config["TEST_STUDENT_UID"] = student_id
        main_app.app.config["TEST_COURSE_ID"] = course_id
        main_app.app.config["TEST_LECTURE_ID"] = lecture_id
        main_app.app.config["TEST_EXAM_ID"] = exam_id

        # oid 签名 —— course/lecture 路由用 SignedIdConverter（<oid:...>），需要签名 URL
        signer = main_app.app.url_map.gradelogy_signer
        main_app.app.config["TEST_COURSE_OID"] = signer.dumps(course_id)
        main_app.app.config["TEST_LECTURE_OID"] = signer.dumps(lecture_id)
        main_app.app.config["TEST_EXAM_OID"] = signer.dumps(exam_id)

    yield main_app.app

    # 清理：恢复原值 + 删临时文件
    try:
        if orig_config_db is None:
            main_app.app.config.pop('DB_PATH', None)  # key 原本不存在就删掉
        else:
            main_app.app.config['DB_PATH'] = orig_config_db
    except Exception:
        pass
    try:
        db_module.DB_PATH = orig_db_module
    except Exception:
        pass
    try:
        import config as cfg_module
        cfg_module.TEMPORARY_GLOBAL_TEACHER_ACCESS = orig_temp_access
    except Exception:
        pass
    try:
        os.unlink(db_path)
    except OSError:
        pass


@pytest.fixture
def anon_client(app):
    """未登录的测试客户端（用于测试未鉴权行为）。"""
    return app.test_client()


@pytest.fixture
def client(app):
    """已登录为 teacher 的测试客户端。"""
    from utilities.sessions import session_epoch
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"] = app.config["TEST_TEACHER_UID"]
        s["auth_epoch"] = session_epoch("/tmp/gradelogy-page-errors")
        s["_csrf"] = "page-errors-token"
    return c


@pytest.fixture
def admin_client(app):
    """已登录为 admin 的测试客户端。"""
    from utilities.sessions import session_epoch
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"] = app.config["TEST_ADMIN_UID"]
        s["auth_epoch"] = session_epoch("/tmp/gradelogy-page-errors")
        s["_csrf"] = "page-errors-token"
    return c


@pytest.fixture
def student_client(app):
    """已登录为 student 的测试客户端。"""
    from utilities.sessions import session_epoch
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"] = app.config["TEST_STUDENT_UID"]
        s["auth_epoch"] = session_epoch("/tmp/gradelogy-page-errors")
        s["_csrf"] = "page-errors-token"
    return c


def login(client, username, password):
    """登录辅助函数。"""
    return client.post('/login', data={
        'username': username,
        'password': password,
    }, follow_redirects=True)


def logout(client):
    """登出辅助函数。"""
    return client.get('/logout', follow_redirects=True)


class TestPublicPages:
    """测试公开页面（无需登录）。"""
    
    def test_login_page(self, anon_client):
        """测试登录页面。"""
        rv = anon_client.get('/login')
        assert rv.status_code == 200
        assert '登录'.encode() in rv.data
    
    def test_index_redirects_to_login(self, anon_client):
        """测试首页重定向到登录。"""
        rv = anon_client.get('/')
        assert rv.status_code in (200, 302)


class TestAdminPages:
    """测试管理员页面。"""
    
    def test_admin_users(self, admin_client):
        rv = admin_client.get('/admin/users')
        assert rv.status_code == 200
    
    def test_admin_ai_usage(self, admin_client):
        rv = admin_client.get('/admin/ai-usage')
        assert rv.status_code == 200
    
    def test_admin_logs(self, admin_client):
        rv = admin_client.get('/admin/logs')
        assert rv.status_code == 200
    
    def test_admin_prompts(self, admin_client):
        rv = admin_client.get('/admin/prompts')
        assert rv.status_code == 200

    def test_admin_sidebar_nav(self, admin_client):
        html = admin_client.get('/admin/users').get_data(as_text=True)
        assert 'portal-sidebar' in html
        assert 'portal-bottom-nav' in html
        assert 'id="portal-more"' in html
        assert '系统管理' in html

    def test_about_dialog_closes_open_more_menu_before_showing(self, admin_client):
        html = admin_client.get('/admin/prompts').get_data(as_text=True)
        assert "btn.closest('dialog')" in html
        assert "document.getElementById('portal-more')" in html
        assert "document.getElementById('teacher-more')" in html
        assert "if (!dlg.open) dlg.showModal();" in html


class TestTeacherPages:
    """测试教师页面（client fixture 已登录为 teacher）。"""
    
    def test_courses_list(self, client):
        rv = client.get('/courses')
        assert rv.status_code == 200
    
    def test_course_detail(self, client):
        cid = client.application.config["TEST_COURSE_OID"]
        rv = client.get(f'/course/{cid}')
        assert rv.status_code == 200
    
    def test_lecture_detail(self, client):
        hid = client.application.config["TEST_LECTURE_OID"]
        rv = client.get(f'/lecture/{hid}')
        assert rv.status_code == 200
    
    def test_prompts_page(self, client):
        rv = client.get('/prompts')
        assert rv.status_code == 200
        assert '系统提示词'.encode() in rv.data
        assert '文件管理 · 只读'.encode() in rv.data
    
    def test_teacher_ai_usage(self, client):
        rv = client.get('/ai-usage')
        assert rv.status_code == 200
    
    def test_teacher_ai_usage_chart_data(self, client):
        rv = client.get('/ai-usage/chart-data')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert 'daily' in data
        assert 'scenes' in data

    def test_teacher_ai_usage_chart_fills_empty_days(self, client, app):
        """没有请求的日期也要出现在图表里。"""
        from datetime import timedelta

        import db as db_module
        from utilities.time_utils import beijing_wall_now

        now = beijing_wall_now().replace(microsecond=0)
        with app.app_context():
            conn = db_module.get_db()
            oid = conn.execute(
                "INSERT INTO ai_operations(teacher_id,operation_type,status,started_at) "
                "VALUES(?,?,?,?)",
                (app.config["TEST_TEACHER_UID"], "scope_analyze", "success",
                 now.isoformat(sep=" "))).lastrowid
            conn.execute(
                "INSERT INTO ai_usage_events(operation_id,attempt,prompt_tokens,"
                "completion_tokens,total_tokens,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (oid, 1, 100, 20, 120, "success", now.isoformat(sep=" ")))
            conn.commit()

        data = json.loads(client.get('/ai-usage/chart-data?period=7').data)
        days = data["daily"]
        expected = [(now.date() - timedelta(days=offset)).isoformat()
                    for offset in range(6, -1, -1)]
        assert [item["day"] for item in days] == expected
        assert days[-1]["total_tokens"] == 120
        assert days[0]["total_tokens"] == 0
        assert days[0]["request_count"] == 0
    
    def test_settings_page(self, client):
        rv = client.get('/settings')
        assert rv.status_code == 404
    
    def test_grading_queue(self, client):
        rv = client.get('/grading-queue')
        assert rv.status_code == 200


class TestExamPages:
    """测试考试相关页面（client fixture 已登录为 teacher）。"""
    
    def test_exam_detail(self, client):
        rv = client.get('/exam/1')
        assert rv.status_code == 200
    
    def test_exam_export_page(self, client):
        rv = client.get('/exam/1/export')
        assert rv.status_code == 200
    
    def test_exam_export_preview_html(self, client):
        rv = client.get('/exam/1/export/preview?format=html')
        assert rv.status_code == 200
        assert rv.content_type.startswith('text/html')
    
    def test_exam_export_preview_md(self, client):
        rv = client.get('/exam/1/export/preview?format=md')
        assert rv.status_code == 200
        assert 'markdown' in rv.content_type
    
    def test_exam_export_download(self, client):
        rv = client.get('/exam/1/export/download')
        assert rv.status_code == 200
        assert 'markdown' in rv.content_type
    
    def test_exam_package_export(self, client):
        rv = client.get('/exam/1/package/export')
        assert rv.status_code == 200
        assert rv.content_type == 'application/zip'


class TestStudentPages:
    """测试学生页面（用 student 登录）。"""
    
    def test_student_home(self, student_client):
        rv = student_client.get('/student')
        assert rv.status_code == 200
    
    def test_student_weak_points(self, student_client):
        rv = student_client.get('/student/weak-points')
        assert rv.status_code == 200

    def test_student_sidebar_nav(self, student_client):
        html = student_client.get('/student').get_data(as_text=True)
        assert 'portal-sidebar' in html
        assert 'portal-bottom-nav' in html
        assert 'id="portal-more"' in html
        assert '我的专属卡片' in html
        assert 'aria-current="page"' in html


class TestPromptsCatalogAPI:
    """测试提示词目录 API（client fixture 已登录为 teacher）。"""
    
    def test_prompt_catalog_content(self, client):
        rv = client.get('/prompts/catalog/grade_prompt')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert 'content' in data
        assert 'key' in data
    
    def test_prompt_catalog_with_subject(self, client):
        rv = client.get('/prompts/catalog/grade_prompt?subject=化学')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert data['subject'] == '化学'
    
    def test_prompt_catalog_not_found(self, client):
        rv = client.get('/prompts/catalog/nonexistent_prompt')
        assert rv.status_code == 404


class TestErrorHandling:
    """测试错误处理（client fixture 已登录为 teacher）。"""
    
    def test_404_page(self, client):
        rv = client.get('/nonexistent-page-12345')
        assert rv.status_code == 404
    
    def test_exam_not_found(self, client):
        rv = client.get('/exam/99999')
        assert rv.status_code == 404
    
    def test_course_not_found(self, client):
        rv = client.get('/course/99999')
        assert rv.status_code == 404


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
