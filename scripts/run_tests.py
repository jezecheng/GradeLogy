"""Run the offline pytest suite without inheriting teaching data or AI credentials."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PATH_SETTINGS = (
    "DB_PATH", "STORAGE_DIR", "LOG_DIR", "BACKUP_DIR", "EXPORT_DIR",
    "ARCHIVE_DIR", "AI_DEBUG_DIR", "SECRET_KEY_FILE",
)


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    args = sys.argv[1:] if argv is None else argv
    with tempfile.TemporaryDirectory(prefix="gradelogy-test-run-") as scratch:
        env = os.environ.copy()
        for key in PATH_SETTINGS:
            env.pop(key, None)
        env.update(DATA_DIR=scratch, TMPDIR=scratch, SECRET_KEY="test-run-secret",
                   AUTO_BACKUP="0", AUTO_MODEL_SYNC="0", AUTO_GRADE="0",
                   AI_API_URL="", AI_API_KEY="", AI_MODEL="",
                   TEMPORARY_GLOBAL_TEACHER_ACCESS="1")
        return subprocess.run(
            [sys.executable, "-m", "pytest", *args], cwd=root, env=env,
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
