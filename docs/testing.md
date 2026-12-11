# 测试流程与补测指南

## 当前本地验证快照（2026-12-11）

- 功能剪除前的离线基线：**1495 passed，162 subtests passed，230.78 秒**；不是当前工作树的验收结果。卡顿修复与防护证据见[诊断记录](test-hang-diagnosis-2026-12-10.md)。
- 当前完整隔离套件：**1541 passed，172 subtests passed，236.46 秒（3 分 56 秒）**，无失败、xfail 或跳过。命令：`.venv/bin/python scripts/run_tests.py --runxfail -q --tb=short`。
- 针对性练习发布快照回归 **3 passed**；覆盖教师草稿不可见、已发布真题写入考试错题表以及页面脚本/汇总修复。
- 工作台/标签/英语变式/Prompt/登录专项此前合跑 **291 passed，29 subtests passed**；工作台包流程专项另 **12 passed**。针对性练习重构切片 **105 passed**；应用装配/会话/安全/API 专项 **194 passed、39 subtests passed**。Prompt Registry 加载校验 78 个活跃 Prompt 文件及 10 个规范学科变体。编译与 `git diff --check` 通过。
- 阶段 3 工作台迁移专项 **180 passed、51 subtests passed**，覆盖两阶段确认、答案裁定、发布与标签引用计数、过期/并发状态保护以及相关恢复路径；执行全量套件时仍使用合成数据与 mock。
- 阶段 4 报告发布子切片专项 **106 passed、3 subtests passed**；单份发布/撤回、讲次批量筛选、跳过不完整复核和学生端可见性回归通过。
- 阶段 4 人工复核子切片专项 **127 passed、3 subtests passed**；整份/逐题保存、草稿与完成状态、学生权限隔离及弱点同步回归通过。
- 阶段 4 批阅 HTTP 适配专项 **144 passed、20 subtests passed**；手动入队、演示模式、去重、讲次/提交状态轮询及权限契约回归通过。
- 阶段 4 讲次标签/难度覆盖专项 **71 passed、4 subtests passed**；人工覆盖、恢复 AI 难度、标签清空/替换和当前题目快照校验回归通过。
- 阶段 4 范围/标签/批阅/复核联合专项 **132 passed、7 subtests passed**；覆盖范围变更确认、忙碌任务保护、派生结果清理/薄弱点重算及变更后自动入队。
- 测试调试器自测的超时抖动已定位并修复：runner 直接加载无副作用的 `scripts.offline_guard`，避免 `tests._offline_guard` 导入 `tests/__init__.py` 时初始化 Flask 应用/SQLite；新增生成测试断言 guard 生效且 `tests` 包未被提前导入。合成挂起用例单独重复 3 轮通过，全量套件通过。
- 阶段 4 学生错题/订正专项 **82 passed、16 subtests passed**；覆盖四类来源的掌握状态、移出/限时恢复、答案图片与回忆状态、订正历史和本人权限。
- 阶段 4 跨来源错题卡片专项 **93 passed**；四来源筛选/搜索/科目边界、已发布作业可见性、组卷和变式来源回归通过。
- 阶段 4 错题页/打印与组合组卷适配专项 **123 passed**；页面筛选、四来源边界、打印预览及 AJAX 错误处理回归通过。
- 阶段 4 变式生成/保存专项 **76 passed**；题源归属、学科门槛、限流及个人练习题写入回归通过；详情/变式/卡片建议专项另 **56 passed**。
- 阶段 4 两阶段卡片建议专项 **76 passed**；候选指纹、会话 token、限流、缺口卡生成与个人卡组去重回归通过。
- 阶段 4 课程/讲次 CRUD 与教师成员专项 **112 passed、21 subtests passed**；创建/编辑、共同教师权限、图谱科目关联清理及上传前校验通过。
- 阶段 4 批量选课、退课/删除事务与共同教师保护专项另 **95 passed、3 subtests passed**；批量入选逐项重验和幂等回归通过。
- 阶段 4 教师共享队列概览/取消专项 **5 passed**；活动任务权限、历史展示和工作流取消通过。
- 阶段 4 教师答案/页码解构、范围重置和批阅复核联合专项 **211 passed、41 subtests passed**；附件预校验、确认门槛、忙碌任务保护和过期 generation 回归通过。
- 阶段 4 课程维护及讲次源文件合并专项 **132 passed、20 subtests passed**；课程批量选课/退课、讲次删除、答案/讲义附件、页码重提取及并发失效保护通过。
- 阶段 4 讲次标签/横向分析/总结 HTTP 适配专项 **72 passed、4 subtests passed**；包含 mock 总结队列执行与数据库写回。
- 阶段 4 按题批量复核专项与相邻流程合跑 **133 passed、3 subtests passed**；题号/ID 讲次范围校验及非法 ID 非截断回归通过。
- 阶段 4 教师 AI 队列页/取消专项 **5 passed**；活动任务范围、历史/完成项展示和系统题库工作流取消回归通过。
- 阶段 4 课程正确率趋势与权限专项合跑 **95 passed、17 subtests passed**；趋势仅统计已发布报告，学生和非授权教师访问边界通过。
- 阶段 4 课程容差与知识图谱关联专项 **45 passed、4 subtests passed**；仅可访问图谱关联、空选择解除和课程对象权限边界回归通过。
- 阶段 5 课程标签/知识图谱绑定专项 **59 passed、4 subtests passed**；覆盖图谱访问成员、空绑定解绑和薄弱点记录同步。
- 阶段 5 课程标签/节点匹配专项 **61 passed**；规范化别名、歧义包含拒绝及图谱节点匹配契约通过。
- 阶段 5 图谱协作/课程绑定专项 **17 passed**；manage-role 鉴权、创建者角色保护、成员添加/移除和课程图谱可见性回归通过。
- 阶段 5 图谱元数据与级联删除专项 **128 passed、3 subtests passed**；元数据编辑权限、名称校验、图谱删除关联数据及文件清理通过。
- 阶段 5 图谱边治理专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；编辑权限、边删除、反向边合并和前置关系成环拒绝通过。
- 阶段 5 图谱去重分批应用/回滚服务专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；超过单批数量拒绝、分批剩余簇、首次快照保留及图谱恢复回滚回归通过。
- 去重建议检查/应用/忽略/回滚 HTTP 路由和过期/逆序保护也由上述知识图谱套件覆盖。
- 去重后台 worker 错误写回、AI 操作完成态和断点续跑均由上述知识图谱完整路由套件覆盖。
- 阶段 5 去重启动/续跑路由专项 **2 passed**；请求新建 run、队列 operation ID 写回、失败 run 从断点恢复和状态保护通过。
- 阶段 5 无关性分析启动/续跑路由专项 **1 passed**；新建任务和失败批次续跑均写回同一 run 的队列 operation ID。
- 阶段 5 图谱体检应用/回滚服务专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；建议应用、边快照回滚和后续应用保护通过。
- 阶段 5 图谱无关性分批应用/回滚服务专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；节点及关系摘除、快照恢复与待确认项保留回归通过。
- 无关性建议选择/校验/应用、丢弃和快照回滚 HTTP 路由均由知识图谱完整路由套件覆盖。
- 阶段 5 图谱成环分析/修复应用/丢弃/回滚专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；AI 缺失状态、反向修边、原图快照回滚与拒绝逆序恢复通过。
- 阶段 5 成环分析/分类重构启动路由专项 **2 passed**；无 AI 配置失败记录和正常队列投递边界通过。
- 阶段 5 图谱分类映射应用/回滚服务专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；选择性应用、未选建议保留、分类快照恢复及逆序回滚保护通过。
- 分类重构无 AI 配置失败、异步分析入队、选择性应用/回滚均由上述知识图谱完整路由套件覆盖。
- 阶段 5 图谱迁移包导入/导出包含在上述知识图谱完整路由套件中；图谱结构导出、全量包往返、导入创建新图谱和临时文件边界通过。
- 阶段 5 图谱资料生命周期/建图恢复专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；上传限制/去重/抽取入队、状态轮询、失败 chunk 重试、删除/归档、启动恢复、去重入队和串行 worker 回归通过。
- 阶段 5 图谱 JSON 查询路由迁移专项（知识图谱完整路由套件）**135 passed、3 subtests passed**；星图节点/边、概念邻居、下钻作用域顺序/上限及只读/编辑权限标记回归通过。
- 阶段 5 图谱体检启动路由专项包含在完整 KG 套件；AI 缺失失败持久化、成功入队资源键和 operation task 参数回归通过。
- 阶段 5 单概念详情页迁移仍由上述知识图谱完整路由套件覆盖；上下游概念、关系标签及跨图谱/学生访问隔离通过。
- 阶段 5 课程图谱热力图 service 迁移专项 **132 passed、3 subtests passed**；只统计已发布报告、半对权重、课程关联以及临时全局访问关闭后的权限边界通过。
- 阶段 5 系统题库导入专项 **256 passed**；ZIP 单卷/集合安全校验、摘要去重、标签索引同步、数据库提交失败回滚和附件清理回归通过。
- 阶段 5 系统题库导入/标签索引联合专项 **296 passed**；覆盖发布引用计数重算、tag ID 回填、共现索引及批量导入/工作流兼容。
- 阶段 5 系统题库批量预检迁移专项 **256 passed**；共同解压预算、CRC 校验、内层 ZIP 与 manifest 条目安全检查通过，批量逐卷事务行为保持兼容。
- 阶段 5 系统题库导入协调器专项 **256 passed**；单卷/集合自动分流、整批预检先于写入、业务坏卷隔离、逐卷 storage failure 汇总及重复包稳定 ID 通过。
- 阶段 5 整卷删除服务专项 **124 passed**；管理员/标题确认、活动任务拒绝、显式级联、标签计数、附件恢复与 HTTP/CSRF 边界通过。
- 阶段 5 题库编辑事务迁移专项（系统题库完整回归）**256 passed**；过期版本、并发重验、重复内容、索引保持、图片写入/提交失败回滚和学生收录稳定性通过。
- 阶段 5 题库母题/小问删除迁移专项（系统题库完整回归）**256 passed**；当前页面题目范围校验、至少留一道母题、子题树删除、学生选题快照清理和新版本/标签索引通过。
- 阶段 6 迁移注册表专项：in-memory SQLite **14 passed**；旧 review 数据保留、幂等 repair、版本冲突、失败 rollback、提示词约束重建对象保留、tag 索引修复、一次性数据导入和隔离备份副本升级通过。
- v16 prompts CHECK rebuild 验证 ID/数据、索引、触发器与 sqlite_sequence 保留，并可写入新 kind；v17 tag tables/columns/indexes 重复启动修复；v18 旧 AI settings/课程教师关联只导入一次。
- legacy restore-copy 场景在副本中执行 v1–v18 并重复初始化；旧 homework 命名、prompt CHECK 与备份表状态保持不变。
- 阶段 6 系统题库/legacy workflow 迁移专项 **260 passed**；旧 ZIP-only CHECK 重建及后续 additive repair 保留试卷 ID、来源摘要、子表引用和附件；重复初始化通过。
- v6 AI operation/usage diagnostics additive migration 由 schema registry 内存测试覆盖，既有操作/调用 ID 和原字段保持。
- v7/v8 考试分数状态回填、题号映射及题目/提交批改字段 default 由同一隔离 schema 测试验证。
- v12 KG build recovery migration 覆盖资料/chunk/去重运行态字段、已有 AI operation/usage 关联和 ETA 表 idempotence。
- 阶段 7 只读 coverage CLI、synthetic package measurement 与 legacy probe guard 专项 **5 passed**；坏/不兼容 SQLite、报告路径冲突、只读输入、HTML 转义、零真实模型调用及 retired probe 通过；offline package builder 回归 **47 passed**。
- 阶段 6 Anki 卡型 CHECK 版本化专项 **5 passed**；复习状态、原卡片 ID、自定义索引/触发器、sqlite_sequence 和 rollback 回归通过。
- 阶段 6 卡库兼容迁移专项 **17 passed**；旧调度状态 backfill、卡库源字段修复、legacy 卡片 ID/复习进度保留及只迁移一次通过。
- 阶段 4 课程导出、队列及管理端点专项 **80 passed、17 subtests passed**；归档失败清理、保留下载权限和历史任务可见性回归通过。
- 阶段 4 课程趋势/雷达分析专项 **96 passed、17 subtests passed**；只统计已发布报告的数据并保留课程访问控制。
- 阶段 4 讲次标签生成入队/状态轮询专项 **92 passed、4 subtests passed**；现有标签生成、忙碌与权限回归通过。
- 阶段 4 课程/讲次 CRUD 与教师协作专项 **112 passed、21 subtests passed**；共同教师权限、创建者保护、课程科目关联清理和上传预校验回归通过。
- 成绩/小分表/答卷批改的旧功能验收已替换为退役契约，验证接口不可调用、模型不入队、历史数据不被修改；不靠 xfail、跳过或恢复旧功能维持绿灯。工作台 fixture 使用隐藏工作台课程和 `system_ai_settings`，不再注入教师密钥。

