# 考试资料包与 AI 来源履历

## 操作与兼容

考试页「资料包 / AI 履历」或「导出数据包」进入选项页，默认下载轻量用量履历，勾选后才包含原始请求 / 响应。课程的考试区上传 ZIP，新建考试并恢复资料与来源履历。导出与导入本身不发起模型请求、不消耗模型 Token。

- 新格式版本 `1.1`，支持原 `1.0` 包；旧包没有 AI 履历时保持空白，不猜测模型或用量。
- 课程考试导入/导出仍是**单卷格式**，不接受多卷集合。系统题库 ZIP 入口另外支持 `format="gradelogy-exam-batch", version="1.0"` 的集合：根清单 `papers` 指向原样的 1.0/1.1 单卷 ZIP，逐卷独立建卷，不合并 questions。集合版本与内层资料包版本互不替代。
- 本地历史仅查询当前导出教师的 `exam_scope` / `exam_analysis` 操作，包含其题干识别、答案、配图及教学分析请求。学生答卷 `exam_grading`、学生成绩、讲次记录不进资料包。
- 导入履历保存在 `exams.ai_history`，不插入 `ai_operations` / `ai_usage_events`，因此不重复记账、不把外部来源 ID 当成本地 ID、不恢复源后台任务。处理中导出的题目仅作为快照导入。
- 再次导出包含既有来源履历和当前教师在这份考试上新增的本地处理历史。保留原始载荷仍须勾选且有权限。

## ZIP 内容

```text
manifest.json        # version、考试信息、题目、文件引用、ai_summary
ai_history.json      # 逐操作/逐请求元数据与重新计算的用量汇总
exam.pdf             # 原始试卷（如有）
answer.pdf           # 标准答案（如有）
images/              # 附图，唯一前缀避免同名覆盖
ai_payloads/         # 可选：有权限且仍可读取的请求/响应安全副本
```

`manifest.json` 的新增字段：

```json
{
  "version": "1.1",
  "ai_history": "ai_history.json",
  "ai_payloads_included": false,
  "ai_summary": {
    "operation_count": 1,
    "request_count": 1,
    "prompt_tokens": 100,
    "completion_tokens": 25,
    "total_tokens": 125,
    "unknown_usage_count": 0
  }
}
```

完整考试信息、题目及 PDF/图片引用仍由 `utilities/exam_package.py` 定义；上面仅展示新增字段。

