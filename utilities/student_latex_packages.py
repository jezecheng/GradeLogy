"""Offline resolver and immutable cache builder for student TeX packages.

The resolver consumes an index document supplied by the caller.  The stable
index shape is ``{"schema_version": 1, "texlive_version": "2026",
"packages": {name: {"version": ..., "archive_sha256": ..., "dependencies":
[...], "engines": [...]}}}``.  A package may instead contain a ``versions``
list/map of those records, each optionally scoped by ``texlive_version`` or
``texlive_versions``.  Unknown metadata fields are intentionally ignored so
index producers can extend the format without changing this consumer.

Package archives are cached by digest under
``<package_cache_root>/archives/<sha256>``.
The immutable layer is published at
``cache_root/<texlive_version>/<package_layer_id>`` when ``cache_root`` is the
``latex_package_cache`` directory (or under that directory when a DATA_DIR is
passed). Local project files are hashed into the lock but are not installed
into this shared layer or included in its cache identity.
Nothing in this module contacts CTAN or invokes TeX Live tools.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Mapping

from utilities.student_latex_compile_contracts import (
    LATEX_COMPILE_ENGINES,
    MAX_COMPILE_BUNDLE_BYTES,
    MAX_COMPILE_PACKAGES,
    LATEX_PACKAGE_CACHE_DIRNAME,
    MAX_PACKAGE_NAME_LENGTH,
    PackageLock,
    validate_compile_request,
)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}$")
_LOCAL_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\.(?:sty|cls)$", re.I)
_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
_MAX_LAYER_BYTES = 1024 * 1024 * 1024
_MAX_ARCHIVE_MEMBERS = 50000
_MAX_RESOLVED_PACKAGES = 4096


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _valid_name(name):
    return (isinstance(name, str) and 1 <= len(name) <= MAX_PACKAGE_NAME_LENGTH
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", name) is not None)


def _profile(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value) is None:
        raise ValueError("Invalid package profile")


def _index_packages(index, texlive_version):
    if not isinstance(index, Mapping):
        raise ValueError("Package index must be a mapping")
    schema = index.get("schema_version", index.get("index_version", index.get("format_version")))
    if isinstance(schema, bool) or schema not in (1, "1"):
        raise ValueError("Unsupported or missing package index schema version")

    selected = index
    index_tl = index.get("texlive_version")
    releases = index.get("releases", index.get("texlive_versions"))
    if isinstance(releases, Mapping):
        release = releases.get(texlive_version)
        if not isinstance(release, Mapping):
            raise ValueError("Package index has no requested TeX Live version")
        selected = release
        index_tl = texlive_version
    if index_tl is not None and str(index_tl) != texlive_version:
        raise ValueError("Package index TeX Live version does not match request")
    packages = selected.get("packages", selected.get("entries"))
    if isinstance(packages, list):
        converted = {}
        for record in packages:
            if not isinstance(record, Mapping):
                raise ValueError("Invalid package index entry")
            name = record.get("name", record.get("ctan_package"))
            if not _valid_name(name) or name in converted:
                raise ValueError("Invalid or ambiguous package index name")
            converted[name] = record
        packages = converted
    if not isinstance(packages, Mapping):
        raise ValueError("Package index must contain a package mapping")

    folded = {}
    for name in packages:
        if not _valid_name(name):
            raise ValueError("Invalid package name in index")
        key = name.casefold()
        if key in folded:
            raise ValueError("Package index contains case-ambiguous names")
        folded[key] = name
    if "profiles" in selected:
        profiles, profiles_present = selected["profiles"], True
    elif selected is not index and "profiles" in index:
        profiles, profiles_present = index["profiles"], True
    else:
        profiles, profiles_present = None, False
    if profiles_present:
        if not isinstance(profiles, Mapping):
            raise ValueError("Package index profiles must be a mapping")
        profile_names = set()
        for profile_id, record in profiles.items():
            _profile(profile_id)
            key = profile_id.casefold()
            if key in profile_names:
                raise ValueError("Package index contains case-ambiguous profile IDs")
            profile_names.add(key)
            if not isinstance(record, Mapping):
                raise ValueError(f"Package profile {profile_id!r} is invalid")
            roots = record.get("packages")
            if not isinstance(roots, list) or len(roots) > MAX_COMPILE_PACKAGES:
                raise ValueError(f"Package profile {profile_id!r} must list at most 100 packages")
            seen_roots = set()
            for name in roots:
                if not _valid_name(name) or name.casefold() in seen_roots:
                    raise ValueError(f"Package profile {profile_id!r} has invalid or duplicate package roots")
                if name.casefold() not in folded:
                    raise ValueError(f"Package profile {profile_id!r} refers to unknown package {name!r}")
                seen_roots.add(name.casefold())
    return packages, folded, profiles


def _records(raw):
    if not isinstance(raw, Mapping):
        raise ValueError("Invalid package record")
    versions = raw.get("versions")
    if versions is None:
        return [raw]
    if isinstance(versions, Mapping):
        records = []
        for version_key, record in versions.items():
            if not isinstance(record, Mapping):
                raise ValueError("Invalid versioned package record")
            item = dict(record)
            item.setdefault("version", str(version_key))
            records.append(item)
        return records
    if isinstance(versions, list):
        if not all(isinstance(record, Mapping) for record in versions):
            raise ValueError("Invalid versioned package record")
        return versions
    raise ValueError("Package versions must be a list or mapping")


def _select_record(name, raw, texlive_version, engine):
    applicable = []
    for record in _records(raw):
        record_tl = record.get("texlive_version")
        record_tls = record.get("texlive_versions")
        if record_tl is not None and str(record_tl) != texlive_version:
            continue
        if record_tls is not None:
            if not isinstance(record_tls, (list, tuple, set)) or texlive_version not in {str(v) for v in record_tls}:
                continue
        applicable.append(record)
    if not applicable:
        raise ValueError(f"Package {name!r} is unavailable for TeX Live {texlive_version}")
    if len(applicable) != 1:
        raise ValueError(f"Package {name!r} has ambiguous versions for TeX Live {texlive_version}")
    record = applicable[0]
    version = record.get("version", record.get("catalogue-version"))
    digest = record.get("archive_sha256", record.get("sha256"))
    archive = record.get("archive")
    if digest is None and isinstance(archive, Mapping):
        digest = archive.get("archive_sha256", archive.get("sha256"))
    if not isinstance(version, str) or _VERSION_RE.fullmatch(version) is None:
        raise ValueError(f"Package {name!r} has an invalid or missing exact version")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise ValueError(f"Package {name!r} has an invalid archive SHA256")
    engines = record.get("engines")
    if engines is not None:
        if not isinstance(engines, (list, tuple, set)) or not engines or any(e not in LATEX_COMPILE_ENGINES for e in engines):
            raise ValueError(f"Package {name!r} has invalid engine metadata")
        if engine not in engines:
            raise ValueError(f"Package {name!r} is incompatible with {engine}")
    incompatible = record.get("incompatible_engines", ())
    if not isinstance(incompatible, (list, tuple, set)) or engine in incompatible:
        raise ValueError(f"Package {name!r} is incompatible with {engine}")
    dependencies = record.get("dependencies", record.get("depends", ()))
    if not isinstance(dependencies, (list, tuple)):
        raise ValueError(f"Package {name!r} has invalid dependencies")
    normalized = []
    seen = set()
    for dependency in dependencies:
        if isinstance(dependency, Mapping):
            dependency = dependency.get("name", dependency.get("ctan_package"))
        if not _valid_name(dependency):
            raise ValueError(f"Package {name!r} has an invalid dependency")
        key = dependency.casefold()
        if key in seen:
            raise ValueError(f"Package {name!r} has duplicate dependencies")
        seen.add(key)
        normalized.append(dependency)
    return version, digest, normalized


def _local_entries(local_files):
    if local_files is None:
        return []
    if isinstance(local_files, Mapping):
        entries = list(local_files.items())
    else:
        try:
            entries = []
            for item in local_files:
                if not isinstance(item, Mapping):
                    raise ValueError("Local TeX files must be a mapping or records")
                name = item.get("file_name", item.get("name"))
                source = item.get("content", item.get("path", item.get("file")))
                entries.append((name, source))
        except TypeError:
            raise ValueError("Local TeX files must be a mapping or records") from None
    result, seen, total_size = [], set(), 0
    for name, source in entries:
        if not isinstance(name, str) or _LOCAL_FILE_RE.fullmatch(name) is None:
            raise ValueError("Local TeX file names must be safe .sty or .cls basenames")
        key = name.casefold()
        if key in seen:
            raise ValueError("Duplicate or case-ambiguous local TeX file name")
        seen.add(key)
        if isinstance(source, (bytes, bytearray, memoryview)):
            content = bytes(source)
        elif isinstance(source, (str, os.PathLike)):
            path = Path(source)
            if path.is_symlink() or not path.is_file():
                raise ValueError("Local TeX file must be a regular non-symlink file")
            content = path.read_bytes()
        elif isinstance(source, Mapping) and isinstance(source.get("content"), (bytes, bytearray, memoryview)):
            content = bytes(source["content"])
        else:
            raise ValueError("Local TeX file content must be bytes or a file path")
        total_size += len(content)
        if total_size > MAX_COMPILE_BUNDLE_BYTES:
            raise ValueError("Local TeX files exceed the compile bundle size limit")
        result.append({"file_name": name, "sha256": _sha256(content), "size_bytes": len(content)})
    return sorted(result, key=lambda item: item["file_name"].casefold())


def _layer_id(texlive_version, engine, packages):
    material = {
        # Bump with the immutable layer layout (TDS mapping + generated ls-R).
        "format": 2,
        "texlive_version": texlive_version,
        "engine": engine,
        "packages": [{key: item[key] for key in ("ctan_package", "version", "archive_sha256")}
                     for item in packages],
    }
    return _sha256(_canonical(material))


def _lock_sha256(lock):
    return _sha256(_canonical({key: value for key, value in lock.items() if key != "lock_sha256"}))


def resolve_package_lock(*, package_profile, texlive_version, engine,
                         requested_packages, local_files, index, cache_root) -> PackageLock:
    """Resolve a request and its full dependency closure from a caller's index.

    ``cache_root`` is accepted as part of the stable 10C API; resolution is
    intentionally read-only and does not require archives to be present yet.
    Local file sources may be ``{basename: bytes_or_path}`` or records with
    ``file_name`` and ``content``/``path``. Only metadata is returned in lock.
    """
    del cache_root  # cache access belongs to the offline layer builder
    _profile(package_profile)
    if not isinstance(texlive_version, str) or re.fullmatch(r"(?:20[0-9]{2}|[0-9]{4})", texlive_version) is None:
        raise ValueError("Invalid TeX Live version")
    try:
        request = validate_compile_request({
            "revision": 1, "engine": engine, "texlive_version": texlive_version,
            "package_profile": package_profile, "packages": requested_packages,
        })
    except (TypeError, KeyError) as exc:
        raise ValueError("Invalid package request") from exc
    packages_index, folded, profiles = _index_packages(index, texlive_version)
    if profiles is None:
        if package_profile != "base":
            raise ValueError(f"Unknown package profile: {package_profile}")
        profile_roots = []
    else:
        profile = profiles.get(package_profile)
        if profile is None:
            raise ValueError(f"Unknown package profile: {package_profile}")
        profile_roots = profile["packages"]
    merged_roots = {}
    for name in profile_roots + request["packages"]:
        key = name.casefold()
        canonical_name = folded.get(key, name)
        merged_roots[key] = min(merged_roots.get(key, canonical_name), canonical_name)
    roots = sorted(merged_roots.values(), key=lambda name: (name.casefold(), name))
    resolved = {}
    origin = {}
    visiting = set()

    def visit(requested, name):
        key = name.casefold()
        if key in visiting:
            raise ValueError("Package dependency cycle detected")
        if key in resolved:
            return
        actual = folded.get(key)
        if actual is None:
            raise ValueError(f"Unknown CTAN package: {name}")
        if len(resolved) >= _MAX_RESOLVED_PACKAGES:
            raise ValueError("Resolved package dependency closure is too large")
        visiting.add(key)
        version, digest, dependencies = _select_record(actual, packages_index[actual], texlive_version, engine)
        origin[key] = requested
        resolved[key] = {"requested_name": requested, "ctan_package": actual,
                         "version": version, "archive_sha256": digest}
        for dependency in dependencies:
            visit(requested, dependency)
        visiting.remove(key)

    direct_keys = {root.casefold() for root in roots}
    for root in sorted(roots, key=str.casefold):
        visit(root, root)
    for root in roots:
        resolved[root.casefold()]["requested_name"] = root
        origin[root.casefold()] = root
    # A dependency reached from more than one root is attributed to the
    # lexicographically first root, independent of caller ordering.
    for root in sorted(roots, key=str.casefold):
        seen = set()

        def assign(name):
            key = name.casefold()
            if key in seen:
                return
            seen.add(key)
            if key not in direct_keys and key in origin and root.casefold() < origin[key].casefold():
                origin[key] = root
                resolved[key]["requested_name"] = root
            actual = folded.get(key)
            if actual:
                _, _, deps = _select_record(actual, packages_index[actual], texlive_version, engine)
                for dep in deps:
                    assign(dep)
        assign(root)

    package_entries = sorted(resolved.values(), key=lambda item: item["ctan_package"].casefold())
    locals_metadata = _local_entries(local_files)
    layer_id = _layer_id(texlive_version, engine, package_entries)
    lock = {
        "contract_version": 1,
        "profile_id": package_profile,
        "texlive_version": texlive_version,
        "engine": engine,
        "packages": package_entries,
        "local_files": locals_metadata,
        "layer_id": layer_id,
    }
    lock["lock_sha256"] = _lock_sha256(lock)
    return lock


def _archive_path(cache_root, digest):
    root = _package_cache_root(cache_root)
    if root.is_symlink():
        raise ValueError("Package cache root cannot be a symlink")
    candidates = [root / "archives" / digest, root / digest]
    for candidate in candidates:
        if (candidate.is_file() and not candidate.is_symlink()
                and not candidate.parent.is_symlink()):
            return candidate
    archive_dir = root / "archives"
    if archive_dir.is_dir() and not archive_dir.is_symlink():
        matches = [path for path in archive_dir.glob(digest + ".*")
                   if path.is_file() and not path.is_symlink()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError("Ambiguous cached package archives")
    raise FileNotFoundError(f"Verified package archive {digest} is not in the local cache")


def _package_cache_root(cache_root):
    root = Path(cache_root)
    return root if root.name == LATEX_PACKAGE_CACHE_DIRNAME else root / LATEX_PACKAGE_CACHE_DIRNAME


def _safe_archive_name(name):
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or "\x00" in name or name.startswith("/")
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ValueError("Package archive contains an unsafe path")
    path = PurePosixPath(name)
    if any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise ValueError("Package archive contains a path traversal")
    if path.is_absolute():
        raise ValueError("Package archive contains an absolute path")
    return path


def _archive_relative(name, *, directory=False):
    """Map TLPDB's texmf-dist tree to the layer's TEXMFHOME/TDS root."""
    rel = _safe_archive_name(name)
    parts = rel.parts
    if parts and parts[0] == "texmf-dist":
        parts = parts[1:]
        if not parts:
            if directory:
                return None
            raise ValueError("Package archive contains a file at the texmf-dist root")
        rel = PurePosixPath(*parts)
    if rel.as_posix() in ("layer.json", "ls-R"):
        raise ValueError("Package archive uses a reserved layer metadata path")
    return rel


def _ls_r_bytes(files):
    """Return a stable Kpathsea filename database for files in TDS layout."""
    directories = {""}
    names_by_directory = {}
    for file_name in files:
        path = PurePosixPath(file_name)
        parent = path.parent.as_posix()
        if parent == ".":
            parent = ""
        directories.add(parent)
        names_by_directory.setdefault(parent, []).append(path.name)
        current = parent
        while current:
            current = PurePosixPath(current).parent.as_posix()
            if current == ".":
                current = ""
            directories.add(current)
    # texhash-style databases include their own basename in the root listing.
    names_by_directory.setdefault("", []).append("ls-R")
    lines = ["% ls-R -- filename database for kpathsea; do not change."]
    for directory in sorted(directories):
        lines.append("./" + directory + ":" if directory else "./:")
        lines.extend(sorted(names_by_directory.get(directory, [])))
        lines.append("")
    return ("\n".join(lines).rstrip("\n") + "\n").encode("utf-8")


def _write_member(root, name, content, files, dirs, total):
    rel = _archive_relative(name)
    parts = rel.parts
    for index in range(1, len(parts)):
        parent = "/".join(parts[:index])
        if parent in files:
            raise ValueError("Package archives contain conflicting paths")
        dirs.add(parent)
    key = rel.as_posix()
    if key in files or key in dirs:
        raise ValueError("Package archives contain duplicate paths")
    if len(files) >= _MAX_ARCHIVE_MEMBERS:
        raise ValueError("Package layer contains too many files")
    if total + len(content) > _MAX_LAYER_BYTES:
        raise ValueError("Package layer exceeds the expanded size limit")
    target = root.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as output:
        output.write(content)
    files[key] = {"sha256": _sha256(content), "size_bytes": len(content)}
    return total + len(content)


def _extract_archive(path, root, files, dirs, total):
    size = path.stat().st_size
    if size > _MAX_ARCHIVE_BYTES:
        raise ValueError("Package archive exceeds the input size limit")
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_MEMBERS:
                raise ValueError("Package archive contains too many members")
            for info in infos:
                name = info.orig_filename
                rel = _archive_relative(name, directory=info.is_dir())
                mode = stat.S_IFMT(info.external_attr >> 16)
                if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ValueError("Package archive contains a link or special file")
                if info.flag_bits & 1:
                    raise ValueError("Encrypted package archives are not supported")
                if info.is_dir():
                    if rel is None:
                        continue
                    key = rel.as_posix()
                    if key in files:
                        raise ValueError("Package archives contain conflicting paths")
                    dirs.add(key)
                    root.joinpath(*rel.parts).mkdir(parents=True, exist_ok=True)
                    continue
                if info.file_size > _MAX_LAYER_BYTES - total:
                    raise ValueError("Package layer exceeds the expanded size limit")
                content = archive.read(info)
                if len(content) != info.file_size:
                    raise ValueError("Package archive member size mismatch")
                total = _write_member(root, name, content, files, dirs, total)
        return total
    try:
        with tarfile.open(path, mode="r:*") as archive:
            members = archive.getmembers()
            if len(members) > _MAX_ARCHIVE_MEMBERS:
                raise ValueError("Package archive contains too many members")
            for member in members:
                rel = _archive_relative(member.name, directory=member.isdir())
                if member.isdir():
                    if rel is None:
                        continue
                    key = rel.as_posix()
                    if key in files:
                        raise ValueError("Package archives contain conflicting paths")
                    dirs.add(key)
                    root.joinpath(*rel.parts).mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise ValueError("Package archive contains a link or special file")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("Cannot read package archive member")
                if member.size > _MAX_LAYER_BYTES - total:
                    raise ValueError("Package layer exceeds the expanded size limit")
                content = stream.read(member.size + 1)
                if len(content) != member.size:
                    raise ValueError("Package archive member size mismatch")
                total = _write_member(root, member.name, content, files, dirs, total)
    except tarfile.TarError as exc:
        raise ValueError("Unsupported or corrupt package archive") from exc
    return total


def _validate_lock(lock):
    if not isinstance(lock, Mapping):
        raise ValueError("Package lock must be a mapping")
    expected = {"contract_version", "profile_id", "texlive_version", "engine", "packages",
                "local_files", "layer_id", "lock_sha256"}
    if (set(lock) != expected or isinstance(lock.get("contract_version"), bool)
            or lock.get("contract_version") != 1):
        raise ValueError("Invalid package lock shape or contract version")
    _profile(lock["profile_id"])
    if lock["engine"] not in LATEX_COMPILE_ENGINES:
        raise ValueError("Invalid engine in package lock")
    if not isinstance(lock["texlive_version"], str) or re.fullmatch(r"(?:20[0-9]{2}|[0-9]{4})", lock["texlive_version"]) is None:
        raise ValueError("Invalid TeX Live version in package lock")
    if not isinstance(lock["packages"], list) or not isinstance(lock["local_files"], list):
        raise ValueError("Invalid package lock entries")
    if (not isinstance(lock["lock_sha256"], str) or not _SHA256_RE.fullmatch(lock["lock_sha256"])
            or _lock_sha256(lock) != lock["lock_sha256"]):
        raise ValueError("Package lock SHA256 mismatch")
    for item in lock["packages"]:
        if not isinstance(item, Mapping) or set(item) != {"requested_name", "ctan_package", "version", "archive_sha256"}:
            raise ValueError("Invalid package lock entry")
        if not _valid_name(item["requested_name"]) or not _valid_name(item["ctan_package"]):
            raise ValueError("Invalid package name in lock")
        if not isinstance(item["version"], str) or _VERSION_RE.fullmatch(item["version"]) is None:
            raise ValueError("Invalid package version in lock")
        if not isinstance(item["archive_sha256"], str) or _SHA256_RE.fullmatch(item["archive_sha256"]) is None:
            raise ValueError("Invalid package archive hash in lock")
    if lock["packages"] != sorted(lock["packages"], key=lambda item: item["ctan_package"].casefold()):
        raise ValueError("Package lock entries are not canonically ordered")
    local_names, local_total = set(), 0
    for item in lock["local_files"]:
        if (not isinstance(item, Mapping) or set(item) != {"file_name", "sha256", "size_bytes"}
                or not isinstance(item["file_name"], str) or _LOCAL_FILE_RE.fullmatch(item["file_name"]) is None
                or not isinstance(item["sha256"], str) or _SHA256_RE.fullmatch(item["sha256"]) is None
                or isinstance(item["size_bytes"], bool) or not isinstance(item["size_bytes"], int)
                or item["size_bytes"] < 0):
            raise ValueError("Invalid local TeX file entry in lock")
        key = item["file_name"].casefold()
        if key in local_names:
            raise ValueError("Duplicate local TeX file in package lock")
        local_names.add(key)
        local_total += item["size_bytes"]
    if local_total > MAX_COMPILE_BUNDLE_BYTES:
        raise ValueError("Local TeX files exceed the compile bundle size limit")
    if lock["local_files"] != sorted(lock["local_files"], key=lambda item: item["file_name"].casefold()):
        raise ValueError("Local TeX file entries are not canonically ordered")
    if not isinstance(lock["layer_id"], str) or not _SHA256_RE.fullmatch(lock["layer_id"]):
        raise ValueError("Invalid layer id in package lock")
    if _layer_id(lock["texlive_version"], lock["engine"], lock["packages"]) != lock["layer_id"]:
        raise ValueError("Package layer id mismatch")


def _make_read_only(root):
    for current, directories, files in os.walk(root, topdown=False):
        for name in files:
            os.chmod(Path(current) / name, 0o444)
        for name in directories:
            os.chmod(Path(current) / name, 0o555)
    os.chmod(root, 0o555)


def _verify_existing_layer(layer_path, lock):
    manifest_path = layer_path / "layer.json"
    if layer_path.is_symlink() or not layer_path.is_dir() or manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("Existing package layer cache entry is invalid")
    try:
        manifest = json.loads(manifest_path.read_text("utf-8"))
    except (OSError, ValueError):
        raise ValueError("Existing package layer manifest is invalid") from None
    expected = {"format_version": 2, "layer_id": lock["layer_id"],
                "texlive_version": lock["texlive_version"], "engine": lock["engine"],
                "packages": [{key: item[key] for key in ("ctan_package", "version", "archive_sha256")}
                             for item in lock["packages"]]}
    if {key: manifest.get(key) for key in expected} != expected or not isinstance(manifest.get("files"), Mapping):
        raise ValueError("Existing package layer does not match the lock")
    seen = set()
    for name, metadata in manifest["files"].items():
        rel = _safe_archive_name(name)
        path = layer_path.joinpath(*rel.parts)
        if path.is_symlink() or not path.is_file() or name in seen:
            raise ValueError("Existing package layer contains unsafe files")
        data = path.read_bytes()
        if not isinstance(metadata, Mapping) or metadata.get("sha256") != _sha256(data) or metadata.get("size_bytes") != len(data):
            raise ValueError("Existing package layer content failed verification")
        seen.add(name)
    manifest_dirs = manifest.get("directories")
    if (not isinstance(manifest_dirs, list)
            or any(not isinstance(name, str) for name in manifest_dirs)
            or manifest_dirs != sorted(set(manifest_dirs))):
        raise ValueError("Existing package layer directory manifest is invalid")
    expected_ls_r = _ls_r_bytes(manifest["files"])
    ls_r_path = layer_path / "ls-R"
    if (ls_r_path.is_symlink() or not ls_r_path.is_file()
            or ls_r_path.read_bytes() != expected_ls_r
            or manifest.get("ls_R_sha256") != _sha256(expected_ls_r)):
        raise ValueError("Existing package layer Kpathsea index failed verification")
    for current, directories, _ in os.walk(layer_path):
        for name in directories:
            if (Path(current) / name).is_symlink():
                raise ValueError("Existing package layer contains unsafe directories")
    actual_files = set()
    actual_directories = set()
    for current, _, names in os.walk(layer_path):
        for name in names:
            full = Path(current) / name
            if full not in (manifest_path, ls_r_path):
                actual_files.add(full.relative_to(layer_path).as_posix())
    for current, names, _ in os.walk(layer_path):
        for name in names:
            actual_directories.add((Path(current) / name).relative_to(layer_path).as_posix())
    if actual_files != seen:
        raise ValueError("Existing package layer has unexpected files")
    if actual_directories != set(manifest_dirs):
        raise ValueError("Existing package layer has unexpected directories")
    return layer_path


def build_package_layer(lock, index, cache_root):
    """Build or verify ``<package_cache_root>/<year>/<layer_id>`` offline."""
    _validate_lock(lock)
    roots = sorted({item["requested_name"] for item in lock["packages"]}, key=str.casefold)
    # Re-resolve from the same versioned index: this verifies dependency closure,
    # engine compatibility, package versions, and archive hashes before use.
    resolved = resolve_package_lock(
        package_profile=lock["profile_id"], texlive_version=lock["texlive_version"],
        engine=lock["engine"], requested_packages=roots, local_files={}, index=index,
        cache_root=cache_root)
    expected_layer_id = _layer_id(lock["texlive_version"], lock["engine"], lock["packages"])
    if expected_layer_id != lock["layer_id"] or resolved["packages"] != lock["packages"]:
        raise ValueError("Package lock does not match the supplied versioned index")
    root = _package_cache_root(cache_root)
    if root.is_symlink():
        raise ValueError("Package cache root cannot be a symlink")
    layers = root / lock["texlive_version"]
    layers.mkdir(parents=True, exist_ok=True)
    if layers.is_symlink():
        raise ValueError("Package layer cache directory cannot be a symlink")
    target = layers / lock["layer_id"]
    if target.exists() or target.is_symlink():
        return _verify_existing_layer(target, lock)

    temp = Path(tempfile.mkdtemp(prefix=".layer-", dir=layers))
    try:
        files, dirs, total, extracted_archives = {}, set(), 0, set()
        for package in lock["packages"]:
            if package["archive_sha256"] in extracted_archives:
                continue
            archive = _archive_path(root, package["archive_sha256"])
            data_hash = hashlib.sha256()
            with archive.open("rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    data_hash.update(chunk)
            if data_hash.hexdigest() != package["archive_sha256"]:
                raise ValueError(f"Package archive hash mismatch for {package['ctan_package']}")
            total = _extract_archive(archive, temp, files, dirs, total)
            # Detect a cache archive replaced between verification and parsing.
            final_hash = hashlib.sha256()
            with archive.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    final_hash.update(chunk)
            if final_hash.hexdigest() != package["archive_sha256"]:
                raise ValueError(f"Package archive changed while building {package['ctan_package']}")
            extracted_archives.add(package["archive_sha256"])
        ls_r = _ls_r_bytes(files)
        with (temp / "ls-R").open("xb") as output:
            output.write(ls_r)
        manifest = {
            "format_version": 2, "layer_id": lock["layer_id"],
            "texlive_version": lock["texlive_version"], "engine": lock["engine"],
            "packages": [{key: item[key] for key in ("ctan_package", "version", "archive_sha256")}
                         for item in lock["packages"]],
            "directories": sorted(dirs),
            "ls_R_sha256": _sha256(ls_r),
            "files": dict(sorted(files.items())),
        }
        with (temp / "layer.json").open("x", encoding="utf-8") as output:
            json.dump(manifest, output, sort_keys=True, separators=(",", ":"))
            output.write("\n")
        try:
            os.rename(temp, target)
        except FileExistsError:
            shutil.rmtree(temp)
        else:
            # 先原子重命名再收紧权限：macOS 下不允许重命名自身不可写的目录
            _make_read_only(target)
        return _verify_existing_layer(target, lock)
    except Exception:
        if temp.exists():
            # The temporary tree is ours, including read-only files after a late failure.
            for current, directories, names in os.walk(temp):
                os.chmod(current, 0o755)
                for name in names:
                    os.chmod(Path(current) / name, 0o644)
                for name in directories:
                    os.chmod(Path(current) / name, 0o755)
            shutil.rmtree(temp, ignore_errors=True)
        raise
