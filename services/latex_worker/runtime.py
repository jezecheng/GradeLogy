"""Offline spool worker for private student LaTeX compilation.

The worker accepts only the frozen Phase 10 manifest, extracts only its
hash-checked files, and executes exactly one selected TeX engine. Mount the
worker container with ``--network=none``; the compiler itself is additionally
invoked with shell escape disabled. Linux Landlock is required for each compile
child; unsupported kernels or seccomp policies fail closed before execution.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import os
import platform
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from utilities.student_latex_compile_contracts import (
    DEFAULT_TEXLIVE_VERSION,
    LATEX_COMPILE_ENGINES,
    LATEX_QUEUE_DIRNAME,
    LATEX_PACKAGE_CACHE_DIRNAME,
    MAX_COMPILE_BUNDLE_BYTES,
    WorkerInputManifest,
    WorkerResult,
)

_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_LAYER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_VERSION_RE = re.compile(r"^(?:20[0-9]{2}|[0-9]{4})$")
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_MANIFEST_MAX_BYTES = 1024 * 1024
_ENTRY_MAX_BYTES = 50 * 1024 * 1024
_UNCOMPRESSED_MAX_BYTES = 100 * 1024 * 1024
_MAX_COMPRESSION_RATIO = 200
_MAX_ARCHIVE_ENTRIES = 2048
_PDFINFO_TIMEOUT_SECONDS = 5
_PDFINFO_MEMORY_BYTES = 512 * 1024 * 1024
_PDFINFO_OUTPUT_BYTES = 64 * 1024
_DIAGNOSTIC_LOCATION_RE = re.compile(
    r"(?<![A-Za-z0-9_.:/\\-])"
    r"(?P<file>(?:[A-Za-z]:)?(?:[/\\])?"
    r"(?:[A-Za-z0-9_.-]+[/\\])*[A-Za-z0-9_.-]+\.(?:tex|sty|cls))"
    r":(?P<line>[0-9]{1,9})(?=[:\s]|$)", re.IGNORECASE)
_MAX_DIAGNOSTICS = 20


class WorkerFailure(Exception):
    """A fixed, non-sensitive failure code suitable for a WorkerResult."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _duplicate_free_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkerFailure("INVALID_MANIFEST")
        result[key] = value
    return result


def _safe_member_name(name: str) -> str:
    if not name or "\\" in name or "\x00" in name:
        raise WorkerFailure("INVALID_ARCHIVE")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise WorkerFailure("INVALID_ARCHIVE")
    normalized = path.as_posix()
    if normalized != name or (":" in path.parts[0]):
        raise WorkerFailure("INVALID_ARCHIVE")
    if normalized in ("manifest.json", "exam.tex", "solutions.tex"):
        return normalized
    if normalized.startswith("assets/") or normalized.startswith("local/"):
        if len(path.parts) >= 2:
            return normalized
    raise WorkerFailure("INVALID_ARCHIVE")


def _read_limited(stream: Any, limit: int) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise WorkerFailure("BUNDLE_TOO_LARGE")
    return data


