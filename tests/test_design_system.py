"""Shared UI foundation and its internal, read-only style board."""
from pathlib import Path

import app as a


ROOT = Path(__file__).resolve().parents[1]


def test_shared_design_tokens_are_loaded_after_legacy_theme(isolated_app):
    response = isolated_app.test_client().get("/login")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'href="/static/design-tokens.css"' in html
    assert html.index('href="/static/responsive.css"') < html.index(
        'href="/static/design-tokens.css"')

    tokens = isolated_app.test_client().get("/static/design-tokens.css")
    assert tokens.status_code == 200
    css = tokens.get_data(as_text=True)
    for token, value in (("--brand-900", "#102b43"), ("--brand-600", "#0876c9"),
                         ("--surface-page", "#edf2f7"), ("--border-subtle", "#dce5ee")):
        assert token in css
        assert value in css
    assert "prefers-reduced-motion: reduce" in css


def test_read_only_style_guide_is_available_to_staff_only(teaching_app, client_for):
    with teaching_app.app_context():
        admin_id = a.get_db().execute(
            "SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()[0]

    for user_id in (admin_id, 2):
        response = client_for(user_id).get("/style-guide")
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "GradeLogy 组件样式板" in page
        assert "不执行保存、发布或删除" in page

    assert client_for(3).get("/style-guide").status_code == 403


def test_style_board_controls_cannot_submit_business_changes():
    template = (ROOT / "templates" / "style_guide.html").read_text(encoding="utf-8")
    assert "<form" not in template
    assert 'type="button"' in template
    assert "url_for(" not in template