以上是当前本地工作树的离线验证；未调用真实 AI、未访问真实教学数据库、未部署。完整套件通过不代表生产浏览器、Docker 部署或真实模型质量已验收。

## 1. 标准入口：pytest，而不是只跑 unittest

**功能性测试不调用任何真实外部 AI。** 本地完整套件、专项回归和 CI 均使用合成数据与 mock/stub 模型返回；不需要模型账号、服务商网络或付费额度。模型输出的解析、参数、异常/重试处理、状态与用量记录仍要测试，但输入输出由测试控制，不测试服务商答案质量。

现有测试混合使用 `unittest.TestCase`、pytest fixture/函数，以及 Node 执行的 JavaScript 回归。**pytest 是完整验收入口**；`unittest discover` 会漏掉 pytest 用例。基线 `d270173` 的 604 个测试中，`test_page_errors.py` 的 28 个测试不会被 unittest 执行。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip check
.venv/bin/python scripts/run_tests.py -q -ra
```

`requirements.txt` 是运行依赖，`requirements-dev.txt` 在其上增加 pytest。`pip check` 只检查已安装包之间的依赖，不证明项目依赖已全部安装；更新代码后必须先安装依赖。2026-12-05 历史审计曾在新增考试测试收集时发现本地漏装 `numpy`，说明依赖更新后仍须显式安装项目依赖。

测试结果必须同时记录 passed、failed、skipped、xfail 和 subtests。`133 subtests passed` 等子测试数量不是新增的 133 个独立测试；不要与主测试数混加。

## 2. 数据与网络隔离

`scripts/run_tests.py` 用当前 Python 启动 pytest，切到仓库根目录，创建/清理临时目录，覆盖数据路径、密钥与 AI 配置并关闭三个周期任务。不改变实际教学数据库或服务。

- `tests/_env_bootstrap.py` 在首次导入 config/app 前覆盖数据根目录，清除继承的单项文件路径和 AI 连接，关闭自动备份/模型同步/定时批阅。
- `tests/_env_bootstrap.py` 在应用导入之前安装 `tests/_offline_guard.py`，阻断 Python socket 连接、发送与 DNS 查询；`tests/conftest.py` 每个用例重新应用同一防护。未 mock 的请求直接在本机抛出断言，不联系服务商；导入阶段、后台线程和用 bootstrap 的 Python 子进程也受保护。
- `scripts/run_tests.py` 显式加载离线 guard 插件；即使传入 `tests/` 之外的合成测试文件、未加载套件 conftest，也在测试导入前启用防护。纯 Python fixture/后台线程不能靠测试入口差异绕过。
- Python monkeypatch 不会自动传播到任意子进程。Node 回归须使用 fake fetch/XHR，Python 子进程须显式导入 bootstrap；禁止在功能测试中用 curl/wget、外部 AI CLI 或真实凭据绕过防护。CI test job 不注入模型服务商密钥。
- 测试名称中的“模型调用”只表示模拟交互；例如助手日志测试使用 fake 模型轮次，不代表真实模型请求。不要依据这类测试声称模型解题质量通过。
- 新路由测试使用 `create_app()` 的独立目录并显式覆盖 `ARCHIVE_DIR`，`initialize_app(..., start_workers=False)` 不启动后台任务。
- 初始化会经过图谱种子钩子，但 `utilities/kg_seed.py` 当前 `_AUTO_SEED_ENABLED=False`，不实际导入离线快照。通用 fixture 可 mock 种子钩子；转换/种子测试单独验证显式转换、导入和禁用行为。
- `AUTO_GRADE=0` 只关闭定时扫描；不要用它代替 AI mock，因为上传/保存范围/标签完成仍会即时尝试入队。
- 不把 `DATA_DIR` 指向生产备份，不读取真实 Key，不用真实学生答卷或成绩当作 fixture。

旧测试仍有模块全局 app、手工 patch DB_PATH 的兼容 fixture。补测试优先使用独立工厂，不扩大共享全局状态；单文件通过后必须合跑。当前未验证 pytest-xdist 并行，**不要直接加 `-n auto`**。

## 3. 快速定位与专项回归

```bash
# 检查收集范围；pytest.ini 默认只收集 tests/
.venv/bin/python scripts/run_tests.py --collect-only -q

