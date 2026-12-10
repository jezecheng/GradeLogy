# 配置参考

配置以 `config.py`、`grading_service.py` 和 `utilities/ai_task_queue.py` 为准。Python 运行只读取**进程环境变量**，不会自动加载项目 `.env`；Docker Compose 用 `.env` 插值，并只把 Compose `environment:` 列出的变量传入容器。

## 数据与监听

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DATA_DIR` | 项目目录 | 持久化根目录；Docker `/data`，`run-local.sh` 默认 `data/local/` |
| `DB_PATH` | `$DATA_DIR/data.sqlite` | 主库；不得让多个部署共享同一库 |
| `STORAGE_DIR` | `$DATA_DIR/uploads` | 原件、考试配图和订正图 |
| `LOG_DIR` | `$DATA_DIR/logs` | 聚合/分类轮转日志 |
| `AI_DEBUG_DIR` | `$DATA_DIR/ai_debug` | 模型请求/响应安全副本；`exam_packages/` 保存导入试卷包的私有载荷，不进整站附件备份 |
| `BACKUP_DIR` | `$DATA_DIR/backups` | 自动/手动 ZIP；恢复前快照当前固定放在 `$DATA_DIR/backups` |
| `EXPORT_DIR` | `$DATA_DIR/exports` | 教师课程导出包，保留约 24 小时 |
| `ARCHIVE_DIR` | `$DATA_DIR/archives` | 图谱源资料归档根目录，实际文件在 `kg/` 下 |
| `HOST` / `PORT` | `0.0.0.0` / `5000` | `python app.py` 的监听参数；本地脚本默认 `127.0.0.1` |
| `APP_VERSION` | 根目录 `VERSION` | 页面和健康检查版本 |
| `GIT_COMMIT` / `GIT_BRANCH` / `GIT_COMMIT_DATE` | 空 | Docker 构建信息；本地 Git 工作副本可直接读版本库 |

Docker 的绑定端口由 Dockerfile/Gunicorn 和 Compose `ports:` 决定，不是只改 `.env` 的 `PORT` 就会改变。主环境映射 `5000:5000`；功能分支映射 `7000:5000`。

## 上传与图谱

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MAX_UPLOAD_MB` | 20 | 常规附件限制；讲次一次最多 20 个文件 |
| `SYSTEM_BANK_MAX_UPLOAD_MB` | 100 | 系统题库 ZIP 与导入请求上限（MB） |
| `SYSTEM_BANK_MAX_EXTRACT_MB` | 500 | 系统题库单卷/整批 ZIP 展开总量上限（MB）；集合累计外层及内层所有成员 |
| `SYSTEM_BANK_MAX_BATCH_PAPERS` | 20 | 系统题库集合 ZIP 最大卷数；全批另共用 4,096 成员、1,000 母题、5,000 节点预算 |
| `KG_MAX_UPLOAD_MB` | 500 | 单份图谱资料上限 |
| `MAX_RESTORE_MB` | 2048 | 整站备份解压总量上限；不能当作所有导入格式都已实现的校验 |
| `KG_DEDUP_CONCURRENCY` | 3 | 去重候选组并行度，限制为 1–8 |

学生订正图片另有固定 5 MB 限制，支持 PNG/JPEG/WebP，不接受 PDF。考试答卷和小分表接口已退役。工作台考试 ZIP 1.1 使用独立限额：HTTP 请求上限 `min(MAX_RESTORE_MB, 512)` MB，ZIP 512 MB、解压总量 512 MB、单文件 128 MB、每份 JSON 16 MB、最多 25,000 个成员。导入不调用 AI；原始请求/响应默认不导出，元数据及来源履历始终保留，见[包格式](exam-package.md)。课程内不提供 ZIP 导入。

请求上限在 CSRF/表单解析前按入口绑定到 `GradeLogyRequest`，不把题库/考试大包额度扩到普通请求。无 Content-Length 的流也受读入上限约束；已知长度超限直接 413，截断/损坏的表格或包仍须通过结构校验才能写库。

## 权限、密钥与会话

| 变量 | 默认值 | 说明 |
|---|---|---|
| `TEMPORARY_GLOBAL_TEACHER_ACCESS` | 1 | 当前策略为教师全局，保留 `1`；学生始终按本人/选课范围隔离，未来改教师课程隔离才设 `0` |
| `SECRET_KEY` | 空 | 优先用环境密钥，否则读取/生成持久密钥文件 |
| `SECRET_KEY_FILE` | `$DATA_DIR/.secret_key` | 应保存到持久可写目录 |
| `COOKIE_SECURE` | 0 | HTTPS 设 `1`；本地 HTTP 设 `1` 会使登录失效 |
| `SESSION_IDLE_TIMEOUT_SECONDS` | 2700 | 连续空闲 45 分钟后退出，必须 >0 |
| `SESSION_IDLE_WARNING_SECONDS` | 2400 | 40 分钟提醒，必须小于超时值 |
| `LEGACY_TIMEZONE` | `TZ` 或 `Asia/Shanghai` | 解释旧的无时区时间；新界面/日志固定北京时间 |
| `LOG_LEVEL` | INFO | 日志级别；单文件 5 MB，轮转保留 5 份 |

