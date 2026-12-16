# 学生 Workspace：Gemini 风格多图解题与顺滑流式改造计划

日期：2026-12-16（进度更新）
分支：`feat/multi-subject-phase1`
规划基线：`57c2cf9`
状态：P0–P3 的一图一道题主流程已实现；P4 完成了 9 次经授权 A/B 和 1 次在 `:7000` 第二套生产实例上的真实默认模式请求，但盲测与反向代理/SSE buffering 审计未完成；P5 的主要 mock/synthetic UI 验收及 `:5000` 生产部署已完成。`main` 目前为 `1481564`，feature 分支为 `156332e`；最新干净 worktree 全量测试为 2018 passed、172 subtests passed。`:5000` 健康检查为 200，静态资源已包含多图调度器；`:7000` 登录态已确认多图 DOM flag 为 `1`。产品多图开关在两套 Compose 中均设为开启，测试思考模式门控保持关闭；两套生产配置对齐修改正在部署。

## 1. 目标

让学生在一个 Gemini 风格的统一 composer 中一次添加多张题图、一次发送，并能分别看到每道题的识别、等待、公开解答流、完成或失败状态。交互应短、可预期、可停止；选择/拖入图片不触发模型，点击发送才授权分析。

对齐 Gemini 可见的交互模式，不复制其内部实现、模型答案或私有推理。保留 GradeLogy 的学习数据权限、错题本二次确认和“不保存题图”边界。

## 2. 研究依据与结论

### 2.1 Gemini 网页的文件交互