# 只跑一个模块 / 用例
.venv/bin/python scripts/run_tests.py tests/test_exam_scorecard.py -q -ra
.venv/bin/python scripts/run_tests.py tests/test_exam_status.py::ExamStatusTest::test_retired_pending_save_cannot_clear_legacy_result -v

# 作业准入、复核、公开状态
.venv/bin/python scripts/run_tests.py tests/test_auto_grade_flow.py tests/test_lecture_preparation.py tests/test_review_regressions.py -q

# 图谱转换/种子与教学可视化
.venv/bin/python scripts/run_tests.py tests/test_cn_taxonomy_import.py tests/test_kg_seed.py tests/test_learning_extensions.py -q -ra

# 卡片、错题答案补录与建卡建议、登录跳转拦截
.venv/bin/python scripts/run_tests.py tests/test_student_flashcards.py tests/test_student_card_suggestions.py tests/test_login_help.py -q

# 文档本地链接、锚点及助手检索
.venv/bin/python scripts/run_tests.py tests/test_documentation.py -q

# 只选旧测试类也可保留隔离入口
.venv/bin/python scripts/run_tests.py tests/test_exam_status.py -v
```

`python -m unittest discover -s tests` 仅兼容旧测试类，不运行 pytest fixture/函数；导入 bootstrap 的用例也有基础网络防护，但不能代替标准入口的完整 fixture 和数据隔离，不推荐作为开发或发布入口。

`test_exam_workspace.py`、`test_exam_uploads.py`、`test_exam_images.py` 中有使用 Node 的脚本回归。没有 Node 时相关用例可能跳过；建议开发/CI 安装 Node 22 或更高 LTS，并查看 skip 原因。这些测试不是完整真实浏览器 E2E。

### 卡住时：先捕获线程栈，不反复延长等待

`scripts/run_tests.py` 提供不依赖新插件的可选诊断模式：

```bash
# 默认：单个测试超过 10 秒输出全部 Python 线程栈；整次运行最多 120 秒
.venv/bin/python scripts/run_tests.py --debug-hang tests/test_exam_analysis.py

