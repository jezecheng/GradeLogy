#!/usr/bin/env python3
"""Print a read-only English-tag migration preview from a sanitized SQLite copy."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as cfg  # noqa: E402
from utilities.english_tag_catalog import (  # noqa: E402
    CSV_FIELDS, build_migration_preview, load_catalog, occurrence_csv_row)


def isolated_database_path(raw_path, *, configured_db=None, data_dir=None):
    path = Path(raw_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("输入必须是一个现存的 SQLite 文件")
    configured_db = Path(configured_db or cfg.DB_PATH).expanduser().resolve()
    configured_data = Path(data_dir or cfg.DATA_DIR).expanduser().resolve()
    if path == configured_db or path == configured_data or configured_data in path.parents:
        raise ValueError("拒绝读取应用当前数据目录；请提供脱敏隔离的 SQLite 副本")
    return path


def _write_exclusive(path, content):
    target = Path(path).expanduser()
    with target.open("x", encoding="utf-8", newline="") as stream:
        stream.write(content)


def _csv_text(report):
    from io import StringIO
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(occurrence_csv_row(row) for row in report["occurrences"])
    return output.getvalue()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sanitized-copy", required=True,
                        help="经批准的脱敏、隔离 SQLite 副本；不会读取当前应用数据库")
    parser.add_argument("--confirm-isolated-copy", action="store_true",
                        help="确认输入是脱敏隔离副本，不包含学生记录")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json-out", help="新建 JSON 报告文件；拒绝覆盖现有文件")
    output.add_argument("--csv-out", help="新建逐条映射预览 CSV；拒绝覆盖现有文件")
    args = parser.parse_args(argv)
    if not args.confirm_isolated_copy:
        parser.error("必须显式确认 --confirm-isolated-copy；工具不检查未经批准的数据源")
    try:
        path = isolated_database_path(args.sanitized_copy)
        uri = path.as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            report = build_migration_preview(db, load_catalog())
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))

    try:
        if args.csv_out:
            _write_exclusive(args.csv_out, _csv_text(report))
            print(f"已生成只读映射预览 CSV：{args.csv_out}（{report['total_assignments']} 条原始赋值；未写入数据库）")
        elif args.json_out:
            _write_exclusive(args.json_out, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(f"已生成只读映射预览 JSON：{args.json_out}（{report['total_assignments']} 条原始赋值；未写入数据库）")
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    except (FileExistsError, OSError) as exc:
        parser.error(f"不能创建报告文件（不会覆盖已有文件）：{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
