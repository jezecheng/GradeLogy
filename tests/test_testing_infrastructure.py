"""Fresh-process isolation must override inherited data paths and credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys
import socket
from unittest import mock

import pytest
from werkzeug.exceptions import RequestEntityTooLarge

import app as a


def test_bootstrap_does_not_inherit_real_data_paths_or_ai_credentials(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    inherited = tmp_path / "must-not-be-created"
    for key in ("DATA_DIR", "DB_PATH", "STORAGE_DIR", "LOG_DIR", "BACKUP_DIR", "EXPORT_DIR",
                "ARCHIVE_DIR", "AI_DEBUG_DIR", "SECRET_KEY_FILE"):
        env[key] = str(inherited / key)
    env.update(AI_API_URL="https://invalid.example", AI_API_KEY="must-not-be-used",
               AI_MODEL="real-model", AUTO_GRADE="1", AUTO_MODEL_SYNC="1", AUTO_BACKUP="1")
    code = """
import json, sys
sys.path.insert(0, 'tests')
import _env_bootstrap
import config
print(json.dumps({key: getattr(config, key) for key in (
    'DATA_DIR', 'DB_PATH', 'STORAGE_DIR', 'ARCHIVE_DIR', 'AI_DEBUG_DIR',
    'AUTO_GRADE', 'AUTO_MODEL_SYNC', 'AUTO_BACKUP', 'AI_API_URL', 'AI_API_KEY', 'AI_MODEL')}))
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert not inherited.exists()
    for key in ("DB_PATH", "STORAGE_DIR", "ARCHIVE_DIR", "AI_DEBUG_DIR"):
        assert Path(config[key]).is_relative_to(config["DATA_DIR"])
    assert all(config[key] is False for key in ("AUTO_GRADE", "AUTO_MODEL_SYNC", "AUTO_BACKUP"))
    assert all(config[key] == "" for key in ("AI_API_URL", "AI_API_KEY", "AI_MODEL"))


def test_offline_guard_rejects_unmocked_socket_connections():
    with socket.socket() as connection:
        with pytest.raises(AssertionError, match="Offline tests cannot open sockets"):
            connection.connect(("127.0.0.1", 1))


@pytest.mark.parametrize("name", ["getaddrinfo", "gethostbyname", "gethostbyname_ex"])
def test_offline_guard_blocks_dns_without_contacting_a_resolver(name):
    with pytest.raises(AssertionError, match="resolve DNS"):
        if name == "getaddrinfo":
            socket.getaddrinfo("offline.example", 443)
        else:
            getattr(socket, name)("offline.example")


def test_offline_guard_blocks_http_before_dns():
    import urllib.request

    with mock.patch.object(socket, "getaddrinfo") as dns:
        with pytest.raises(AssertionError, match="Offline tests cannot open sockets"):
            urllib.request.urlopen("https://offline.example/v1/chat/completions", timeout=1)
    dns.assert_not_called()


def test_bootstrap_blocks_network_before_pytest_fixtures_and_in_worker_threads():
    root = Path(__file__).resolve().parents[1]
    code = """
import sys
sys.path.insert(0, 'tests')
import _env_bootstrap
import socket
from concurrent.futures import ThreadPoolExecutor

def verify_blocked():
    for attempt in (lambda: socket.getaddrinfo('offline.example', 443),
                    lambda: socket.create_connection(('offline.example', 443), timeout=1)):
        try:
            attempt()
        except AssertionError as exc:
            assert 'Offline tests' in str(exc)
        else:
            raise AssertionError('Network guard was not installed')

verify_blocked()
with ThreadPoolExecutor(max_workers=1) as pool:
    pool.submit(verify_blocked).result(timeout=2)
print('network blocked before fixtures and in worker threads')
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=root,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "network blocked before fixtures and in worker threads" in result.stdout


@pytest.mark.parametrize("endpoint,values,limit", [
    ("exam_upload", {"eid": 50}, 2),
    ("knowledge_graph_import", {}, 3),
    ("knowledge_graph_upload", {"gid": 100}, 4),
    ("system_bank_import", {}, 5),
])
def test_endpoint_limits_do_not_enlarge_factory_configuration(tmp_path, endpoint, values, limit):
    application = a.create_app({
        "DATA_DIR": str(tmp_path), "ARCHIVE_DIR": str(tmp_path / "archives"), "SECRET_KEY": "limits-test",
        "MAX_UPLOAD_MB": 2, "MAX_RESTORE_MB": 3, "KG_MAX_UPLOAD_MB": 4, "SYSTEM_BANK_MAX_UPLOAD_MB": 5,
    })
    assert application.config["MAX_CONTENT_LENGTH"] == 4 * 1024 * 1024
    with application.test_request_context():
        path = a.url_for(endpoint, **values)
    with application.test_request_context(path, method="POST"):
        a.limit_body_size()
        assert a.request.max_content_length == limit * 1024 * 1024


def test_stream_without_content_length_is_still_limited(isolated_app):
    isolated_app.config["GRADELOGY_SETTINGS"]["MAX_UPLOAD_MB"] = 1
    with isolated_app.test_request_context("/exam/50/upload", method="POST", data=b"x" * (1024 * 1024 + 1),
                                            environ_overrides={"HTTP_TRANSFER_ENCODING": "chunked", "wsgi.input_terminated": True}):
        assert a.request.content_length is None
        a.limit_body_size()
        try:
            data = a.request.get_data()
        except RequestEntityTooLarge:
            return
        # Werkzeug may return the bounded prefix, raising only on the next read.
        assert len(data) == 1024 * 1024
        with pytest.raises(RequestEntityTooLarge):
            a.request.stream.read(1)
