# 文档与测试审计（2026-12-05）

> **当前结果**：原审计用例已按「教师全局、学生仅本人相关教学数据」修复/调整并移除全部 xfail，审计专项 18 项通过。最终工作区完整回归 **881 passed / 133 subtests passed**，无失败、xfail 或跳过；包含保留的并行功能及上传限制集成修复。第一轮 16 个失败仅作历史证据。

## 范围与结论

- 分支：`feat/multi-subject-phase1`；审阅起点：`d270173`，工作区原先干净。
- 核对 README、全部顶层正式手册、部署/开发说明、应用生命周期、课程/考试/图谱/学生路由、新增工具模块和现有测试结构；历史方案和已有报告保留日期上下文。
- **需要补充测试**：原套件虽通过，但未覆盖新小分表、考试答卷分栏/评分、试卷发布权限、种子导入及部分学情/订正流程。
- 第一轮只更新文档、测试入口和缺陷复现；第二轮应用户要求修复生产逻辑并恢复正常断言。真实 VLM 质量仍需单独评估，不能用 xfail 代替修复。

## 文档纠正重点

| 过期或不准确说法 | 当前事实 |
|---|---|
| 考试只能手动录分，不做 AI 批阅 | 手动录分仍为稳定路径；代码已有小分表和答卷 AI 评分试验入口，存在下面的运行缺陷 |
| 报告页是唯一发布入口 | 讲次页也支持批量发布，仍统一写 `report_published` |
| 同时批阅 2 份 | 线程池默认 2，但顶层后台 AI 任务共享单一执行锁；任务内部仍可并行 |
| 启动只迁移/启动线程 | 显式初始化还会尝试离线导入 11 学科种子；`start_workers=False` 也会尝试 |
| 图谱结构包不含治理/用量 | 当前 `scope=graph` 仍保留体检、治理与用量，去除资料、块、成员和节点/边出处 |
| 图谱热力图/前置推荐均未实现 | 已有基础热力图、迷你图谱、雷达/趋势和最多 5 项前置复习排序，不等于完整教学闭环 |
| 学生错题本支持任意时间/讲次筛选、独立“已掌握”状态 | 当前筛选为课程/标签/判定/复习；“已掌握”按钮写 `reviewed`，不是薄弱点的独立 mastered |
| `.env` 中任意配置会进入 Docker | 只有 Compose 列出的变量进入容器；其他变量须添加 environment 或覆盖文件 |
| 只有 main 会自动部署 | `feat/multi-subject-phase1` 也会触发独立的 7000 端口/`data-branch` 部署 |
| unittest 是全量测试入口 / 历史还有 141 失败 | 当前 pytest 基线 604 passed + 133 subtests；unittest 漏掉 28 个 pytest 用例，历史失败计划不是当前结果 |

## 第一轮缺陷证据（历史）

以下是修复前的证据。当前对应测试已改为 `audit_regression` 正常断言，具体处理见第二轮记录；所有数据均为合成/临时数据。

| ID | 优先级 | 缺陷与影响 | 对应测试 |
|---|---|---|---|
| AUD-01 | P1 | 小分表 upload/commit/check 使用未定义 `_json`，并在考试/课程 `sqlite3.Row` 上调用 `.get()`；预览失败、确认或已有成绩查询抛异常 | `test_exam_scorecard.py`：preview、commit、saved_results |
| AUD-02 | P1 | `source_no_map` 经 JSON 保存后 key 为字符串，结构比对/逐题消费使用整数；正常题号可能被识别为不匹配或跳过 | `test_structure_check_accepts_persisted_json_source_numbers` |
| AUD-03 | P1 | Excel 学号为数字时直接 `.strip()`，读取成功后仍无法解析 | `test_excel_numeric_cells_are_normalized_before_parsing` |
| AUD-04 | P0 | 学生匹配查询所有启用角色，可能把教师/管理员姓名误匹配为学生；提交又信任部分前端候选 ID，需整体校验 | `test_student_matching_cannot_select_a_teacher_account`（已证明角色混入；前端校验需继续补测） |
| AUD-05 | P1 | 小分表薄弱点按调用累加，无考试级去重；重复导入重复统计，且不接学生讲次错题本 | `test_reimporting_same_exam_is_idempotent_for_weak_point_counts` |
| AUD-06 | P1 | 答卷预扫描切分成功后返回值引用未赋值的 `locate_result`，导致识别管线异常 | `test_prescan_split_recognition_returns_success_without_unbound_local` |
| AUD-07 | P0 | 试卷 Markdown 下载未复用 HTML 可见性校验：本班学生模式可被匿名/外班下载，管理员模式可被教师下载 | `test_markdown_does_not_bypass_publication_visibility`（3 种角色场景） |
| AUD-08 | P0 | 图谱热力图只校验课程关联，未校验查询教师对课程有权；只读图谱浏览可越界获得他班学情 | `test_graph_browsing_does_not_authorize_another_courses_heatmap` |
| AUD-09 | P0 | 按题批量修改传 `question_ids` 时 UPDATE 未限定本讲/课程，授权课程的教师可修改另一课程题目 | `test_batch_review_cannot_update_question_ids_from_another_course` |
| AUD-10 | P1 | 删除提交/题目未清理 `question_corrections`，产生订正孤儿记录；保留/删除政策应同步统一服务 | `test_deleting_submission_cleans_correction_rows` |
| AUD-11 | P1 | 考试评分 worker 已完成后，请求末尾仍把 `grading_status` 无条件写回 queued；分数已更新而 UI 排队状态不结束 | `test_fast_grading_completion_is_not_overwritten_as_queued` |