系统题库集合可用 `.venv/bin/python scripts/build_exam_batch.py --output batch.zip one.zip two.zip` 制作；可附加已有 `--token-summary summary.csv`，不推算未知用量、不调用 AI、不重写单卷清单。仅把多个 ZIP 压在一起、没有集合根清单的普通总 ZIP 不能直接导入。集合共同安全预算、权限及逐卷失败规则见[系统题库](system-question-bank.md#多卷集合-zip)。

## AI 元数据

`ai_history.json` 的 `format` 为 `gradelogy-exam-ai-history-v1`，操作存于 `operations`：

- 操作：`source` / `source_label`、`source_operation_id`、`operation_type`、配置模型、开始/结束时间、状态、错误和 `events`。源 ID 只用于追溯，不授予本地操作访问权限。
- 请求：源事件 ID、`attempt`、逻辑调用序号 `call_index`、阶段、类型、HTTP 状态、服务商请求 ID、响应模型、耗时、结束原因及错误。
- Token：`prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`、`reasoning_tokens`，未知值为 JSON `null`。原始服务商 `usage` 和计价快照 `pricing` 在可获得时保留。
- `summary` 按实际事件重新计算：请求次数包含重试；各 Token 只累计已知值，并保留总量/输入/输出未知次数。模型汇总优先用响应模型，缺失时用操作配置模型，再缺失则显示未知。包内声明的汇总不能覆盖事件明细。
- `files.request` / `files.response` 可包含 `path`、安全副本的 `size` 和 `sha256`；源请求原始大小/哈希仍是独立元数据，脱敏后的字节可能不同。
- `payload_status` 区分 `included`、`omitted`、`missing`、`restricted`、`not_recorded`。没有保存的原文不会用业务输出重新拼造。

外部工具或当前聊天生成包时，可使用 `operation_type="exam_processing"`，明确 `source_label`。不能获得实际服务商请求 ID、模型或 Token 时留空 / `null`；GradeLogy 不会自动获取 OpenCode 等外部会话的账单。来源履历是源包声明，不是已经过服务商验证的消费证据。

## 原始载荷与权限

本地载荷使用现有 AI 调试安全副本，不读取或打包 API Key 配置表。原文可能包含试卷答案、提示词和图片 base64，不能公开分享。

导入载荷在私有 `AI_DEBUG_DIR/exam_packages/exam_<新考试ID>_<随机值>/` 下压缩存储，文件不进入公开 `uploads/`。下载需教师身份、考试访问权限以及本次导入教师身份；共同教师可以查看来源汇总，不能凭源事件 ID 访问其他教师的原文。导入教师本地上下文 `_import` / `stored_path` 不进入再次导出的 JSON，也不接受包内伪造值。

整站备份携带数据库中的来源元数据，但不包含 `AI_DEBUG_DIR` 载荷。要迁移原文，应导出勾选原始载荷的考试包或单独妥善备份私有目录。教学删除仍遵循当前附件 / 审计保留政策，不能视为对原始载荷的完整擦除。

## 体积、限额与失败处理

只迁移计数、模型和 Token 通常仅增加少量 JSON；真实压缩增量取决于请求数量与服务商附加用量字段。包含图像的完整请求可能达到数 MB 至数百 MB，重复请求 / 重试也分别保留，不能拿元数据的增量估算原始载荷。

选项页展示未压缩元数据及可访问载荷的大小参考，实际 ZIP 体积以下载文件为准。参考值不代表缺失或无权限载荷可以恢复，也不代表新增模型消费。

网页导出通过临时文件生成并流式下载，原始载荷分块解压/压缩，避免把整包和所有图片原文一起堆入内存。直接调用工具函数时默认仍返回 ZIP bytes，传入 `output` 文件可使用同样的文件输出方式。

网页导入直接读取上传临时文件；同一 ZIP 载荷被多个请求引用时只落盘一次，避免通过重复引用放大磁盘占用。请求次数仍按事件计算，不因共享载荷而合并或减少。

- HTTP 上传：`min(MAX_RESTORE_MB, 512)` MB，包含 multipart 开销。
- ZIP 文件和解压总量：各 512 MB；单文件 128 MB；每份 JSON 16 MB；最多 25,000 个 ZIP 成员。
- AI 历史：最多 1,000 个操作 / 10,000 个请求事件。
- 拒绝重复成员名、符号链接、加密/不支持压缩方式、不安全路径、非有限或负数用量、缺失附件及载荷大小/哈希不符。
- 导入先校验，再通过数据库 savepoint 和随机文件目录落盘；失败只回滚本次写入与新文件，不覆盖或丢弃调用方既有变更。

离线回归入口：

```bash
.venv/bin/python scripts/run_tests.py tests/test_exam_package.py tests/test_ai_debug_logs.py -q -ra
```

项目完整验收与真实模型费用验证须按[测试指南](testing.md)单独执行。

可复现的合成体积测量（临时数据、无真实 AI 调用）：

```bash
.venv/bin/python scripts/measure_exam_package.py --requests 100 --image-kib 128
```

本轮样本：100 次请求，每次使用 128 KiB 高熵字节模拟已压缩图片；同一批附件的 ZIP 基线约 128.6 KiB。轻量履历增加 2,109 字节（约 2.1 KB），含原始请求/响应增加约 12.7 MiB。该合成样本的记录相似、压缩率较高，真实请求 ID、错误及服务商附加字段不同会改变结果，不能当作固定上限。测量同时校验私有载荷导入/再导出与本地用量不重复记账。