def _validate_manifest(raw: bytes, claimed_job_id: str) -> WorkerInputManifest:
    try:
        manifest = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_duplicate_free_object)
    except (UnicodeDecodeError, json.JSONDecodeError, WorkerFailure):
        raise WorkerFailure("INVALID_MANIFEST") from None
    fields = {
        "contract_version", "job_id", "project_revision", "engine",
        "texlive_version", "package_profile", "package_lock_sha256",
        "package_layer_id", "source_sha256", "files",
    }
    if not isinstance(manifest, dict) or set(manifest) != fields:
        raise WorkerFailure("INVALID_MANIFEST")
    if (type(manifest["contract_version"]) is not int
            or manifest["contract_version"] != 1
            or manifest["job_id"] != claimed_job_id
            or type(manifest["project_revision"]) is not int
            or manifest["project_revision"] < 1
            or manifest["engine"] not in LATEX_COMPILE_ENGINES
            or not isinstance(manifest["texlive_version"], str)
            or not _VERSION_RE.fullmatch(manifest["texlive_version"])
            or not isinstance(manifest["package_profile"], str)
            or not _PROFILE_ID_RE.fullmatch(manifest["package_profile"])
            or not isinstance(manifest["package_layer_id"], str)
            or not _LAYER_ID_RE.fullmatch(manifest["package_layer_id"])
            or not isinstance(manifest["package_lock_sha256"], str)
            or not _SHA256_RE.fullmatch(manifest["package_lock_sha256"])
            or not isinstance(manifest["source_sha256"], str)
            or not _SHA256_RE.fullmatch(manifest["source_sha256"])
            or not isinstance(manifest["files"], list)):
        raise WorkerFailure("INVALID_MANIFEST")

    seen: set[str] = set()
    for item in manifest["files"]:
        if not isinstance(item, dict) or set(item) != {"file_name", "sha256", "size_bytes"}:
            raise WorkerFailure("INVALID_MANIFEST")
        name = item["file_name"]
        if not isinstance(name, str):
            raise WorkerFailure("INVALID_MANIFEST")
        safe_name = _safe_member_name(name)
        if safe_name == "manifest.json" or safe_name in seen:
            raise WorkerFailure("INVALID_MANIFEST")
        seen.add(safe_name)
        if (not isinstance(item["sha256"], str)
                or not _SHA256_RE.fullmatch(item["sha256"])
                or type(item["size_bytes"]) is not int
                or item["size_bytes"] < 0
                or item["size_bytes"] > _ENTRY_MAX_BYTES):
            raise WorkerFailure("INVALID_MANIFEST")
    if "exam.tex" not in seen or "solutions.tex" not in seen:
        raise WorkerFailure("INVALID_MANIFEST")
    canonical_files = sorted(manifest["files"], key=lambda item: item["file_name"])
    source_descriptor = json.dumps(
        canonical_files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(source_descriptor).hexdigest() != manifest["source_sha256"].lower():
        raise WorkerFailure("HASH_MISMATCH")
    return manifest


def _extract_bundle(bundle: Path, job_id: str, destination: Path) -> WorkerInputManifest:
    try:
        bundle_info = bundle.lstat()
        if not os.path.isfile(bundle) or bundle.is_symlink():
            raise WorkerFailure("INVALID_ARCHIVE")
        if bundle_info.st_size > MAX_COMPILE_BUNDLE_BYTES:
            raise WorkerFailure("BUNDLE_TOO_LARGE")
        with zipfile.ZipFile(bundle, "r") as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_ENTRIES:
                raise WorkerFailure("BUNDLE_TOO_LARGE")
            names: set[str] = set()
            total_size = 0
            for info in infos:
                name = _safe_member_name(info.filename)
                if name in names:
                    raise WorkerFailure("INVALID_ARCHIVE")
                names.add(name)
                mode = (info.external_attr >> 16) & 0xFFFF
                file_type = mode & 0o170000
                if info.is_dir() or (file_type and file_type != 0o100000):
                    raise WorkerFailure("INVALID_ARCHIVE")
                if info.flag_bits & 0x1:
                    raise WorkerFailure("INVALID_ARCHIVE")
                if info.file_size > _ENTRY_MAX_BYTES:
                    raise WorkerFailure("BUNDLE_TOO_LARGE")
                total_size += info.file_size
                if total_size > _UNCOMPRESSED_MAX_BYTES:
                    raise WorkerFailure("BUNDLE_TOO_LARGE")
                if info.file_size and (not info.compress_size
                        or info.file_size > info.compress_size * _MAX_COMPRESSION_RATIO):
                    raise WorkerFailure("BUNDLE_TOO_LARGE")
            if "manifest.json" not in names:
                raise WorkerFailure("INVALID_MANIFEST")
            manifest_info = next(info for info in infos if info.filename == "manifest.json")
            if manifest_info.file_size > _MANIFEST_MAX_BYTES:
                raise WorkerFailure("BUNDLE_TOO_LARGE")
            with archive.open(manifest_info) as stream:
                manifest_data = _read_limited(stream, _MANIFEST_MAX_BYTES)
            manifest = _validate_manifest(manifest_data, job_id)
            manifest_files = {item["file_name"]: item for item in manifest["files"]}
            if names != set(manifest_files) | {"manifest.json"}:
                raise WorkerFailure("INVALID_ARCHIVE")

            for info in infos:
                name = info.filename
                if name == "manifest.json":
                    continue
                expected = manifest_files[name]
                if info.file_size != expected["size_bytes"]:
                    raise WorkerFailure("HASH_MISMATCH")
                with archive.open(info) as stream:
                    data = _read_limited(stream, _ENTRY_MAX_BYTES)
                if (len(data) != expected["size_bytes"]
                        or hashlib.sha256(data).hexdigest() != expected["sha256"].lower()):
                    raise WorkerFailure("HASH_MISMATCH")
                target = destination.joinpath(*PurePosixPath(name).parts)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with target.open("xb") as output:
                    output.write(data)
                target.chmod(0o600)
            return manifest
    except WorkerFailure:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, ValueError):
        raise WorkerFailure("INVALID_ARCHIVE") from None


def _package_layer(data_dir: Path, manifest: WorkerInputManifest) -> Path:
    cache = data_dir / LATEX_PACKAGE_CACHE_DIRNAME
    version_root = cache / manifest["texlive_version"]
    layer = version_root / manifest["package_layer_id"]
    if layer.is_symlink():
        raise WorkerFailure("PACKAGE_LAYER_UNAVAILABLE")
    try:
        resolved_cache = cache.resolve(strict=True)
        resolved_layer = layer.resolve(strict=True)
    except OSError:
        raise WorkerFailure("PACKAGE_LAYER_UNAVAILABLE") from None
    if (not resolved_layer.is_dir()
            or resolved_layer.parent != version_root.resolve(strict=True)
            or not str(resolved_layer).startswith(str(resolved_cache) + os.sep)):
        raise WorkerFailure("PACKAGE_LAYER_UNAVAILABLE")
    return resolved_layer