初始部分测试按关闭全局访问的隔离模式验证。随后用户明确当前教师全局，因此教师跨课程读取不是当前策略下的漏洞；学生/匿名隔离始终需要保留。批量操作仍必须约束 URL 指定的讲次与题号，这属于目标正确性，不是收回教师全局权限。

## 第二轮修复与权限合同

教学权限暂分教师/学生：`TEMPORARY_GLOBAL_TEACHER_ACCESS=1` 时教师全局访问课程、考试、教学附件和学情；学生只看自己的成绩、作业结果、错题与订正，并按选课范围读取学生可见资料。管理员现有运维功能保留，不在本轮删除。

| ID | 当前处理 |
|---|---|
| AUD-01 | 小分表改用统一 JSON 解析和字典记录；兼容中文文件名，解析失败清理新临时文件，写入在同一事务内 |
| AUD-02 | 题号映射统一为正整数，手工“跳过”明确删除默认映射；校验目标属于当前考试 |
| AUD-03 | 数字 Excel 学号/列名统一文本；真实 xlsx 回归，xlsx/xls 读取依赖已加入运行清单，读取错误不再吞掉 |
| AUD-04 | 只匹配启用学生；重算并验证候选，歧义须明确选择；保留过滤前行号，空勾选拒绝导入；密码仅成功建号后展示，不进入日志 |
| AUD-05 | 新增 `exam_tag_results` 按考试/学生/题号保存来源；重导替换、与讲次合并重算，缺考/待录入/删除撤销对应贡献，不重复计数或覆盖个人备注 |
| AUD-06 | 分栏与整页分支共同累计版面说明，不再引用未赋值变量 |
| AUD-07 | HTML/MD 共用授权；教师全局可读（历史 admin 标记按教师资料处理），学生仅可读所选课程的 students 资料，匿名/外班拒绝 |
| AUD-08 | 当前教师全局读取热力图为允许行为；学生不能读全班接口；保留关闭开关后的课程校验兼容模式 |
| AUD-09 | 全局教师可从正确讲次操作任意课程，但记录 ID 必须属于请求讲次/题号；拒绝混入其他讲次、使用真实影响行数 |
| AUD-10 | 统一删除服务清理订正；移出/删除用户、课程时同时清理考试标签来源，保留其他学生/课程数据 |
| AUD-11 | 先预留 queued 再启动 worker，防止跨教师重复入队与状态覆盖；入队失败恢复状态，执行失败回滚新成绩并标失败，运行中禁止重传 |

新增学生访问回归还验证伪造 student_id、他人报告/附件/订正、教师写接口，以及移出课程后的残留记录隔离。浏览器小分表 helper 不自动选择模糊候选，保存空映射，转义动态文字；新账号信息保留在当前页供安全分发，不自动刷新丢失。

考试逐题来源表不会猜测/回填无法追溯的历史统计；已有历史小分表在备份后重导建立来源。学生错题列表仍是讲次题目，考试逐题错题列表属于另一个功能，不在本轮宣称完成。

### 并行集成与请求上限

保留其他会话的考试资料包/系统题库改动，没有删除缺失模块引用来伪装测试通过。模块补齐后发现题库默认 100 MB 扩大了显式小上限实例的 `MAX_CONTENT_LENGTH`，破坏旧工厂配置用例。

现使用兼容 Flask 3.0/3.1 的 `GradeLogyRequest`，在 CSRF/表单解析前按端点设置请求上限：普通、恢复/图谱、考试包和题库各自独立。工厂原全局配置契约不被新题库上限扩大，大包入口仍可使用自己的额度；没有 Content-Length 的流也有读入上限。新增回归验证 4 种端点与无长度流，不以改大旧测试期望值掩盖问题。

文档/助手专项当前 69 项通过（16 个子测试），依赖检查和差异/语法检查通过；真实 AI、生产数据、部署操作均未使用。

### 第二轮最终验证

