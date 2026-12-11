"""公开登录帮助与匿名登录失败信息回归测试。"""
import re
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

import app as a
from werkzeug.security import check_password_hash, generate_password_hash


class LoginHelpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gradelogy-login-help-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = a.create_app({
            "DATA_DIR": str(self.root),
            "SECRET_KEY": "login-help-test-secret",
            "TESTING": True,
            "AUTO_BACKUP": False,
            "AUTO_MODEL_SYNC": False,
            "AUTO_GRADE": False,
        })
        a.initialize_app(self.app, start_workers=False)
        with self.app.app_context():
            a.get_db().execute(
                "INSERT INTO users(username,password_hash,display_name,role,active) "
                "VALUES(?,?,?,?,1)",
                ("known-user", generate_password_hash("correct-password"), "测试教师", "teacher"))
            a.get_db().commit()
        self.client = self.app.test_client()

    def test_anonymous_login_shows_public_help_and_keeps_form_and_csrf(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        for text in ("GradeLogy", "作业与复核", "试卷资料工作台", "个人学习空间",
                     "快速上手", "系统架构", "系统时间", "本次启动", "系统版本"):
            with self.subTest(text=text):
                self.assertIn(text, page)
        with self.client.session_transaction() as session:
            self.assertNotIn("uid", session)

        class LoginFormParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.form = None
                self.inputs = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "form" and attrs.get("method") == "post":
                    self.form = attrs
                if tag == "input":
                    self.inputs.append(attrs)

        parser = LoginFormParser()
        parser.feed(response.get_data(as_text=True))
        self.assertIsNotNone(parser.form)
        by_name = {field.get("name"): field for field in parser.inputs}
        self.assertIn("required", by_name["username"])
        self.assertEqual(by_name["password"].get("type"), "password")
        self.assertIn("required", by_name["password"])
        self.assertEqual(by_name["_csrf"].get("type"), "hidden")
        self.assertTrue(by_name["_csrf"].get("value"))

    def test_login_documentation_links_are_public_and_allowlisted(self):
        for name in ("quick-start", "architecture"):
            with self.subTest(name=name):
                page = self.client.get(f"/login/docs/{name}")
                self.assertEqual(page.status_code, 200)
                self.assertIn("GradeLogy", page.get_data(as_text=True))
        self.assertEqual(self.client.get("/login/docs/admin").status_code, 404)

    def test_start_time_is_set_once_for_each_initialized_app(self):
        first = self.app.extensions["gradelogy_started_at"]
        a.initialize_app(self.app, start_workers=False)
        self.assertEqual(self.app.extensions["gradelogy_started_at"], first)

    def test_help_root_redirects_to_the_current_role_manual(self):
        with self.app.app_context():
            db = a.get_db()
            admin_id = db.execute(
                "SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            teacher_id = db.execute(
                "SELECT id FROM users WHERE username='known-user'"
            ).fetchone()["id"]
            db.execute(
                "INSERT INTO users(username,password_hash,display_name,role,active) "
                "VALUES('help-student','x','合成学生','student',1)")
            student_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()

        self.assertTrue(self.client.get("/help").headers["Location"].startswith("/login"))
        for uid, role in ((admin_id, "admin"), (teacher_id, "teacher"),
                          (student_id, "student")):
            with self.subTest(role=role):
                client = self.app.test_client()
                with client.session_transaction() as session:
                    session["uid"] = uid
                    session["auth_epoch"] = a.session_epoch(str(self.root))
                response = client.get("/help")
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["Location"], f"/help/{role}")
                manual = client.get(response.headers["Location"])
                self.assertEqual(manual.status_code, 200)
                self.assertIn('href="/help"', manual.get_data(as_text=True))
                self.assertIn("关于 GradeLogy", manual.get_data(as_text=True))

        student = self.app.test_client()
        with student.session_transaction() as session:
            session["uid"] = student_id
            session["auth_epoch"] = a.session_epoch(str(self.root))
        self.assertEqual(student.get("/help/admin").status_code, 404)

    def test_bootstrap_admin_and_created_default_accounts_can_keep_initial_password(self):
        client = self.app.test_client()
        page = client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        login = client.post("/login", data={
            "_csrf": csrf, "username": "admin", "password": "admin123",
        })
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.headers["Location"], "/")

        with self.app.app_context():
            admin = a.get_db().execute(
                "SELECT id,must_change_password FROM users WHERE username='admin'"
            ).fetchone()
        self.assertEqual(admin["must_change_password"], 0)

        page = client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        csrf = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        created = client.post("/admin/users/create", data={
            "_csrf": csrf, "username": "default-student", "display_name": "合成学生",
            "role": "student", "password": "123456",
        })
        self.assertEqual(created.status_code, 302)
        with self.app.app_context():
            student = a.get_db().execute(
                "SELECT id,must_change_password FROM users WHERE username='default-student'"
            ).fetchone()
        self.assertEqual(student["must_change_password"], 0)

        reset = client.post(f"/admin/users/{student['id']}/reset", data={
            "_csrf": csrf, "password": "123456",
        })
        self.assertEqual(reset.status_code, 302)
        with self.app.app_context():
            changed = a.get_db().execute(
                "SELECT must_change_password FROM users WHERE id=?", (student["id"],)
            ).fetchone()[0]
        self.assertEqual(changed, 0)

    def test_failed_login_does_not_disclose_account_existence(self):
        page = self.client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        unknown = self.client.post("/login", data={
            "_csrf": csrf, "username": "missing-user", "password": "anything",
        })
        wrong_password = self.client.post("/login", data={
            "_csrf": csrf, "username": "known-user", "password": "wrong-password",
        })
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(wrong_password.status_code, 200)
        unknown_page = unknown.get_data(as_text=True)
        password_page = wrong_password.get_data(as_text=True)
        # The page clock changes on every request; compare all other rendered content.
        normalize_clock = lambda page: re.sub(
            r'<time id="system-clock"[^>]*>.*?</time>',
            '<time id="system-clock">[clock]</time>', page, flags=re.DOTALL)
        self.assertEqual(normalize_clock(unknown_page), normalize_clock(password_page))
        self.assertIn("用户名或密码错误", unknown_page)
        for disclosure in ("用户不存在", "账号不存在", "未注册", "missing-user", "known-user"):
            self.assertNotIn(disclosure, unknown_page)

    def test_system_initial_passwords_remain_usable_for_legacy_accounts(self):
        initial_passwords = ("admin123", "123456")
        with self.app.app_context():
            db = a.get_db()
            for index, password in enumerate(initial_passwords):
                db.execute(
                    "INSERT INTO users(username,password_hash,display_name,role,active,must_change_password) "
                    "VALUES(?,?,?,?,1,1)",
                    (f"legacy-default-{index}", generate_password_hash(password), "测试账号", "teacher"),
                )
            db.commit()

        for index, password in enumerate(initial_passwords):
            with self.subTest(password_index=index):
                client = self.app.test_client()
                page = client.get("/login")
                csrf = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
                response = client.post("/login", data={
                    "_csrf": csrf,
                    "username": f"legacy-default-{index}",
                    "password": password,
                })
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["Location"], "/")
                with self.app.app_context():
                    required = a.get_db().execute(
                        "SELECT must_change_password FROM users WHERE username=?",
                        (f"legacy-default-{index}",),
                    ).fetchone()[0]
                self.assertEqual(required, 0)

    def test_random_temporary_password_still_requires_change(self):
        with self.app.app_context():
            a.get_db().execute(
                "INSERT INTO users(username,password_hash,display_name,role,active,must_change_password) "
                "VALUES(?,?,?, 'student',1,1)",
                ("temporary-user", generate_password_hash("random-temp-987"), "临时账号"),
            )
            a.get_db().commit()
        client = self.app.test_client()
        page = client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        response = client.post("/login", data={
            "_csrf": csrf, "username": "temporary-user", "password": "random-temp-987",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/password")
        password_page = client.get("/password")
        self.assertIn("一次性临时密码", password_page.get_data(as_text=True))

    def test_password_change_accepts_system_initial_password(self):
        client = self.app.test_client()
        login_page = client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"',
                         login_page.get_data(as_text=True)).group(1)
        login = client.post("/login", data={
            "_csrf": csrf, "username": "known-user", "password": "correct-password",
        })
        self.assertEqual(login.status_code, 302)

        for index, password in enumerate(("admin123", "123456")):
            with self.subTest(password_index=index):
                password_page = client.get("/password")
                password_csrf = re.search(
                    r'name="_csrf" value="([^"]+)"', password_page.get_data(as_text=True)
                ).group(1)
                response = client.post("/password", data={
                    "_csrf": password_csrf,
                    "old": "correct-password",
                    "new": password,
                }, follow_redirects=True)
                self.assertIn("密码已更新", response.get_data(as_text=True))
                with self.app.app_context():
                    row = a.get_db().execute(
                        "SELECT password_hash,must_change_password FROM users WHERE username=?",
                        ("known-user",),
                    ).fetchone()
                self.assertTrue(check_password_hash(row["password_hash"], password))
                self.assertEqual(row["must_change_password"], 0)
                # Restore a distinct current password before testing the other default.
                if index == 0:
                    password_page = client.get("/password")
                    password_csrf = re.search(
                        r'name="_csrf" value="([^"]+)"', password_page.get_data(as_text=True)
                    ).group(1)
                    client.post("/password", data={
                        "_csrf": password_csrf,
                        "old": password,
                        "new": "correct-password",
                    })

    def test_password_change_rejects_reusing_a_custom_current_password(self):
        client = self.app.test_client()
        login_page = client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"', login_page.get_data(as_text=True)).group(1)
        login = client.post("/login", data={
            "_csrf": csrf, "username": "known-user", "password": "correct-password",
        })
        self.assertEqual(login.status_code, 302)

        password_page = client.get("/password")
        password_csrf = re.search(
            r'name="_csrf" value="([^"]+)"', password_page.get_data(as_text=True)
        ).group(1)
        response = client.post("/password", data={
            "_csrf": password_csrf,
            "old": "correct-password",
            "new": "correct-password",
        }, follow_redirects=True)
        self.assertIn("新密码不能与当前密码相同", response.get_data(as_text=True))

    def test_login_next_blocks_protocol_relative_and_backslash_targets(self):
        from urllib.parse import quote

        for target in ("//evil.example", "/\\evil.example", "/\tevil.example",
                       "https://evil.example"):
            with self.subTest(target=target):
                client = self.app.test_client()
                page = client.get("/login")
                csrf = re.search(r'name="_csrf" value="([^"]+)"',
                                 page.get_data(as_text=True)).group(1)
                response = client.post("/login?next=" + quote(target, safe=""),
                                       data={"_csrf": csrf, "username": "known-user",
                                             "password": "correct-password"})
                self.assertEqual(response.status_code, 302)
                location = response.headers["Location"]
                self.assertTrue(location.startswith("/"))
                self.assertNotIn("evil.example", location.replace("%2F", "/").lower())

        client = self.app.test_client()
        page = client.get("/login")
        csrf = re.search(r'name="_csrf" value="([^"]+)"',
                         page.get_data(as_text=True)).group(1)
        response = client.post("/login?next=/student/cards",
                               data={"_csrf": csrf, "username": "known-user",
                                     "password": "correct-password"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/student/cards")

    def test_assistant_has_explicit_font_choices_and_two_resize_anchors(self):
        with self.client.session_transaction() as session:
            session["uid"] = 2
            session["auth_epoch"] = a.session_epoch(str(self.root))
        response = self.client.get("/help/teacher")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('id="assistant-font-small"', page)
        self.assertIn('data-font-size="15"', page)
        self.assertIn('id="assistant-font-large"', page)
        self.assertIn('data-font-size="18"', page)
        self.assertIn('id="assistant-resize-top-left"', page)
        self.assertIn('id="assistant-resize-bottom-left"', page)


if __name__ == "__main__":
    unittest.main()
