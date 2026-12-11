# 本地开发环境

建议使用 Python 3.12，项目虚拟环境位于 `.venv/`，不修改系统 Python。本轮本地验证使用 3.12.16；这不是所有新克隆都已经安装好的环境，也不是必须锁定的补丁版本。

启动脚本通过 `python app.py` 显式初始化数据库并启动已启用的后台服务；CN-Math-Taxonomy 自动种子导入当前关闭。正式部署入口为 `wsgi:app`；单纯导入 `app` 或调用 `create_app()` 不创建数据目录/密钥文件、不建库或启动任务，文件准备与密钥持久化在 `initialize_app()` 中完成。详见[代码结构](architecture.md)。

## 首次安装与代码更新

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip check
```

已有虚拟环境更新代码后，也要重新执行安装依赖命令；`pip check` 无法发现尚未安装的项目直接依赖。开发依赖包含 pytest，生产只需 `requirements.txt`。`.env` 不会被 Python 自动加载，需要显式导出环境变量，见[配置参考](configuration.md)。

## 启动

在项目目录中打开终端，运行：

```bash
sh run-local.sh
```

打开 <http://127.0.0.1:5000>。首次登录用户名为 `admin`，初始密码为 `admin123`；可继续使用，建议改成个人专用密码。终端按 `Control+C` 停止服务；修改代码后停止并重新启动。

如果 5000 端口被占用：

```bash
PORT=5001 sh run-local.sh
```

此时访问 <http://127.0.0.1:5001>。

## 本地数据与自动任务

启动脚本默认只监听本机，数据库、上传文件、备份与日志保存在 `data/local/`，可用 `DATA_DIR` 覆盖。`.venv/` 和 `data/` 已被 Git 忽略。`data/runtime/` 是部分工作副本自行保存的工具/缓存记录，不是脚本保证生成的环境。

本地启动脚本默认关闭定时自动备份、自动模型同步和定时自动批阅扫描。注意 `AUTO_GRADE=0` 只关闭周期扫描；学生提交、保存范围或标签生成成功时仍可能触发即时自动批阅（还须满足完整数据准备、标签、AI 配置及次数限制）。需要测试定时任务时可显式开启：

```bash
AUTO_BACKUP=1 AUTO_MODEL_SYNC=1 AUTO_GRADE=1 sh run-local.sh
```

AI 批阅需要在应用中配置自己的模型服务和 API Key；环境验证未调用真实 AI 服务。

仓库保留的 11 学科 CN-Math-Taxonomy 快照不会因启动或关闭/开启周期任务而自动导入；需要时应按[图谱说明](knowledge_graph.md#101-首次启动的内置种子)手动转换和导入。当前教师全局策略保持开关 `1`，学生始终本人/选课范围隔离。日常/测试数据不混用，模型质量与当前测试结果以[测试指南](testing.md)为准。

## 测试与依赖

完整隔离测试以 pytest 为准：

```bash
.venv/bin/python scripts/run_tests.py -q -ra
.venv/bin/python scripts/run_tests.py tests/test_documentation.py -q
```

检查依赖，或按项目需求安装依赖：

```bash
.venv/bin/python -m pip check --no-cache-dir
.venv/bin/python -m pip install --no-cache-dir -r requirements.txt
```

`unittest discover` 会漏掉 pytest 用例，不是全量验收。Node 脚本回归建议安装 Node LTS；真实浏览器、Docker 和 VLM 另行验收。已知失败与发布检查见[测试指南](testing.md)。

需要记录当前安装版本时，可自行保存本地快照：

```bash
mkdir -p data/runtime
.venv/bin/python -m pip freeze > data/runtime/requirements-installed.txt
```

快照不应提交敏感路径，也不代替仓库的运行/开发依赖清单。当前验证状态见[测试指南](testing.md)；[文档与测试审计](documentation-audit-2026-12-05.md)和历史维护记录只代表其日期基线。
