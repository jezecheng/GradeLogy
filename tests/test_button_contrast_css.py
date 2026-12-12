"""Shared high-contrast action colors must not be overridden by global resets."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def _rule(css, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"missing CSS rule for {selector}"
    return match.group(1)


def _hex(value):
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(rgb):
    values = [channel / 255 for channel in rgb]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
              for value in values]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(foreground, background):
    first, second = _luminance(foreground), _luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def test_global_link_color_reset_is_low_specificity_for_component_actions():
    tokens = (ROOT / "static" / "design-tokens.css").read_text(encoding="utf-8")
    assert ":where(body:not(.sap-login-shell)) a {" in tokens
    assert ".portal-ui button:not([class]):not(:disabled)" in tokens
    assert ".teacher-ui button:not([class]):not(:disabled)" in tokens
    assert (".portal-ui button:not(.ghost):not(.danger):not(.btn-link):not(.difficulty-star):"
            "not(.nav-help):not(:disabled) {\n  background-color:") not in tokens


def test_primary_and_secondary_system_bank_buttons_have_readable_foregrounds():
    css = (ROOT / "static" / "system_bank.css").read_text(encoding="utf-8")
    primary = _rule(css, ".bank-button")
    secondary = _rule(css, ".bank-button-secondary")
    primary_bg = _hex(re.search(r"background:\s*(#[0-9a-fA-F]{3,6})", primary).group(1))
    primary_fg = _hex(re.search(r"color:\s*(#[0-9a-fA-F]{3,6})", primary).group(1))
    secondary_bg = _hex(re.search(r"background:\s*(#[0-9a-fA-F]{3,6})", secondary).group(1))
    secondary_fg = _hex(re.search(r"color:\s*(#[0-9a-fA-F]{3,6})", secondary).group(1))
    assert _contrast(primary_fg, primary_bg) >= 4.5
    assert _contrast(secondary_fg, secondary_bg) >= 4.5