# 缩小到明确的卡顿用例，先输出栈，再安全停止
.venv/bin/python scripts/run_tests.py --debug-hang \
  --hang-dump-after 5 --hang-timeout 30 \
  tests/test_exam_analysis.py::ExamAnalysisWorkflowTest::test_batch_confirm_unlocks_low_confidence_questions
```

- 诊断模式默认 `-vv`，显示最后一个开始的用例；pytest 内置 `faulthandler_timeout` 在每个用例（含 setup/teardown）超过阈值时输出一次所有 Python 线程调用栈。
- `--hang-timeout` 是整次 pytest 子进程的期限，不是每个用例的期限；超过后返回 **124**。macOS/Linux 对本次新建进程组发送 TERM，必要时升级 KILL；Windows 回退为终止 pytest 进程。Ctrl+C 返回 130。
- 默认捕获普通输出，避免重复异常刷满终端；调用栈仍输出到原始 stderr。诊断时不要加 `-s` 或开启全量实时日志，否则忙循环可快速产生大量日志。调用栈本身不显示变量值，但错误输出仍需按敏感资料处理。
- 临时数据目录、空 AI 配置和套件的离线 socket 防护保持不变。未加 `--debug-hang` 时维持普通测试入口行为。
- 栈停在 `as_completed`/`wait` 只表明正在等待；要结合 worker 栈判断。反复出现相同异常且相同输入仍 ready，则优先检查异常分支是否更新处理集合/失败状态，而不是归咎于模型速度。

<a id="4-已知缺陷与发布门槛"></a>

## 4. 发布验收与审计回归

第一轮用严格 xfail 记录 16 个缺陷场景；第二轮已修复生产逻辑并按用户确认的教师全局/学生本人数据策略调整用例，**全部移除 xfail**。当前 `audit_regression("AUD-xx")` 是正常测试，不是失败豁免，来源见[修复记录](documentation-audit-2026-12-05.md)。

```bash
# 完整套件：即使将来误加 xfail，也按正常断言执行
.venv/bin/python scripts/run_tests.py --runxfail -q --tb=short

