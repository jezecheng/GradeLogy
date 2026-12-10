# 学科知识图谱模块：形成依据、组织形式与接口

本文说明 GradeLogy 当前知识图谱模块的实际实现，重点回答三个问题：

1. 图谱依据什么形成，模型在其中做什么；
2. 资料、文本块、概念、关系和课程关联在系统内如何组织；
3. 模块目前提供哪些 Web、JSON 和内部 Python 接口。

> 当前实现是 **Flask 单体应用内的轻量图谱模块**，底层使用 SQLite 邻接表，不是独立的 Neo4j 服务。图谱数据通过登录鉴权的内部 JSON 接口下发给前端，不提供带独立 Token 的公开 REST API。

当前实现（2026-12-10）：热力图、迷你图谱和薄弱点排序已有基础实现；教师全局可查看班级学情，学生只看本人判定/薄弱点。CN-Math-Taxonomy 自动种子导入现已关闭，仓库快照仍可手动转换/导入。历史权限修复见[2026-12-05 审计记录](documentation-audit-2026-12-05.md)。

图谱列表、概念与关系对已登录教师开放浏览；所有教师也可将任意系统图谱关联到自己可访问的课程。权限受 `TEMPORARY_GLOBAL_TEACHER_ACCESS` 影响：**当前默认 `1`** 时，所有老师对所有图谱拥有编辑权限，也能下载资料；设为 `0` 后恢复图谱协作角色限制，源资料仅对创建者、获授权 `use/edit/manage` 成员及管理员开放。课程范围同时按该开关控制。知道文件地址本身不授予权限。

体检和分类操作应用前保存快照，并记录应用后的图谱指纹。只有节点、关系、资料和文本块未发生后续变化时，才能回滚；否则保留当前成果。旧版本快照没有校验信息，不能直接回滚，可使用完整备份或手工调整。

## 1. 模块定位

知识图谱用于把教材、考纲、讲义等资料沉淀为统一的学科概念及其关系，为讲评课诊断、跨讲次薄弱点分析和前置知识追问提供结构化参照。

当前版本**不会在每次批阅时自动把整张图谱注入模型**。课程标签可匹配节点和前置关系，辅助报告、讲次、横纵分析及最多 5 项复习顺序建议；诊断仍需教师判断，教师确认、复测反馈和学习任务闭环待完善。

### 1.1 为什么需要知识图谱（价值）

| 价值 | 说明 |
| --- | --- |
| 从"错题"到"错因" | 错题标签定位到知识点后，沿 `prerequisite` 反向追溯前置概念缺口，避免只在表面知识点上反复讲评。 |
| 教学决策 | 按讲次、班级统计概念命中与前置缺口，帮助老师决定讲评优先级和复习顺序。 |
| 学科结构沉淀 | 把教材、考纲、讲义中的概念与关系沉淀为可复用的学科资产，新老师接班不必从零梳理。 |
| AI 可解释 | 节点/关系保留来源和证据，为报告归因及后续讲解提供依据；当前助手/MCP 没有图谱专用问答或自动组卷工具。 |
| 多人共建 | 所有教师可浏览与关联图谱；在正常权限模式下由创建者/管理员和获授权成员按管理、编辑角色维护。临时全局教师访问开启时，所有老师均获得图谱编辑权限，部署者应明确评估。 |

### 1.2 当前实现进度

| 能力 | 状态 | 说明 |
| --- | --- | --- |
| 资料上传、解析、分块、概念与关系抽取 | 已完成 | PDF/Word/Markdown/TXT；后台建图，支持多文件、失败重试和重启续建。 |
| 离线图谱快照 | 可手动导入 | 仓库保留 11 学科 cn-math-taxonomy 快照及转换工具；`kg_seed.py` 自动导入开关关闭，启动不会导入或补齐图谱。 |
| 增量建图防环 | 已完成 | 写入 `prerequisite` 前用递归 CTE 检查可达性，会成环的关系直接跳过并计数提示。 |
| 存量成环报告 | 已完成 | 对前置子图做强连通分量分析，在详情页列出环上概念和置信度最低、建议优先处理的关系。 |
| 关系维护 | 已完成 | 关系边支持删除与反向；反向仅限 `prerequisite`，先排除原边做防环校验，重复反向边自动合并。 |
| AI 图谱体检 | 已完成 | LLM 只输出结构化建议（合并节点/反向/删除/下线），服务端校验 ID、合并冲突与成环风险后生成预览；用户确认后应用，应用前保存快照，可回滚。 |
| AI 智能去重 | 已完成 | 三路召回疑似重复概念（别名/名称归一冲突、跨分类共享邻居、同分类 token 重叠），候选组按 `KG_DEDUP_CONCURRENCY` 并发送 LLM 判定；逐组进度实时可见，失败/重启后可从未完成候选组断点续跑（已完成组不重复调用模型）；按簇可视化预览，教师逐簇确认后应用，复用体检的校验/快照/回滚。 |
| 分类重构 | 已完成 | 模型给出概念分类映射建议，服务端校验后逐项预览，教师确认后应用；应用前保存快照，无后续变化时可回滚。 |
| 无关性分析 | 已完成 | 全量概念按 `RELEVANCE_BATCH`（默认 40 个/批）并发交模型，识别培训机构、班型、课程体系、招生政策、资料名称等无关条目；支持断点续跑，勾选后连同关系摘除，应用前保存快照。 |
| 迁移包导入导出 | 已完成 | 完整包携带源资料（含可读取的归档文件）；结构范围去除资料/块/成员/出处，两种仍保留体检、治理与用量。应用导出省略原图谱名，导入重新命名并新建。 |
| 资料归档减容 | 已完成 | 把已建图资料的源文件移出 `uploads/` 到独立归档目录，仅保留建图历史（元数据、文本块、节点、关系、体检记录）；归档文件不进系统备份，可随时还原。 |
| 协作权限 | 已完成 | 创建者/管理员拥有管理权限；获授权成员可设为管理、编辑或使用角色。成员管理只对管理角色开放；教师只读浏览和课程关联不依赖成员记录。`TEMPORARY_GLOBAL_TEACHER_ACCESS=1` 时所有老师临时获得编辑权限，但不因此获得管理角色。 |
| 图谱运营指标 | 已完成 | 详情页展示语料文件与各数据表的空间占用、累计构建用时、Token 和涉及模型。 |
| 课程关联 | 已完成 | 所有教师可把系统图谱引入有权课程；课程学科变更会清理与新学科不一致的关联。 |
| 迷你图谱/热力图/前置排序 | 基础实现 | 全局教师读取已发布作业热力图，学生只读本人迷你图谱与薄弱点；兼容隔离模式课程校验已修复。 |
| 根因联动 | 部分完成 | 已按课程关联图谱匹配标签与前置关系，辅助分析；教师确认与复习路径闭环待完善。 |

### 1.3 Roadmap

截至 2026-12-10，P1–P5 均有部分基础，不代表整阶段完成。已有标签匹配/报告诊断、人工治理、错题/薄弱点/前置排序、基础热力图、增量建图、JSON 迁移和部分审计。下表只列仍未闭环的目标，不代表当前操作前置条件。界面历史方案见[设计评估](ui-design.md)。

