import hashlib

import pytest

from utilities.student_latex_packages import resolve_package_lock


def _index(entries=None, **updates):
    result = {
        "schema_version": 1,
        "texlive_version": "2026",
        "packages": entries or {
            "alpha": {
                "version": "1.2",
                "archive_sha256": "a" * 64,
                "dependencies": ["beta"],
                "engines": ["xelatex", "lualatex"],
            },
            "beta": {"version": "2.0", "archive_sha256": "b" * 64},
        },
    }
    result.update(updates)
    return result


def _resolve(index=None, **updates):
    args = {
        "package_profile": "base",
        "texlive_version": "2026",
        "engine": "xelatex",
        "requested_packages": ["alpha"],
        "local_files": {},
        "index": index or _index(),
        "cache_root": "/offline/cache",
    }
    args.update(updates)
    return resolve_package_lock(**args)


def test_resolves_dependency_closure_and_deterministic_versioned_lock():
    first = _resolve()
    second = _resolve(requested_packages=["alpha"])
    assert [entry["ctan_package"] for entry in first["packages"]] == ["alpha", "beta"]
    assert first["packages"][1]["requested_name"] == "alpha"
    assert first["layer_id"] == second["layer_id"]
    assert first["lock_sha256"] == second["lock_sha256"]
    assert len(first["layer_id"]) == 64
    assert first["layer_id"].isalnum()


def test_local_tex_files_affect_lock_hash_but_not_shared_layer_identity():
    source = b"\\ProvidesPackage{local}"
    locked = _resolve(local_files={"local.sty": source})
    assert locked["local_files"] == [{
        "file_name": "local.sty", "sha256": hashlib.sha256(source).hexdigest(),
        "size_bytes": len(source),
    }]
    no_locals = _resolve()
    changed_local = _resolve(local_files={"local.sty": source + b" changed"})
    assert locked["layer_id"] == no_locals["layer_id"] == changed_local["layer_id"]
    assert locked["lock_sha256"] != no_locals["lock_sha256"]
    assert locked["lock_sha256"] != changed_local["lock_sha256"]


@pytest.mark.parametrize("updates, message", [
    ({"requested_packages": ["missing"]}, "Unknown CTAN package"),
    ({"engine": "pdflatex"}, "incompatible"),
])
def test_rejects_unknown_and_engine_incompatible_packages(updates, message):
    with pytest.raises(ValueError, match=message):
        _resolve(**updates)


def test_rejects_version_ambiguity_bad_archive_hash_and_bad_dependency():
    ambiguous = _index({"alpha": {"versions": [
        {"version": "1", "archive_sha256": "a" * 64},
        {"version": "2", "archive_sha256": "b" * 64},
    ]}})
    with pytest.raises(ValueError, match="ambiguous"):
        _resolve(ambiguous)
    bad_hash = _index({"alpha": {"version": "1", "archive_sha256": "../bad"}})
    with pytest.raises(ValueError, match="SHA256"):
        _resolve(bad_hash)
    bad_dep = _index({"alpha": {"version": "1", "archive_sha256": "a" * 64,
                                "dependencies": ["../../escape"]}})
    with pytest.raises(ValueError, match="dependency"):
        _resolve(bad_dep)


@pytest.mark.parametrize("name", ["../escape.sty", "subdir/local.sty", "bad.tex", "A\\B.cls"])
def test_rejects_unsafe_local_tex_file_names(name):
    with pytest.raises(ValueError, match="file names"):
        _resolve(local_files={name: b"x"})


def test_supports_index_release_maps_and_rejects_wrong_index_version():
    index = {"schema_version": 1, "releases": {"2026": {"packages": {
        "alpha": {"version": "1.0", "archive_sha256": "a" * 64},
    }}}}
    assert _resolve(index, requested_packages=["alpha"])["packages"][0]["version"] == "1.0"
    with pytest.raises(ValueError, match="schema"):
        _resolve({"schema_version": 99, "packages": {}})


def test_versioned_profiles_merge_roots_with_requested_packages():
    index = _index({
        "alpha": {"version": "1.2", "archive_sha256": "a" * 64,
                  "dependencies": ["beta"]},
        "beta": {"version": "2.0", "archive_sha256": "b" * 64},
        "school-extra": {"version": "3.0", "archive_sha256": "c" * 64},
    }, profiles={
        "base": {"packages": []},
        "school": {"packages": ["school-extra"]},
    })
    lock = _resolve(index, package_profile="school", requested_packages=["alpha"])
    assert [item["ctan_package"] for item in lock["packages"]] == [
        "alpha", "beta", "school-extra"]
    assert lock["profile_id"] == "school"


def test_unknown_profiles_are_rejected_and_legacy_catalogs_only_allow_base():
    with pytest.raises(ValueError, match="Unknown package profile"):
        _resolve(package_profile="school")
    index = _index(profiles={"school": {"packages": []}})
    with pytest.raises(ValueError, match="Unknown package profile"):
        _resolve(index, package_profile="base")
    with pytest.raises(ValueError, match="Unknown package profile"):
        _resolve(index, package_profile="missing")
