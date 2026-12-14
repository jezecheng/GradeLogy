"""Synchronize selected TeX Live packages from a pinned HTTPS mirror.

Supported mirror catalog (UTF-8 JSON, SHA256 pinned by the operator):

    {"schema_version": 1, "texlive_version": "2026", "packages": {
      "pkg": {"version": "1.0", "archive_sha256": "<64 lowercase hex>",
              "archive_size_bytes": 1234, "expanded_size_bytes": 5678,
              "archive_path": "archives/ctan/pkg.tar.xz",
              "dependencies": [], "engines": ["xelatex"]}},
     "profiles": {"base": {"packages": []}, "school": {"packages": ["pkg"]}}}

Package records are one exact record per name for that TeX Live release.
Unknown metadata keys are allowed; archive paths must be safe paths beneath
the configured mirror's ``archives/`` directory. This deliberately supports
a constrained, versioned JSON catalog rather than parsing untrusted TLPDB.
The catalog is fetched only from ``<mirror>/texlive/<year>/index.json`` and
must match ``--index-sha256``. Archive bytes are independently size/hash
checked and safely inspected before atomic publication into the offline cache.
The validated resolver index is published at
``<DATA_DIR>/latex_package_indexes/<year>.json``; archives are stored at
``<DATA_DIR>/latex_package_cache/archives/<sha256>``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlsplit

if __package__ in (None, ""):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utilities.student_latex_compile_contracts import LATEX_PACKAGE_CACHE_DIRNAME
from utilities.student_latex_packages import (
    _extract_archive,
    resolve_package_lock,
)


SYNC_TIMEOUT_SECONDS = 20
MAX_INDEX_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_EXPANDED_BYTES = 1024 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_YEAR_RE = re.compile(r"^(?:20[0-9]{2}|[0-9]{4})$")
_ARCHIVE_PATH_RE = re.compile(r"^[A-Za-z0-9._~/-]{1,1024}$")


def _pairs_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Package catalog contains duplicate JSON keys")
        result[key] = value
    return result


def _reject_json_constant(_value):
    raise ValueError("Package catalog contains an invalid JSON number")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _origin(parts):
    return (parts.scheme.lower(), (parts.hostname or "").lower(),
            parts.port if parts.port is not None else 443)


def _validate_mirror(mirror_url):
    if not isinstance(mirror_url, str):
        raise ValueError("Mirror URL must be configured by the operator")
    parts = urlsplit(mirror_url)
    try:
        valid_port = parts.port
    except ValueError:
        raise ValueError("Invalid mirror URL port") from None
    if (parts.scheme.lower() != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or any(segment in (".", "..") for segment in parts.path.split("/"))):
        raise ValueError("Package mirror must be a safe operator-configured HTTPS base URL")
    if valid_port is not None and not 1 <= valid_port <= 65535:
        raise ValueError("Invalid mirror URL port")
    base = mirror_url.rstrip("/") + "/"
    return base, _origin(parts)


class _SameOriginHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Permit only a small number of redirects within the configured HTTPS origin."""

    max_redirections = 5
    max_repeats = 2

    def __init__(self, allowed_origin):
        super().__init__()
        self.allowed_origin = allowed_origin

    def redirect_request(self, request, fp, code, message, headers, new_url):
        parts = urlsplit(new_url)
        try:
            destination = _origin(parts)
        except ValueError:
            raise urllib.error.HTTPError(new_url, code, "Invalid redirect URL", headers, fp)
        if (parts.scheme.lower() != "https" or destination != self.allowed_origin
                or parts.username is not None or parts.password is not None):
            raise urllib.error.HTTPError(new_url, code, "Unsafe mirror redirect", headers, fp)
        return super().redirect_request(request, fp, code, message, headers, new_url)


