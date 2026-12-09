"""The operational preflight CLI is explicit, read-only and synthetic-only in tests."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import app as a
from tests.test_card_library_migration import _public_card, _public_deck


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "card_library_preflight.py"


def _env(tmp_path):
    data_dir = tmp_path / "app-data"
    data_dir.mkdir(parents=True)
    env = os.environ.copy()
    env.update(DATA_DIR=str(data_dir), DB_PATH=str(data_dir / "live.sqlite"),
               SECRET_KEY="preflight-cli-test")
    return env, data_dir


def test_preflight_cli_requires_confirmation_and_refuses_configured_app_database(tmp_path):
    env, data_dir = _env(tmp_path)
    app_db = data_dir / "live.sqlite"
    app_db.touch()
    no_ack = subprocess.run(
        [sys.executable, str(SCRIPT), "--sanitized-copy", str(app_db)],
        capture_output=True, text=True, env=env)
    assert no_ack.returncode == 2
    assert "confirm-isolated-copy" in no_ack.stderr

    refused = subprocess.run(
        [sys.executable, str(SCRIPT), "--sanitized-copy", str(app_db),
         "--confirm-isolated-copy"], capture_output=True, text=True, env=env)
    assert refused.returncode == 2
    assert "拒绝检查应用当前数据目录" in refused.stderr


def test_preflight_cli_reads_only_an_explicit_synthetic_copy(teaching_app, tmp_path):
    with teaching_app.app_context():
        db = a.get_db()
        deck = _public_deck(db, "CLI 合成审计卡组")
        _public_card(db, deck, "仅用于合成审计的题干", "不输出正文的答案")
        db.commit()
        source_path = teaching_app.config["DB_PATH"]

    isolated = tmp_path / "approved-sanitized-copy.sqlite"
    with sqlite3.connect(source_path) as source, sqlite3.connect(isolated) as destination:
        source.backup(destination)
    env, _ = _env(tmp_path / "runner")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--sanitized-copy", str(isolated),
         "--confirm-isolated-copy"], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["read_only"] is True and report["cutover_active"] is False
    assert report["source_counts"]["decks"] == 1
    assert "仅用于合成审计的题干" not in result.stdout
    assert "不输出正文的答案" not in result.stdout