| 阶段 | 目标 |
| --- | --- |
| P1 根因联动 | 错题标签 → 图谱节点 → 前置缺口链路自动生成，讲评页直接给出"建议先补哪个概念"，并允许老师确认/否决。 |
| P2 质量治理自动化 | 在体检建议基础上，对高置信的同名合并、孤立节点下线提供"一键应用"；补充置信度校准、重复证据检测与体检定时任务。 |
| P3 教学闭环 | 在当前权限校验与基础可视化上继续完善统计解释，增加教师确认、学习任务、复测反馈及效果验证。 |
| P4 工程能力 | 建图任务多 worker 队列与限流；按资料增量重建；GraphML 导入导出（JSON 迁移包已支持）；图谱版本快照与差异对比。 |
| P5 治理与审计 | 全量操作审计、快照保留策略、跨学科图谱复用（资料归档减容已落地）。 |

## 2. 图谱在教学环节中的消费（当前实现）

图谱**不参与讲次判分**：逐题「对 / 半对 / 错 / 无法判定」仍由模型依据学生作答与教师版答案给出。图谱提供「归因骨架 + 聚合主键」，有以下核心消费及可视化入口：

| 环节 | 代码入口 | 图谱如何使用 | 未挂载图谱或匹配失败时 |
| --- | --- | --- | --- |
| 1. 知识点标签生成 | `lecture_tags_generate` → `analyze_question_tags(candidate_nodes=...)` | 把课程所挂图谱的节点名作为术语候选注入提示词，让模型优先使用图谱中的标准名称 | 标签仍按教材/题目内容生成，只是命名可能与图谱不一致 |
| 2. 单份作业报告 | `_kg_diagnosis`（`generate_report` 中调用） | 标签匹配节点后，统计「题目 × 知识点」判定矩阵；查直接前置，区分本次已考也失分的薄弱前置与本次未考的前置 | 报告退化为纯统计与 AI 评语，不含图谱矩阵与前置归因 |
| 3. 讲次级横向分析 | `_kg_weakness_chains` → 横向分析 prompt | 为每讲薄弱标签列出最多 5 个直接前置，拼成「薄弱点 → 前置依赖」文本，要求 AI 判断是前置基础不牢还是当前概念理解偏差 | 提示词注明「未挂载图谱或未匹配」，AI 仅依据题目统计总结 |
| 4. 学生纵向分析 | `_student_kg_longitudinal_context` → 纵向分析 prompt | 只取跨讲重复错/半对；附各讲证据；仅当相邻节点也是该生已观测重复薄弱点时才输出前置/后续关联链 | 明说「不推断知识依赖」或「不能据此推断更深层原因」 |
| 5. 薄弱点档案与学生星图 | `_update_student_weak_points`、`_weak_point_groups`、`/student/weak-points/galaxy.json` | 标签落到节点后写入 `graph_id/node_id/node_name/definition`；学生页按节点聚合去重，星图点亮薄弱点及其一跳邻居 | 未匹配标签仍以标签名单独成卡，但不进入星图；课程未挂图谱时星图为空 |
| 6. 讲次迷你图谱 | `lecture_mini_graph`、`student_lecture_mini_graph` | 匹配本讲标签、补充邻居；教师读全班公开判定，学生只读自己的公开判定 | 无图谱/标签/匹配节点返回空结构，无个人判定时灰色 |
| 7. 图谱热力图 | `knowledge_graph_heatmap_data` | 查询关联课程已发布作业，按原名/归一化精确匹配，半对记半权重 | 不使用手工绑定/相似度兜底；未覆盖节点无数据；当前只向教师/管理员开放，课程权限按当前教师全局策略校验 |
| 8. 前置复习排序 | `_compute_review_order` | 对已匹配且状态 weak 的点按薄弱前置、深度、错误率排序，最多 5 项 | 无匹配薄弱点不推荐，不生成新复习任务 |

课程雷达/趋势直接使用作业统计，不必关联图谱；不能把雷达维度误写为图谱分类，也不能把这些图表的数字当成同一口径。

### 2.1 标签如何匹配到图谱节点

`_resolve_tag_node` 的匹配顺序固定，越靠前优先级越高：

1. **教师手工绑定**：课程「标签绑定」页（`/course/<cid>/tag-links`）中该标签对应的节点优先，用于纠正自动匹配错误；
2. **原名精确**：标签与节点 `name` 完全相同；
3. **归一化精确**：去空白、标点并统一大小写后相同；
4. **包含关系**：标签包含节点名或节点名包含标签，取覆盖比例最高者；若前两名得分差距小于 `0.12`，宁可不匹配，避免把学生挂到错误节点；
5. **相似度兜底**：`difflib` 比率 ≥ `0.86` 才接受。

全部失败时只写知识图谱日志（`kg_log`），不改动批阅结果。教师可在标签绑定页查看未匹配标签及数量并手工兜底；手工绑定后立即回刷该课程的薄弱点记录。

### 2.2 单份报告中的图谱诊断

`_kg_diagnosis` 以「题目 × 知识点」生成矩阵，并把两类文本注入报告提示词：

- `kg_context`：每个薄弱知识点的判定分布、已考且失分的前置、本次未考的前置；
- `kg_question_context`：按题号给出该题匹配到的知识点与前置薄弱提示。

报告提示词要求 AI **仅依据已有逐题判定与图谱前置关系**分析错误原因，不得臆造学生未表现出的问题。`report.py` 会把「指示标签 / 单题评语」两列并入逐题表；教师报告页和学生报告页都会展示该诊断矩阵。图谱只是归因参照，最终判断仍由教师确认。

### 2.3 薄弱点档案的状态机

`_update_student_weak_points` 主要在报告发布/撤回、人工复核完成时重算；范围重设、删除等另有清理路径，标签手工绑定会刷新节点归属：

- 跨讲次累计，同一讲同一题只取最近一次提交；只有出现「错 / 半对」的知识点才建档，全对不产生薄弱点；
- 状态为 `weak`（薄弱）、`reviewed`（已复习）、`mastered`（已掌握）、`removed`（已移除）；
- 连续 `WEAK_AUTO_REVIEW_STREAK`（默认 2）个讲次全对，`weak` 自动收敛为 `reviewed`；`mastered` 只由学生自己确认；
- 同一讲次重复批改保留学生已设状态；**后续讲次**再次做错才回退为 `weak`；已 `removed` 的点在同一讲重批不会恢复，新讲次再错才恢复；
- 学生页按图谱节点聚合同一节点的多个标签，并展示该节点的前置知识；星图每个薄弱点最多保留 6 条一跳边（前置 > 包含 > 相关），补全可见背景节点之间的边，按图谱分类聚拢，未匹配单独计数。

### 2.4 可视化口径与边界

- 热力图按 `(错 + 0.5 × 半对) ÷ (对 + 半对 + 错)` 汇总已发布作业，不计无法判定；标签只作原名/归一化精确匹配，不走完整手工绑定/相似度链路。
- 学生迷你图谱按个人本讲判定着色，同标签多题取最高错误率；星图按薄弱点累计判定，二者不同于作业全对率。
- 前置排序不是已验证的根因或自适应路径，仅从当前 weak 点中提供最多 5 项顺序，不调用 AI。