- [Gemini Apps Help：Attach & analyze files](https://support.google.com/gemini/answer/14903178?hl=en) 描述在同一个 prompt 中添加文件；网页端最多可加 **10 个文件（视可用性而定）**。官方说明还列出非视频文件的大小上限为 100 MB，视频另有大小/时长限制。
- [Gemini Apps limits & feature availability](https://support.google.com/gemini/answer/16275805?hl=en) 说明可用量、功能和上下文额度依套餐/可用性变化，不能把一个静态额度当成长期服务承诺。
- 对 GradeLogy 的启示：**一次提交多图是 UI/产品动作**，不要求底层一定是一次模型调用；附件应在同一 composer 内预览，任务状态进入消息区，而不是展开第二块大面板。

### 2.2 DeepSeek 图片和流式协议

- [DeepSeek Vision 文档](https://api-docs.deepseek.com/guides/vision) 说明 `deepseek-flash` 支持图片与文本混合的 content parts，并明确支持多图；接口文档给出高于产品 UI 所需的技术上限。其 inline 图片仍受单图、请求体和总大小限制。Files API 能复用上传文件，但会改变图片是否被远端保留的隐私假设。
- [Chat Completions API](https://api-docs.deepseek.com/api/create-chat-completion) 说明 `stream: true` 时以 SSE 返回 partial deltas。
- [Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode) 说明 thinking 默认开启、默认 effort 为 high；`reasoning_content` 与最终 `content` 分开返回。官方提供禁用 thinking 或降低 effort 的参数，但切换前必须验证数学正确率。
- 这能解释“已连接流，但很久没有公开答案”：SSE 已建立不等于公开答案 token 已生成。不能将 reasoning/CoT 转发给学生；应立即显示明确的公开状态，并另测 `first_reasoning_ms`、`first_answer_delta_ms`。

### 2.3 长耗时任务的用户反馈

- [Nielsen Norman Group：Visibility of System Status](https://www.nngroup.com/articles/visibility-system-status/) 建议持续、及时地向用户反馈状态；对耗时操作，进度反馈能减少重复操作和不确定感。
- GradeLogy 已加入消息区等待卡、15 秒等待时长提示；本轮在本机隔离合成服务中验证了批次卡、首公开 delta、逐题失败/停止和不保存图片历史。真实 gateway 的长等待行为仍未请求验证。

## 3. 当前代码与实测边界

### 已有能力

- `templates/_assistant.html` / `static/student_assistant_home.css`：学生页已改成单一紧凑 composer；题图缩略图行内显示；移除底部“解题/练习/分析”快捷分类和旧式大块图片预览面板。
- `static/assistant.js`：普通对话、单图分析均有 SSE 读取、停止和公开正文增量；拖图不自动选择 `@图片解题`。
- `utilities/llm.py`：请求设置 `stream=true`；仅向前端输出公开 `content`，忽略 provider `reasoning_content`。
- `utilities/student_image_solver.py`：单图 JSON 字段解析器可增量输出 `answer` / `solution`，并记录传输、首个 reasoning / answer / solution 时间。
- `app.py`：单图 `/student/assistant/image-solve` SSE 路由；草稿签名与错题保存保持独立确认。

### 尚未实现

- 上传控件和前端状态仍只有一个文件（如 `imageFile` / `imageObjectUrl`）；路由和 solver 以单个 `file` / `image_bytes` 为输入。
- 没有 batch id / image id，也没有每图独立排队、完成、失败、重试、取消及答案归属。
- 不能把多页标为“同一道题”，也不能在同一批里把多张图分别当成多道题。
- 已有浏览器合成 SSE 验证证明前端可以在 `complete` 前显示测试 delta；此前一次真实请求总耗时约 78.8 秒，用户确认首个可读答案约一分钟后才出现、随后逐段显示。未获授权不再发起真实模型调用。

## 4. 推荐产品决策

### 默认语义

1. **默认一张图 = 一道独立题**，一次点击“发送”后创建 N 个独立 image job，并按原上传顺序显示结果。
2. 多张图若是**同一道题的连续页面**，允许用户选中若干缩略图并执行“合并为一道题”；这些图作为一个有序输入组，不分开判题。
3. 选图、拖放、粘贴和本机压缩只准备附件，不调用模型。发送一次时清楚显示将处理几题、预计有几次 AI 分析；不自动重试收费请求。

### 批量请求策略

- **独立题默认每图一个模型调用、并发上限 2**：便于逐题流式、独立停止/重试和错误隔离；UI 应清楚显示 N 道题可能产生 N 次调用/计费。
- **同题多页使用一个模型调用**：按上传顺序附带多图，并明确页码/题干关系。
- DeepSeek 技术上限不是产品目标。建议首版最多 10 张；每图类型/像素受当前本机优化和服务器限制；增加一个**批次合计大小**上限，使图片 base64 编码、文本和 JSON 后仍低于 gateway 请求体限制。文件/API 上限由运行时配置取最小值；上线前通过测试网关验证，不把官方上限直接视为本项目上限。
- 首版避免用 Files API 长期保存题图，除非明确验证 provider 留存/删除机制并重新评审隐私要求。历史仍只保存文字和答案，不存原图、base64、blob URL 或上传凭证。

## 5. 分阶段实施

### P0：provider 契约与基线指标（先做，不发生产请求）

- [x] 查阅并记录 Gemini / DeepSeek 官方接口的公开文件数、大小、图片 parts 与 streaming 能力限制；不把 API 硬上限当作产品上限。
- [ ] 记录当前实际 endpoint、模型 ID、gateway 是否转发 `stream=true`、多图 content parts、thinking / reasoning effort 参数及 SSE flush 行为；模型页面标签不能替代协议验证。
- [x] 用 fake provider 契约测试两张有序图片经 `messages[].content[]` 发出并收到 SSE deltas；其余 status/delta/error/complete、JSON fallback、reasoning-only 与断开场景沿用现有测试。
- [ ] 把 fake provider 契约扩充至 1/10 张图、图像顺序/混合分组及 request body aggregate 限制。
- [ ] 建立安全指标：`preprocess_ms`、上传字节/图数、请求开始、SSE 首字节、首 reasoning、首公开 delta、每题完成、取消/错误。只记录模型/状态/时间/字节数/令牌数，不记题图、prompt、答案正文或 CoT。
- [ ] 在非生产环境用 mock 和 synthetic images 验证；真实 gateway A/B 需用户明确授权并说明费用。

**Gate：**兼容 endpoint 能准确确认是否接收多图和流式；此时尚不更换模型、不更改默认思考参数。

### P1：多附件 composer

- [x] 增加受 `STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED` 控制的多文件输入；默认关闭，直到 P2/P3 的后端和流式 UI 可用。
- [x] 选择、拖放、粘贴统一进入本机准备路径；选择时不触发模型。
- [x] 同一 composer 内以有序小缩略图、序号、移除、拖动/Alt+方向键排序显示；显示 `N/10` 和本机压缩进度。
- [x] 校验 MIME、单图限制和 30 MiB（或更严 workspace 限制）的批次压缩后总量；文件与对象 URL 仅驻留页面内存，不写入 sessionStorage/历史。
- [ ] 对同一题多页提供轻量分组/“合并为一道题”；默认仍是一图一道题。
- [x] 后端逐图 SSE 与 P3 调度完成后，flag 开启时支持批量发送；经用户授权，production Compose 显式开启并已部署；`config.py` 通用默认仍关闭。

**测试：**多选/拖放/粘贴顺序一致；预览全部可读；删除/重排正确；选择时 0 次模型调用；键盘可操作；窄屏附件条可横向滚动而不遮挡输入区。

P1 回归测试确认 `STUDENT_ASSISTANT_MULTI_IMAGE_ENABLED` 未配置时仍走原有单图流程；测试中可将 app config 设为 true 查看多图准备视图。生产 Compose 显式设为 1，配置默认值仍为 0；匿名生产访问无法核验登录态 DOM flag。

### P2：后端逐题身份、配额与隐私边界

- [x] 兼容扩展现有单图 route：允许客户端附带校验过的 `batch_id` / `image_id`；SSE 事件带 `version,image_id,sequence`，旧客户端省略 ID 时仍正常工作。
- [x] 向学生上下文提供每分钟剩余图片分析额度；每个 item 仍计一次现有 AI 尝试，不绕过速率限制、不自动增加额度。
- [x] 每张独立题的签名草稿绑定 student/session/batch/image hash/item id/expiry；每次错题保存仍需原有二次确认。
- [x] 图像 binary、base64 和 provider Files API ID 不进入会话消息、日志、错误响应或操作审计正文。历史保留“图片未保留”和题目文字/答案。

**测试：**旧单图请求向后兼容；跨学生访问、CSRF、超限、无效 item id、坏 MIME、剩余额度、签名草稿 item id、history storage 无图。

P2 当前采用“每个图片 item 复用现有单图 SSE endpoint”的兼容策略，不新增接收多文件的 route；前端 P3 批次调度器负责同一 `batch_id` 下为每张图分配不同 `image_id`。实际 gateway 对高并发的限速仍须后续 staging 验证。

### P3：每题流式调度与前端任务状态

- [x] 前端按图片创建 job，并以 `batch_id,image_id` 调用现有单图 SSE route；逐图显示 status、answer/solution delta、complete/error，历史只保留文字及序号。
- [x] 批次只启动上下文返回的每分钟剩余额度；超出的题图留在 composer；后端以原子额度预留避免并发绕过默认每分钟 3 次限制。
- [x] 单图 job 使用独立 AbortController；“停止本题”仅取消该项，“停止全部”取消在途/排队项。失败隔离且可单独重试，不自动重发收费请求。
- [x] 独立题最多并发 2，其余显式排队；每个 image id 更新自己的状态卡，结果标注原始顺序，允许乱序完成。
- [x] 每题即刻显示排队/等待状态；15 秒后更新等待时间；公开 delta 到达后显示答案/步骤流，完成后保持展开。
- [ ] 同题多页作为一个 job，按上传次序提供图片引用；首版不承诺模型一定能推断页面顺序，提供页面排序控件。

**测试：**通过合成 delayed SSE、并发额度预留、历史图像负载过滤及前端调度/停止/逐题关联合同测试；另在 QA 浏览器 mock 流中看到第二题先于第一题完成、15 秒等待文案可见，且 stop 控件可用。真实代理断开与 30 秒视觉节奏仍未完整复核。

### P4：首 token 延迟与推理模式评估

- [x] 分别记录 `upstream_sse_open_ms`、`first_answer_delta_ms` / `first_solution_delta_ms`，并在上游 SSE 建立时向用户显示“等待首段公开解答”；不把首 status/首 reasoning 说成首字。
- [ ] 对当前 `deepseek/deepseek-flash` QA endpoint 用独立数学题集做盲测后，再决定是否提供快速/准确档。已完成非盲 exploratory A/B（每模式 3 题/请求）：default/high 与 disabled 各 3/3 正确；low 仅 1/3 可解析（另 2 题 JSON 解析失败）；disabled 首公开 delta 中位约 1.91s，default/high 约 4.16s。样本太小且 low 结构化输出不稳定，不改生产默认或新增学生档位。
- [x] 不显示 `reasoning_content`；用可公开的等待语句和阶段提示替代。既有 fake-provider 测试覆盖 CoT 不泄漏。
- [ ] 检查应用服务器、反向代理、压缩和 SSE buffering；周期性心跳只说明连接还活着，不等同于模型在产出答案。

已补充受配置门控的 `default` / `low` / `disabled` 测试思考模式：两套生产默认关闭，最大输出限制 2048 tokens，测试模式请求遇到非 SSE 不会自动发起第二次收费 fallback。按用户授权每模式最多 3 次、总预算 $5 已完成 9 次 exploratory A/B；按公开峰时费率估算约 **$0.0122**（实际 gateway 账单未读取）。另经新增授权，在 `:7000` 第二套生产实例完成一次默认模式合成图片请求；测试思考模式门控已提交关闭。产品多图开关两套生产均开启。

### P5：视觉与交互验收、生产发布

- [ ] 固定同一浏览器 viewport / zoom 完成剩余矩阵（同题多页合并、30 秒持续等待、认证后的生产学生页仍待验收）；桌面和 390px 移动视口模拟已检查空态、4 图及 10 图附件条，10 图可横向滚动且整页无溢出/发送栏遮挡；mock 流验证乱序题目编号和 15 秒等待文案。上述 UI smoke 未发 image-solve 请求，无题图进入会话存储。本机压缩后移除按钮禁用问题已修复。
- [x] 用本机隔离 synthetic SSE 完成主要 UI/DOM 烟测：4 张输入按额度仅发 3 张；题目隔离成功/失败、逐题停止与整批停止；刷新历史不恢复题图；无 console error。未连接真实 gateway。
- [x] 多图功能在 `:7000` 第二套生产实例登录核验 `data-multi-image-enabled=1`；两套生产 Compose 均显式设为 `1`，`config.py` 通用默认仍为关闭。`:5000` 已部署 `1481564`，静态资源包含多图调度器。一次性测试思考模式门控已提交恢复为关闭。
- [x] 全量 pytest、定向测试、JS/Python 静态语法检查通过；最新干净 worktree 全量结果 **2018 passed, 172 subtests passed**，另有 1 条 ZIP 重名 warning。main CI run `49746792610` 和生产部署成功；测试提交 `ed48147` 的 branch CI 成功。离线全量测试不发真实模型请求。
- [ ] 完整乱序/长等待矩阵、同题多页合并及 `:5000` 生产认证态权限/开关核验仍待完成。`:7000` 生产登录态已确认开关；`:5000` 匿名 `/student` 转到登录页，DOM flag 未核验。

**P4/P5 剩余与实测记录（2026-12-16）：**main `1481564` 的 full CI 和 `:5000` 部署成功；feature `ed48147` 的新增测试 CI 成功，全量干净测试为 2018 passed、172 subtests passed。`:5000` `/healthz` 返回 200，`assistant.js` 有多图调度器；匿名 `/student` 转到登录页，故未核验其登录 DOM flag。用户确认 `:7000` 是第二套生产实例；该实例登录态 DOM flag 为 `1`。在 `:7000` 使用 720×240、9,113 字节合成图完成恰好 1 次真实默认模式 SSE 请求：HTTP 200，模型 `deepseek/deepseek-flash`，服务端输出上限 2048 tokens，prompt/completion/reasoning tokens 为 1466/378/175，服务端 latency 2246ms，浏览器首个公开 delta 1914ms，总时长 2386ms。只收集状态、耗时、token 数和事件类型；未读取答案正文、未保存错题/会话，无题图、prompt、答案或 CoT 入日志。实际账单不可读取；调用受用户批准的单次额度和 token 上限约束。测试完成后提交将测试思考模式恢复关闭，并正在更新 `:7000` 生产配置；生产产品开关仍为开启。当前配置修正还会移除 branch workflow 曾临时设置的 `DEBUG_DB_API=1`，使其回到与 main 一样的默认关闭状态。反向代理/SSE buffering、30 秒持续等待矩阵仍未审计；同题多页合并按产品决策留作后续，本阶段仍是一图一道题。

## 6. 关键测试矩阵

| 场景 | 验收要求 |
|---|---|
| 添加 1/2/10 张图 | 选择/拖放/粘贴一致；没有模型请求；缩略图在 composer 内 |
| 点击批量发送 | 每题有确定的 image id、顺序和请求/费用说明；显示队列状态 |
| 首 token 延迟 | 即刻消息区状态；15 秒和 30 秒仍有可读进度及停止入口；不伪装答案流 |
| 逐题流 | 第一题答案在 batch complete 前出现；题目输出不交叉；答案/解析标签保持展开 |
| 一项失败/一项停止 | 其他题继续；可以只重试失败项；停止后不自动重复请求 |
| 同题多页 | 上传顺序可调整；按一组题发送且不误当多题 |
| 隐私 | 会话/日志/浏览器存储无图像 bytes、data URL、blob URL 或 provider 文件 ID |
| 个人错题保存 | 每个 image result 分开、二次确认；沿用原来的权限和有效草稿校验 |
| 响应式 | 10 个缩略图不挡输入、发送/停止/删除按钮；键盘/读屏能识别每题状态 |

## 7. 首版推荐默认值

1. 用户一次最多选 **10 张**；超出时就地提示，而不是静默丢弃。总压缩后请求体按当前 provider/服务器限制设上限并留 base64/JSON 余量。
2. 默认 **一张图一道题**，一次点击启动整批；每题独立请求、并发 2、独立结果与停止。因当前后端每分钟默认最多 3 次图片分析，首版一次实际发送的题数不得超过当前剩余额度，按钮旁明确“最多 N 次 AI 分析”。将配额调高须单独授权。
3. 用户把多张图标成同一道题时，合并为一个多图 request，不额外创建多份答案。
4. 选图不触发 AI；只有发送按钮触发；不自动重试收费请求；不保存题图。
5. first-public-token 未到时，显示可读耗时/状态；只有真实 answer/solution delta 到达后才显示流式正文。

## 8. 本轮参考链接

- [Gemini Apps：Attach & analyze files](https://support.google.com/gemini/answer/14903178?hl=en)
- [Gemini Apps limits & feature availability](https://support.google.com/gemini/answer/16275805?hl=en)
- [DeepSeek API：Vision / multi-image inputs and limits](https://api-docs.deepseek.com/guides/vision)
- [DeepSeek API：Chat Completions streaming](https://api-docs.deepseek.com/api/create-chat-completion)
- [DeepSeek API：Thinking mode defaults and controls](https://api-docs.deepseek.com/guides/thinking_mode)
- [DeepSeek API：模型与定价](https://api-docs.deepseek.com/quick_start/pricing)（2026-12-16 核对，用于 QA 预算估算；实际 gateway 费率仍须核实）
- [Nielsen Norman Group：Visibility of System Status](https://www.nngroup.com/articles/visibility-system-status/)

> 以上资料核对日期为 2026-12-15。Gemini consumer limits、DeepSeek API limits、实际学校 gateway 配置是三层不同限制；实施前必须以测试环境的实际 endpoint/套餐/反向代理配置为准。