# 原审计场景：教师全局、学生/匿名隔离、导入与评分正确性
.venv/bin/python scripts/run_tests.py -m audit_regression -q
```

发布要求全部用例通过，无失败/xfail/意外跳过；不能继续采用历史计划的“失败降到个位数”。教师全局互访是当前允许行为，不该被当成失败；但学生不能读他人成绩/作业/错题，批量修改也不能脱离 URL 的讲次/题号目标。`-m known_bug` 是第一轮历史命令，不再作为当前入口。

## 5. 覆盖现状与补充优先级

| 领域 | 现有验证 | 本轮补充 / 后续需求 |
|---|---|---|
| 登录、空闲会话、CSRF、账号/选课 | sessions、login、roster、admin、enrollment 测试 | 新鲜进程环境隔离；继续补账号状态变化和跨角色矩阵 |
| 讲次准备、自动批阅、复核/发布 | preparation、auto_grade、review、tag_routes | 已有较完整回归；新增批量复核跨课程 ID 攻击复现 |
| 工作台识别、配图、分析与传输 | exam_uploads/images/analysis/workspace/package | 使用工作台课程和系统连接 fixture；验证并发、异常、编辑保护、ZIP 履历与学生勾选 |
| 统一配置与退役接口 | system_ai_config、course_exam_materials/tools、exam_scorecard/grading/status | 管理员权限、密钥不回显、环境优先、恢复/同步、旧接口无读写/入队、原始数据保留 |
| 试卷发布/资料包 | export/publications；`test_exam_package.py` 覆盖 AI 模型/Token 履历、旧包、私有载荷、限额/路径/哈希、同名与重复引用、失败回滚及不重复记账 | 补共同教师全链路、真实大包/断电恢复及浏览器下载/导入 E2E；发布权限仍须独立验收 |
| DOCX ingestion adapter | `test_docx_ingest.py` 覆盖 DOCX 原件保留、对象清单、按需渲染、裁剪资产与输入拒绝 | Microsoft Word/LibreOffice 的实际图形界面转换及模型视觉质量需按任务单独验收，不由离线单元测试代替 |
| 系统题库单试卷 | `test_system_bank_workflow.py` 覆盖 PDF 解构停留点、手动母题选择/确认、缺图、信心建议/采用、取消/重启、旧 CHECK 迁移与稳定索引 | 模型调用使用合成返回；真实 OCR 完整性、配图和答案质量另需脱敏样本验收 |
| 图谱建图/治理/迁移 | knowledge_graph 大量单元与路由测试 | 新增 11 学科真实离线快照转换、节点/边计数、来源授权、种子幂等/失败降级 |
| 学情/学生订正 | 原套件有薄弱点/错题/附件基础测试 | 新增趋势、热力图口径、前置推荐、私人订正、订正清理；错题答案补录、AI 变式题与建卡建议的生成/采用/忽略/限流（`test_student_card_suggestions.py`）、个人卡组删除与列表公式渲染（`test_student_flashcards.py`）、登录 `next` 外跳拦截（`test_login_help.py`）；雷达和近期新增时间边界仍需补充 |
| 文档/助手 | 原 suite 检索手动/自动批阅前置条件 | 新增本地链接/锚点、考试/小分表/种子检索、缺陷追踪标记一致性 |

**关键边界**——HTML/MD 共用授权，学生按选课与本人过滤；拒绝他人报告/附件/订正。教师不能配置 AI，普通课程不能调用工作台整理，退役考试接口不读写或入队；批量作业复核限定请求目标。

**当前数据口径**——历史成绩/报告/教师密钥不自动清除，也不采用旧教师连接。考试判定和旧小分表自动生成的 `exam:<id>:<题号>` 录题卡不进入当前学习统计；个人笔记、自主录题与勾选仍保留。日期化审计中的旧评分修复属于历史证据。

**P2：工程验收**——版本化迁移、考试资料包大包/断电恢复、恢复前任务排空、Node/浏览器交互和 Linux/Docker 冒烟。真实 VLM 效果评估不属于功能性测试或 CI 门槛，不随工程验收自动执行。考试 ZIP 1.1 已增加独立限额、可选原始载荷和来源履历回归；体积测量可运行 `scripts/measure_exam_package.py`，不调用真实 AI。

遗留解析/报告辅助模块及其依赖暂保留，不再提供小分表或答卷评分的运行时入口；数据库历史迁移仍单独验证幂等和原始记录保留。

## 6. 隔离服务冒烟与模型效果的边界

### 独立服务冒烟

使用临时数据，不使用日常本地实例：

```bash
TEST_DATA_DIR="$(mktemp -d)"
DATA_DIR="$TEST_DATA_DIR" AUTO_BACKUP=0 AUTO_MODEL_SYNC=0 AUTO_GRADE=0 \
  AI_API_URL= AI_API_KEY= AI_MODEL= \
  .venv/bin/gunicorn -w 1 --threads 8 --timeout 600 -b 127.0.0.1:5010 wsgi:app