恢复撤销会话使用独立 `.session_epoch`，即使固定 `SECRET_KEY`，旧 Cookie 也失效。教师全局不等于学生全局，学生/匿名保护由各接口独立校验；HTML/MD 与逐题归属修复见[审计记录](documentation-audit-2026-12-05.md)。

## AI 与后台任务

| 变量 | 默认值 | 说明 |
|---|---|---|
| `AI_API_URL` / `AI_API_KEY` / `AI_MODEL` | 空 | 设置环境 Key 后必须三项完整，整套优先于网页配置 |
| `EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE` | 90 | 考试自动附图门槛，限制为 1–100 |
| `EXAM_ANALYSIS_AUTO_CONFIDENCE` | 90 | 考试题目分析/建议自动应用门槛，限制为 1–100 |
| `EXAM_ANALYSIS_PARALLEL` | 4 | 不同母题分析并行度，限制为 1–8 |
| `GRADING_CONCURRENCY` | 2 | 讲次批阅线程池，限制为 1–4；顶层执行受共享锁限制 |
| `AI_TASK_CONCURRENCY` | 2 | 通用 AI 线程池，限制为 1–4；不是顶层任务实际并行数 |
| `AUTO_GRADE` / `AUTO_GRADE_HOURS` | 1 / 6 | 定时作业扫描开关/小时；`0` 不关闭事件即时入队 |
| `AUTO_BACKUP` / `BACKUP_KEEP` | 1 / 7 | 每 30 分钟检查当日备份，保留最近 7 份 ZIP |
| `AUTO_MODEL_SYNC` / `MODEL_SYNC_HOURS` | 1 / 24 | 模型清单周期同步开关/小时 |

缺省/空环境 Key 时使用管理员「AI 配置」（`/admin/ai-settings`）保存的统一连接；旧教师 `settings` / `ai_api_keys` 保留但不再采用，不自动迁移某位教师的密钥。环境 Key 非空时，地址、Key、模型整套优先，缺项留空报错，不从数据库补齐。没有环境 Key 时，系统数据库连接优先，环境地址/模型只作缺项默认值。

输出上限、仅闲时调用、演示模式、自动批阅次数均由管理员统一维护。所有角色和命令行/MCP 使用同一连接，操作发起人与用量归属不变；教师不能读写配置或切换密钥。模型需支持对应任务的图片输入。模型周期同步只对一个启用管理员身份执行，不按教师重复请求。工作台整理任务可在重启后恢复；普通课程考试不再进入识别/分析队列。当前 CN-Math-Taxonomy 自动种子导入开关在代码中关闭。

## Docker 自定义变量如何生效

当前两份 Compose 直接传入的可配置变量为 `SECRET_KEY`、`COOKIE_SECURE`、`AI_API_URL`、`AI_API_KEY`、`AI_MODEL`、`LOG_LEVEL`、`TEMPORARY_GLOBAL_TEACHER_ACCESS`、`SYSTEM_BANK_MAX_UPLOAD_MB`、`SYSTEM_BANK_MAX_EXTRACT_MB`、`SYSTEM_BANK_MAX_BATCH_PAPERS`，另固定 `TZ` 和 `DATA_DIR`。

例如，仅把 `AUTO_GRADE=0` 写到 `.env` **不会传入当前容器**。需要在 Compose 的 `environment:` 添加，或在项目目录创建覆盖文件：

```yaml
# compose.override.yaml
services:
  gradelogy:
    environment:
      AUTO_GRADE: ${AUTO_GRADE:-1}
      AUTO_BACKUP: ${AUTO_BACKUP:-1}
      AUTO_MODEL_SYNC: ${AUTO_MODEL_SYNC:-1}
      KG_MAX_UPLOAD_MB: ${KG_MAX_UPLOAD_MB:-500}
      EXAM_ANALYSIS_PARALLEL: ${EXAM_ANALYSIS_PARALLEL:-4}
```

主部署的普通 `docker compose up -d --build` 会读取默认覆盖文件；功能分支使用显式文件列表，须同样显式指定覆盖文件：

```bash
docker compose -f docker-compose.branch.yml -f compose.override.yaml up -d --build
```

自动部署 workflow 的文件列表也须同步。不要把 `.env`、真实密钥、数据库或调试包提交到仓库。