def _limit_child(limits: dict[str, float | int]) -> None:
    memory = int(limits["memory_bytes"])
    output = int(limits["output_bytes"])
    cpu = max(1, int(float(limits["timeout_seconds"]) + 5))
    # macOS can refuse an address-space limit below the Python interpreter's
    # already-mapped VM size. The production Linux image enforces RLIMIT_AS.
    if sys.platform != "darwin":
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (output, output))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    if sys.platform.startswith("linux"):
        _install_network_seccomp_filter()


def _configured_compile_identity() -> tuple[int, int]:
    try:
        uid = int(os.environ.get("LATEX_COMPILE_UID", "1001"), 10)
        gid = int(os.environ.get("LATEX_COMPILE_GID", "1001"), 10)
    except ValueError:
        raise ValueError("Invalid compile identity configuration") from None
    if (uid <= 0 or gid <= 0 or uid == os.getuid() or gid == os.getgid()):
        raise ValueError("Compile identity must be distinct from the worker supervisor")
    return uid, gid


def _set_no_new_privs() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.restype = ctypes.c_int
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p,
                           ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(38, 1, None, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "Unable to set no_new_privs")


def _clear_linux_capabilities() -> None:
    class CapHeader(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]

    class CapData(ctypes.Structure):
        _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32),
                    ("inheritable", ctypes.c_uint32)]

    header = CapHeader(0x20080522, 0)  # _LINUX_CAPABILITY_VERSION_3
    empty = (CapData * 2)()
    libc = ctypes.CDLL(None, use_errno=True)
    capability_syscall = {
        "x86_64": 126, "amd64": 126, "aarch64": 91, "arm64": 91,
    }.get(platform.machine().lower())
    if capability_syscall is None:
        raise OSError("Unsupported architecture for capability clearing")
    libc.syscall.restype = ctypes.c_long
    if libc.syscall(
            ctypes.c_long(capability_syscall),
            ctypes.cast(ctypes.byref(header), ctypes.c_void_p),
            ctypes.cast(ctypes.byref(empty), ctypes.c_void_p)) != 0:
        raise OSError(ctypes.get_errno(), "Unable to clear compiler capabilities")
    libc.prctl.restype = ctypes.c_int
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p,
                           ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(47, 4, None, 0, 0) != 0:  # PR_CAP_AMBIENT_CLEAR_ALL
        raise OSError(ctypes.get_errno(), "Unable to clear ambient compiler capabilities")


def _drop_compile_identity(uid: int, gid: int) -> None:
    """Irreversibly drop the compiler child to its dedicated unprivileged IDs."""
    if not sys.platform.startswith("linux") or not hasattr(os, "setresuid"):
        raise OSError("Compile identity isolation requires Linux setresuid/setresgid")
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    _clear_linux_capabilities()
    _set_no_new_privs()
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid):
        raise OSError("Compiler identity drop did not take effect")


def _prepare_compile_workspace(work: Path, compile_gid: int) -> None:
    """Give only the isolated job tree group access needed by the compile ID."""
    original_gid = os.getegid()
    linux = sys.platform.startswith("linux")
    try:
        if linux:
            # CAP_SETGID is the only extra capability needed by the supervisor.
            os.setegid(compile_gid)
        for current, directories, files in os.walk(work, topdown=True, followlinks=False):
            current_path = Path(current)
            for name in directories + files:
                path = current_path / name
                if path.is_symlink():
                    raise WorkerFailure("INVALID_ARCHIVE")
                if linux:
                    os.chown(path, -1, compile_gid, follow_symlinks=False)
                path.chmod(0o770 if path.is_dir() else 0o660)
            if linux:
                os.chown(current_path, -1, compile_gid, follow_symlinks=False)
            current_path.chmod(0o770)
    finally:
        if linux:
            os.setegid(original_gid)


def _landlock_syscall_numbers() -> tuple[int, int, int]:
    if platform.machine().lower() in ("x86_64", "amd64", "aarch64", "arm64"):
        return 444, 445, 446  # create_ruleset, add_rule, restrict_self
    raise OSError("Unsupported architecture for filesystem isolation")