- **课程试卷独立**：仅自主勾选，不产生考试判定或成绩；历史 `exam_tag_results` 保留但不贡献当前薄弱点统计。个人笔记与收录保留。
- **数字助手与 MCP 不提供图谱/薄弱点工具**：助手只检索操作说明和本人可见数据，不做图谱推理。学生学习助手的错题分析只按知识点标签聚类并给出题目链接，不读取图谱前置关系。
- **图谱是可选增强**：未关联图谱时，建课、提交、批阅、复核、报告和薄弱点仍可正常运行，只是缺少前置归因和星图关系。
- **结论需教师判断**：前置关系是学科结构假设，不等于已证实的学生因果；当前已有基础排序，不自动布置/验证学习任务。
- **当前权限合同**：教师全局可读教学图谱/学情，学生不能读班级统计；学生接口只读取本人数据。`TEMPORARY_GLOBAL_TEACHER_ACCESS=0` 是未来兼容的教师隔离模式，不是当前部署必选项。

## 3. 图谱形成的依据

### 3.1 第一依据是教师上传的资料

图谱不是让模型自由生成一套“它认为正确”的学科体系，而是以教师上传的资料为主要证据来源。系统提示词明确要求：

- 只抽取资料中明确出现的概念、定理、方法、公式或典型迷思概念；
- 不凭空补充资料之外的内容；
- 关系必须带资料原句或关键短语作为 `evidence`；
- 信息不足时宁缺毋滥；
- 每条抽取结果带 `0~1` 的模型置信度。

因此，资料质量、PDF 文字层质量和模型抽取质量共同决定图谱质量。扫描版 PDF 如果没有可抽取的文字层，不能直接用于当前建图流程。

### 3.2 模型负责“抽取”，数据库负责“沉淀”

LLM 每次只处理一个文本块或截断后的子块，输出严格 JSON：

```json
{
  "concepts": [
    {
      "name": "概念名称",
      "category": "模块/主题分类",
      "definition": "一句话定义",
      "aliases": ["同义写法"],
      "confidence": 0.9
    }
  ],
  "relations": [
    {
      "from": "前置或上位概念",
      "to": "后续或下位概念",
      "relation": "prerequisite",
      "evidence": "资料依据",
      "confidence": 0.85
    }
  ]
}
```

模型输出经过 JSON 修复、字段清洗、关系白名单校验和置信度截断后才进入数据库。单批提示词最多要求 25 个概念和 40 条关系，避免无节制扩展。

三类关系的方向定义如下：

| 关系 | 含义 | 方向 |
|---|---|---|
| `prerequisite` | 前置知识 | `from` 是学习 `to` 前必须具备的基础 |
| `contains` | 结构包含 | `from` 是上位概念，`to` 是下位概念 |
| `related` | 并列、互补或经常共同考查 | 不表达学习先后依赖 |

### 3.3 归一化和多资料增量合并形成统一图谱

不同资料可能使用同一概念的不同写法。系统先对概念名及别名执行去空白、去标点、统一大小写的归一化，再按 `(graph_id, normalized)` 合并节点。

合并时会汇总别名、定义、依据、置信度和资料出处。关系按 `(graph_id, src_id, dst_id, relation)` 去重，因此同一关系被多份资料支持时不会生成重复边，而会保留多份资料出处。

这意味着图谱的形成依据不是某一次模型调用，而是：

**上传资料证据 + 分块模型抽取 + 概念归一化 + 多资料增量合并 + 后续持续增强。**

## 4. 从资料到图谱的完整流程

```mermaid
flowchart TD
    A[教师上传 PDF / Word / Markdown / TXT] --> B{格式、大小与 SHA-256 校验}
    B -->|重复或不合格| X[跳过并提示原因]
    B -->|通过| C[按页抽取文字并清洗]
    C --> D[约 3000 字切块<br/>相邻块重叠 200 字]
    D --> E[(kg_materials<br/>kg_chunks)]
    R[服务启动扫描<br/>待建图 / 建图中资料] --> F
    E --> F[单进程串行建图队列]
    F --> G{已有成功抽取结果?}
    G -->|是| J[复用该 chunk 结果]
    G -->|否| H[调用 OpenAI 兼容 Chat Completions]
    H --> I{输出截断?}
    I -->|是且仍可拆分| H1[对半拆批或拆正文后重试]
    H1 --> H
    I -->|否| J
    J --> K[(逐块保存 extraction_json<br/>状态、错误与时间)]
    K --> L[汇总本资料全部已保存抽取结果]
    L --> M[概念归一化、别名与关系解析]
    M --> N[(kg_nodes<br/>kg_edges)]
    N --> O[ECharts 知识星系<br/>概念邻域 / 课程关联]
```

### 4.1 上传与文本分块

| 项目 | 当前规则 |
|---|---|
| 文件格式 | `.pdf`、`.doc`、`.docx`、`.md`、`.markdown`、`.txt` |
| 单份文件上限 | 默认 500MB，可通过 `KG_MAX_UPLOAD_MB` 调整 |
| 去重方式 | 同一图谱内按文件 SHA-256 去重 |
| PDF 处理 | 使用 `pypdfium2` 按页读取文字层 |
| Word 处理 | DOCX 读取正文 XML；DOC 解析 Word 97-2003 二进制正文，加密文档需先解除密码 |
| 文本编码 | 依次尝试 UTF-8-SIG、UTF-8、GB18030 |
| 单份资料建图文本上限 | 前 120,000 字 |
| 分块大小 | 每块最多约 3,000 字 |
| 块间重叠 | 200 字，实际步进为 2,800 字 |
| 页边界 | 跨页不合并，保留 `page_no` 便于追溯 |

上传成功后，系统先保存原始文件、资料记录和全部文本块，再启动后台建图。多份资料可以一次上传，也可以在建图过程中继续追加。

### 4.2 串行调用模型

当前每份资料由后台线程处理，图谱建图与讲次/通用 AI 任务共享顶层执行锁，同一时刻只执行一个顶层后台任务。去重等任务内部仍可并行请求，不能把它理解为所有模型 HTTP 请求全串行。

每个 chunk 独立经历：

`pending → running → success / failed`

模型调用的输出上限为 `32768 tokens`。如果推理模型把 token 用在思考过程并导致正文截断，系统会优先对半拆批；单块正文大于 1,000 字时，会在换行或句号附近继续对半拆分，而不是直接放弃整份资料。

### 4.3 逐块保存，最后统一合图

每个成功 chunk 的概念和关系都会立即保存到 `kg_chunks.extraction_json`。一份资料的全部 chunk 处理完后，系统再统一汇总该资料所有已保存的抽取结果：

1. 先合并全部概念，建立名称和别名到节点 ID 的映射；
2. 再解析跨 chunk 关系，避免前置概念和后续概念位于不同块时丢边；
3. 最后一次性写入节点和边，并更新资料状态。

部分 chunk 失败时，已有成功结果仍可合图；如果最终没有任何概念，资料标记为失败，否则标记为完成并保留“部分片段失败”的提示。

### 4.4 服务重启后的恢复

服务启动时扫描所有“待建图”和“建图中”资料，按资料 ID 重新入队：

- 已有成功 `extraction_json` 的 chunk 不再调用模型；
- `pending`、`running`、`failed` chunk 重新执行；
- 如果中断发生在合图之后，唯一键和出处合并逻辑保证重放不会制造重复节点或边；
- 同一资料通过进程内登记集合防止重复入队。

这套机制是“数据库保存进度 + 内存线程调度”，不是独立的分布式任务队列。

## 5. 系统内的组织形式

### 5.1 总体数据关系

