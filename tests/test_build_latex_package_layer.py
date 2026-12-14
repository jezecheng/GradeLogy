import hashlib
import io
import json
import os
import tarfile
import urllib.error
import urllib.request

import pytest

from utilities.student_latex_packages import build_package_layer, resolve_package_lock
from scripts.sync_latex_package_cache import (
    _SameOriginHTTPSRedirectHandler,
    sync_package_cache,
)


def _archive(path, members=None):
    members = members or {"texmf-dist/tex/latex/demo/demo.sty": b"package contents"}
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as output:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            output.addfile(info, io.BytesIO(content))
    data = stream.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _archive_payload(member_name, content):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as output:
        info = tarfile.TarInfo(member_name)
        info.size = len(content)
        output.addfile(info, io.BytesIO(content))
    return stream.getvalue()


def _sync_catalog(archives, *, archive_path="archives/demo.tar.gz", expanded_size=None,
                  profiles=None):
    package_records = {}
    for name, payload in archives.items():
        package_records[name] = {
            "version": "1.0",
            "archive_sha256": hashlib.sha256(payload).hexdigest(),
            "archive_size_bytes": len(payload),
            "expanded_size_bytes": sum(member.size for member in _tar_members(payload)),
            "archive_path": archive_path if name == "demo" else f"archives/{name}.tar.gz",
            "dependencies": ["dependency"] if name == "demo" and "dependency" in archives else [],
        }
    if expanded_size is not None:
        package_records["demo"]["expanded_size_bytes"] = expanded_size
    catalog = {"schema_version": 1, "texlive_version": "2026",
               "packages": package_records}
    if profiles is not None:
        catalog["profiles"] = profiles
    raw = json.dumps(catalog, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return raw, package_records


def _tar_members(payload):
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as archive:
        return archive.getmembers()


def _fixture(tmp_path, members=None, local_files=None):
    digest = _archive(tmp_path / "latex_package_cache" / "archives" / "placeholder", members)
    cache = tmp_path / "latex_package_cache"
    source = cache / "archives" / "placeholder"
    target = cache / "archives" / digest
    source.rename(target)
    index = {
        "schema_version": 1,
        "texlive_version": "2026",
        "packages": {"demo": {"version": "1.0", "archive_sha256": digest}},
    }
    lock = resolve_package_lock(
        package_profile="base", texlive_version="2026", engine="xelatex",
        requested_packages=["demo"], local_files=local_files or {}, index=index,
        cache_root=tmp_path,
    )
    return lock, index, cache, target


def test_offline_builder_verifies_archive_and_creates_versioned_readonly_layer(tmp_path):
    lock, index, cache, archive = _fixture(tmp_path, local_files={"project.cls": b"local"})
    layer = build_package_layer(lock, index, tmp_path)
    assert layer == cache / "2026" / lock["layer_id"]
    assert (layer / "tex/latex/demo/demo.sty").read_bytes() == b"package contents"
    assert not (layer / "local" / "project.cls").exists()
    manifest = json.loads((layer / "layer.json").read_text())
    assert "local_files" not in manifest
    ls_r = (layer / "ls-R").read_text()
    assert "./tex/latex/demo:" in ls_r
    assert "demo.sty" in ls_r
    assert "layer.json" not in ls_r
    assert build_package_layer(lock, index, tmp_path) == layer
    assert os.stat(layer).st_mode & 0o222 == 0
    assert os.stat(archive).st_mode & 0o222 != 0


def test_local_project_files_change_lock_but_reuse_same_package_layer(tmp_path):
    lock_one, index, _, _ = _fixture(tmp_path, local_files={"project.cls": b"one"})
    layer_one = build_package_layer(lock_one, index, tmp_path)
    lock_two = resolve_package_lock(
        package_profile="base", texlive_version="2026", engine="xelatex",
        requested_packages=["demo"], local_files={"other.sty": b"two"},
        index=index, cache_root=tmp_path,
    )
    layer_two = build_package_layer(lock_two, index, tmp_path)
    assert lock_one["layer_id"] == lock_two["layer_id"]
    assert lock_one["lock_sha256"] != lock_two["lock_sha256"]
    assert layer_one == layer_two


def test_builder_maps_both_texmf_dist_and_unprefixed_tds_paths(tmp_path):
    lock, index, cache, _ = _fixture(tmp_path, members={
        "texmf-dist/tex/latex/demo/demo.sty": b"from-prefixed-tree",
        "fonts/tfm/public/demo/demo.tfm": b"from-unprefixed-tree",
    })
    layer = build_package_layer(lock, index, tmp_path)
    assert layer == cache / "2026" / lock["layer_id"]
    assert (layer / "tex/latex/demo/demo.sty").read_bytes() == b"from-prefixed-tree"
    assert (layer / "fonts/tfm/public/demo/demo.tfm").read_bytes() == b"from-unprefixed-tree"
    ls_r = (layer / "ls-R").read_text()
    assert "./fonts/tfm/public/demo:" in ls_r
    assert "demo.tfm" in ls_r
    assert "./tex/latex/demo:" in ls_r
    assert "demo.sty" in ls_r


def test_builder_rejects_paths_that_collide_after_texmf_dist_mapping(tmp_path):
    lock, index, _, _ = _fixture(tmp_path, members={
        "texmf-dist/tex/latex/demo/demo.sty": b"first",
        "tex/latex/demo/demo.sty": b"second",
    })
    with pytest.raises(ValueError, match="duplicate paths"):
        build_package_layer(lock, index, tmp_path)


def test_builder_rejects_tampered_path_and_kpathsea_index(tmp_path):
    lock, index, _, _ = _fixture(tmp_path)
    layer = build_package_layer(lock, index, tmp_path)
    try:
        for current, directories, files in os.walk(layer):
            os.chmod(current, 0o755)
            for name in files:
                os.chmod(os.path.join(current, name), 0o644)
        (layer / "ls-R").write_text("tampered\\n")
        with pytest.raises(ValueError, match="Kpathsea index"):
            build_package_layer(lock, index, tmp_path)

        manifest_path = layer / "layer.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["../escape.sty"] = {"sha256": "0" * 64, "size_bytes": 0}
        manifest_path.write_text(json.dumps(manifest))
        with pytest.raises(ValueError, match="path traversal"):
            build_package_layer(lock, index, tmp_path)
    finally:
        for current, directories, files in os.walk(layer):
            os.chmod(current, 0o755)
            for name in files:
                os.chmod(os.path.join(current, name), 0o644)


def test_builder_rejects_archive_digest_mismatch(tmp_path):
    lock, index, _, archive = _fixture(tmp_path)
    archive.write_bytes(b"not the indexed archive")
    with pytest.raises(ValueError, match="hash mismatch"):
        build_package_layer(lock, index, tmp_path)


@pytest.mark.parametrize("member", ["../../escape", "/absolute", "bad\\path"])
def test_builder_rejects_archive_path_traversal(tmp_path, member):
    lock, index, _, _ = _fixture(tmp_path, members={member: b"nope"})
    with pytest.raises(ValueError, match="path"):
        build_package_layer(lock, index, tmp_path)


def test_builder_refuses_tampered_lock_or_index(tmp_path):
    lock, index, _, _ = _fixture(tmp_path)
    changed = dict(lock)
    changed["engine"] = "pdflatex"
    with pytest.raises(ValueError, match="SHA256"):
        build_package_layer(changed, index, tmp_path)
    with pytest.raises(ValueError, match="does not match"):
        build_package_layer(lock, {**index, "texlive_version": "2025"}, tmp_path)


def test_sync_fetches_pinned_index_and_only_requested_dependency_archives(tmp_path):
    demo = _archive_payload("texmf-dist/tex/latex/demo/demo.sty", b"demo")
    dependency = _archive_payload("texmf-dist/tex/latex/dependency/dep.sty", b"dep")
    raw_index, records = _sync_catalog({"demo": demo, "dependency": dependency})
    base = "https://mirror.example.test/root/"
    index_url = base + "texlive/2026/index.json"
    responses = {index_url: raw_index,
                 base + records["demo"]["archive_path"]: demo,
                 base + records["dependency"]["archive_path"]: dependency}
    seen = []

    def fake_fetch(url, *, timeout, max_bytes):
        seen.append(url)
        assert timeout == 20
        assert len(responses[url]) <= max_bytes
        return responses[url]

    result = sync_package_cache(
        mirror_url="https://mirror.example.test/root", texlive_version="2026",
        engine="xelatex", requested_packages=["demo"], package_profile="base",
        data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(),
        fetch=fake_fetch,
    )
    assert result["index_path"] == tmp_path / "latex_package_indexes" / "2026.json"
    assert result["index_path"].read_bytes() == raw_index
    assert {path.name for path in result["archive_paths"]} == {
        records["demo"]["archive_sha256"], records["dependency"]["archive_sha256"]}
    assert len(seen) == 3
    assert (tmp_path / "latex_package_cache" / "archives" / records["demo"]["archive_sha256"]).is_file()
    second_seen = []
    sync_package_cache(
        mirror_url="https://mirror.example.test/root", texlive_version="2026",
        engine="xelatex", requested_packages=["demo"], package_profile="base",
        data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(),
        fetch=lambda url, **kwargs: second_seen.append(url) or responses[url],
    )
    assert second_seen == [index_url]


def test_sync_includes_profile_roots_in_archive_closure(tmp_path):
    demo = _archive_payload("texmf-dist/tex/latex/demo/demo.sty", b"demo")
    dependency = _archive_payload("texmf-dist/tex/latex/dependency/dep.sty", b"dep")
    profile_root = _archive_payload("texmf-dist/tex/latex/school/school.sty", b"school")
    raw_index, records = _sync_catalog(
        {"demo": demo, "dependency": dependency, "school-extra": profile_root},
        profiles={"base": {"packages": []}, "school": {"packages": ["school-extra"]}},
    )
    base = "https://mirror.example.test/"
    responses = {base + "texlive/2026/index.json": raw_index}
    for name, record in records.items():
        responses[base + record["archive_path"]] = {
            "demo": demo, "dependency": dependency, "school-extra": profile_root,
        }[name]
    fetched = []
    result = sync_package_cache(
        mirror_url="https://mirror.example.test", texlive_version="2026",
        engine="xelatex", requested_packages=["demo"], package_profile="school",
        data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(),
        fetch=lambda url, **kwargs: fetched.append(url) or responses[url],
    )
    assert result["package_lock"]["profile_id"] == "school"
    assert {item["ctan_package"] for item in result["package_lock"]["packages"]} == {
        "demo", "dependency", "school-extra"}
    assert len(fetched) == 4


def test_sync_redirect_policy_rejects_downgrade_and_cross_origin():
    handler = _SameOriginHTTPSRedirectHandler(("https", "mirror.example.test", 443))
    request = urllib.request.Request("https://mirror.example.test/catalog")
    for destination in ("http://mirror.example.test/archive", "https://other.example/archive"):
        with pytest.raises(urllib.error.HTTPError, match="Unsafe mirror redirect"):
            handler.redirect_request(request, None, 302, "Found", {}, destination)


@pytest.mark.parametrize("mirror", ["http://mirror.example.test", "https://user@mirror.example.test"])
def test_sync_requires_operator_configured_https_mirror(tmp_path, mirror):
    with pytest.raises(ValueError, match="HTTPS"):
        sync_package_cache(
            mirror_url=mirror, texlive_version="2026", engine="xelatex",
            requested_packages=["demo"], package_profile="base", data_dir=tmp_path,
            index_sha256="a" * 64, fetch=lambda *_args, **_kwargs: b"{}",
        )


def test_sync_rejects_unpinned_catalog_before_archive_fetch(tmp_path):
    archive = _archive_payload("texmf-dist/demo.sty", b"demo")
    raw_index, _ = _sync_catalog({"demo": archive})
    called = []
    with pytest.raises(ValueError, match="pinned SHA256"):
        sync_package_cache(
            mirror_url="https://mirror.example.test", texlive_version="2026",
            engine="xelatex", requested_packages=["demo"], package_profile="base",
            data_dir=tmp_path, index_sha256="0" * 64,
            fetch=lambda url, **kwargs: called.append(url) or raw_index,
        )
    assert len(called) == 1
    assert not (tmp_path / "latex_package_cache").exists()


def test_sync_rejects_unsafe_catalog_paths_before_download(tmp_path):
    archive = _archive_payload("texmf-dist/demo.sty", b"demo")
    raw_index, _ = _sync_catalog({"demo": archive}, archive_path="archives/../escape.tar.gz")
    called = []
    with pytest.raises(ValueError, match="unsafe archive path"):
        sync_package_cache(
            mirror_url="https://mirror.example.test", texlive_version="2026",
            engine="xelatex", requested_packages=["demo"], package_profile="base",
            data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(),
            fetch=lambda url, **kwargs: called.append(url) or raw_index,
        )
    assert len(called) == 1


def test_sync_validates_archive_digest_and_expanded_size_before_publication(tmp_path):
    archive = _archive_payload("texmf-dist/demo.sty", b"demo")
    raw_index, records = _sync_catalog({"demo": archive}, expanded_size=999)
    base = "https://mirror.example.test/"
    responses = {base + "texlive/2026/index.json": raw_index,
                 base + records["demo"]["archive_path"]: archive}

    def fetch(url, **_kwargs):
        return responses[url]

    with pytest.raises(ValueError, match="expanded size"):
        sync_package_cache(
            mirror_url="https://mirror.example.test", texlive_version="2026",
            engine="xelatex", requested_packages=["demo"], package_profile="base",
            data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(), fetch=fetch,
        )
    assert not (tmp_path / "latex_package_cache" / "archives" /
                records["demo"]["archive_sha256"]).exists()


def test_sync_rejects_archive_hash_or_size_mismatch_without_publication(tmp_path):
    archive = _archive_payload("texmf-dist/demo.sty", b"demo")
    raw_index, records = _sync_catalog({"demo": archive})
    base = "https://mirror.example.test/"
    responses = {base + "texlive/2026/index.json": raw_index,
                 base + records["demo"]["archive_path"]: b"x" * len(archive)}
    with pytest.raises(ValueError, match="SHA256"):
        sync_package_cache(
            mirror_url="https://mirror.example.test", texlive_version="2026",
            engine="xelatex", requested_packages=["demo"], package_profile="base",
            data_dir=tmp_path, index_sha256=hashlib.sha256(raw_index).hexdigest(),
            fetch=lambda url, **kwargs: responses[url],
        )
    assert not (tmp_path / "latex_package_cache" / "archives" /
                records["demo"]["archive_sha256"]).exists()
