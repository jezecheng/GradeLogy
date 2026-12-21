"""学生端学习导航入口与目标页标题契约。"""
from html.parser import HTMLParser


class StudentNavigationParser(HTMLParser):
    """提取导航容器内真实链接及页面标题，不依赖整页文本排列。"""

    VOID_ELEMENTS = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                     "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, html):
        super().__init__()
        self.stack = []
        self.links = []
        self.headings = []
        self._active_link = None
        self._active_heading = None
        self.feed(html)

    @staticmethod
    def _classes(attrs):
        return set(attrs.get("class", "").split())

    def handle_starttag(self, tag, raw_attrs):
        attrs = dict(raw_attrs)
        ancestors = list(self.stack)
        if tag == "a":
            self._active_link = {"href": attrs.get("href"), "text": [], "ancestors": ancestors}
        elif tag == "h1":
            self._active_heading = []
        if tag not in self.VOID_ELEMENTS:
            self.stack.append((tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID_ELEMENTS:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self._active_link is not None:
            self._active_link["text"].append(data)
        if self._active_heading is not None:
            self._active_heading.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._active_link is not None:
            self._active_link["text"] = " ".join("".join(self._active_link["text"]).split())
            self.links.append(self._active_link)
            self._active_link = None
        elif tag == "h1" and self._active_heading is not None:
            self.headings.append(" ".join("".join(self._active_heading).split()))
            self._active_heading = None

        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    @staticmethod
    def _has_ancestor(link, tag, *, class_name=None, element_id=None):
        for ancestor_tag, attrs in link["ancestors"]:
            if ancestor_tag != tag:
                continue
            if class_name is not None and class_name not in StudentNavigationParser._classes(attrs):
                continue
            if element_id is not None and attrs.get("id") != element_id:
                continue
            return True
        return False

    def sidebar_links(self):
        return [link for link in self.links
                if self._has_ancestor(link, "aside", class_name="portal-sidebar")
                and self._has_ancestor(link, "nav")]

    def role_navigation_links(self):
        return [link for link in self.links
                if self._has_ancestor(link, "aside", class_name="portal-sidebar")
                or self._has_ancestor(link, "aside", class_name="teacher-sidebar")
                or self._has_ancestor(link, "div", class_name="portal-more-links")
                or self._has_ancestor(link, "div", class_name="teacher-more-links")]

    def mobile_links(self):
        return [link for link in self.links
                if self._has_ancestor(link, "nav", class_name="portal-bottom-nav")]

    def more_menu_links(self):
        return [link for link in self.links
                if self._has_ancestor(link, "dialog", element_id="portal-more")
                and self._has_ancestor(link, "div", class_name="portal-more-links")]


def test_student_desktop_navigation_order(client_for, route_url):
    response = client_for(3).get(route_url("student_home"))
    assert response.status_code == 200
    page = StudentNavigationParser(response.get_data(as_text=True))

    expected = [
        ("学习助手", route_url("student_home")),
        ("校内试卷", route_url("student_school_exams")),
        ("模拟考试", route_url("student_exam_list")),
        ("校外题库", route_url("student_bank")),
        ("我的错题本", route_url("student_wrong_questions")),
        ("我的专属题库", route_url("student_practice_questions")),
        ("我的专属卡片", route_url("student_cards")),
        ("薄弱点", route_url("student_weak_points")),
    ]
    assert [(link["text"], link["href"]) for link in page.sidebar_links()[:len(expected)]] == expected


def test_student_mobile_navigation_keeps_five_core_destinations(client_for, route_url):
    response = client_for(3).get(route_url("student_home"))
    assert response.status_code == 200
    page = StudentNavigationParser(response.get_data(as_text=True))

    expected_destinations = [
        route_url("student_home"),
        route_url("student_school_exams"),
        route_url("student_bank"),
        route_url("student_wrong_questions"),
        route_url("student_practice_questions"),
    ]
    links = page.mobile_links()
    assert len(links) == 5
    assert [link["href"] for link in links] == expected_destinations

    more_hrefs = {link["href"] for link in page.more_menu_links()}
    assert route_url("student_dashboard") in more_hrefs
    assert route_url("student_cards") in more_hrefs
    assert route_url("student_weak_points") in more_hrefs


def test_teacher_and_admin_navigation_exclude_student_personal_destinations(
        client_for, route_url):
    student_destinations = {
        route_url("student_home"),
        route_url("student_dashboard"),
        route_url("student_school_exams"),
        route_url("student_bank"),
        route_url("student_wrong_questions"),
        route_url("student_practice_questions"),
        route_url("student_cards"),
        route_url("student_weak_points"),
    }

    for user_id, endpoint in ((2, "courses"), (1, "admin_users")):
        response = client_for(user_id).get(route_url(endpoint))
        assert response.status_code == 200
        page = StudentNavigationParser(response.get_data(as_text=True))
        assert not student_destinations.intersection(
            link["href"] for link in page.role_navigation_links()
        ), endpoint


def test_student_learning_pages_have_contract_headings(client_for, route_url):
    expected = {
        "student_practice_questions": "我的专属题库",
        "student_cards": "我的专属卡片",
        "student_school_exams": "校内试卷",
        "student_bank": "校外题库",
    }
    client = client_for(3)

    for endpoint, heading in expected.items():
        response = client.get(route_url(endpoint))
        assert response.status_code == 200, endpoint
        page = StudentNavigationParser(response.get_data(as_text=True))
        assert heading in page.headings, (endpoint, page.headings)
