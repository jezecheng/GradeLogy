# LaTeX 工作台与 PDF 服务轻量方案调研

- 日期：2026-12-14
- 状态：研究与方案建议，未实现代码。
- 在线资料在 2026-12-14 查阅；组件许可和版本在接入前仍需再次核对。

## 建议摘要

采用 **CodeMirror 6（源码编辑）+ 现有 KaTeX（快速公式预览）+ 隔离式 Tectonic worker（正式编译 PDF）+ PDF.js（浏览器预览）**。第一版不引入 AI 生成源码，也不把完整 TeX 编译放在主 Flask 请求进程内。

```text
教师 / 学生工作台
  ├─ CodeMirror：源码、模板、错误行定位
  ├─ KaTeX：公式片段即时预览（不是完整文档排版）
  └─ 编译 PDF → 202 job → 隔离的 Tectonic worker
                         └─ 私有短期 PDF artifact → PDF.js 预览 / 下载
```

Tectonic 的 XeTeX/TeXLive 基础适合需要中文字体、公式、图表和完整文档布局的 PDF；PDF.js 已用于浏览器端查看 PDF 的同类场景。KaTeX 继续用于轻量的公式即时预览，避免把局部渲染误称为完整 LaTeX 编译。

## 7000 端单路径 E2E 记录

7000 的 About 面板显示部署版本 `65248c2 · feat/multi-subject-phase1`，与推送提交一致。按用户修正，选用“从系统题库收录错题”分支，没有继续题图 OCR 分支。

一次完整路径：

1. 管理员创建合成教师、合成学生和独立英语课程，只把该学生加入这门测试课程；系统 AI 配置已配置且非演示模式。
2. 学生从嘉定英语一模收录第 32 题到题库错题本；统一错题本显示 1 条“题库收录 / 未掌握”记录，沉浸式题目详情可打开。
3. 从该题上下文打开 Digital Assistant，询问 until 与 when 的区别，成功返回基于当前题目的分步解释。
4. 从同一错题生成 1 道相近难度的语法变式，结果成功并保存到“我的专属题库”。

**模型调用审计**：共 2 次模型请求，均为 `deepseek/deepseek-flash`，均成功；没有手动重试。

| 流程步骤 | 请求 / 用量 | 延迟 | 费用 |
|---|---|---:|---:|
| Digital Assistant | 1 轮；输入 2,540、输出 229、合计 2,769 tokens；工具 `my_library_question` | 服务端日志 1.71 s；浏览器请求 2.723 s | 活动日志不记录货币费用；按同一模型公开价目 ¥1/M 输入、¥4/M 输出估算约 ¥0.00346（约 ¥0.0035） |
| 变式生成 | 1 次请求；输入 857、输出 697、合计 1,554 tokens | AI 用量页 3.8 s；浏览器请求 5.093 s | AI 用量页预估 ¥0.0036 |
| **合计** | **2 次模型请求** | — | **约 ¥0.0071 估算值，非服务商最终账单** |

费用说明：变式生成金额来自 `admin/ai-usage` 的请求快照；助手目前写入 `student_activity_logs`，可查到轮数、token、模型和耗时，但没有货币费用字段，因此按同模型的输入/输出价估算。最终费用以服务商账单为准。

截图（不含凭据）：

- `outputs/phase8-7000-2026-12-14/wrong-notebook.png`
- `outputs/phase8-7000-2026-12-14/wrong-question-assistant-variant.png`

范围说明：本次线上路径覆盖题库收录、统一错题本、题目上下文助手、变式生成与专属题库保存。没有在此线上路径追加 AI 批改、错误确认、个人卡采纳或掌握间隔复习；这些逻辑已由 Phase 4–7 离线集成测试覆盖。曾预备的合成题图在本机浏览器预览阶段提示“图片无法读取”，未提交 OCR 请求；之后按用户要求改走系统题库分支。所有 E2E 凭据均未写入源码、Planning 或截图。

## 组件比较

| 组件 | 合适职责 | 优点 | 限制 / 风险 |
|---|---|---|---|
| **Tectonic** | 正式 LaTeX → PDF worker | XeTeX/TeXLive；Unicode / OpenType；输出 PDF；MIT；bundle/cache 可复用 | 冷启动会下载支持文件并生成格式文件；官方入门文档说明首次 build 可需一两分钟。需要预热 bundle/cache 并限制编译资源 |
| **SwiftLaTeX** | 浏览器内 WASM 编译备选 | PDFTeX/XeTeX WASM；编译在浏览器本地；可不上传源码 | 初次下载 TeX 文件可能较久；WYSIWYG 标注为 WIP；仓库采用 AGPL-3.0，接入前要做许可证评估；不作为首期生产依赖 |
| **KaTeX** | 行内 / 块级数学公式预览 | 快速、适合即时公式反馈；GradeLogy 已有 vendored KaTeX 使用基础 | 不是完整文档/PDF 编译器；只支持其声明的 TeX 子集 |
| **PDF.js** | PDF 页面渲染 | 浏览器端 PDF 解析和 canvas 页面渲染；Apache-2.0 | 是 viewer，不负责生成 PDF |
| **CodeMirror 6** | LaTeX 源码编辑器 | 模块化、可按需组装；MIT | 需要选定/维护 LaTeX 语法高亮与 snippets；首期也可保留纯 textarea 降低包袱 |