| 检查 | 结果 |
|---|---|
| 最终完整 `--runxfail` 套件 | **881 passed，133 subtests passed**，87.03 秒；无失败/xfail/跳过 |
| 原审计专项 | **18 passed**，已恢复正常断言，教师跨课程读取按当前允许策略验证 |
| 文档与助手 | **69 passed，16 subtests passed**；路径/锚点及当前操作帮助通过 |
| 工厂与流式上传 | 原配置回归恢复，4 类端点各自限额；未知总长读流有上限，新增回归通过 |
| 依赖/差异/语法 | `pip check`、`git diff --check`、`compileall` 通过 |
| 真实 AI / 真实教学数据 | 未使用，模型准确率/费用与完整浏览器/Docker 验收仍另行安排 |
| 并行改动 / 发布 | 保留其他会话改动；本轮未提交、推送或部署 |

验收命令：`.venv/bin/python scripts/run_tests.py --runxfail -q --tb=short`。旧部署若将 `TEMPORARY_GLOBAL_TEACHER_ACCESS` 设为 `0`，须显式改为 `1` 并重启才能采用当前教师全局策略；本轮没有擅自修改 `.env` 或重启真实服务。

## 截至 2026-12-05 的待专项验证清单（历史快照）

> 下列项目记录的是本审计形成时的计划，不应当作当前缺陷清单；后续修复与验证以更新后的代码和[测试指南](testing.md)为准。Excel 依赖和错误提示已在后续更新中处理。

- 小分表空勾选的默认全导入、过滤后的 fuzzy row_index、非有限/负分、同名歧义、导入新账号的管理员治理和凭据安全分发。
- 当时 `openpyxl` / `xlrd` 尚未列入运行依赖且读取异常被吞掉；后续已加入运行依赖并明确反馈读取错误。旧 `.xls` 的更多真实工作簿版式仍需专项样本。
- 考试资料 ZIP 的文件名碰撞、解压限额、坏包和失败回滚，与图谱迁移服务的严格校验不可混为一谈。
- 答卷评分返回总分/逐题/题数一致性、漏题、空白与识别失败区分，重传/重识别中任务版本保护和重启恢复。
- 雷达学生查询范围、不同图表的“无法判定”分母、近期新增时间格式/边界、重复提交统计与标签匹配一致性。
- 资料发布 HTML 的教师/协作权限与 MD 统一、学生附图访问、报告快照版本/撤回和自定义文本安全。
- 数据库迁移/外键、归档源文件、AI 调试载荷的保留/备份策略；恢复前写入阻断与队列排空。
- MCP 启动仅核对账号/角色、不核对 active/密码，运行中也不复查启停；须单独测试账号回收与客户端身份撤销，网页停用不能等同停掉 MCP。

## 第一轮验证记录（历史）

| 检查 | 结果 |
|---|---|
| 原始 pytest 全套（修改前） | 604 passed，133 subtests passed，62.65 秒 |
| Python / pytest | 本地 Python 3.12.16 / pytest 9.2.0 |
| 初始 `pip check` | 通过；随后新增模块收集发现漏装运行依赖 numpy，说明不能只靠 pip check |
| 新增测试场景 | 94 个：78 个正常契约/文档/隔离场景，16 个严格 xfail 缺陷复现，对应 11 类问题 |
| 完整 pytest 回归（实施后） | **682 passed，16 xfailed，133 subtests passed**，64.51 秒；无普通失败或跳过 |
| 发布阻断 `-m known_bug --runxfail` | **16 failed，682 deselected**，2.74 秒，退出码 1；证明未修复问题仍阻断发布 |
| 文档与助手专项 | 65 passed，16 subtests passed；本地路径/锚点和新流程检索通过（不校验外部网址可用性） |
| 依赖补齐 | 按 requirements-dev 安装 numpy 2.5.5 / olefile 0.47，随后 pip check 通过；未安装可选 Excel 读取库 |
| Node | v24.22.3；本轮既有 Node 回归无跳过 |
| 独立工厂/种子冒烟 | 实际导入 11 图谱 / 4,234 节点 / 6,661 边，第二次初始化无重复；`/healthz`、`/login` 均 200 |
| 差异/语法检查 | `git diff --check` 与 `python -m compileall -q scripts tests` 通过 |
| 真实 AI / 真实学生数据 | 未使用 |
| Docker 镜像、云端部署、完整浏览器 E2E、覆盖率测量 | 未执行；不能由离线套件推断通过 |
| 提交 / 推送 / 自动发布 | 本轮未执行 |

以上数字保留第一轮快照。当前完整验证入口为 `.venv/bin/python scripts/run_tests.py --runxfail -q`，审计专项为 `-m audit_regression -q`；不再使用 `-m known_bug` 作为当前入口。数据均为临时/合成数据，默认 socket 防护阻止未 mock 的 Python 网络连接。

正式维护入口：[文档索引](README.md) · [代码结构](architecture.md) · [配置参考](configuration.md) · [测试指南](testing.md)。历史 `planning/test-failures-fix-plan-2026-12-05.md` 和 `test-failures-fix-report/` 仅保留原基线的证据，不覆盖本次验证。