```mermaid
erDiagram
    KNOWLEDGE_GRAPHS ||--o{ KG_MATERIALS : contains
    KNOWLEDGE_GRAPHS ||--o{ KG_CHUNKS : owns
    KNOWLEDGE_GRAPHS ||--o{ KG_NODES : owns
    KG_MATERIALS ||--o{ KG_CHUNKS : splits_into
    KG_NODES ||--o{ KG_EDGES : src_id
    KG_NODES ||--o{ KG_EDGES : dst_id
    COURSES ||--o{ COURSE_KNOWLEDGE_GRAPHS : links
    KNOWLEDGE_GRAPHS ||--o{ COURSE_KNOWLEDGE_GRAPHS : linked_by

    KNOWLEDGE_GRAPHS {
        INTEGER id PK
        TEXT subject
        TEXT name
        TEXT description
        TEXT grade_level
        INTEGER created_by
    }
    KG_MATERIALS {
        INTEGER id PK
        INTEGER graph_id FK
        TEXT filename
        TEXT stored_name
        TEXT sha256
        TEXT status
        TEXT started_at
        TEXT finished_at
    }
    KG_CHUNKS {
        INTEGER id PK
        INTEGER graph_id
        INTEGER material_id FK
        INTEGER page_no
        INTEGER chunk_no
        TEXT content
        TEXT status
        TEXT extraction_json
    }
    KG_NODES {
        INTEGER id PK
        INTEGER graph_id FK
        TEXT name
        TEXT normalized
        TEXT aliases
        TEXT source_materials
        REAL confidence
    }
    KG_EDGES {
        INTEGER id PK
        INTEGER graph_id FK
        INTEGER src_id FK
        INTEGER dst_id FK
        TEXT relation
        TEXT evidence
        TEXT source_materials
        REAL confidence
    }
    COURSE_KNOWLEDGE_GRAPHS {
        INTEGER course_id PK
        INTEGER graph_id PK
    }
```

### 5.2 各表的职责

| 表 | 职责 | 关键约束或字段 |
|---|---|---|
| `knowledge_graphs` | 一张独立学科图谱 | 学科、名称、说明、学段、创建者 |
| `kg_materials` | 原始资料及文件级状态 | `UNIQUE(graph_id, sha256)`；保存页数、字数、错误和处理时间；`archived_at` 非空表示源文件已归档（移出 uploads 但建图历史保留） |
| `kg_chunks` | 资料文本块及断点续建状态 | 保存页码、块号、正文、chunk 状态、抽取 JSON、错误和时间 |
| `kg_nodes` | 概念节点 | `UNIQUE(graph_id, normalized)`；保存定义、别名、出处和置信度 |
| `kg_edges` | 有向关系边 | `UNIQUE(graph_id, src_id, dst_id, relation)`；保存依据、出处和置信度 |
| `kg_audits` | 图谱体检记录 | 保存模型、建议 JSON、未通过校验的原因、应用前快照、`operation_id` 与状态 |
| `kg_category_maps` | 分类重构记录 | 保存模型生成的分类映射、校验未通过项、应用前快照、`operation_id` 与状态 |
| `kg_dedup_runs` | 智能去重记录 | 保存候选组、模型输出、校验通过/拒绝的合并簇、应用前快照、`operation_id` 与状态 |
| `kg_relevance_runs` | 无关性分析记录 | 保存分批进度、模型判定、待摘除概念、应用前快照、`operation_id` 与状态 |
| `kg_members` | 图谱协作成员 | 复合主键 `(graph_id, user_id)`；`role` 为 `manage/edit/use` |
| `course_knowledge_graphs` | 课程与图谱多对多关联 | 复合主键 `(course_id, graph_id)` |

`aliases` 使用 JSON 文本保存；`source_materials` 使用带分隔符的资料 ID 列表保存，用于判断一个节点或边由哪些资料共同支撑。

删除资料时，系统只回收“仅由该资料支撑”的节点和边；如果仍有其他资料出处，节点或边会保留。

### 5.3 文件、图数据与审计数据

- 原始资料：`uploads/kg/<graph_id>/`；
- 图、资料、文本块和关联：主 SQLite 数据库；
- 建图任务：`ai_operations.operation_type = 'kg_build'`，通过 `material_id` 关联资料；
- 单次模型尝试：`ai_usage_events`，通过 `chunk_id` 关联文本块；
- 图谱体检：`ai_operations.operation_type = 'kg_audit'`，`kg_audits.operation_id` 记录对应调用，用于把 token 归属到图谱；
- 整站备份：数据库与 `uploads/kg/` 一起打包；已归档源文件位于 `$DATA_DIR/archives/kg/`，不进入整站备份。独立图谱完整迁移包会从归档目录读取可用源文件，两种包范围不同。

详情页的「存储明细」把空间拆成两部分：语料文件大小，以及 `knowledge_graphs/kg_materials/kg_chunks/kg_nodes/kg_edges/kg_audits/kg_members` 各表的估算占用。由于运行环境的 SQLite 未启用 `dbstat`，表占用按行文本长度加约 15% 行头与索引开销估算，并在页面上注明口径。资料区另显示已归档数量与已节省空间，已归档资料的源文件不计入语料文件大小。

因此，恢复系统时既能恢复图数据，也能恢复形成图谱的原始证据和逐块处理记录。

### 5.4 展示组织

详情页同时使用四种视图：

1. **资料视图**：文件状态、页数、字数、本地处理时间、chunk 统计、ETA 和请求明细；
2. **表格视图**：概念节点与关系边，可折叠；关系边支持反向与删除；
3. **图形视图（知识星系）**：ECharts 5 力导向图，默认只画按 `category` 路径聚合出的星团（每层最多 24 个），点击星团逐层下钻，进入某模块且概念数不超过 150 时才渲染真实节点与关系；节点半径随连接度 `degree` 变化，只默认显示连接度前 50 的枢纽标签，滚轮放大后按视野动态补充次级标签；悬停/点击触发 `emphasis.focus: 'adjacency'` 邻接聚光，点击概念从右侧抽屉展示定义、证据出处和上下游跳转；
4. **治理视图**：顶部以 Tile 形式切换「图谱体检 / 智能去重 / 分类重构 / 无关性分析」四个子页，下方展开对应内容；另含协作成员管理、空间/耗时/Token/模型指标与存储明细。

### 5.5 知识星系界面（生产图谱实测）

以下截图来自从生产环境导出的化学知识图谱迁移包（`scope=graph`）重新导入后的实例，包内声明 2639 个概念、4753 条关系；导入后数据库节点与边数量一致，`graph.json` 返回 711 个分类，最大连接度为 43（速率常数），浏览器控制台无脚本报错。

**星团概览**：首屏不再渲染 2000+ 节点，而是把节点按 `category` 的 `/` 层级聚合为星团（每层最多 24 个，超出部分折叠为「其他 N 类」继续下钻），星团大小与其概念数成正比、边按星团间关系聚合。首屏元素数从 2639 个节点降到 24 个星团，力导向布局瞬间稳定：

![知识星系星团概览](images/kg-galaxy-overview.jpg)

**逐层下钻**：点击星团进入下一层，面包屑记录路径（如「全部 › 电化学」）。某个分支的概念数不超过 150 时改为渲染真实概念与关系，此时恢复完整的力导向、粒子与标签 LOD：

![知识星系下钻后的概念视图](images/kg-galaxy-drill.jpg)

**滚轮放大**：`graphRoam` 触发 LOD，按视野补充次级节点标签，并按连接度分层限制数量避免重叠：

