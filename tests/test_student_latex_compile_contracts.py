import pytest

from utilities.student_latex_compile_contracts import validate_compile_request


def _request(**updates):
    request = {
        "revision": 3,
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_profile": "base",
        "packages": [],
    }
    request.update(updates)
    return request


def test_compile_request_accepts_supported_engines_and_dynamic_packages():
    result = validate_compile_request(_request(
        engine="lualatex", package_profile="course-english-v2",
        packages=["babel", "microtype", "fontawesome5"],
    ))
    assert result["engine"] == "lualatex"
    assert result["packages"] == ["babel", "microtype", "fontawesome5"]


@pytest.mark.parametrize("changes", [
    {"revision": True},
    {"engine": "latexmk"},
    {"texlive_version": "../../etc"},
    {"package_profile": "../cache"},
    {"packages": ["../../payload"]},
    {"packages": ["babel", "Babel"]},
    {"packages": ["x" * 65]},
    {"packages": ["x"] * 101},
])
def test_compile_request_rejects_invalid_or_ambiguous_values(changes):
    with pytest.raises(ValueError):
        validate_compile_request(_request(**changes))


def test_compile_request_rejects_unknown_fields_and_missing_fields():
    with pytest.raises(ValueError, match="exactly"):
        validate_compile_request({**_request(), "tex_source": "untrusted"})
    incomplete = _request()
    incomplete.pop("packages")
    with pytest.raises(ValueError, match="exactly"):
        validate_compile_request(incomplete)
