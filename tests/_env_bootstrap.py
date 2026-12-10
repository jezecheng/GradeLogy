# -*- coding: utf-8 -*-
"""测试环境引导：在导入 app/config 之前把数据目录指向临时目录。

单独运行某个测试文件时，模块导入顺序不受 unittest discover 控制；
这个模块保证 config 第一次被导入前 DATA_DIR 已就绪；不继承真实数据路径或 AI 密钥。
"""
import atexit
import os
import shutil
import sys
import tempfile

if __package__:
    from ._offline_guard import install
else:
    from _offline_guard import install

# Install before importing the app, not only while a pytest fixture is active.
# This also protects unittest and Python child processes that use this bootstrap.
install()

if not ({"config", "db", "app"} & set(sys.modules)):
    _ROOT = tempfile.mkdtemp(prefix="gradelogy-tests-")
    for _key in ("DB_PATH", "STORAGE_DIR", "LOG_DIR", "BACKUP_DIR", "EXPORT_DIR",
                 "ARCHIVE_DIR", "AI_DEBUG_DIR", "SECRET_KEY_FILE"):
        os.environ.pop(_key, None)
    os.environ.update(DATA_DIR=_ROOT, AUTO_BACKUP="0", AUTO_MODEL_SYNC="0",
                      AUTO_GRADE="0", SECRET_KEY="test-secret",
                      AI_API_URL="", AI_API_KEY="", AI_MODEL="")
    atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)
