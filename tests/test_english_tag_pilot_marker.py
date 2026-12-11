"""Public pilot notices must not imply unfinished English features are live."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_login_feature_overview_marks_english_tag_pilot_as_in_development(isolated_app):
    response = isolated_app.test_client().get("/login")
    assert response.status_code == 200
    assert "英语考点闭环 · 首期试点开发中" in response.get_data(as_text=True)


def test_student_manual_distinguishes_planned_pilot_from_live_features():
    manual = (ROOT / "docs" / "student.md").read_text(encoding="utf-8")
    assert "英语考点闭环 · 首期试点开发中" in manual
    assert "当前仍处于开发准备阶段" in manual
    assert "不代表新考点簇流程已经开放" in manual


def test_english_tagify_prompt_separates_word_form_format_from_word_class_concepts():
    prompt = (ROOT / "prompts" / "system_bank" / "tag_only.md").read_text(encoding="utf-8")
    assert "词形转换 / 用所给词的适当形式" in prompt
    assert "不要与“词形转换”互相替代" in prompt
    assert "题型、题目章节标题和命题指令不得混进 tags" in prompt
    assert "method_tags 只写解题过程" in prompt
