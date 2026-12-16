import hashlib
import json
import os
import shlex
import stat
import sys
import textwrap
import threading
import time
from pathlib import Path
import zipfile

import pytest

from services.latex_worker import runtime as worker_runtime
from services.latex_worker.runtime import run_once
from utilities.student_latex_jobs import sanitize_log_summary


_REAL_DROP_COMPILE_IDENTITY = worker_runtime._drop_compile_identity
JOB_ID = "0123456789abcdef0123456789abcdef"
PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


@pytest.fixture(autouse=True)
def fake_compile_isolation_for_fake_processes(monkeypatch):
    """Keep these fake-process tests portable; production isolation is Linux-only."""
    monkeypatch.setattr(worker_runtime, "_drop_compile_identity", lambda uid, gid: None)
    monkeypatch.setattr(worker_runtime, "_install_filesystem_sandbox", lambda work, layer: None)
    supervisor_uid = os.geteuid() if hasattr(os, "geteuid") else None
    supervisor_gid = os.getegid() if hasattr(os, "getegid") else None
    compile_uid = 1001
    compile_gid = 1001
    while compile_uid == supervisor_uid:
        compile_uid += 1
    while compile_gid == supervisor_gid:
        compile_gid += 1
    monkeypatch.setenv("LATEX_COMPILE_UID", str(compile_uid))
    monkeypatch.setenv("LATEX_COMPILE_GID", str(compile_gid))
    if sys.platform.startswith("linux"):
        monkeypatch.setattr(os, "setegid", lambda gid: None)
        monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)