def _fetch_https(url, *, timeout, max_bytes, allowed_origin):
    opener = urllib.request.build_opener(_SameOriginHTTPSRedirectHandler(allowed_origin))
    request = urllib.request.Request(url, headers={"User-Agent": "GradeLogy-package-cache-sync/1"})
    with opener.open(request, timeout=timeout) as response:
        final = urlsplit(response.geturl())
        if final.scheme.lower() != "https" or _origin(final) != allowed_origin:
            raise ValueError("Mirror response escaped its configured HTTPS origin")
        length = response.headers.get("Content-Length")
        if length is not None:
            try:
                declared_length = int(length)
            except (TypeError, ValueError):
                raise ValueError("Mirror returned an invalid Content-Length") from None
            if declared_length < 0 or declared_length > max_bytes:
                raise ValueError("Mirror response exceeds the configured size limit")
        chunks, total = [], 0
        while True:
            chunk = response.read(min(1024 * 1024, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Mirror response exceeds the configured size limit")
        if length is not None and total != declared_length:
            raise ValueError("Mirror response length does not match Content-Length")
        return b"".join(chunks)


def _parse_index(raw_bytes, texlive_version, expected_sha256):
    if not isinstance(raw_bytes, bytes) or len(raw_bytes) > MAX_INDEX_BYTES:
        raise ValueError("Package catalog exceeds the index size limit")
    if _sha256(raw_bytes) != expected_sha256:
        raise ValueError("Package catalog does not match the operator-pinned SHA256")
    try:
        document = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates,
                              parse_constant=_reject_json_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("Package catalog must be valid UTF-8 JSON") from None
    if (not isinstance(document, dict) or isinstance(document.get("schema_version"), bool)
            or document.get("schema_version") != 1
            or document.get("texlive_version") != texlive_version
            or not isinstance(document.get("packages"), dict)):
        raise ValueError("Unsupported or mismatched versioned package catalog")
    return document


def _validate_archive_metadata(index):
    packages = index["packages"]
    folded = set()
    for name, record in packages.items():
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}", name)
                or name.casefold() in folded):
            raise ValueError("Package catalog contains an unsafe or ambiguous package name")
        folded.add(name.casefold())
        if not isinstance(record, dict) or "versions" in record:
            raise ValueError("Package catalog records must contain one exact release per package")
        version = record.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}", version):
            raise ValueError(f"Package {name!r} has an invalid exact version")
        archive_hash = record.get("archive_sha256")
        if not isinstance(archive_hash, str) or not _SHA256_RE.fullmatch(archive_hash):
            raise ValueError(f"Package {name!r} has an invalid archive SHA256")
        for field, maximum in (("archive_size_bytes", MAX_ARCHIVE_BYTES),
                               ("expanded_size_bytes", MAX_EXPANDED_BYTES)):
            size = record.get(field)
            if isinstance(size, bool) or not isinstance(size, int) or size < 1 or size > maximum:
                raise ValueError(f"Package {name!r} has invalid {field}")
        archive_path = record.get("archive_path")
        if (not isinstance(archive_path, str) or not _ARCHIVE_PATH_RE.fullmatch(archive_path)
                or not archive_path.startswith("archives/")
                or any(part in ("", ".", "..") for part in archive_path.split("/"))):
            raise ValueError(f"Package {name!r} has an unsafe archive path")
        dependencies = record.get("dependencies", [])
        if not isinstance(dependencies, list) or any(
                not isinstance(dependency, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}", dependency)
                for dependency in dependencies):
            raise ValueError(f"Package {name!r} has unsafe dependency metadata")
        engines = record.get("engines")
        if engines is not None and (not isinstance(engines, list) or not engines
                                    or any(engine not in ("xelatex", "pdflatex", "lualatex")
                                           for engine in engines)):
            raise ValueError(f"Package {name!r} has unsafe engine metadata")
    return packages


def _archive_url(base, archive_path):
    # Catalog paths are constrained relative paths, never complete URLs.
    return urljoin(base, archive_path)


def _verified_existing(path, digest, size):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Existing package-cache object is not a regular file")
    if path.stat().st_size != size:
        raise ValueError("Existing package-cache object has an unexpected size")
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    if hasher.hexdigest() != digest:
        raise ValueError("Existing package-cache object failed SHA256 verification")


def _atomic_publish(path, data, digest, *, size_limit):
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink():
        raise ValueError("Package cache directory cannot be a symlink")
    if path.exists() or path.is_symlink():
        _verified_existing(path, digest, len(data))
        return path
    if len(data) > size_limit or _sha256(data) != digest:
        raise ValueError("Refusing to publish unverified package-cache bytes")
    fd, temporary_name = tempfile.mkstemp(prefix=".incoming-", dir=parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o444)
        try:
            os.link(temporary, path)
        except FileExistsError:
            _verified_existing(path, digest, len(data))
        return path
    finally:
        temporary.unlink(missing_ok=True)


def _inspect_package_archive(path, expected_expanded_size):
    with tempfile.TemporaryDirectory(prefix=".inspect-", dir=path.parent) as expanded:
        actual_size = _extract_archive(path, Path(expanded), files={}, dirs=set(), total=0)
    if actual_size != expected_expanded_size:
        raise ValueError("Package archive expanded size does not match catalog metadata")


