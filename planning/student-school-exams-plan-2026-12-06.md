# 学生行首选题与校内考试真题

状态：**completed（本次范围）**。日期：2026-12-06。

## 1. 本次需求与界面

- 母题及每个层级的小问以独立 `details` 折叠；母题默认展开，未选小问默认收起，已选小问及必要祖先展开。
- 收录 checkbox 固定在行标题最左侧，具有 44px 独立点击区；与折叠控件为兄弟节点，不需要展开题干即可勾选，点标题不改变收录。
- 学生「题库练习」顶层来源 tab：**系统题库 / 校内考试真题**。校内区按所在课程、考试名称筛选，显示原考试与课程出处。
- 错题本来源 tab：**作业错题 / 题库收录 / 校内考试收录**。校内收录继续按母题归组，共用待复习 / 已复习、相似题与管理问题反馈流程。

## 2. 权限与内容合同

1. 校内考试元数据只显示学生已加入课程的数据，不信任 query / form 中的 student_id。
2. 题目只读取 `exam_publications.visibility='students'` 的结构化快照；每次读 / 收录 / 改状态 / 反馈 / 取图都重新校验选课关系和可见性。
3. 不读取 `exams.scope_candidates` 当前草稿作为学生内容。教师发布时先按选中的母题筛选，再保存公开题干与配图、答案 / 解析选项所允许的字段。
4. 不公开原始教师 PDF、评分点、AI 候选、学生成绩或学生答卷。配图只允许该发布快照实际引用的图片，路径校验并禁止越出附件根目录。
5. 历史发布没有结构化快照时，仅提供原有 HTML / Markdown 阅读，明确提示重新发布后逐题勾选；迁移不得从当前草稿倒填。
6. 保留已有学生发布快照的权限语义：最新一次面向学生发布版本用于列表；教师后来保存另一份仅教师发布，不会隐式撤销原学生可见版本。

## 3. 数据与版本

| 数据 | 设计 |
|---|---|
| `exam_publications.questions_json` | 幂等补列，默认 `[]`；新发布保存所选题目的公开结构化快照 |
| `student_exam_question_reviews` | 学生 + 考试 ID + 母题稳定 key 唯一；保存 publication_id、selected_parts、两种状态、revision、时间 |
| `system_bank_feedback.source_snapshot` | 校内反馈带 source=school、课程 / 考试 / 发布 ID、母题 key、位置、公开文字快照 |

校内题不复制进共享系统题库。重新发布后学生主动收录同一考试同 key 时更新版本，不重复生成母题卡片，并将更新版本置为待复习；未重新选择前仍复习原发布版本。新增小问重回待复习，缩小收录范围 / 重复保存不重置。

移出课程通过现有删除服务清理该课程校内收录；直接删除选课关系也会立即阻止旧记录与配图访问。删除考试、发布记录、学生账号时清理收录引用；旧系统题库收录保持不变。

## 4. 操作入口

| 路径 | 功能 |
|---|---|
| `GET /student/bank/school` | 本人课程考试目录 |
| `GET /student/bank/school/papers/<oid>` | 学生发布版本，母子题折叠与收录 |
| `GET .../question?key=<mother_key>` | 母题详情、复习与相似题 |
| `POST .../selection?key=<mother_key>` | 保存选择，校验发布版本与个人 revision |
| `POST .../review?key=<mother_key>` | 切换待复习 / 已复习 |
| `POST .../feedback?key=<mother_key>` | 校内试题 / 答案疑点送达管理留言 |
| `GET .../files/<path>` | 仅快照引用的公开图片 |
| `GET /student/wrong-questions/school` | 个人校内考试收录与状态筛选 |

校内反馈使用原管理留言 UI；管理员可核实，教师按照全局课程访问策略核实，关闭全局时只允许本课程教师读取和处理。学生只看自己的反馈与回复。

## 5. 实施与验收

| 工作项 | 状态 | 证据 |
|---|---|---|
| 行首 checkbox、母子题独立折叠 | implemented | `_student_bank_question.html`、`student_bank.css`；HTML 结构回归 |
| 课程考试来源 tab 与所在课程筛选 | implemented | `student_school_routes.py`、`student_school_exams.html` |
| 教师发布结构化快照与旧发布兼容 | implemented | `exam_export.save_exam_publication`、`db.py`；不回填教师草稿 |
| 校内收录、两种状态、相似题 | implemented | `utilities/student_school_exams.py`、共享错题本模板 |
| 校内问题反馈及教师权限 | implemented | 校内反馈端点、既有管理留言队列的课程权限过滤 |
| 专项自动测试 | completed | 181 passed，覆盖题库 / 校内 / 发布 / 学生访问回归 |
| 完整离线套件 | completed | 1085 passed、133 subtests passed，102.21s |
| 浏览器交互与窄屏 | completed | 合成数据、隔离临时数据库；验证行首勾选、独立折叠、校内收录及 390px 视口 |

关键场景：折叠时可收录；标题折叠不收录；深层小问保持祖先条件；同班不同学生收录隔离；外班 / 教师可见发布均 404；未发布答案、未选母题及教师新草稿不可泄露；图片白名单；旧发布只阅读；重复发布不重复收录；状态并发与 CSRF；移出课程立即失效；校内反馈权限与回复。

验证记录：

- `.venv/bin/python scripts/run_tests.py -q -ra`：**1085 passed, 133 subtests passed in 102.21s**。
- `node --check static/student_bank.js` 与 `git diff --check`：通过。
- 浏览器：小问收起时勾选仍收起且保存成功；点母题标题只折叠，未勾选；母题收起后勾选整题仍保持收起。进入校内考试错题本后显示正确来源及已选小问。
- 390px iframe 视口：文档宽度 390px，无横向溢出；checkbox 点击区宽度 44px，位于标题左侧，label 方向为 row；已选小问展开、未选小问保持折叠。
- 使用合成账号 / 试卷和临时数据库，不修改真实课程、考试或学生记录。

## 6. 后续空间

- 旧发布资料批量升级需要教师明确重发，不允许无提示自动扩大公开范围。
- 发布版本撤回 / 停用 UI 可后续增加；所有本次读入口已有即时可见性校验。
- 大量校内收录时可把快照检索索引化；当前按发布版本缓存规范化结构，分页展示。
- 逐小问独立复习状态、复测、打印与反馈历史事件继续按原错题本规划推进，不改变本次两种状态合同。