def _manifest_payload(files=None, **updates):
    files = files or {
        "exam.tex": b"\\documentclass{article}\\begin{document}Exam\\end{document}",
        "solutions.tex": b"\\documentclass{article}\\begin{document}Answers\\end{document}",
        "assets/diagram.txt": b"local asset",
        "local/course.sty": b"% local style",
    }
    descriptors = [
        {"file_name": name, "sha256": hashlib.sha256(content).hexdigest(),
         "size_bytes": len(content)}
        for name, content in files.items()
    ]
    canonical_descriptors = json.dumps(
        sorted(descriptors, key=lambda item: item["file_name"]),
        sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest = {
        "contract_version": 1,
        "job_id": JOB_ID,
        "project_revision": 7,
        "engine": "xelatex",
        "texlive_version": "2026",
        "package_profile": "base",
        "package_lock_sha256": "a" * 64,
        "package_layer_id": "layer_abc123",
        "source_sha256": hashlib.sha256(canonical_descriptors).hexdigest(),
        "files": descriptors,
    }
    manifest.update(updates)
    return manifest, files


def _write_bundle(queue, manifest=None, files=None, *, extra_entries=()):
    inbox = queue / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    manifest, files = _manifest_payload(files, **(manifest or {}))
    path = inbox / f"{JOB_ID}.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(name, content)
        for name, content in extra_entries:
            archive.writestr(name, content)
    return path


def _setup(tmp_path, *, engine_script=None, engine="xelatex"):
    data = tmp_path / "data"
    queue = data / "latex_compile_queue"
    package_layer = data / "latex_package_cache" / "2026" / "layer_abc123"
    package_layer.mkdir(parents=True)
    package_layer.chmod(0o555)
    _write_bundle(queue, manifest={"engine": engine})
    engines = {}
    if engine_script is not None:
        executable = tmp_path / "fake-tex"
        executable.write_text(textwrap.dedent(engine_script).lstrip())
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
        engines[engine] = str(executable)
    return data, queue, engines


def _success_script(args_path):
    return f"""\
        #!/bin/sh
        printf 'TEXMFHOME=%s\\n' "$TEXMFHOME" > {shlex.quote(str(args_path))}
        printf 'TEXINPUTS=%s\\n' "$TEXINPUTS" >> {shlex.quote(str(args_path))}
        printf '%s\\n' "$@" >> {shlex.quote(str(args_path))}
        test ! -w "$TEXMFHOME" || exit 23
        test -f local/course.sty || exit 24
        cat > exam.pdf <<'PDF'
        %PDF-1.4
        1 0 obj << /Type /Page >> endobj
        %%EOF
        PDF
    """


def _fake_pdfinfo(tmp_path, pages, *, args_path=None):
    executable = tmp_path / f"fake-pdfinfo-{pages}"
    lines = ["#!/bin/sh"]
    if args_path:
        lines.append(f"printf '%s\\n' \"$@\" > {shlex.quote(str(args_path))}")
    lines.extend((
        'test "$#" -eq 1 && test "$1" = exam.pdf || exit 9',
        f"printf 'Pages: {pages}\\n'",
    ))
    executable.write_text("\n".join(lines) + "\n")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return str(executable)


@pytest.mark.parametrize("engine", ["xelatex", "pdflatex", "lualatex"])
def test_worker_compiles_with_exact_engine_arguments_and_publishes_pdf_first(tmp_path, engine):
    args_path = tmp_path / "engine-args.txt"
    data, queue, engines = _setup(
        tmp_path, engine_script=_success_script(args_path), engine=engine)

    pdfinfo_args = tmp_path / "pdfinfo-args.txt"
    assert run_once(queue, data, engine_paths=engines,
                    pdfinfo_path=_fake_pdfinfo(tmp_path, 1, args_path=pdfinfo_args)) == JOB_ID

    outbox = queue / "outbox"
    result = json.loads((outbox / f"{JOB_ID}.result.json").read_text())
    assert result == {
        "job_id": JOB_ID,
        "status": "succeeded",
        "exit_code": 0,
        "duration_ms": result["duration_ms"],
        "pdf_sha256": hashlib.sha256(PDF).hexdigest(),
        "pdf_size_bytes": len(PDF),
        "page_count": 1,
        "log_summary": "Compilation completed.",
    }
    assert (outbox / f"{JOB_ID}.pdf").read_bytes() == PDF
    assert not (queue / "running" / f"{JOB_ID}.zip").exists()

    engine_environment_and_args = args_path.read_text().splitlines()
    assert engine_environment_and_args[0] == (
        f"TEXMFHOME={data / 'latex_package_cache' / '2026' / 'layer_abc123'}")
    assert engine_environment_and_args[1].startswith("TEXINPUTS=/")
    assert engine_environment_and_args[1].endswith("/local//:")
    assert engine_environment_and_args[2:] == [
        "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error",
        "-file-line-error", "exam.tex",
    ]
    assert pdfinfo_args.read_text().splitlines() == ["exam.pdf"]


def test_worker_rejects_hash_mismatch_without_leaking_input_or_paths(tmp_path):
    data, queue, _ = _setup(tmp_path)
    bundle = queue / "inbox" / f"{JOB_ID}.zip"
    manifest, files = _manifest_payload()
    manifest["files"][0]["sha256"] = "c" * 64
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(name, content)

    run_once(queue, data)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "HASH_MISMATCH"
    assert result["status"] == "failed"
    assert "exam.tex" not in result["log_summary"]
    assert str(tmp_path) not in json.dumps(result)
    assert not (queue / "outbox" / f"{JOB_ID}.pdf").exists()


@pytest.mark.parametrize("malicious_name", ["../escape", "/absolute", "assets/../../escape"])
def test_worker_rejects_unlisted_or_traversal_members(tmp_path, malicious_name):
    data, queue, _ = _setup(tmp_path)
    _write_bundle(queue, extra_entries=((malicious_name, b"nope"),))

    run_once(queue, data)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["status"] == "failed"
    assert result["error_code"] == "INVALID_ARCHIVE"
    assert not (tmp_path / "escape").exists()


def test_worker_rejects_symlink_entries(tmp_path):
    data, queue, _ = _setup(tmp_path)
    manifest, files = _manifest_payload()
    path = queue / "inbox" / f"{JOB_ID}.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(name, content)
        symlink = zipfile.ZipInfo("assets/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(symlink, "../../outside")

    run_once(queue, data)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "INVALID_ARCHIVE"


def test_worker_rejects_duplicate_archive_names(tmp_path):
    data, queue, _ = _setup(tmp_path)
    manifest, files = _manifest_payload()
    path = queue / "inbox" / f"{JOB_ID}.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("exam.tex", files["exam.tex"])

    run_once(queue, data)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "INVALID_ARCHIVE"


def test_worker_rejects_high_ratio_zip_bomb(tmp_path):
    data, queue, _ = _setup(tmp_path)
    files = {
        "exam.tex": b"x" * 100_000,
        "solutions.tex": b"solutions",
    }
    _write_bundle(queue, files=files)

    run_once(queue, data)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "BUNDLE_TOO_LARGE"


def test_worker_honors_cancel_marker_and_keeps_result_last(tmp_path):
    data, queue, engines = _setup(
        tmp_path, engine_script=_success_script(tmp_path / "engine-args.txt"))
    marker_dir = queue / "cancel"
    marker_dir.mkdir(parents=True)
    (marker_dir / f"{JOB_ID}.cancel").touch()

    run_once(queue, data, engine_paths=engines,
             pdfinfo_path=_fake_pdfinfo(tmp_path, 1))

    result_path = queue / "outbox" / f"{JOB_ID}.result.json"
    result = json.loads(result_path.read_text())
    assert result["status"] == "cancelled"
    assert result["error_code"] == "CANCELLED"
    assert not (queue / "outbox" / f"{JOB_ID}.pdf").exists()


def test_worker_times_out_and_kills_engine_process_group(tmp_path):
    data, queue, engines = _setup(
        tmp_path, engine_script="""\
            #!/bin/sh
            sleep 10
        """)

    run_once(queue, data, engine_paths=engines,
             limits={"timeout_seconds": 0.2, "poll_seconds": 0.02})

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "TIMEOUT"
    assert result["status"] == "failed"


def test_compile_failure_exposes_only_validated_bundle_diagnostics(tmp_path):
    script = """\
        #!/bin/sh
        printf '%s\\n' \
            './exam.tex:17: PRIVATE SOURCE TEXT' \
            'local/course.sty:22: PRIVATE STYLE TEXT' \
            'unlisted.tex:5: UNLISTED TEXT' \
            '/private/absolute/exam.tex:99: ABSOLUTE PATH' >&2
        exit 1
    """
    data, queue, engines = _setup(tmp_path, engine_script=script)

    run_once(queue, data, engine_paths=engines)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    expected = (
        "TeX compilation failed. Diagnostics: exam.tex:17; course.sty:22")
    assert result["status"] == "failed"
    assert result["error_code"] == "COMPILE_FAILED"
    assert result["log_summary"] == expected
    assert sanitize_log_summary(result["log_summary"]) == expected
    for secret in ("PRIVATE", "UNLISTED", "ABSOLUTE", "/private", "unlisted.tex"):
        assert secret not in result["log_summary"]


def test_unsupported_texlive_version_is_rejected_before_engine_execution(
        tmp_path, monkeypatch):
    marker = tmp_path / "engine-ran"
    script = f"""\
        #!/bin/sh
        touch {shlex.quote(str(marker))}
        exit 1
    """
    data, queue, engines = _setup(tmp_path, engine_script=script)
    _write_bundle(queue, manifest={"texlive_version": "2025"})
    monkeypatch.setenv("LATEX_WORKER_TEXLIVE_VERSIONS", "2025,2026")
    monkeypatch.setenv("LATEX_WORKER_TEXLIVE_VERSION", "2025")

    run_once(queue, data, engine_paths=engines)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["status"] == "failed"
    assert result["error_code"] == "UNSUPPORTED_TEXLIVE_VERSION"
    assert not marker.exists()


def test_running_bundle_remains_until_result_completion(tmp_path):
    started = tmp_path / "engine-started"
    release = tmp_path / "release-engine"
    script = f"""\
        #!/bin/sh
        touch {shlex.quote(str(started))}
        while [ ! -f {shlex.quote(str(release))} ]; do sleep 0.02; done
        cat > exam.pdf <<'PDF'
        %PDF-1.4
        1 0 obj << /Type /Page >> endobj
        %%EOF
        PDF
    """
    data, queue, engines = _setup(tmp_path, engine_script=script)
    outcomes = []
    worker = threading.Thread(
        target=lambda: outcomes.append(run_once(queue, data, engine_paths=engines)))
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert started.exists()
        assert (queue / "running" / f"{JOB_ID}.zip").is_file()
        assert not (queue / "inbox" / f"{JOB_ID}.zip").exists()
        assert not (queue / "outbox" / f"{JOB_ID}.result.json").exists()
    finally:
        release.touch()
        worker.join(timeout=5)
    assert not worker.is_alive()
    assert outcomes == [JOB_ID]
    assert (queue / "outbox" / f"{JOB_ID}.result.json").is_file()
    assert not (queue / "running" / f"{JOB_ID}.zip").exists()


def test_worker_recovers_crash_stale_running_bundle_and_retries(tmp_path):
    script = _success_script(tmp_path / "engine-args.txt")
    data, queue, engines = _setup(tmp_path, engine_script=script)
    running = queue / "running"
    running.mkdir(exist_ok=True)
    os.replace(queue / "inbox" / f"{JOB_ID}.zip", running / f"{JOB_ID}.zip")

    run_once(queue, data, engine_paths=engines,
             pdfinfo_path=_fake_pdfinfo(tmp_path, 1))

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["status"] == "succeeded"
    assert not (running / f"{JOB_ID}.zip").exists()
    assert not (queue / "inbox" / f"{JOB_ID}.zip").exists()


def test_worker_does_not_recover_running_bundle_with_result_marker(tmp_path):
    marker = tmp_path / "engine-ran"
    script = f"""\
        #!/bin/sh
        touch {shlex.quote(str(marker))}
        exit 1
    """
    data, queue, _ = _setup(tmp_path, engine_script=script)
    running_bundle = queue / "running" / f"{JOB_ID}.zip"
    running_bundle.parent.mkdir(parents=True, exist_ok=True)
    running_bundle.write_bytes((queue / "inbox" / f"{JOB_ID}.zip").read_bytes())
    result_marker = queue / "outbox" / f"{JOB_ID}.result.json"
    result_marker.parent.mkdir(parents=True, exist_ok=True)
    result_marker.write_text('{"job_id":"already-complete"}')

    assert run_once(queue, data) is None

    assert not running_bundle.exists()
    assert not (queue / "inbox" / f"{JOB_ID}.zip").exists()
    assert result_marker.read_text() == '{"job_id":"already-complete"}'
    assert not marker.exists()


def test_running_recovery_never_overwrites_same_id_inbox_bundle(tmp_path):
    data, queue, _ = _setup(
        tmp_path, engine_script=_success_script(tmp_path / "engine-args.txt"))
    running_bundle = queue / "running" / f"{JOB_ID}.zip"
    running_bundle.parent.mkdir(parents=True, exist_ok=True)
    os.replace(queue / "inbox" / f"{JOB_ID}.zip", running_bundle)
    running_bytes = running_bundle.read_bytes()
    changed_files = {
        "exam.tex": b"\\documentclass{article}\\begin{document}New\\end{document}",
        "solutions.tex": b"\\documentclass{article}\\begin{document}Answers\\end{document}",
    }
    inbox_bundle = _write_bundle(queue, files=changed_files)
    inbox_bytes = inbox_bundle.read_bytes()

    assert run_once(queue, data) is None

    assert running_bundle.read_bytes() == running_bytes
    assert inbox_bundle.read_bytes() == inbox_bytes


def test_stale_running_cancel_marker_completes_as_cancelled(tmp_path):
    data, queue, engines = _setup(
        tmp_path, engine_script=_success_script(tmp_path / "engine-args.txt"))
    running_bundle = queue / "running" / f"{JOB_ID}.zip"
    running_bundle.parent.mkdir(parents=True, exist_ok=True)
    os.replace(queue / "inbox" / f"{JOB_ID}.zip", running_bundle)
    marker = queue / "cancel" / f"{JOB_ID}.cancel"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()

    run_once(queue, data, engine_paths=engines)

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["status"] == "cancelled"
    assert not running_bundle.exists()


def test_worker_applies_page_cap_and_never_publishes_excess_pages(tmp_path):
    script = """\
        #!/bin/sh
        cat > exam.pdf <<'PDF'
        %PDF-1.7
        1 0 obj << /Type /ObjStm /N 2 /First 20 >> stream
        [compressed page-tree and page objects]
        endstream endobj
        %%EOF
        PDF
    """
    data, queue, engines = _setup(tmp_path, engine_script=script)

    run_once(queue, data, engine_paths=engines,
             pdfinfo_path=_fake_pdfinfo(tmp_path, 2), limits={"page_limit": 1})

    result = json.loads((queue / "outbox" / f"{JOB_ID}.result.json").read_text())
    assert result["error_code"] == "PAGE_LIMIT"
    assert not (queue / "outbox" / f"{JOB_ID}.pdf").exists()


def test_worker_claim_is_visible_until_result_is_written(tmp_path):
    data, queue, _ = _setup(tmp_path)
    bundle = queue / "inbox" / f"{JOB_ID}.zip"
    assert bundle.exists()
    # A pre-cancelled job lets us inspect the completed protocol state without
    # relying on a live TeX installation.
    cancel = queue / "cancel"
    cancel.mkdir()
    (cancel / f"{JOB_ID}.cancel").touch()
    run_once(queue, data)
    assert not (queue / "running" / f"{JOB_ID}.zip").exists()
    assert (queue / "outbox" / f"{JOB_ID}.result.json").exists()


def test_worker_idle_queue_returns_none(tmp_path):
    queue = tmp_path / "latex_compile_queue"
    data = tmp_path / "data"

    assert run_once(queue, data) is None


def test_worker_drops_compile_identity_through_hook(tmp_path, monkeypatch):
    marker = tmp_path / "compile-identities.txt"
    sandbox_marker = tmp_path / "sandbox-paths.txt"
    monkeypatch.setenv("LATEX_COMPILE_UID", "2101")
    monkeypatch.setenv("LATEX_COMPILE_GID", "2102")

    def record_identity(uid, gid):
        with marker.open("a", encoding="ascii") as output:
            output.write(f"{uid}:{gid}\n")

    monkeypatch.setattr(worker_runtime, "_drop_compile_identity", record_identity)

    def record_sandbox(work, layer):
        layer_path = str(layer) if layer is not None else "<none>"
        with sandbox_marker.open("a", encoding="utf-8") as output:
            output.write(f"{work}|{layer_path}\n")

    monkeypatch.setattr(
        worker_runtime, "_install_filesystem_sandbox", record_sandbox)
    data, queue, engines = _setup(
        tmp_path, engine_script=_success_script(tmp_path / "engine-args.txt"))

    run_once(queue, data, engine_paths=engines,
             pdfinfo_path=_fake_pdfinfo(tmp_path, 1))

    assert marker.read_text().splitlines() == ["2101:2102", "2101:2102"]
    sandbox_calls = [line.split("|", 1) for line in sandbox_marker.read_text().splitlines()]
    assert len(sandbox_calls) == 2
    assert sandbox_calls[0][0] == sandbox_calls[1][0]
    assert sandbox_calls[0][1] == str(
        data / "latex_package_cache" / "2026" / "layer_abc123")
    assert sandbox_calls[1][1] == "<none>"


def test_identity_drop_uses_empty_groups_res_ids_cap_clear_and_no_new_privs(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_runtime.sys, "platform", "linux")
    monkeypatch.setattr(worker_runtime.os, "setgroups", lambda groups: calls.append(("groups", groups)))
    monkeypatch.setattr(worker_runtime.os, "setresgid",
                        lambda *ids: calls.append(("gid", ids)), raising=False)
    monkeypatch.setattr(worker_runtime.os, "setresuid",
                        lambda *ids: calls.append(("uid", ids)), raising=False)
    monkeypatch.setattr(worker_runtime.os, "getresgid",
                        lambda: (1001, 1001, 1001), raising=False)
    monkeypatch.setattr(worker_runtime.os, "getresuid",
                        lambda: (1001, 1001, 1001), raising=False)
    monkeypatch.setattr(worker_runtime, "_clear_linux_capabilities",
                        lambda: calls.append(("capabilities", "cleared")))
    monkeypatch.setattr(worker_runtime, "_set_no_new_privs",
                        lambda: calls.append(("no_new_privs", True)))

    _REAL_DROP_COMPILE_IDENTITY(1001, 1001)

    assert calls == [
        ("groups", []),
        ("gid", (1001, 1001, 1001)),
        ("uid", (1001, 1001, 1001)),
        ("capabilities", "cleared"),
        ("no_new_privs", True),
    ]


def test_compile_workspace_permissions_are_group_private(tmp_path):
    work = tmp_path / "work"
    local = work / "local"
    local.mkdir(parents=True)
    source = local / "course.sty"
    source.write_text("% style")

    worker_runtime._prepare_compile_workspace(work, 1001)

    assert stat.S_IMODE(work.stat().st_mode) == 0o770
    assert stat.S_IMODE(local.stat().st_mode) == 0o770
    assert stat.S_IMODE(source.stat().st_mode) == 0o660


def test_compose_worker_is_networkless_and_grants_only_identity_caps():
    repo_root = Path(__file__).resolve().parents[1]
    policy_doc = (repo_root / "deploy/latex-worker-host-security.md").read_text(
        encoding="utf-8")
    assert "landlock_create_ruleset` (syscall 444)" in policy_doc
    assert "landlock_restrict_self` (446)" in policy_doc
    assert "capset` to clear the child effective" in policy_doc
    assert "CAP_DAC_OVERRIDE" in policy_doc
    for compose_name, queue_volume in (
            ("docker-compose.yml", "./data/latex_compile_queue:/data/latex_compile_queue:rw"),
            ("docker-compose.branch.yml",
             "./data-branch/latex_compile_queue:/data/latex_compile_queue:rw")):
        content = (repo_root / compose_name).read_text(encoding="utf-8")
        service = content.split("  latex-worker:", 1)[1]
        active_service = "\n".join(line.split("#", 1)[0] for line in service.splitlines())
        assert "network_mode: none" in service
        assert 'user: "1000:1000"' in service
        assert 'group_add: ["${LATEX_COMPILE_GID:-1001}"]' in service
        assert "cap_drop: [ALL]" in service
        assert "cap_add: [SETUID, SETGID]" in service
        assert "no-new-privileges:true" in service
        assert "deploy/latex-worker-host-security.md" in service
        assert "seccomp=unconfined" not in active_service
        assert "DAC_OVERRIDE" not in service
        assert "LATEX_COMPILE_UID: ${LATEX_COMPILE_UID:-1001}" in service
        assert "LATEX_COMPILE_GID: ${LATEX_COMPILE_GID:-1001}" in service
        assert queue_volume in service
        assert "/data/latex_package_cache:ro" in service