def _publish_verified_archive(cache_archives, record, data):
    digest = record["archive_sha256"]
    size = record["archive_size_bytes"]
    if len(data) != size or len(data) > MAX_ARCHIVE_BYTES or _sha256(data) != digest:
        raise ValueError("Downloaded package archive failed size or SHA256 verification")
    cache_archives.mkdir(parents=True, exist_ok=True)
    if cache_archives.is_symlink():
        raise ValueError("Package archive cache cannot be a symlink")
    target = cache_archives / digest
    if target.exists() or target.is_symlink():
        _verified_existing(target, digest, size)
        _inspect_package_archive(target, record["expanded_size_bytes"])
        return target

    fd, temporary_name = tempfile.mkstemp(prefix=".verify-", dir=cache_archives)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        _inspect_package_archive(temporary, record["expanded_size_bytes"])
        # Re-hash after archive inspection, then atomically create the digest name.
        _verified_existing(temporary, digest, size)
        os.chmod(temporary, 0o444)
        try:
            os.link(temporary, target)
        except FileExistsError:
            _verified_existing(target, digest, size)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def sync_package_cache(*, mirror_url, texlive_version, engine, requested_packages,
                       package_profile, data_dir, index_sha256, fetch=None):
    """Fetch a pinned catalog and requested dependency archives into local cache.

    ``fetch`` is an offline-test seam with signature
    ``fetch(url, *, timeout, max_bytes) -> bytes``. Production calls use the
    bounded same-origin HTTPS opener. The materialized index path is
    ``<data_dir>/latex_package_indexes/<texlive_version>.json``. Returned paths
    also identify the resolved lock and archives published by this invocation.
    """
    if not isinstance(texlive_version, str) or not _YEAR_RE.fullmatch(texlive_version):
        raise ValueError("Invalid TeX Live version")
    if not isinstance(index_sha256, str) or not _SHA256_RE.fullmatch(index_sha256):
        raise ValueError("Operator must provide a lowercase SHA256 pin for the package catalog")
    base, allowed_origin = _validate_mirror(mirror_url)
    index_url = urljoin(base, f"texlive/{texlive_version}/index.json")

    def get(url, max_bytes):
        if fetch is not None:
            data = fetch(url, timeout=SYNC_TIMEOUT_SECONDS, max_bytes=max_bytes)
            if not isinstance(data, bytes) or len(data) > max_bytes:
                raise ValueError("Fetch callback returned a non-byte or oversized response")
            return data
        return _fetch_https(url, timeout=SYNC_TIMEOUT_SECONDS, max_bytes=max_bytes,
                            allowed_origin=allowed_origin)

    raw_index = get(index_url, MAX_INDEX_BYTES)
    index = _parse_index(raw_index, texlive_version, index_sha256)
    package_records = _validate_archive_metadata(index)
    lock = resolve_package_lock(
        package_profile=package_profile, texlive_version=texlive_version,
        engine=engine, requested_packages=requested_packages, local_files={},
        index=index, cache_root=data_dir)
    selected_records = []
    for item in lock["packages"]:
        record = package_records.get(item["ctan_package"])
        if not isinstance(record, dict):
            raise ValueError("Resolved package is missing its archive metadata")
        if record.get("version") != item["version"] or record.get("archive_sha256") != item["archive_sha256"]:
            raise ValueError("Resolved package does not match pinned catalog archive metadata")
        selected_records.append(record)

    cache_root = Path(data_dir) / LATEX_PACKAGE_CACHE_DIRNAME
    archive_dir = cache_root / "archives"
    index_path = Path(data_dir) / "latex_package_indexes" / f"{texlive_version}.json"
    if index_path.exists() or index_path.is_symlink():
        _verified_existing(index_path, index_sha256, len(raw_index))
    published = []
    fetched_hashes = set()
    for record in selected_records:
        digest = record["archive_sha256"]
        if digest in fetched_hashes:
            continue
        target = archive_dir / digest
        if target.exists() or target.is_symlink():
            _verified_existing(target, digest, record["archive_size_bytes"])
            _inspect_package_archive(target, record["expanded_size_bytes"])
            published.append(target)
            fetched_hashes.add(digest)
            continue
        url = _archive_url(base, record["archive_path"])
        data = get(url, record["archive_size_bytes"])
        published.append(_publish_verified_archive(archive_dir, record, data))
        fetched_hashes.add(digest)

    _atomic_publish(index_path, raw_index, index_sha256, size_limit=MAX_INDEX_BYTES)
    return {"index_path": index_path, "package_lock": lock, "archive_paths": published}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror", required=True, help="operator-configured HTTPS mirror base URL")
    parser.add_argument("--texlive-version", required=True)
    parser.add_argument("--index-sha256", required=True,
                        help="operator-pinned SHA256 of texlive/<version>/index.json")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--engine", required=True, choices=("xelatex", "pdflatex", "lualatex"))
    parser.add_argument("--package-profile", default="base")
    parser.add_argument("--package", action="append", required=True, dest="packages",
                        help="CTAN package name; repeat for multiple requested packages")
    args = parser.parse_args(argv)
    try:
        result = sync_package_cache(
            mirror_url=args.mirror, texlive_version=args.texlive_version,
            engine=args.engine, requested_packages=args.packages,
            package_profile=args.package_profile, data_dir=args.data_dir,
            index_sha256=args.index_sha256)
    except (OSError, UnicodeError, ValueError, urllib.error.URLError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(result["index_path"])
    for archive in result["archive_paths"]:
        print(archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
