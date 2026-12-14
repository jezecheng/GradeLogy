"""Build a student TeX package layer from an offline SHA256 archive cache."""

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utilities.student_latex_packages import build_package_layer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path, help="resolved package lock JSON")
    parser.add_argument("--index", required=True, type=Path, help="versioned package index JSON")
    parser.add_argument("--cache-root", required=True, type=Path,
                        help="DATA_DIR or its latex_package_cache directory")
    args = parser.parse_args(argv)
    try:
        lock = json.loads(args.lock.read_text(encoding="utf-8"))
        index = json.loads(args.index.read_text(encoding="utf-8"))
        layer_path = build_package_layer(lock, index, args.cache_root)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.error(str(exc))
    print(layer_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
