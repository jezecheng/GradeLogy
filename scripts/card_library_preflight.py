#!/usr/bin/env python3
"""Print a read-only reconciliation report for a sanitized SQLite copy only."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as cfg  # noqa: E402
from utilities.card_library_reconciliation import build_reconciliation_report  # noqa: E402


def _isolated_path(raw_path):
    path = Path(raw_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("输入必须是一个现存的 SQLite 文件")
    configured_db = Path(cfg.DB_PATH).expanduser().resolve()
    configured_data = Path(cfg.DATA_DIR).expanduser().resolve()
    if path == configured_db or configured_data == path or configured_data in path.parents:
        raise ValueError("拒绝检查应用当前数据目录；请先准备目录外的脱敏隔离副本")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sanitized-copy", required=True,
                        help="经批准的脱敏、隔离 SQLite 副本路径；不会检查生产库")
    parser.add_argument("--confirm-isolated-copy", action="store_true",
                        help="确认此文件确为脱敏隔离副本，而非生产或当前应用数据库")
    args = parser.parse_args(argv)
    if not args.confirm_isolated_copy:
        parser.error("必须显式确认 --confirm-isolated-copy；本工具不接受未经批准的数据源")
    try:
        path = _isolated_path(args.sanitized_copy)
        uri = path.as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            report = build_reconciliation_report(db)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["readiness"] in (
        "preflight_ready", "post_cutover_consistent") else 2


if __name__ == "__main__":
    raise SystemExit(main())