![知识星系放大后的标签](images/kg-galaxy-zoom.jpg)

**节点抽屉**：点击概念后邻接节点高亮、无关节点暗化，右侧滑出半透明抽屉，展示定义、连接度、置信度、前置/延伸/相关概念及其证据出处，并提供「查看完整概念页」入口：

![知识星系节点抽屉](images/kg-galaxy-drawer.jpg)

## 6. 当前提供的 HTTP 接口

### 6.1 接口性质与权限

这些接口是 GradeLogy 内部 Web 功能的一部分，使用登录会话鉴权，不是带独立 API Token 的公开 REST API。

路径中的 `<oid:...>` 是系统签名后的对象 ID，不应直接替换为未经编码的数据库整数。所有教师可浏览图谱并将其关联到可访问的课程；写操作按协作角色控制，但临时全局教师访问开关会授予所有老师 `edit` 权限：

| 角色 | 能力 |
| --- | --- |
| `manage` | 改名、删除图谱、分配/移除成员；创建者和管理员自动拥有 |
| `edit` | 上传/重试/删除资料、下载资料、归档/还原资料、反向/删除关系、执行体检并应用建议、执行分类重构并应用建议、执行智能去重并应用建议 |
| `use` | 协作成员角色；可下载图谱源资料，但关联课程不再要求 `use` 角色 |
| 其他教师（只读） | 仅在 `TEMPORARY_GLOBAL_TEACHER_ACCESS=0` 时适用：查看图谱、概念邻域与运营指标，可将图谱关联到自己有权限的课程，但不能下载源资料 |

`TEMPORARY_GLOBAL_TEACHER_ACCESS` 默认是 `1`：普通教师实际按 `edit` 角色授权（但仍非 `manage`）；设为 `0` 才按上表的创建者和协作成员角色进行隔离。该开关也影响教师访问课程的范围，部署环境应在开放真实学生数据前显式检查。

课程关联要求当前账号对目标课程有权限（创建者或共同管理老师）；成员管理只对 `manage` 开放。

| 方法 | 路径 | 用途 | 返回 |
|---|---|---|---|
| GET | `/knowledge-graphs` | 图谱列表及资料、节点、边数量 | HTML |
| POST | `/knowledge-graphs/create` | 创建图谱；表单 `subject/name/description/grade_level` | 重定向 |
| GET | `/knowledge-graphs/<oid:gid>` | 图谱详情、资料、表格和知识星系 | HTML |
| GET | `/knowledge-graphs/<oid:gid>/concepts/<oid:nid>` | 单个概念上下游邻域 | HTML |
| GET | `/knowledge-graphs/<oid:gid>/graph.json` | 全量节点（含 `degree`）、关系、分类与统计，供知识星系一次性加载 | JSON |
| GET | `/knowledge-graphs/<oid:gid>/heatmap.json?course_id=` | 教师/管理员读取关联课程公开统计；当前教师全局，关闭开关后按课程校验 | JSON |
| GET | `/knowledge-graphs/<oid:gid>/neighbors.json?node_id=` | 概念直接前置/延伸/相关邻域，附概念页带签名的跳转 `url` | JSON |
| GET | `/knowledge-graphs/<oid:gid>/scope.json?ids=` | 查询当前层级的概念与内部关系，最多 200 个节点、400 条边，供表格联动 | JSON |
| GET | `/knowledge-graphs/<oid:gid>/status.json` | 建图状态轮询 | JSON |
| GET | `/knowledge-graphs/<oid:gid>/export` | 导出指定图谱的迁移包；`scope=graph` 时仅导出知识图谱；包内不保留图谱名称 | ZIP 下载 |
| POST | `/knowledge-graphs/import` | 导入迁移包并新建图谱；表单 `package/name`，名称由导入者指定 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/materials` | 上传一份或多份资料；表单字段 `files` | 重定向 |
| POST | `/knowledge-graphs/materials/<oid:mid>/retry` | 重试失败资料的建图；复用成功文本块，仅重新处理未完成块 | 重定向 |
| POST | `/knowledge-graphs/materials/<oid:mid>/delete` | 删除资料并回收其独有节点和边 | 重定向 |
| POST | `/knowledge-graphs/materials/<oid:mid>/archive` | 把已建图资料的源文件移入归档目录，保留建图历史 | 重定向 |
| POST | `/knowledge-graphs/materials/<oid:mid>/restore` | 把已归档资料的源文件还原回 uploads | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/materials/bulk-archive` | 批量归档资料；表单 `material_ids` 多选，整体事务一致 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/materials/bulk-restore` | 批量还原已归档资料；表单 `material_ids` 多选 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/edit` | 修改名称和说明；表单 `name/description` | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/delete` | 删除整张图谱、关联和原始文件 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/edges/<oid:eid>/reverse` | 反向前置关系；会成环则拒绝，重复边自动合并 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/edges/<oid:eid>/delete` | 删除一条关系边 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/audit` | 运行 AI 图谱体检并保存建议 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/audit/<oid:aid>/apply` | 应用体检建议并保存应用前快照 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/audit/<oid:aid>/rollback` | 从快照回滚已应用的建议 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/audit/<oid:aid>/discard` | 忽略一次体检结果 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/dedup` | 异步运行智能去重并保存合并簇建议；候选组并发判定并逐组记录进度 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/dedup/<oid:did>/resume` | 从断点继续未完成的候选组，已完成组复用结果 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/dedup/<oid:did>/apply` | 应用所选去重合并簇并保存应用前快照；表单 `keep_ids` 为保留的簇 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/dedup/<oid:did>/rollback` | 从快照回滚最近一次已应用的去重 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/dedup/<oid:did>/discard` | 忽略一次去重结果 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/categories/analyze` | 异步分析并预览分类重构建议 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/categories/<oid:mid>/apply` | 应用所选分类映射；表单 `selected` 为所选映射索引 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/categories/<oid:mid>/rollback` | 从应用前快照回滚分类重构 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/categories/<oid:mid>/discard` | 忽略一次待处理的分类重构建议 | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/members` | 新增或调整协作老师；表单 `user_id/role` | 重定向 |
| POST | `/knowledge-graphs/<oid:gid>/members/<oid:uid>/remove` | 移除协作老师 | 重定向 |
| POST | `/course/<oid:cid>/knowledge-graphs` | 整体替换课程关联；表单 `graph_ids` 可多选 | 重定向 |

迁移包（`format=gradelogy-kg`, `version=2`）除 `data.json`、`manifest.json` 和 `files/` 下的原始资料外，还会写入：

- `metadata.json`：结构化元数据，包含学科/学段、各表数量、关系类型及方向、字段释义、出处约定和导入建议，且有意省略原图谱名称；
- `README.md`：面向人与大语言模型的自然语言说明，解释包结构、关系语义、关键字段以及重建图谱的最小步骤。

导入仍兼容 `version=1` 的旧包；新包缺少这两个说明文件时也允许导入。

独立图谱包的 `governance` 包含分类、去重、无关性、成环治理及去重组；`usage` 包含相关 AI 操作和请求明细。两种导出范围均保留这些历史及 `kg_audits`。导入会重映射 ID；历史快照不能不经校验直接回滚，建议重新生成治理建议。包可能包含账号/业务载荷等信息，分享前检查。

`scope=graph` 去除原始资料、文本块和协作成员，节点/边 `source_materials` 清空；但保留体检、治理和用量。它可重建结构及相关历史，不能恢复教材证据文件，不能直接当作匿名纯图分享。由 cn-math-taxonomy 转换器新生成的包没有既有治理/用量，因此这些段为空。

### 6.2 建图状态 JSON

请求：

```http
GET /knowledge-graphs/<oid:gid>/status.json
```

只展开某份资料的 AI Request 时：

```http
GET /knowledge-graphs/<oid:gid>/status.json?material_id=42
```

`material_id` 必须属于当前图谱，否则返回 404。未传该参数时不加载请求历史，避免轮询传输不必要的数据。

典型响应结构：

```json
{
  "counts": {"materials": 4, "nodes": 128, "edges": 236, "chunks": 41},
  "status_counts": {"done": 2, "building": 1, "pending": 1, "failed": 0},
  "building": true,
  "materials": [
    {
      "id": 42,
      "label": "处理中",
      "style": "building",
      "icon": "",
      "error": "",
      "page_count": 18,
      "char_count": 32000,
      "created_at_local": "2026-11-16 08:30",
      "started_at_local": "2026-11-16 08:31",
      "finished_at_local": "",
      "elapsed_text": "3 分 20 秒",
      "chunks": {"total": 12, "pending": 3, "running": 1, "success": 8, "failed": 0},
      "eta_s": 125,
      "eta_text": "2 分 5 秒"
    }
  ],
  "request_material_id": 42,
  "requests": [
    {
      "operation_id": 91,
      "chunk_no": 4,
      "attempt": 1,
      "status": "success",
      "started_at": "2026-11-16 08:33",
      "elapsed_s": 25.1,
      "elapsed_text": "25 秒",
      "prompt_tokens": 3200,
      "completion_tokens": 1100,
      "total_tokens": 4300,
      "finish_reason": "stop",
      "error": ""
    }
  ]
}
```

ETA 取本资料最近 5 个成功 chunk 的实际总耗时中位数，估算待处理块和当前运行块的剩余时间，因此只是“粗估”，不是分布式调度系统的精确承诺。

### 6.3 页面轮询与请求时序

```mermaid
sequenceDiagram
    participant B as 教师浏览器
    participant F as Flask
    participant W as 后台建图线程
    participant D as SQLite
    participant L as OpenAI 兼容模型服务

    B->>F: POST /knowledge-graphs/<gid>/materials
    F->>D: 保存资料、原始文件索引与 chunks
    F->>W: 登记并启动串行建图
    F-->>B: 返回详情页

    loop 每个未完成 chunk
        W->>D: 标记 chunk = running
        W->>D: 写入 AI operation / running request
        W->>L: POST /chat/completions
        L-->>W: concepts + relations + usage
        W->>D: 更新同一请求行并保存 extraction_json
        W->>D: 标记 chunk = success / failed
    end

    W->>D: 汇总抽取结果并幂等合并 nodes / edges
    B->>F: GET status.json（活动任务每 4 秒）
    F->>D: 读取资料、chunk 统计和进度
    F-->>B: counts + status_counts + materials + building
    B->>F: GET status.json?material_id=<id>
    F-->>B: 追加该资料的 AI Request 明细