def _install_filesystem_sandbox(work: Path, package_layer: Path | None) -> None:
    """Restrict the child to its job tree, system runtime files, and this layer."""
    if not sys.platform.startswith("linux"):
        raise OSError("Filesystem isolation requires Linux Landlock")

    class RulesetAttr(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathBeneathAttr(ctypes.Structure):
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    def syscall(libc: Any, number: int, *arguments: Any) -> int:
        values = [ctypes.c_long(number)]
        for argument in arguments:
            if argument is None:
                values.append(ctypes.c_void_p())
            elif isinstance(argument, int):
                values.append(ctypes.c_ulong(argument))
            else:
                values.append(ctypes.cast(argument, ctypes.c_void_p))
        return int(libc.syscall(*values))

    create_number, add_number, restrict_number = _landlock_syscall_numbers()
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = syscall(libc, create_number, None, 0, 1)  # LANDLOCK_CREATE_RULESET_VERSION
    if abi < 1:
        raise OSError(ctypes.get_errno(), "Landlock is unavailable")

    execute, write_file, read_file, read_dir = 1 << 0, 1 << 1, 1 << 2, 1 << 3
    remove_dir, remove_file = 1 << 4, 1 << 5
    make_dir, make_reg = 1 << 7, 1 << 8
    handled = execute | write_file | read_file | read_dir | remove_dir | remove_file
    handled |= make_dir | make_reg | (1 << 6) | (1 << 9) | (1 << 10) | (1 << 11) | (1 << 12)
    refer, truncate, ioctl_dev = 1 << 13, 1 << 14, 1 << 15
    if abi >= 2:
        handled |= refer
    if abi >= 3:
        handled |= truncate
    if abi >= 5:
        handled |= ioctl_dev

    ruleset_attr = RulesetAttr(handled)
    ruleset_fd = syscall(
        libc, create_number, ctypes.byref(ruleset_attr),
        ctypes.sizeof(ruleset_attr), 0)
    if ruleset_fd < 0:
        raise OSError(ctypes.get_errno(), "Unable to create filesystem sandbox")

    open_path = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_CLOEXEC", 0)
    opened_fds: list[int] = []

    def add_path(path: Path, allowed: int, *, required: bool = False) -> None:
        if not path.exists():
            if required:
                raise OSError("Required filesystem sandbox path is missing")
            return
        fd = os.open(path, open_path)
        opened_fds.append(fd)
        rule = PathBeneathAttr(allowed, fd)
        if syscall(libc, add_number, ruleset_fd, 1, ctypes.byref(rule), 0) != 0:
            raise OSError(ctypes.get_errno(), "Unable to add filesystem sandbox rule")

    work_rights = read_file | read_dir | write_file | remove_dir | remove_file | make_dir | make_reg
    if abi >= 2:
        work_rights |= refer
    if abi >= 3:
        work_rights |= truncate
    system_read = read_file | read_dir
    system_executable = system_read | execute
    try:
        add_path(work, work_rights, required=True)
        if package_layer is not None:
            add_path(package_layer, read_file | read_dir, required=True)
        for system_path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/opt"):
            add_path(Path(system_path), system_executable)
        for system_path in ("/etc", "/var"):
            add_path(Path(system_path), system_read)
        add_path(Path("/dev"), read_file | read_dir)
        add_path(Path("/dev/null"), read_file | write_file)
        for device in ("/dev/zero", "/dev/random", "/dev/urandom"):
            add_path(Path(device), read_file)
        if syscall(libc, restrict_number, ruleset_fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "Unable to enforce filesystem sandbox")
    finally:
        for fd in opened_fds:
            os.close(fd)
        os.close(ruleset_fd)


def _prepare_compile_child(limits: dict[str, float | int], work: Path,
                           package_layer: Path | None, compile_uid: int,
                           compile_gid: int) -> None:
    os.umask(0o007)
    _drop_compile_identity(compile_uid, compile_gid)
    _install_filesystem_sandbox(work, package_layer)
    _limit_child(limits)


def _install_network_seccomp_filter() -> None:
    """Deny socket syscalls in the compiler process and all its descendants."""
    machine = platform.machine().lower()
    syscall_numbers = {
        "x86_64": (0xC000003E, (41, 42, 43, 44, 45, 46, 47, 48, 49, 50,
                                53, 54, 55, 288, 299, 307, 425, 426, 427)),
        "amd64": (0xC000003E, (41, 42, 43, 44, 45, 46, 47, 48, 49, 50,
                               53, 54, 55, 288, 299, 307, 425, 426, 427)),
        "aarch64": (0xC00000B7, (198, 199, 200, 201, 202, 203, 204, 205, 206,
                                 207, 208, 209, 210, 211, 212, 242, 243, 269,
                                 425, 426, 427)),
        "arm64": (0xC00000B7, (198, 199, 200, 201, 202, 203, 204, 205, 206,
                               207, 208, 209, 210, 211, 212, 242, 243, 269,
                               425, 426, 427)),
    }
    architecture = syscall_numbers.get(machine)
    if architecture is None:
        raise OSError("Unsupported architecture for network syscall filter")

    class SockFilter(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                    ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort),
                    ("filter", ctypes.POINTER(SockFilter))]

    audit_arch, numbers = architecture
    instructions = [
        SockFilter(0x20, 0, 0, 4),  # BPF_LD | BPF_W | BPF_ABS: seccomp_data.arch
        SockFilter(0x15, 1, 0, audit_arch),  # Skip kill when this is the expected ABI.
        SockFilter(0x06, 0, 0, 0x80000000),  # SECCOMP_RET_KILL_PROCESS
        SockFilter(0x20, 0, 0, 0),  # seccomp_data.nr
    ]
    for number in numbers:
        instructions.extend((
            SockFilter(0x15, 0, 1, number),  # BPF_JMP | BPF_JEQ | BPF_K
            SockFilter(0x06, 0, 0, 0x00050000 | errno.EPERM),  # RET_ERRNO
        ))
    instructions.append(SockFilter(0x06, 0, 0, 0x7FFF0000))  # SECCOMP_RET_ALLOW
    filters = (SockFilter * len(instructions))(*instructions)
    program = SockFprog(len(instructions), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.restype = ctypes.c_int
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p,
                           ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(38, 1, None, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "Unable to set no_new_privs")
    if libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:  # PR_SET_SECCOMP/FILTER
        raise OSError(ctypes.get_errno(), "Unable to install network syscall filter")


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _worktree_size(root: Path) -> int:
    total = 0
    for current, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories
                          if not (Path(current) / name).is_symlink()]
        for name in files:
            path = Path(current) / name
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
    return total


