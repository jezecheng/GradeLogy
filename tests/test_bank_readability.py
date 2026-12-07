"""相关题公式保持完整并进入 KaTeX；核心正文比辅助元信息突出。"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import app as a
from tests.test_bank_metadata import marked_paper  # noqa: F401
from tests.test_system_bank import bank_app, manifest  # noqa: F401
from utilities import system_bank as bank


FORMULAS = [
    (r"$f(x)=\frac{x^2+1}{x-1}$", r"f(x)=\frac{x^2+1}{x-1}"),
    (r"\(\sqrt{a^2+b^2}\)", r"\sqrt{a^2+b^2}"),
    (r"$$\sum_{i=1}^{n}i=\frac{n(n+1)}{2}$$", r"\sum_{i=1}^{n}i=\frac{n(n+1)}{2}"),
    (r"\[\begin{aligned}x&=1\\y&=2\end{aligned}\]", r"\begin{aligned}x&=1\\y&=2\end{aligned}"),
]


@pytest.mark.parametrize("formula,expression", FORMULAS)
def test_formula_preview_never_cuts_tex_delimiters(formula, expression):
    text = "已知背景条件。" * 20 + formula + "，求结论。"
    assert len(text) > 90
    assert bank._stem_preview(text) == text
    assert bank._stem_preview("普通文字" * 50) == ("普通文字" * 50)[:90] + "…"


@pytest.mark.parametrize("uid", [1, 2, 6, 3])
def test_all_roles_related_preview_is_a_math_rendering_target(bank_app, marked_paper, client_for, route_url, uid):
    formula = FORMULAS[0][0]
    text = "保留完整公式。" * 20 + formula
    with bank_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT question_json FROM system_bank_questions WHERE id=?", (marked_paper["other_qid"],)).fetchone()
        data = json.loads(row[0])
        data["stem"] = text
        db.execute("UPDATE system_bank_questions SET stem=?,question_json=? WHERE id=?",
                   (text, bank._json(data), marked_paper["other_qid"]))
        db.commit()
    endpoint = "student_bank_question" if uid == 3 else "system_bank_question"
    response = client_for(uid).get(route_url(endpoint, qid=marked_paper["qid"]))
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'class="bank-related-stem question-stem"' in html
    assert formula in html
    assert ".bank-related-stem,.review-item" in html
    assert "has-rendered-math" in html


def test_preserved_formulas_render_with_the_real_offline_katex_bundle():
    if not shutil.which("node"):
        pytest.skip("Node is required for the offline KaTeX regression")
    root = Path(__file__).resolve().parents[1]
    script = "const katex=require('./static/vendor/katex/katex.min.js'); const cases=" + json.dumps([expression for _, expression in FORMULAS]) + "; for(const tex of cases){const html=katex.renderToString(tex,{throwOnError:true}); if(!html.includes('katex-html')) throw new Error('Not rendered');}"
    result = subprocess.run(["node", "-e", script], cwd=root, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_bank_readability_styles_keep_metadata_smaller_than_core_content():
    root = Path(__file__).resolve().parents[1]
    bank_css = (root / "static/system_bank.css").read_text()
    assert ".bank-workspace .question-stem { font-size: 18px;" in bank_css
    assert ".bank-workspace .bank-related-stem { font-size: 16px;" in bank_css
    assert ".bank-related-stem.has-rendered-math { display: block; -webkit-line-clamp: unset;" in bank_css
    assert ".bank-workspace .bank-answer h4 { font-size: 16px;" in bank_css
