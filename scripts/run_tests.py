"""Run the offline pytest suite without inheriting teaching data or AI credentials."""
import argparse
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile


PATH_SETTINGS = (
    "DB_PATH", "STORAGE_DIR", "LOG_DIR", "BACKUP_DIR", "EXPORT_DIR",
    "ARCHIVE_DIR", "AI_DEBUG_DIR", "SECRET_KEY_FILE",
)


def _positive_seconds(value):
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a positive number of seconds") from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("expected a finite, positive number of seconds")
    return seconds


def _options(argv):
    # Leave all other arguments (including pytest --help) to pytest.
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--debug-hang", action="store_true")
    parser.add_argument("--hang-dump-after", type=_positive_seconds, default=10.0)
    parser.add_argument("--hang-timeout", type=_positive_seconds, default=120.0)
    options, pytest_args = parser.parse_known_args(argv)
    if options.debug_hang and options.hang_dump_after >= options.hang_timeout:
        parser.error("--hang-dump-after must be shorter than --hang-timeout")
    return options, pytest_args


def _stop_process_group(process):
    """Stop our pytest process tree before its temporary data is removed."""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    else:
        process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
        process.wait()
    else:
        # The pytest leader may exit on TERM while a descendant ignores it.
        # Only our new session/process group is targeted, never a shared group.
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _run_debug(command, root, env, timeout):
    process = subprocess.Popen(
        command, cwd=root, env=env, start_new_session=(os.name == "posix"),
    )
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"\n[hang-debug] Run exceeded {timeout:g}s; stopping pytest. "
              "See the last test and thread traceback above.", file=sys.stderr, flush=True)
        _stop_process_group(process)
        return 124
    except KeyboardInterrupt:
        _stop_process_group(process)
        return 130


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    options, args = _options(sys.argv[1:] if argv is None else argv)
    with tempfile.TemporaryDirectory(prefix="gradelogy-test-run-") as scratch:
        env = os.environ.copy()
        for key in PATH_SETTINGS:
            env.pop(key, None)
        env.update(DATA_DIR=scratch, TMPDIR=scratch, SECRET_KEY="test-run-secret",
                   AUTO_BACKUP="0", AUTO_MODEL_SYNC="0", AUTO_GRADE="0",
                   AI_API_URL="", AI_API_KEY="", AI_MODEL="",
                   TEMPORARY_GLOBAL_TEACHER_ACCESS="1")
        # Install the test-only guard even for explicitly selected/generated
        # files outside tests/, before their imports or fixtures can run.
        command = [sys.executable, "-m", "pytest", "-p", "scripts.offline_guard"]
        if options.debug_hang:
            env["PYTHONUNBUFFERED"] = "1"
            # Capture normal logs so a busy exception loop cannot flood the
            # terminal. Pytest's faulthandler writes to the original stderr FD.
            command += ["-vv", "--capture=fd", "-o",
                        f"faulthandler_timeout={options.hang_dump_after:g}"]
            command += args
            print(f"[hang-debug] All-thread stack dump after {options.hang_dump_after:g}s "
                  f"per test; whole-run deadline {options.hang_timeout:g}s. "
                  "Temporary data and offline guards remain enabled.", flush=True)
            return _run_debug(command, root, env, options.hang_timeout)
        return subprocess.run(command + args, cwd=root, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
