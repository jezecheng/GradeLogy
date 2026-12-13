"""Static behavior contract for self-rated practice spacing and fading UI."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_practice_card_offers_only_explicit_self_ratings():
    template = (ROOT / "templates/student_variant_bank.html").read_text(encoding="utf-8")
    script = (ROOT / "static/student_practice_scheduler.js").read_text(encoding="utf-8")
    for rating in ("again", "hard", "good", "easy"):
        assert f'data-practice-rating="{rating}"' in template
    assert "按自己的回忆情况自评" in template
    assert "AI 批改结果不会自动更新掌握状态" in template
    assert "rating: rating" in script
    assert "X-CSRF-Token" in script
    assert "student_practice_attempt" not in script


def test_default_queue_explains_fading_and_has_mastered_and_all_filters():
    template = (ROOT / "templates/student_variant_bank.html").read_text(encoding="utf-8")
    route = (ROOT / "student_variant_routes.py").read_text(encoding="utf-8")
    assert 'name="mastery"' in template
    assert "暂时淡出（到期可回来）" in template
    assert "已掌握（含未到期维护）" in route
    assert "mastery_enabled" in route
    assert "mature_interval_days" in route