```

### 6.4 对外模型接口

建图模块本身不监听独立端口。它向外调用教师 AI 配置中的 OpenAI 兼容端点：

```http
POST {api_url}/chat/completions
Authorization: Bearer <api_key>
Content-Type: application/json
```

每个 HTTP 尝试都会记录模型、attempt、状态、耗时、token、finish reason 和错误。管理员 AI 日志与教师端请求明细复用这些记录，不维护两套统计口径。

## 7. 主要内部 Python 接口

| 位置 | 函数 | 职责 |
|---|---|---|
| `utilities/kg_text.py` | `extract_pages(path)` | PDF 按页、Word 按分页符或文本整体抽取 |
| `utilities/kg_text.py` | `chunk_pages(pages)` | 清洗并按约 3000 字分块 |
| `utilities/kg_text.py` | `normalize_concept(name)` | 概念名及别名归一化 |
| `utilities/knowledge_graph.py` | `analyze_batch(...)` | 调用 LLM 并清洗抽取 JSON |
| `utilities/knowledge_graph.py` | `extract_material(...)` | 资料解析、截断和 chunk 持久化 |
| `utilities/knowledge_graph.py` | `build_material(...)` | 逐块续建、保存结果并统一合图 |
| `utilities/knowledge_graph.py` | `merge_extraction(...)` | 节点、别名、关系和出处增量合并，前置关系写前防环 |
| `utilities/knowledge_graph.py` | `prerequisite_reachable(...)` | 递归 CTE 判断前置子图可达性 |
| `utilities/knowledge_graph.py` | `prerequisite_cycles(...)` | 强连通分量找出存量前置环 |
| `utilities/knowledge_graph.py` | `delete_material(...)` | 删除资料并回收独有图元素 |
| `utilities/knowledge_graph.py` | `layered_graph(...)` | 生成前置关系分层数据（详情页已改用知识星系，保留供脚本与测试使用） |
| `utilities/knowledge_graph.py` | `graph_payload(...)` | 汇总全量节点、关系、分类与节点连接度 `degree`，供知识星系接口下发 |
| `utilities/knowledge_graph.py` | `concept_neighbors(...)` | 查询概念直接上下游邻域 |
| `utilities/knowledge_graph.py` | `analyze_graph(...)` | 调用模型生成图谱体检建议 |
| `utilities/knowledge_graph.py` | `validate_audit_suggestions(...)` | 校验建议的 ID、合并冲突和成环风险 |
| `utilities/knowledge_graph.py` | `apply_audit(...)` / `restore_snapshot(...)` | 应用建议与快照回滚 |
| `utilities/kg_dedup.py` | `build_dedup_candidates(...)` / `run_dedup(...)` / `run_dedup_run(...)` | 三路召回疑似重复概念，并发分批送 LLM 判定合并簇；持久化逐组状态与进度，支持断点续跑，汇总后复用体检校验 |
| `utilities/kg_relevance.py` | `analyze_relevance_batch(...)` / `run_relevance_run(...)` / `assemble_relevance_result(...)` | 分批并发识别无关概念，持久化批次进度与断点续跑，汇总待摘除条目 |
| `utilities/knowledge_graph.py` | `analyze_categories(...)` / `validate_category_map(...)` / `apply_category_map(...)` | 分类重构建议、归属校验与应用 |
| `utilities/kg_transfer.py` | `export_graph(..., scope="full"|"graph")` / `import_graph(...)` | 导出完整迁移包或仅图谱包，导入时重建节点、关系与（完整包）资料 |
| `utilities/kg_archive.py` | `archive_material(...)` / `restore_material_archive(...)` / `bulk_archive_materials(...)` | 资料源文件归档/还原与批量事务，解析归档路径 |
| `app.py` | `start_kg_recovery()` | 启动时恢复待建图和建图中资料 |

## 8. 当前边界

1. **单机单进程调度**：串行锁和防重集合都在进程内，不能直接当作多 worker 或多实例分布式队列使用。
2. **轻量邻接表**：适合当前直接上下游、出处和分层查询；不提供 Cypher、Gremlin 或复杂图算法。
3. **首载仍为全量图**：`graph.json` 一次性下发全部节点与边，没有分页或增量版本；`scope.json` 和 `neighbors.json` 已支持局部表格及概念详情查询。接口均依赖登录权限，不是公开 API。
4. **抽取结果需要教学复核**：置信度来自模型自评，不等同于经过教师审核的正确率。
5. **归一化不是完整本体推理**：当前主要解决同名和别名合并，不自动证明两个不同概念在语义上完全等价。
6. **ETA 是经验估算**：模型限流、重试、推理长度和网络状况都可能使实际时间变化。
7. **表空间是估算值**：环境未启用 SQLite `dbstat`，不读取真实页分配，按行内容长度与固定开销推算。
8. **体检不自动落库**：LLM 建议必须经过服务端校验和人工确认；同名合并、孤立节点下线目前也不自动执行。
9. **根因联动尚未闭环**：标签、报告、分析与薄弱点已用图谱，另有前置排序；不在每次判分时注入整图，不把前置缺口当作已证实因果，教师确认和复测反馈仍待完善。
10. **去重不自动合并**：LLM 只给出合并簇建议，必须经服务端校验（ID 归属、冲突、防环）和教师逐簇确认后才应用；应用前保存快照，可回滚。单组模型失败只记录错误、不中断整体。
11. **归档不删建图历史**：归档只移动源文件，`kg_chunks/kg_nodes/kg_edges/kg_materials` 行全部保留；归档文件不进系统备份，可还原。建图中/待建图的资料不允许归档。

## 9. 实现与验证索引

- 建图提示词、抽取、合并、删除和图查询：[utilities/knowledge_graph.py](../utilities/knowledge_graph.py)
- 智能去重（三路召回、并发判定、断点续跑）：[utilities/kg_dedup.py](../utilities/kg_dedup.py)
- 无关性分析（分批并发、断点续跑）：[utilities/kg_relevance.py](../utilities/kg_relevance.py)
- 迁移包导入导出：[utilities/kg_transfer.py](../utilities/kg_transfer.py)
- 报告、横向/纵向分析中的图谱消费：`app.py` 的 `_kg_diagnosis`、`_kg_weakness_chains`、`_student_kg_longitudinal_context`、`_update_student_weak_points`；提示词注入见 [utilities/pdfgrade.py](../utilities/pdfgrade.py)
- 文本抽取、分块和概念归一化：[utilities/kg_text.py](../utilities/kg_text.py)
- Web 路由、后台队列、启动恢复、状态 JSON：[app.py](../app.py)
- SQLite 表结构与启动中断处理：[db.py](../db.py)
- OpenAI 兼容调用、重试和请求事件：[utilities/llm.py](../utilities/llm.py)
- AI operation、usage、token 和费用记录：[ai_usage.py](../ai_usage.py)
- 教师端页面、知识星系容器与轮询：[templates/knowledge_graph.html](../templates/knowledge_graph.html)
- 知识星系前端渲染（层级聚合与下钻、ECharts 力导向、LOD 标签、抽屉、粒子）：[static/kg_echarts.js](../static/kg_echarts.js)
- 概念邻域页面：[templates/knowledge_graph_concept.html](../templates/knowledge_graph_concept.html)
- 单元与路由测试：[tests/test_knowledge_graph.py](../tests/test_knowledge_graph.py)
- 快照转换与种子测试：[tests/test_cn_taxonomy_import.py](../tests/test_cn_taxonomy_import.py)、[tests/test_kg_seed.py](../tests/test_kg_seed.py)
- 热力图/前置排序：[tests/test_learning_extensions.py](../tests/test_learning_extensions.py)
- 面向教师的使用说明：[docs/teacher.md](teacher.md)

### 教师浏览分区（2026-11-18）

详情页默认打开浏览：搜索全部概念的名称、分类与别名，结果可直接进入概念页；星团仍按分类逐层下钻。资料、治理、协作与存储独立分区，构建失败和成环保留可见入口。图形库加载失败时保留搜索与服务端概念列表。快速切换概念不会用旧请求覆盖新详情，关闭抽屉后恢复焦点。

搜索复用一次全量图谱数据请求，新增概念页链接；当前仍有全量传输成本。scope/neighbor 的局部请求不等于按需加载整图，后续优化应分别度量传输、布局和详情延迟。

## 10. 外部知识图谱接入（cn-math-taxonomy）

GradeLogy 可以直接导入外部构建好的知识图谱——只要外部数据能被转换为 GradeLogy 的迁移包格式（`scope=graph` 的 ZIP，含 `data.json` + `manifest.json` + `metadata.json`）。这让 GradeLogy 不必从零开始收集资料建图，就能快速获得一张结构完整的学科知识图谱。

### 10.1 首次启动的内置种子

仓库中保留 `utilities/kg_seed.py` 和 11 学科离线快照，但 `_AUTO_SEED_ENABLED=False`；当前 `initialize_app()` 不会自动导入这些图谱。此开关不是环境变量，重启、`start_workers=False` 或周期任务开关都不会改变状态。需要使用数据时，请用 `utilities/cn_taxonomy_import.py` 转换所需学科迁移包，再由有权限的用户手动导入。

种子函数若经代码显式启用，会优先以首个活跃管理员为 owner，没有时选活跃教师；当前禁用状态下不创建 owner、不导入图谱。

种子函数保留的幂等规则是名称检测，不是版本管理：若将来显式重新启用，任意一张图谱名以 `-CN-Math-Taxonomy` 结尾就会跳过整套；部分失败不会自动补齐，快照升级也不更新。当前自动导入关闭，不能把启动成功理解为已安装任何预置图谱。

手动导入的图谱归当前导入账号所有；教师可浏览/关联，正常模式下修改需协作授权。课程表单提供 9 个常用学科；文件化 Prompt 变体与离线图谱快照的学科范围并非一一对应，关联/学科变更时应人工核对。

### 10.2 cn-math-taxonomy 项目简介

[cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy) 是 xiaoyang111222 维护的
中小学·高中知识图谱。当前仓库快照覆盖 11 个学科、4,234 个知识点、
6,671 条先修关系。上游另外维护题库；本仓库只保存 `topics.json`（知识点）+
`dependencies.json`（先修关系），不包含 `questions/*.json`。本次节点/边数已由离线测试核对，题库规模不由当前快照验证。

数据格式参考 [Marble os-taxonomy](https://github.com/withmarbleapp/os-taxonomy)，
采用「topic → dependencies」的 DAG 模式，每条边有 `hard`/`soft` 强度。

**授权**：CC BY-NC 4.0（非商业免费使用并署名；商业使用需单独授权）。
完整授权文本见仓库 `LICENSE` 文件。

### 10.3 转换为 GradeLogy 迁移包

GradeLogy 提供转换工具 `utilities/cn_taxonomy_import.py`，读取 cn-math-taxonomy
的 topics.json 和 dependencies.json，按学科 id 前缀（如 `cnm_`=数学、`cne_`=英语、
`cnk_`=化学等，共 11 个学科）拆分，为每个学科生成一个独立的 GradeLogy 迁移包。

核心转换逻辑：

| cn-math-taxonomy 字段 | GradeLogy 目标字段 | 处理方式 |
|---|---|---|
| `topics[].name` | `kg_nodes.name` / `normalized` | 保留名称；normalized 做全角 ASCII 转半角、去空白、小写 |
| `topics[].domain + grade + semester + chapter` | `kg_nodes.category` | 用 ` · ` 拼接保留完整分层 |
| `topics[].description + mastery_criteria + diagnostic_question` | `kg_nodes.definition` | 三段合并 |
| `topics[].standards[].confidence` | `kg_nodes.confidence` | `exact`→1.0, `partial`→0.6, 无 standards→0.8 |
| `dependencies[].prerequisiteId → topicId` | `kg_edges.src_id → dst_id` | 先分配整数 id 再替换引用 |
| `dependencies[].strength` | `kg_edges.confidence` | `hard`→1.0, `soft`→0.6 |
| `dependencies[].reason` | `kg_edges.evidence` | 直接取 |

转换脚本自动处理的边界情况：

- **跨学科边过滤**：cn-math-taxonomy 的 dependencies.json 共 6,671 条边，
  其中 10 条跨学科（两端 topic id 前缀不同）。转换时按学科分组后，只保留
  两端都在本科目内的边，避免跨学科图谱。
- **normalized 去重**：同一图谱内 `UNIQUE(graph_id, normalized)` 约束严格。
  转换时自动检测重复，第二个重复节点加 `#序号` 后缀消歧。
- **原始 topic id 到整数 id 的映射**：cn-math-taxonomy 用字符串 id
  （如 `cnm_221`），GradeLogy 用自增整数。转换脚本先分配整数 id，
  再替换所有 dependencies 引用。

同源/目标/关系的重复边只保留首条；转换不提供增量更新或完整图谱质量证明。`category` 当前用 ` · ` 拼接，而知识星系按 `/` 分层，不能声称导入后自动按年级/章节层层下钻；需要时先用分类重构调整。

```bash
.venv/bin/python utilities/cn_taxonomy_import.py \
  --topics third_party/cn-math-taxonomy/topics.json \
  --deps third_party/cn-math-taxonomy/dependencies.json \
  --output kg-import-zips --source-version v2026.11.27

# 只转换数学和英语：重复 --prefix，不是一次参数后写两个前缀
.venv/bin/python utilities/cn_taxonomy_import.py \
  --topics third_party/cn-math-taxonomy/topics.json \
  --deps third_party/cn-math-taxonomy/dependencies.json \
  --output kg-import-zips --prefix cnm --prefix cne
```

改映射用 `--prefix-override cnm=数学`，不是 `--prefix cnm=数学`。

### 10.4 11 学科迁移包产出

| 学科 | 原始前缀 | 节点 | 边 | ZIP 大小 |
|---|---|---|---|---|
| 数学 | cnm | 883 | 1,484 | 149.6 KB |
| 语文 | cnc | 827 | 1,148 | 134.5 KB |
| 英语 | cne | 791 | 1,028 | 99.4 KB |
| 物理 | cnp | 269 | 637 | 70.3 KB |
| 化学 | cnk | 147 | 285 | 32.6 KB |
| 生物 | cnb | 201 | 342 | 61.1 KB |
| 历史 | cnh | 254 | 513 | 70.5 KB |
| 地理 | cng | 178 | 302 | 49.4 KB |
| 道德与法治 | cnd | 269 | 386 | 72.6 KB |
| 科学 | cns | 262 | 294 | 34.4 KB |
| 思想政治 | cnz | 153 | 242 | 48.2 KB |

上述节点/边是当前快照计数，共 4,234 节点、6,661 条图内边；ZIP 大小仅是历史参考，元数据和压缩版本会改变体积。

每个 ZIP 内部结构：

```
<学科>-CN-Math-Taxonomy.zip
├── data.json        # graph + materials + nodes + edges + audits + members + governance + usage
├── manifest.json    # format=gradelogy-kg, version=2, scope=graph
├── metadata.json    # 面向 LLM 的元数据（学科、来源、关系语义、字段映射）
└── README.md        # 面向人的说明（转换说明、授权、导入注意事项）
```

`scope=graph` 表示只导出节点和边，不含原始资料（cn-math-taxonomy 本身没有资料文件）。
所有节点的 `source_materials` 字段为空字符串。

### 10.5 导入到 GradeLogy

GradeLogy 已有成熟的迁移包导入链路（`utilities/kg_transfer.py` 的
`import_graph` 函数，对应 HTTP 路由 `POST /knowledge-graphs/import`），
转换后的 11 个 ZIP 可以：

1. 直接在 GradeLogy 知识图谱页面逐个上传导入；
2. 或用 Python 批量调 `import_graph`（传入 SQLite 连接、ZIP 路径、upload_dir、
   owner_id 和图谱名称）。

`import_graph` 的流程是：校验包结构 → 建 `knowledge_graphs` 记录 →
重映射 id 写入 `kg_nodes` / `kg_edges` → 落盘。整包事务，失败自动回滚。

### 10.6 导入后在 GradeLogy 中的消费

导入后的 cn-math-taxonomy 图谱和 GradeLogy 自行生成的图谱在消费链路上**完全一致**，
可以直接用于：

- **课程关联**：课程 → 关联学科知识图谱（同课程同图谱约束满足）
- **知识点标签匹配**：批改后标签精确匹配到节点 → 沿先修边追溯前置
- **薄弱点写入**：讲次发布/撤回或人工复核触发重算，匹配到节点后写入 `student_weak_points`；仅保存范围不生成 AI 标签
- **星图渲染**：知识星系直接可视化，按 `category` 分层星团聚合首屏渲染

### 10.7 版本更新策略

cn-math-taxonomy 按日期发布版本（`v2026.11.27` 即打包日期）。更新步骤：

1. 导出系统备份与旧图谱包，记录课程关联和手工标签绑定；保留旧图谱。
2. 获取匹配版本的 topics/dependencies，记录来源、授权与版本；转换到独立目录并验证计数/关键前置链。
3. 导入为**另一张新图谱**，核对后逐课程切换关联并重新检查/绑定标签；`import_graph` 不会覆盖或更新原图。
4. 确认备份与新图消费都正确后，再由有管理权限的人决定是否退役旧图。不要先删旧图再验证新包。

当前自动种子导入关闭。即使以后显式重新启用，种子名称后缀也只防止重复导入、不记录升级版本；不能靠修改 SNAPSHOT.json 或重启完成上述迁移。

项目内保留的原始数据快照位于 `third_party/cn-math-taxonomy/`，
随转换脚本一起纳入 git 管理。版本信息记录在该目录的 `SNAPSHOT.json`。

### 10.8 边界与风险

| 事项 | 说明 |
|---|---|
| **source_materials 为空** | cn-math-taxonomy 没有原始 PDF 材料，导入后 `kg_nodes.source_materials` 全为空。GradeLogy 的「图谱体检」中涉及材料溯源的入口不可用 |
| **题库未接入** | 当前仓库快照及转换器只处理 topics/dependencies，不转换上游题库，也没有图谱题库专用数据模型 |
| **跨学科边已过滤** | 原始 10 条跨学科边（6,671 条中）在转换时被跳过，不会出现在任何图谱里 |
| **知识点匹配率** | 核心消费按本页 2.1 的手工绑定/精确/归一化/包含/相似度链路；转换包不自带别名，热力图另用精确匹配。应分别抽检，不能保证所有图表匹配率一致 |
| **数据准确性** | cn-math-taxonomy 的知识点拆分粒度、先修关系（hard/soft）由作者按课标与教材构建，未经过 GradeLogy 侧教师审核。首次用于批量薄弱点诊断前，建议教师逐科目抽查关键链 |
| **授权继承** | 导入后的数据库记录（`kg_nodes` / `kg_edges` 及其快照）继承 CC BY-NC 4.0，商业使用需联系原作者。GradeLogy 代码本身不受影响 |
