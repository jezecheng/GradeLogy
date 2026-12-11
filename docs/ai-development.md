# 开发与维护指南

GradeLogy 使用 Flask、SQLite 和 Jinja2。按业务逐步拆分职责，保持现有教学流程，每一步同时更新文档与测试。当前结构见[架构说明](architecture.md)，考试分析和标签同步见[专项说明](exam-analysis.md)；[日期化审计](documentation-audit-2026-12-05.md)与[历史维护记录](maintenance-progress.md)只用于追溯。

## 开发环境

建议使用 Python 3.12；macOS/Linux 可直接运行，Windows 可参考 [Docker 本机部署](deploy-standalone.md)。当前工作副本的配置和启动方法见 [本地开发环境](local-development.md)。新环境执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
sh run-local.sh
```

访问 <http://127.0.0.1:5000>，健康检查为 `/healthz`。pytest 包含 unittest 和 pytest 用例，测试入口自动使用临时数据和空 AI 配置：

```bash
.venv/bin/python scripts/run_tests.py -q -ra
.venv/bin/python scripts/run_tests.py -m audit_regression -q
.venv/bin/python -m pip check
git diff --check
```

## 应用创建与启动

| 入口 | 职责 |
| --- | --- |
| `create_app(config_overrides)` | 创建独立应用并绑定路由、签名器和队列；不创建数据目录/密钥文件，不建库、迁移或启动后台任务 |
| `initialize_app(application, start_workers=False)` | 初始化和迁移数据库；不恢复中断任务，不启动后台任务 |
| `initialize_app(application)` | 初始化数据库、恢复中断任务状态，并启动已启用的后台服务 |
| `python app.py` | 显式初始化后启动本地服务 |
| `wsgi:app` | 正式运行入口；Docker 已使用此入口 |

两种 `initialize_app` 都会经过图谱种子钩子，但当前 `_AUTO_SEED_ENABLED=False`，不会导入 CN-Math-Taxonomy 快照；`start_workers=False` 也不改变该开关。`initialize_app` 显式准备目录/日志并持久化密钥；单纯导入 `app` 或调用 `create_app` 不做这些文件写入。环境 `DATA_DIR` 推导持久化路径；工厂覆盖 `DATA_DIR` 的测试还须显式覆盖 `ARCHIVE_DIR`。配置及 Docker `.env` 传入范围见[配置参考](configuration.md)。

生产仍使用单进程、多线程。各队列属于应用实例，顶层 AI 执行锁及部分后台启动锁属于进程；任务内部可以并行请求。多进程租约、关闭与排空机制尚待实现，不要直接增加 Gunicorn worker 数。测试不要依赖 sleep 或真实模型耗时模拟竞态，应注入受控队列/事件。

## 必须保持的业务规则

| 范围 | 规则 |
| --- | --- |
| 附件与分析 | 当前教师全局策略保持 `TEMPORARY_GLOBAL_TEACHER_ACCESS=1`；学生始终按本人/选课范围过滤，纵向分析限定所选课程和学生；未来切换教师课程隔离再设 `0` |
| 讲次重新批阅 | 入队即隐藏旧结果；新题复核或明确跳过、报告生成并显式发布后再公开 |
| 课程考试 | 只关联工作台传来的试卷；不识别/改题/生成答案，不录分/批改学生答卷/生成考试报告；历史原始数据保留但不进入当前统计 |
| AI 写入 | 业务结果与成功状态一并提交；失败先回滚 |
| 功能性测试 | 模型返回与 HTTP 传输使用 mock/stub，禁止外部 AI、真实凭据和绕过离线防护；验证应用行为，不把模型效果当作测试门槛 |
| 数据恢复 | 撤销全部旧登录，兼容旧数据库迁移；不得覆盖开发者的教学数据做测试 |
| 图谱回滚 | 在写锁内校验应用后状态；后续编辑和旧快照不得直接覆盖 |
| 图谱消费 | 图谱不参与判分；标签匹配节点、前置关系只用于报告矩阵、横向/纵向分析和薄弱点聚合；匹配失败只记日志，不得改变批改判定；无图谱时全部相关功能须可降级运行 |
| 删除 | 通过统一删除服务清理关联记录，事务由调用方提交 |
| AI 配置 | 环境密钥存在时使用完整环境配置；缺接口或模型应报配置错误 |
| 学科扩展 | 在 `utilities/prompts_subjects.py` 注册变体并验证 builder；当前未知学科回退物理，不能只新增课程字符串就宣称有完整学科规则 |

## 修改流程

1. 阅读相关正式手册、业务实现、当前审计和历史记录，明确触发条件及验收结果。
2. 完成一个可验证的修改，兼容已有数据；不要顺带修改无关模块。
3. 验证角色、异常和事务；先复现原问题再验证修复。运行[完整测试和发布验收](testing.md)，不能只跑 unittest 或单文件；修复后移除 xfail，保留 `audit_regression` 正常断言，不把教师全局互访错当失败。
4. 同步 README、角色手册、模块或部署说明，删去过期和重复表述；操作条件变化时同步更新教师流程表和助手检索回归测试。
5. 检查差异和文件清单。提交、推送及部署按用户授权执行；`main` 和 `feat/multi-subject-phase1` 推送都可能触发部署。两条 workflow 都有测试 job，但功能分支当前跑定向卡片库回归，主分支跑完整离线套件；详见[测试指南](testing.md)。

可使用 [Trae](https://www.trae.cn/)、[Claude Code](https://docs.anthropic.com/en/docs/claude-code/overview) 或 [Codex](https://github.com/openai/codex) 辅助维护。提供需求、约束和验收标准，以代码差异及验证结果判断是否完成。
