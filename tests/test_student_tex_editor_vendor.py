"""Static checks for the self-hosted CodeMirror 6 TeX editor bundle."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "static/vendor/codemirror6"
SCRIPT = VENDOR / "codemirror6.js"
STYLES = VENDOR / "codemirror6.css"
LICENSES = VENDOR / "LICENSES.md"


def test_vendor_bundle_exposes_the_stable_editor_api():
    bundle = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"GradeLogyTexEditor=Object\.freeze\(\{create:", bundle)
    for member in ("view", "getValue", "setValue", "destroy"):
        assert f"{member}:" in bundle
    for feature in (
        "line numbers",
        "bracket matching",
        "auto-close brackets",
        "line wrapping",
        "Tab indentation",
        "undo/redo",
        "TeX/LaTeX syntax highlighting",
    ):
        assert feature in bundle[:500]


def test_vendor_bundle_is_self_hosted_and_includes_editor_styles():
    bundle = SCRIPT.read_text(encoding="utf-8")
    styles = STYLES.read_text(encoding="utf-8")
    assert not re.search(r"(?:from\s*|import\s*\()\s*['\"]https?://", bundle)
    assert not re.search(r"(?:unpkg|cdnjs|jsdelivr)\.com", bundle + styles, re.IGNORECASE)
    assert ".cm-editor" in styles
    assert ".cm-gutters" in styles


def test_vendor_attribution_covers_codemirror_and_transitive_mit_licenses():
    attribution = LICENSES.read_text(encoding="utf-8")
    assert "MIT License" in attribution
    for package in (
        "@codemirror/view",
        "@codemirror/commands",
        "@codemirror/legacy-modes",
        "@lezer/common",
        "@marijn/find-cluster-break",
        "style-mod",
        "w3c-keyname",
    ):
        assert package in attribution


def test_only_prebuilt_assets_and_attribution_are_shipped():
    assert SCRIPT.is_file() and SCRIPT.stat().st_size > 100_000
    assert STYLES.is_file() and STYLES.stat().st_size > 100
    assert LICENSES.is_file()
    assert not (VENDOR / "node_modules").exists()
