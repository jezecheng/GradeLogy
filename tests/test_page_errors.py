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
    
    # 使用临时数据库
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    
    main_app.app.config['TESTING'] = True
    main_app.app.config['DB_PATH'] = db_path
    main_app.app.config['WTF_CSRF_ENABLED'] = False
    
    with main_app.app.app_context():
        import db
        db.init_db(db_path)
        
        # 创建测试用户
        conn = db.get_db(db_path)
        from werkzeug.security import generate_password_hash
        
        # 管理员
        conn.execute(
            "INSERT INTO users(username, password_hash, role, display_name, active) VALUES(?,?,?,?,?)",
            ("admin", generate_password_hash("admin123"), "admin", "管理员", 1)
        )
        # 教师
        conn.execute(
            "INSERT INTO users(username, password_hash, role, display_name, active) VALUES(?,?,?,?,?)",
            ("teacher", generate_password_hash("teacher123"), "teacher", "测试教师", 1)
        )
        # 学生
        conn.execute(
            "INSERT INTO users(username, password_hash, role, display_name, active) VALUES(?,?,?,?,?)",
            ("student", generate_password_hash("student123"), "student", "测试学生", 1)
        )
        
        # 创建测试课程
        conn.execute(
            "INSERT INTO courses(name, description) VALUES(?,?)",
            ("测试课程", "用于测试的课程")
        )
        course_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        
        # 关联教师和课程
        conn.execute(
            "INSERT INTO course_teachers(course_id, teacher_id) VALUES(?,?)",
            (course_id, 2)  # teacher_id = 2
        )
        
        # 注册学生到课程
        conn.execute(
            "INSERT INTO enrollments(course_id, student_id) VALUES(?,?)",
            (course_id, 3)  # student_id = 3
        )
        
        # 创建测试讲次
        conn.execute(
            "INSERT INTO lectures(course_id, title, description) VALUES(?,?,?)",
            (course_id, "测试讲次", "测试讲次描述")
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
        
        # 创建默认提示词
        for kind in ('grade', 'report', 'tag_horizontal', 'tag_vertical'):
            conn.execute(
                "INSERT INTO prompts(teacher_id, kind, name, content, is_default) VALUES(?,?,?,?,?)",
                (None, kind, f"默认{kind}提示词", f"这是默认的{kind}提示词内容", 1)
            )
        
        conn.commit()
    
    yield main_app.app
    
    # 清理
    os.unlink(db_path)


@pytest.fixture
def client(app):
    """创建测试客户端。"""
    return app.test_client()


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
    """测试公开页面。"""
    
    def test_login_page(self, client):
        """测试登录页面。"""
        rv = client.get('/login')
        assert rv.status_code == 200
        assert '登录'.encode() in rv.data
    
    def test_index_redirects_to_login(self, client):
        """测试首页重定向到登录。"""
        rv = client.get('/')
        assert rv.status_code in (200, 302)


class TestAdminPages:
    """测试管理员页面。"""
    
    def test_admin_users(self, client):
        """测试用户管理页面。"""
        login(client, 'admin', 'admin123')
        rv = client.get('/admin/users')
        assert rv.status_code == 200
    
    def test_admin_ai_usage(self, client):
        """测试 AI 用量页面（管理员）。"""
        login(client, 'admin', 'admin123')
        rv = client.get('/admin/ai-usage')
        assert rv.status_code == 200
    
    def test_admin_logs(self, client):
        """测试日志页面。"""
        login(client, 'admin', 'admin123')
        rv = client.get('/admin/logs')
        assert rv.status_code == 200
    
    def test_admin_prompts(self, client):
        """测试提示词管理页面（管理员）。"""
        login(client, 'admin', 'admin123')
        rv = client.get('/admin/prompts')
        assert rv.status_code == 200


class TestTeacherPages:
    """测试教师页面。"""
    
    def test_courses_list(self, client):
        """测试课程列表。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/courses')
        assert rv.status_code == 200
    
    def test_course_detail(self, client):
        """测试课程详情。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/course/1')
        assert rv.status_code == 200
    
    def test_lecture_detail(self, client):
        """测试讲次详情。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/lecture/1')
        assert rv.status_code == 200
    
    def test_prompts_page(self, client):
        """测试我的提示词页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/prompts')
        assert rv.status_code == 200
        assert '我的提示词'.encode() in rv.data
    
    def test_teacher_ai_usage(self, client):
        """测试 AI 用量页面（教师）。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/ai-usage')
        assert rv.status_code == 200
    
    def test_teacher_ai_usage_chart_data(self, client):
        """测试 AI 用量图表数据 API。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/ai-usage/chart-data')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert 'daily' in data
        assert 'scenes' in data
    
    def test_settings_page(self, client):
        """测试设置页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/settings')
        assert rv.status_code == 200
    
    def test_grading_queue(self, client):
        """测试批阅队列页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/grading-queue')
        assert rv.status_code == 200


class TestExamPages:
    """测试考试相关页面。"""
    
    def test_exam_detail(self, client):
        """测试考试详情页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1')
        assert rv.status_code == 200
    
    def test_exam_export_page(self, client):
        """测试导出设置页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1/export')
        assert rv.status_code == 200
    
    def test_exam_export_preview_html(self, client):
        """测试导出预览（HTML）。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1/export/preview?format=html')
        assert rv.status_code == 200
        assert rv.content_type.startswith('text/html')
    
    def test_exam_export_preview_md(self, client):
        """测试导出预览（Markdown）。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1/export/preview?format=md')
        assert rv.status_code == 200
        assert 'markdown' in rv.content_type
    
    def test_exam_export_download(self, client):
        """测试下载 Markdown。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1/export/download')
        assert rv.status_code == 200
        assert 'markdown' in rv.content_type
    
    def test_exam_package_export(self, client):
        """测试导出数据包。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/1/package/export')
        assert rv.status_code == 200
        assert rv.content_type == 'application/zip'


class TestStudentPages:
    """测试学生页面。"""
    
    def test_student_home(self, client):
        """测试学生首页。"""
        login(client, 'student', 'student123')
        rv = client.get('/student')
        assert rv.status_code == 200
    
    def test_student_weak_points(self, client):
        """测试薄弱点页面。"""
        login(client, 'student', 'student123')
        rv = client.get('/student/weak-points')
        assert rv.status_code == 200


class TestPromptsCatalogAPI:
    """测试提示词目录 API。"""
    
    def test_prompt_catalog_content(self, client):
        """测试获取提示词内容。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/prompts/catalog/grade_prompt')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert 'content' in data
        assert 'key' in data
    
    def test_prompt_catalog_with_subject(self, client):
        """测试按学科获取提示词内容。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/prompts/catalog/grade_prompt?subject=化学')
        assert rv.status_code == 200
        data = json.loads(rv.data)
        assert data['subject'] == '化学'
    
    def test_prompt_catalog_not_found(self, client):
        """测试获取不存在的提示词。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/prompts/catalog/nonexistent_prompt')
        assert rv.status_code == 404


class TestErrorHandling:
    """测试错误处理。"""
    
    def test_404_page(self, client):
        """测试 404 页面。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/nonexistent-page-12345')
        assert rv.status_code == 404
    
    def test_exam_not_found(self, client):
        """测试访问不存在的考试。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/exam/99999')
        assert rv.status_code == 404
    
    def test_course_not_found(self, client):
        """测试访问不存在的课程。"""
        login(client, 'teacher', 'teacher123')
        rv = client.get('/course/99999')
        assert rv.status_code == 404


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
