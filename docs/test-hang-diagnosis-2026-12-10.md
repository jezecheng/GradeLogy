# 考试分析测试卡顿诊断（2026-12-10）

基线：`feat/multi-subject-phase1` / `5504623`，当前本地工作树。只使用隔离合成数据库与 mock 模型；未访问生产、未调用真实 AI。下文先保留修复前的诊断证据，末节记录后续业务修复与验证。

## 结论

卡顿是**异常驱动的无限重试循环**，不是已经证明的数据库死锁或 Gemini 超时：

1. `app.py:_exam_analyze_ready()` 将 `process_group()` 提交给 `ThreadPoolExecutor`。新工作线程不会自动继承 Flask 应用上下文。
2. `process_group()` 在模型调用之前执行 `tracker.progress()`；它经 `ExamStageTracker._log()` 调用 `ai_usage._log_ai_progress()`，后者使用 Flask `g` / `get_db()` 写进度。
3. 此处抛出 `RuntimeError: Working outside of application context`，且进度调用位于局部模型调用的 `try` 之外，因此整个 future 失败，模型 mock 还未执行。
4. 主线程 `future.result()` 捕获异常后将 `group_results` 设为 `[]`。更新 `visited`、失败数和题目状态的逻辑都位于结果遍历中，因此这些逻辑没有执行。
5. 下一轮 `while True` 中两道题仍是 ready 且未 visited，再次创建线程池执行同样代码。重复异常、线程创建和日志写入不停发生，测试请求不返回。

相关调用链：

```text
test_batch_confirm_unlocks_low_confidence_questions
  -> exam_scope_confirm
  -> _queue_exam_analysis
  -> SyncAiTaskQueue.submit -> runner
  -> _exam_analyze_ready
     -> ThreadPoolExecutor -> process_group
        -> tracker.progress -> _log_ai_progress -> get_db -> Flask g
           RuntimeError: Working outside of application context
     -> except: group_results = []
     -> visited 不变 -> 同一批题目重新执行
```

`d1c27fa` 将原串行 `process_group()` 调用改为线程池，并增加 `group_results=[]` 的异常分支；当前变更没有为其原有进度数据库写入传递应用上下文。虽然注释称“DB 写回在主线程”，进度回调也是数据库写入，不满足这个假设。

## 复现与对照证据

- `test_exam_analysis.py` 共收集 52 项；详细运行前 40 项结束后卡在 `ExamAnalysisWorkflowTest::test_batch_confirm_unlocks_low_confidence_questions`。
- 新诊断入口用 `--hang-dump-after 2 --hang-timeout 6`：输出线程栈，随后按本地期限以 124 退出。主线程栈在异常日志处理/`_exam_analyze_ready()` 循环中，记录反复出现相同 `parent=q0/q1` 上下文异常。
- 临时对照实验只在测试进程内将 `ExamStageTracker.progress()` 换成不读写数据库的观察回调，未改源码或测试断言。同一用例 **1 passed in 0.20s**，原有模型调用次数与题目确认断言均通过；四次 worker 进度回调的 `has_app_context()` 全为 False，后续主线程回调为 True。
- 这证明最先阻断模型调用的是 worker 进度回调；无限循环由异常分支不更新处理状态共同造成。临时禁用进度仅用于诊断，不是修复方案。

诊断模式的使用方法见[测试指南](testing.md#卡住时先捕获线程栈不反复延长等待)。初次开启实时日志时出现大量重复异常，最终诊断入口已改为捕获普通输出，避免刷屏。

## 最初的修复建议

1. 明确线程边界：要么把进度写入放回主线程，要么为 worker 显式创建正确应用的上下文和独立连接；不得跨线程复用同一 SQLite 连接。`_upload_dir()`、配置和 usage hook 也应按同一边界审查，否则可能回退到错误应用的全局路径。
2. future 的异常不能变成无声空结果：为该组每个 `(key, signature)` 记录一次失败/已尝试，或让当前分析任务明确失败并退出。不能在无任何状态变化时无期限重试。
3. 补回归：带真实进度回调的多组分析、worker 异常终止、单组失败不重复请求、独立应用路径/配置隔离和进度写入可靠性。
4. 修复后先跑此单用例与完整考试分析模块，再按[测试指南](testing.md)运行全量套件；最初诊断时尚未有修复后全量结果。

## 后续修复与验证

用户要求继续后，已在 `app.py:_exam_analyze_ready()` 实施：

- 在调度线程捕获所属 Flask 应用和附件路径；每个模型工作线程显式创建该应用的独立上下文。配置、图片读取与用量 hook 使用正确实例，SQLite 连接不跨线程共享，工作线程上下文结束后关闭连接。
- 将共享 `ExamStageTracker.progress()` 调用全部放回调度线程，避免进度读改写并发丢失；模型请求仍使用母题线程池并发。
- 提交任务时就登记本轮已尝试的 `(key, signature)`；未改变的失败输入不会再次提交，显式强制重生成也不例外。真正改变的输入仍可在后续检查中处理。
- future 的意外异常转换为该组每个小问的失败结果，保存失败原因并保留原有元数据；其它成功题组照常写回，全部失败时操作明确结束为 failed。

新增四项回归覆盖真实进度回调、并发 rendezvous、正确实例的图片/配置/用量写入、意外 worker 异常、全部组失败，以及批量返回畸形数据。异常回归用有界来源检查将潜在无限循环变为快速断言失败，不依赖无限等待。

已运行 `.venv/bin/python scripts/run_tests.py --debug-hang --hang-dump-after 10 --hang-timeout 60 tests/test_exam_analysis.py --tb=short`：**56 passed，25 subtests passed，2.28 秒**。原卡顿用例通过，没有禁用真实进度回调或将模型改为串行。并发/原卡顿/强制失败输入三项用例重复五轮全部通过（每轮 0.44–0.45 秒，不计为新增 15 个独立测试）。

首次完整回归已正常结束：**1485 passed，3 failed，162 subtests passed，230.47 秒**。三个失败均位于 `tests/test_kg_seed.py`，原因是已有代码关闭自动种子导入，而旧测试未显式开启待验证的导入分支，与考试并发修复无关。

随后仅修正种子测试前置条件：以 `enabled_seed` fixture 显式开启导入分支，保留全部原有导入/失败/清理断言，并新增默认关闭、重复初始化不导入的回归。没有恢复生产自动种子。种子、考试分析与文档合跑：**99 passed，25 subtests passed，3.12 秒**。

最终完整验证命令：`.venv/bin/python scripts/run_tests.py --debug-hang --hang-dump-after 30 --hang-timeout 600 --runxfail -q --tb=short`。结果：**1489 passed，162 subtests passed，226.15 秒（3 分 46 秒）**；无失败、xfail 或跳过，未触发卡顿超时终止。`git diff --check`、相关 Python 编译和 `pip check` 通过；未提交、推送或部署，原有工作区资料保留。