def _publish_result(outbox: Path, result: WorkerResult, pdf_source: Path | None) -> None:
    outbox.mkdir(parents=True, exist_ok=True)
    job_id = result["job_id"]
    pdf_target = outbox / f"{job_id}.pdf"
    if pdf_target.exists():
        pdf_target.unlink()
    if pdf_source is not None:
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{job_id}.", suffix=".pdf.tmp", dir=outbox)
        temporary_pdf = Path(temporary_name)
        os.close(fd)
        try:
            shutil.copyfile(pdf_source, temporary_pdf)
            os.chmod(temporary_pdf, 0o600)
            with temporary_pdf.open("rb") as copied:
                os.fsync(copied.fileno())
            os.replace(temporary_pdf, pdf_target)
        finally:
            temporary_pdf.unlink(missing_ok=True)
    payload = json.dumps(result, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{job_id}.", suffix=".result.tmp", dir=outbox)
    temporary_result = Path(temporary_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_result, outbox / f"{job_id}.result.json")
    finally:
        temporary_result.unlink(missing_ok=True)


def _recover_running_bundles(inbox: Path, running: Path, outbox: Path) -> None:
    """Recover crash-stale claims without replacing queued or completed jobs."""

    def has_result(job_id: str) -> bool:
        try:
            return stat.S_ISREG((outbox / f"{job_id}.result.json").lstat().st_mode)
        except FileNotFoundError:
            return False

    for claimed in sorted(running.glob("*.zip")):
        job_id = claimed.name[:-4]
        if not _JOB_ID_RE.fullmatch(job_id):
            continue
        try:
            if not stat.S_ISREG(claimed.lstat().st_mode):
                continue
            if has_result(job_id):
                claimed.unlink()
                continue
            inbox_bundle = inbox / f"{job_id}.zip"
            if inbox_bundle.exists() or inbox_bundle.is_symlink():
                continue
            os.replace(claimed, inbox_bundle)
        except OSError:
            # Leave unverifiable spool state in place for operator inspection.
            continue


def _result(job_id: str, status: str, started: float, *, exit_code: int = 1,
            error_code: str | None = None, log_summary: str = "Compilation failed.",
            pdf_path: Path | None = None, page_count: int | None = None) -> WorkerResult:
    value: WorkerResult = {
        "job_id": job_id,
        "status": status,  # type: ignore[typeddict-item]
        "exit_code": exit_code,
        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
        "log_summary": log_summary,
    }
    if error_code:
        value["error_code"] = error_code
    if pdf_path is not None:
        value["pdf_sha256"] = _sha256_file(pdf_path)
        value["pdf_size_bytes"] = pdf_path.stat().st_size
    if page_count is not None:
        value["page_count"] = page_count
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _diagnostic_summary(log_path: Path, manifest: WorkerInputManifest) -> str:
    """Return only validated bundle basenames and line numbers from TeX output."""
    basename_counts: dict[str, int] = {}
    manifest_paths: set[str] = set()
    for item in manifest["files"]:
        file_name = item["file_name"]
        if not file_name.lower().endswith((".tex", ".sty", ".cls")):
            continue
        manifest_paths.add(file_name)
        basename = PurePosixPath(file_name).name
        basename_counts[basename] = basename_counts.get(basename, 0) + 1
    unique_basenames = {name for name, count in basename_counts.items() if count == 1}

    diagnostics: list[str] = []
    seen: set[tuple[str, int]] = set()
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as log:
            for log_line in log:
                for match in _DIAGNOSTIC_LOCATION_RE.finditer(log_line):
                    candidate = match.group("file")
                    line_number = int(match.group("line"))
                    if line_number < 1 or candidate.startswith(("/", "\\")):
                        continue
                    if re.match(r"^[A-Za-z]:", candidate) or "\\" in candidate:
                        continue
                    relative_name = candidate[2:] if candidate.startswith("./") else candidate
                    parts = relative_name.split("/")
                    if any(part in ("", ".", "..") for part in parts):
                        continue
                    basename = PurePosixPath(relative_name).name
                    if (relative_name not in manifest_paths
                            and basename not in unique_basenames):
                        continue
                    if basename not in unique_basenames:
                        continue
                    key = (basename, line_number)
                    if key in seen:
                        continue
                    seen.add(key)
                    diagnostics.append(f"{basename}:{line_number}")
                    if len(diagnostics) >= _MAX_DIAGNOSTICS:
                        break
                if len(diagnostics) >= _MAX_DIAGNOSTICS:
                    break
    except OSError:
        pass
    if diagnostics:
        return "TeX compilation failed. Diagnostics: " + "; ".join(diagnostics)
    return "TeX compilation failed."


def _pdf_page_count(work: Path, package_layer: Path, cancel_marker: Path,
                    pdfinfo_path: str | None, compile_uid: int,
                    compile_gid: int) -> tuple[int | None, str | None, bool]:
    """Use bounded Poppler parsing; never return pdfinfo's untrusted text."""
    executable = pdfinfo_path or shutil.which("pdfinfo")
    if not isinstance(executable, str) or not executable or "\x00" in executable:
        return None, "PDFINFO_UNAVAILABLE", False
    executable = os.path.abspath(executable)
    output_path = work / "pdfinfo-output.log"
    limits: dict[str, float | int] = {
        "timeout_seconds": _PDFINFO_TIMEOUT_SECONDS,
        "memory_bytes": _PDFINFO_MEMORY_BYTES,
        "output_bytes": _PDFINFO_OUTPUT_BYTES,
    }
    env = {
        "PATH": os.pathsep.join((str(Path(executable).parent), "/usr/local/bin", "/usr/bin", "/bin")),
        "HOME": str(work),
        "TMPDIR": str(work),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
        "no_proxy": "",
    }
    try:
        with output_path.open("wb") as output:
            process = subprocess.Popen(
                [executable, "exam.pdf"],
                cwd=work,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
                preexec_fn=lambda: _prepare_compile_child(
                    limits, work, None, compile_uid, compile_gid),
            )
            deadline = time.monotonic() + _PDFINFO_TIMEOUT_SECONDS
            while process.poll() is None:
                if cancel_marker.exists():
                    _kill_process_group(process)
                    return None, "CANCELLED", True
                if time.monotonic() >= deadline:
                    _kill_process_group(process)
                    return None, "PDFINFO_TIMEOUT", False
                try:
                    output_size = output_path.stat().st_size
                except OSError:
                    output_size = 0
                if output_size > _PDFINFO_OUTPUT_BYTES:
                    _kill_process_group(process)
                    return None, "PDFINFO_OUTPUT_LIMIT", False
                time.sleep(0.05)
            exit_code = process.returncode or 0
    except FileNotFoundError:
        return None, "PDFINFO_UNAVAILABLE", False
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, "PDFINFO_FAILED", False

    if exit_code != 0 or output_path.stat().st_size > _PDFINFO_OUTPUT_BYTES:
        return None, "INVALID_PDF", False
    try:
        output = output_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, "PDFINFO_FAILED", False
    page_fields = re.findall(r"(?m)^Pages:\s*([0-9]+)\s*$", output)
    if len(page_fields) != 1:
        return None, "INVALID_PDF", False
    pages = int(page_fields[0])
    if pages < 1:
        return None, "INVALID_PDF", False
    return pages, None, False


def _compile(manifest: WorkerInputManifest, package_layer: Path, work: Path,
             cancel_marker: Path, engine_paths: dict[str, str] | None,
             limits: dict[str, float | int], started: float,
             pdfinfo_path: str | None, compile_uid: int,
             compile_gid: int) -> tuple[WorkerResult, Path | None]:
    if cancel_marker.exists():
        return _result(manifest["job_id"], "cancelled", started,
                       error_code="CANCELLED", log_summary="Compilation cancelled."), None
    engine = manifest["engine"]
    executable = (engine_paths or {}).get(engine)
    if executable is None:
        executable = shutil.which(engine)
    if not isinstance(executable, str) or not executable or "\x00" in executable:
        raise WorkerFailure("ENGINE_UNAVAILABLE")
    executable = os.path.abspath(executable)
    engine_bin = str(Path(executable).parent)
    env = {
        "PATH": os.pathsep.join((engine_bin, "/usr/local/bin", "/usr/bin", "/bin")),
        "HOME": str(work),
        "TMPDIR": str(work),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TEXMFHOME": str(package_layer),
        "TEXMFVAR": str(work / "texmf-var"),
        "TEXMFCONFIG": str(work / "texmf-config"),
        "TEXMFOUTPUT": str(work),
        "TEXINPUTS": f"{work / 'local'}//:",
        "openin_any": "p",
        "openout_any": "p",
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
        "no_proxy": "",
    }
    command = [executable, "-no-shell-escape", "-interaction=nonstopmode",
               "-halt-on-error", "-file-line-error", "exam.tex"]
    log_path = work / "compiler-output.log"
    initial_worktree_size = _worktree_size(work)
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=work,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
                preexec_fn=lambda: _prepare_compile_child(
                    limits, work, package_layer, compile_uid, compile_gid),
            )
            deadline = time.monotonic() + float(limits["timeout_seconds"])
            while process.poll() is None:
                if cancel_marker.exists():
                    _kill_process_group(process)
                    return _result(manifest["job_id"], "cancelled", started,
                                   error_code="CANCELLED",
                                   log_summary="Compilation cancelled."), None
                if time.monotonic() >= deadline:
                    _kill_process_group(process)
                    return _result(manifest["job_id"], "failed", started,
                                   error_code="TIMEOUT",
                                   log_summary="Compilation exceeded its time limit."), None
                if (_worktree_size(work) - initial_worktree_size
                        > int(limits["output_bytes"])):
                    _kill_process_group(process)
                    return _result(manifest["job_id"], "failed", started,
                                   error_code="OUTPUT_LIMIT",
                                   log_summary="Compilation output exceeded its size limit."), None
                time.sleep(min(0.1, max(0.01, float(limits["poll_seconds"]))))
            exit_code = process.returncode or 0
    except FileNotFoundError:
        return _result(manifest["job_id"], "failed", started,
                       error_code="ENGINE_UNAVAILABLE",
                       log_summary="Selected TeX engine is unavailable."), None
    except (OSError, ValueError, subprocess.SubprocessError):
        return _result(manifest["job_id"], "failed", started,
                       error_code="WORKER_ERROR", log_summary="Compilation could not be started."), None

    if exit_code != 0:
        return _result(manifest["job_id"], "failed", started, exit_code=exit_code,
                       error_code="COMPILE_FAILED",
                       log_summary=_diagnostic_summary(log_path, manifest)), None
    pdf_path = work / "exam.pdf"
    if pdf_path.is_symlink() or not pdf_path.is_file():
        return _result(manifest["job_id"], "failed", started,
                       error_code="PDF_MISSING",
                       log_summary="TeX did not produce a valid PDF."), None
    pdf_size = pdf_path.stat().st_size
    if pdf_size < 5:
        return _result(manifest["job_id"], "failed", started,
                       error_code="INVALID_PDF", log_summary="TeX produced an invalid PDF."), None
    if pdf_size > int(limits["output_bytes"]):
        return _result(manifest["job_id"], "failed", started,
                       error_code="OUTPUT_LIMIT",
                       log_summary="Compilation output exceeded its size limit."), None
    pdf_data = pdf_path.read_bytes()
    if not pdf_data.startswith(b"%PDF-") or b"%%EOF" not in pdf_data[-2048:]:
        return _result(manifest["job_id"], "failed", started,
                       error_code="INVALID_PDF", log_summary="TeX produced an invalid PDF."), None
    pages, page_error, cancelled = _pdf_page_count(
        work, package_layer, cancel_marker, pdfinfo_path, compile_uid, compile_gid)
    if cancelled:
        return _result(manifest["job_id"], "cancelled", started,
                       error_code="CANCELLED", log_summary="Compilation cancelled."), None
    if page_error:
        return _result(manifest["job_id"], "failed", started,
                       error_code=page_error,
                       log_summary="TeX produced an invalid PDF."), None
    assert pages is not None
    if pages > int(limits["page_limit"]):
        return _result(manifest["job_id"], "failed", started,
                       error_code="PAGE_LIMIT",
                       log_summary="Compilation exceeded its page limit."), None
    return _result(manifest["job_id"], "succeeded", started, exit_code=0,
                   log_summary="Compilation completed.", pdf_path=pdf_path,
                   page_count=pages), pdf_path


