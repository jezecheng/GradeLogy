"""Frozen request/job contracts for private student LaTeX compilation (Phase 10)."""

from typing import Literal, NotRequired, TypedDict
import re


LATEX_COMPILE_CONTRACT_VERSION = 1
LATEX_COMPILE_ENGINES = ("xelatex", "pdflatex", "lualatex")
LATEX_COMPILE_STATUSES = (
    "queued", "preparing", "running", "succeeded", "failed", "cancelled",
)
DEFAULT_TEXLIVE_VERSION = "2026"
DEFAULT_PACKAGE_PROFILE = "base"
LATEX_QUEUE_DIRNAME = "latex_compile_queue"
LATEX_PACKAGE_CACHE_DIRNAME = "latex_package_cache"
MAX_COMPILE_BUNDLE_BYTES = 100 * 1024 * 1024
MAX_COMPILE_PACKAGES = 100
MAX_PACKAGE_NAME_LENGTH = 64

_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_PACKAGE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,63}$")
_TEXLIVE_VERSION_RE = re.compile(r"^(?:20[0-9]{2}|[0-9]{4})$")


class CompileRequest(TypedDict):
    """Exact JSON body for POST /student/tex-workbench/projects/<id>/compile."""

    revision: int
    engine: Literal["xelatex", "pdflatex", "lualatex"]
    texlive_version: str
    package_profile: str
    packages: list[str]


class PackageLockEntry(TypedDict):
    requested_name: str
    ctan_package: str
    version: str
    archive_sha256: str


class LocalTexFile(TypedDict):
    file_name: str
    sha256: str
    size_bytes: int


class PackageLock(TypedDict):
    contract_version: int
    profile_id: str
    texlive_version: str
    engine: str
    packages: list[PackageLockEntry]
    local_files: list[LocalTexFile]
    layer_id: str
    lock_sha256: str


class CompileJobRecord(TypedDict):
    """Internal owner-scoped record. Do not serialize owner_id in public responses."""

    id: str
    owner_id: int
    project_id: str
    project_revision: int
    source_sha256: str
    engine: str
    texlive_version: str
    package_profile: str
    package_lock_json: str
    status: str
    queued_at: str
    started_at: NotRequired[str | None]
    finished_at: NotRequired[str | None]
    cancel_requested: NotRequired[bool]
    artifact_name: NotRequired[str | None]
    pdf_sha256: NotRequired[str | None]
    page_count: NotRequired[int | None]
    error_code: NotRequired[str | None]
    log_summary: NotRequired[str]


class PublicCompileJob(TypedDict):
    id: str
    project_id: str
    revision: int
    engine: str
    texlive_version: str
    package_profile: str
    status: str
    stale: bool
    queued_at: str
    started_at: NotRequired[str | None]
    finished_at: NotRequired[str | None]
    log_summary: str
    pdf_url: NotRequired[str]


class WorkerInputManifest(TypedDict):
    """Manifest inside one private queue bundle; paths are relative bundle paths."""

    contract_version: int
    job_id: str
    project_revision: int
    engine: str
    texlive_version: str
    package_profile: str
    package_lock_sha256: str
    package_layer_id: str
    source_sha256: str
    files: list[LocalTexFile]


class WorkerResult(TypedDict):
    job_id: str
    status: Literal["succeeded", "failed", "cancelled"]
    exit_code: int
    duration_ms: int
    pdf_sha256: NotRequired[str]
    pdf_size_bytes: NotRequired[int]
    page_count: NotRequired[int]
    log_summary: str
    error_code: NotRequired[str]


def validate_compile_request(value):
    """Validate and normalize the public request without resolving package names.

    A syntactically valid package name is not an installation permission: the
    package resolver must find it in its versioned CTAN index and produce a
    content-addressed offline layer before a job can be queued.
    """
    if not isinstance(value, dict) or set(value) != {
            "revision", "engine", "texlive_version", "package_profile", "packages"}:
        raise ValueError(
            "Request must contain exactly revision, engine, texlive_version, "
            "package_profile, and packages")

    revision = value["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("revision must be a positive integer")
    engine = value["engine"]
    if engine not in LATEX_COMPILE_ENGINES:
        raise ValueError("Unsupported TeX engine")
    version = value["texlive_version"]
    if not isinstance(version, str) or not _TEXLIVE_VERSION_RE.fullmatch(version):
        raise ValueError("Invalid TeX Live version")
    profile = value["package_profile"]
    if not isinstance(profile, str) or not _PROFILE_ID_RE.fullmatch(profile):
        raise ValueError("Invalid package profile")
    packages = value["packages"]
    if not isinstance(packages, list) or len(packages) > MAX_COMPILE_PACKAGES:
        raise ValueError("packages must be a list of at most 100 CTAN package names")
    normalized = []
    seen = set()
    for name in packages:
        if (not isinstance(name, str) or len(name) > MAX_PACKAGE_NAME_LENGTH
                or not _PACKAGE_NAME_RE.fullmatch(name)):
            raise ValueError("Invalid CTAN package name")
        key = name.casefold()
        if key in seen:
            raise ValueError("Duplicate CTAN package name")
        seen.add(key)
        normalized.append(name)
    return {
        "revision": revision,
        "engine": engine,
        "texlive_version": version,
        "package_profile": profile,
        "packages": normalized,
    }