## 推荐 MVP 契约

### 用户界面

- 三栏/双栏：左侧模板与文档列表，中间源码，右侧公式预览或 PDF 预览；窄屏切换为 tab。
- 编辑区先支持 `.tex` 主文档和少量安全附件（PNG/JPEG）；保存草稿与“编译 PDF”分离。
- 输入变化时可 debounce 做 KaTeX 公式预览；PDF 仅在显式编译成功后刷新。
- 编译失败显示截断、脱敏的行列诊断，不以部分/旧 PDF 伪装成功。
- 预设作文卷、讲义、答题纸模板；模板限制宏包集合，暂不做任意 Preamble 自动生成。

### 服务边界

- `POST /api/latex/jobs` 接受当前用户有权访问的 document revision；返回 `202 + job_id`。
- worker 以非 root、每任务隔离的临时目录运行固定 Tectonic 命令；不得拼接用户 shell 字符串。
- 首期建议限制：源码 ≤256 KiB、附件总量 ≤10 MiB、PDF ≤20 MiB、页数 ≤50、单次编译墙钟 ≤60 秒、内存/CPU 有硬上限；根据压测再调整。
- 禁用 shell escape；编译容器网络默认关闭；使用预下载、版本固定的 Tectonic bundle，不允许用户触发任意 CTAN URL 下载。
- worker 只读工具链与 bundle，单任务写独立 tmpfs；完成后清理临时源文件，PDF 使用 owner-scoped artifact 授权并设置短期保留期。
- 记录 job 状态、版本、耗时、退出码、PDF 大小；不把 LaTeX 全文、学生答案或完整日志写入普通应用日志。
- PDF.js 仅从同源、短期授权的 artifact endpoint 取文件，保留课程/题目访问控制。

### 安全和质量门槛

- 用户输入、模板、宏、图片路径均为不可信内容；拒绝 `..` 路径、绝对路径、任意网络资源和越权 artifact id。
- KaTeX `trust:false`；给 `maxSize`、`maxExpand` 设有限值；不要把用户 HTML 扩展标记作为可信模板。
- 文件名规范化、内容类型和魔数双重验证；PDF 大小/页数检查；超时和取消需清理 worker 与临时文件。
- 编译服务对相同内容 hash 可复用短期缓存，但缓存 key 必须包含 engine/bundle/template version 和用户隔离范围。
- E2E / 自动化只用合成题与 stub；真实 7000 验收不得顺带测试任意宏包或外网抓取。

## 分阶段建议

1. **轻量预览**：源码 textarea/CodeMirror + 现有 KaTeX，提供数学表达式、表格/题目文本模板；不声称导出了正式 PDF。
2. **隔离 PDF 编译**：Tectonic worker、预热 bundle、job 状态、PDF.js 预览和下载；先内部教师试点。
3. **模板与协作**：修订历史、课程内共享、PDF 版式/页眉/答题区模板、复杂中文字体回归；基于实测评估是否需要 SwiftLaTeX 离线模式。

## 在线资料（官方文档）

- Tectonic 项目与许可证、Unicode、bundle/cache：[tectonic-typesetting.github.io](https://tectonic-typesetting.github.io/en-US/)
- Tectonic 首次构建与缓存说明：[Build Your First Document](https://tectonic-typesetting.github.io/book/latest/getting-started/first-document.html)
- Tectonic bundle CLI：[bundle](https://tectonic-typesetting.github.io/book/latest/v2cli/bundle.html)
- SwiftLaTeX WASM 引擎、CTAN 拉取、WYSIWYG 状态与 AGPL-3.0：[swiftlatex.com](https://www.swiftlatex.com/)、[GitHub README](https://github.com/SwiftLaTeX/SwiftLaTeX)
- KaTeX 支持命令清单：[Supported Functions](https://katex.org/docs/supported.html)；不可信内容安全选项：[Security](https://katex.org/docs/security.html)、[Options](https://katex.org/docs/options.html)
- PDF.js 浏览器 PDF 解析/渲染及 Apache-2.0：[项目主页](https://mozilla.github.io/pdf.js/)、[示例](https://mozilla.github.io/pdf.js/examples/)
- CodeMirror 模块与 API 文档：[codemirror.net](https://codemirror.net/docs/)；MIT 许可证：[codemirror/dev LICENSE](https://github.com/codemirror/dev/blob/main/LICENSE)