```

另开终端检查 `/healthz` 与 `/login` 返回 200。完成后在服务终端 `Ctrl+C`；只清理自己创建的临时目录。健康检查仅验证数据库连接和存储可写，不证明 Schema、AI 配置、全角色权限和业务闭环都正常。

### 模型效果不属于功能性测试

离线 mock 验证程序控制流，不证明 OCR 准确率、定位质量、评分一致性或服务商费用。**这些指标不纳入本项目功能性测试，不能要求为了测试通过而调用真实 AI。** 如果以后用户另行明确要求评估模型效果，应作为独立、经授权的脱敏样本实验，不加入 `tests/`、默认测试入口或 CI，也不借此读取日常教学数据。

根目录 `test_exam_grading_vlm.py` 是历史手工探针，不属于自动套件。其数据库表/路径、白色覆盖预处理和 `/v1` URL 拼接已与当前实现不一致，不能直接作为现版本验收入口；需先修订，不能无意读取真实配置发起收费请求。

## 7. CI 与发布流程

两个部署 workflow 都有测试 job，失败时不会进入部署 job：`main` 使用 Python 3.12、Node 22、开发依赖检查及完整离线 `--runxfail` 套件；`feat/multi-subject-phase1` 也检查 Python/Node/依赖，但当前只运行卡片库相关的定向回归，不等同完整套件。Pull request 会触发相应 workflow；仓库设置是否将检查设为必需项仍需管理员确认。部署结果仍须另行核对。

完整测试约 4 分钟，CI job 超时设为 15 分钟。测试 job 只运行离线功能性测试；真实模型和真实教学数据不参与。部署健康检查是单独的部署步骤，不是外部 AI 验证。

2026-12-05 的[审计记录](documentation-audit-2026-12-05.md)只代表当时基线；不要把它的数量当作当前结果。每次运行应记录自己的 passed / failed / xfail / skipped / subtests。当前尚未测量覆盖率；若要量化可单独安装 coverage，运行 `coverage run -m pytest tests/`、`coverage report -m`，并同样使用临时环境。覆盖率不能代替关键业务与权限断言。
