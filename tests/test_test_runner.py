"""The hang debugger adds diagnostics without changing test/data isolation."""
import os
from pathlib import Path
import signal
import subprocess
from unittest import mock

import pytest

from scripts import run_tests


def test_normal_runner_keeps_pytest_arguments_and_isolation(monkeypatch):
    monkeypatch.setenv("AI_API_KEY", "synthetic-inherited-key")
    monkeypatch.setenv("DB_PATH", "/not-a-test-database")
    with mock.patch.object(run_tests.subprocess, "run") as run:
        run.return_value.returncode = 5
        assert run_tests.main(["--collect-only", "-q"]) == 5
    command = run.call_args.args[0]
    assert command[-2:] == ["--collect-only", "-q"]
    assert "scripts.offline_guard" in command
    assert "tests._offline_guard" not in command
    env = run.call_args.kwargs["env"]
    assert env["AI_API_KEY"] == "" and "DB_PATH" not in env
    assert env["AUTO_GRADE"] == "0"
    assert not Path(env["DATA_DIR"]).exists()


def test_debug_runner_enables_native_stack_dumps_and_deadline():
    with mock.patch.object(run_tests.subprocess, "Popen") as popen:
        popen.return_value.wait.return_value = 0
        assert run_tests.main(["--debug-hang", "--hang-dump-after", "2",
                               "--hang-timeout", "8", "tests/test_documentation.py"]) == 0
    command = popen.call_args.args[0]
    assert "faulthandler_timeout=2" in command
    assert "-vv" in command and "--capture=fd" in command
    assert command[-1] == "tests/test_documentation.py"
    assert popen.call_args.kwargs["start_new_session"] == (os.name == "posix")
    assert popen.call_args.kwargs["env"]["AI_API_KEY"] == ""
    popen.return_value.wait.assert_called_once_with(timeout=8)


def test_timeout_stops_only_its_process_group_and_returns_124():
    process = mock.Mock(pid=7654321)
    process.wait.side_effect = [subprocess.TimeoutExpired("pytest", 2),
                                subprocess.TimeoutExpired("pytest", 3), -9]
    with mock.patch.object(run_tests.subprocess, "Popen", return_value=process), \
            mock.patch.object(run_tests.os, "killpg", create=True) as killpg:
        assert run_tests._run_debug(["pytest"], Path.cwd(), {}, 2) == 124
    if os.name == "posix":
        assert killpg.call_args_list == [mock.call(process.pid, signal.SIGTERM),
                                         mock.call(process.pid, signal.SIGKILL)]
    else:
        process.terminate.assert_called_once()
        process.kill.assert_called_once()


def test_keyboard_interrupt_stops_debug_run():
    process = mock.Mock(pid=7654321)
    process.wait.side_effect = [KeyboardInterrupt, -15]
    with mock.patch.object(run_tests.subprocess, "Popen", return_value=process), \
            mock.patch.object(run_tests.os, "killpg", create=True):
        assert run_tests._run_debug(["pytest"], Path.cwd(), {}, 2) == 130


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_timeout_also_stops_descendants_when_pytest_leader_exits_on_term():
    process = mock.Mock(pid=7654321)
    process.wait.side_effect = [subprocess.TimeoutExpired("pytest", 2), -15]
    with mock.patch.object(run_tests.subprocess, "Popen", return_value=process), \
            mock.patch.object(run_tests.os, "killpg") as killpg:
        assert run_tests._run_debug(["pytest"], Path.cwd(), {}, 2) == 124
    assert killpg.call_args_list == [mock.call(process.pid, signal.SIGTERM),
                                     mock.call(process.pid, signal.SIGKILL)]


@pytest.mark.parametrize("seconds", ["0", "-1", "nan", "inf", "bad"])
def test_invalid_deadlines_are_rejected(seconds):
    with pytest.raises(SystemExit):
        run_tests._options(["--debug-hang", "--hang-timeout", seconds])


def test_stack_dump_must_precede_deadline():
    with pytest.raises(SystemExit):
        run_tests._options(["--debug-hang", "--hang-dump-after", "20", "--hang-timeout", "10"])


def test_real_debug_run_dumps_stack_and_exits_without_harness_timeout(tmp_path):
    hanging_test = tmp_path / "test_synthetic_hang.py"
    hanging_test.write_text(
        "import threading\n\ndef test_synthetic_hang():\n    threading.Event().wait()\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [run_tests.sys.executable, str(Path(run_tests.__file__).resolve()),
         "--debug-hang", "--hang-dump-after", "0.2", "--hang-timeout", "4",
         str(hanging_test)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 124
    assert "test_synthetic_hang" in result.stdout
    assert "Timeout (" in result.stderr
    assert "threading.py" in result.stderr
    assert "stopping pytest" in result.stderr


def test_runner_guards_generated_tests_outside_suite_conftest(tmp_path):
    standalone_test = tmp_path / "test_offline_generated.py"
    standalone_test.write_text(
        "import os, socket, sys, urllib.request, pytest\n\n"
        "def test_offline():\n"
        "    assert 'tests' not in sys.modules\n"
        "    assert os.environ.get('AI_API_KEY') == ''\n"
        "    with pytest.raises(AssertionError, match='Offline tests'):\n"
        "        socket.getaddrinfo('offline.example', 443)\n"
        "    with pytest.raises(AssertionError, match='Offline tests'):\n"
        "        urllib.request.urlopen('https://offline.example/v1/chat/completions', timeout=1)\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [run_tests.sys.executable, str(Path(run_tests.__file__).resolve()), str(standalone_test), "-q"],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