def run_once(queue_root: str | os.PathLike[str], data_dir: str | os.PathLike[str], *,
             engine_paths: dict[str, str] | None = None,
             pdfinfo_path: str | None = None,
             limits: dict[str, float | int] | None = None) -> str | None:
    """Claim and process one queued ZIP; return its job id, or ``None`` if idle.

    ``queue_root`` is the ``latex_compile_queue`` directory itself. Recovery
    assumes one serialized worker per queue. Optional
    engine/pdfinfo path overrides and limit overrides are intended for isolated
    tests and controlled deployments; command-line arguments are never accepted
    from the bundle.
    """
    queue = Path(queue_root)
    compile_uid, compile_gid = _configured_compile_identity()
    if queue.is_symlink():
        raise ValueError("Queue root must not be a symlink")
    queue.mkdir(parents=True, exist_ok=True)
    inbox, running, outbox, cancel = (queue / name for name in
                                      ("inbox", "running", "outbox", "cancel"))
    for directory in (inbox, running, outbox, cancel):
        directory.mkdir(parents=True, exist_ok=True)
        if (directory.is_symlink() or not directory.is_dir()
                or directory.resolve().parent != queue.resolve()):
            raise ValueError("Invalid queue directory")
    _recover_running_bundles(inbox, running, outbox)
    candidates = sorted(inbox.glob("*.zip"))
    for candidate in candidates:
        job_id = candidate.name[:-4]
        if not _JOB_ID_RE.fullmatch(job_id):
            continue
        try:
            has_result = stat.S_ISREG(
                (outbox / f"{job_id}.result.json").lstat().st_mode)
        except FileNotFoundError:
            has_result = False
        if has_result:
            candidate.unlink(missing_ok=True)
            continue
        claimed = running / f"{job_id}.zip"
        if claimed.exists() or claimed.is_symlink():
            continue
        try:
            os.replace(candidate, claimed)
        except (FileNotFoundError, FileExistsError, PermissionError):
            continue
        started = time.monotonic()
        caps: dict[str, float | int] = {
            "timeout_seconds": 120,
            "memory_bytes": 1024 * 1024 * 1024,
            "output_bytes": 20 * 1024 * 1024,
            "page_limit": 50,
            "poll_seconds": 0.1,
        }
        if limits:
            unknown = set(limits) - set(caps)
            if unknown:
                claimed.unlink(missing_ok=True)
                raise ValueError(f"Unknown worker limit: {sorted(unknown)[0]}")
            caps.update(limits)
        if (caps["timeout_seconds"] <= 0 or caps["memory_bytes"] <= 0
                or caps["output_bytes"] <= 0 or caps["page_limit"] <= 0
                or caps["poll_seconds"] <= 0):
            claimed.unlink(missing_ok=True)
            raise ValueError("Worker limits must be positive")

        pdf_to_publish: Path | None = None
        result_written = False
        try:
            if (cancel / f"{job_id}.cancel").exists():
                result = _result(job_id, "cancelled", started,
                                 error_code="CANCELLED",
                                 log_summary="Compilation cancelled.")
                _publish_result(outbox, result, None)
                result_written = True
                return job_id
            with tempfile.TemporaryDirectory(prefix="latex-worker-") as temporary:
                work = Path(temporary)
                work.chmod(0o700)
                manifest = _extract_bundle(claimed, job_id, work)
                if manifest["texlive_version"] != DEFAULT_TEXLIVE_VERSION:
                    raise WorkerFailure("UNSUPPORTED_TEXLIVE_VERSION")
                layer = _package_layer(Path(data_dir), manifest)
                _prepare_compile_workspace(work, compile_gid)
                result, pdf_to_publish = _compile(
                    manifest, layer, work, cancel / f"{job_id}.cancel",
                    engine_paths, caps, started, pdfinfo_path,
                    compile_uid, compile_gid)
                if result["status"] == "succeeded":
                    # Publish while the private temporary tree still exists.
                    _publish_result(outbox, result, pdf_to_publish)
                    result_written = True
                    pdf_to_publish = None
                    return job_id
                _publish_result(outbox, result, None)
                result_written = True
                return job_id
        except WorkerFailure as failure:
            result = _result(job_id, "failed", started, error_code=failure.code,
                             log_summary="Compilation job was rejected or unavailable.")
            _publish_result(outbox, result, None)
            result_written = True
            return job_id
        except Exception:
            # Never serialize exception text: it may contain paths or source.
            result = _result(job_id, "failed", started, error_code="WORKER_ERROR",
                             log_summary="Worker could not complete this job.")
            _publish_result(outbox, result, None)
            result_written = True
            return job_id
        finally:
            if result_written:
                claimed.unlink(missing_ok=True)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline student LaTeX compile worker")
    parser.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "/data"))
    parser.add_argument("--poll-seconds", type=float,
                        default=float(os.environ.get("POLL_SECONDS", "1")))
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")
    if sys.platform.startswith("linux"):
        _install_network_seccomp_filter()
    data_dir = Path(args.data_dir)
    queue = data_dir / LATEX_QUEUE_DIRNAME
    while True:
        processed = run_once(queue, data_dir)
        if processed is None:
            time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
