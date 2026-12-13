# LaTeX 工作台与 PDF 服务轻量方案调研

- 日期：2026-12-14
- 状态：基于用户补充的体验和 package 扩展要求修订；未实现代码。
- 在线资料在 2026-12-14 查阅；组件许可和版本在接入前仍需再次核对。

## 目标对齐：接近 TeXPage，且可扩展 packages

目标不是只做“一个 LaTeX 文本框加 PDF 导出”，而是接近 TeXPage 的一体化工作台：

```text
文件树 / 大纲 / 模板 / package 面板 | 源码编辑器 | PDF 即时预览
                          └─ 编译日志、错误定位、修订历史
```

TeXPage 官方介绍公开列出云端即时编译、PDF 并排预览、文件大纲、符号/公式/表格工具、版本历史；其说明还列出 XeLaTeX、pdfLaTeX、LuaLaTeX 与按项目选择 TeX Live 版本。用户补充的“未来可自由扩展 packages”意味着后端目标应是**版本化 TeX Live 环境 + 可增量扩展的包层**，不能把包名硬编码为一份静态 allowlist。

推荐技术组合：**CodeMirror 6 + 现有 KaTeX 做公式片段即时预览 + 隔离式 TeX Live worker 做正式编译 + PDF.js 显示 PDF**。这是以 TeXPage 式多引擎与 package 扩展能力优先的目标架构，接受编译 worker 与 package cache 较重。若试点阶段明确只要求 XeLaTeX，Tectonic 自动取 bundle 缺失文件可以作为较轻的过渡实现，但不能宣称等同完整 TeX Live 的引擎/版本/宏包覆盖。第一版不引入 AI 自动改源码，也不在主 Flask 请求进程内编译。

### TeXPage 交互要点与本项目取舍

- **编辑体验**：文件树、语法高亮、命令补全/可复用 snippets、同步滚动的大纲、源码与 PDF 并排、即时编译状态和可定位的日志错误。
- **常用工具**：公式编辑器/实时公式预览、符号选择器、表格生成器；先提供小型符号/表格/公式工具，不复制云协作、Git 同步或 AI 功能。
- **持久化**：项目多文件、自动保存草稿、显式修订/版本；每次 PDF 结果绑定源 revision、engine、TeX Live 版本和 package profile，保证复现。
- **package 扩展**：标准 TeX Live/CTAN 包可按项目 profile 增量添加；允许上传项目自带 `.sty/.cls/.bst` 等源码资产。包解析与安装使用受控镜像和版本化缓存，用户不需要提代码改动即可使用新包。

TeXPage 的公开资料没有描述完整的任意包安装 API/政策，因此以上 package manager 是 GradeLogy 的设计目标，不应声称与 TeXPage 内部实现相同。

## 新增产品流程：母题勾选 → 自动组卷 → Workbench `.tex`

用户补充的核心产物不是临时打印页，而是**可继续编辑、可复现编译的 Workbench 项目**。起点复用学生题库/错题本的母题级选择；目前已有的 `/student/paper-compose` 与 `/student/paper-compose/preview` 会校验学生可见的来源题并渲染临时 HTML 预览，但还不会按题型聚类，也不会创建 Workbench 文件。

### 选择与编排规则

- 学生在统一题库/错题视图中以**母题**为选择单位，列表行显示试卷出处、题号、题型和小问数量；同一母题不因多个小问产生多个顶层选择框。
- 若该母题只收录了部分小问，默认带入这些已收录小问及母题上下文；提供“整道母题 / 当前已收录小问”的批量设置，避免误把未选择的小问自动加入。保留原始小问顺序。
- 组卷时按受控题型自动聚类并加小节标题（如选择、填空、阅读、翻译、其他）；同类题按学生选择的母题顺序稳定排序。题号在聚类后从 1 连续自增，母题内的小问编号保留为子编号，不与顶层题号冲突。
- 每题/小问在生成清单中保留来源类型、来源 ID、原题号/小问 key、内容 hash 和答案版本，便于在 Workbench 侧栏返回来源；变式题保持独立来源标记，不伪装成系统母题。

### Workbench 产物

学生确认后在当前用户私有 Workbench 项目中创建：

```text
exam.tex                 % 仅题目、题型分组、连续题号与作答空间
solutions.tex            % 对应题号的参考答案和解析
assets/                  % 自动复制/裁剪后的题目图片
packages.lock / manifest % engine、TeX Live 版本和 package profile
```

两个 `.tex` 文件共享版本固定的 `preamble`/模板；**试卷和答案解析物理分离**，可独立预览、下载或再次编辑。生成过程只做确定性排版和字段映射，不调用 AI 改写题目或答案；题目缺少答案时保留明确的缺失标记，不猜测补写。图片使用相对路径放进项目 `assets/`，PDF 编译和预览沿用上文 TeX Live worker + PDF.js。

### 图片自动带入与来源安全

- 对系统题库/校内发布的母题图，若当前学生有权查看，自动将相应原题图或页码裁剪图复制到项目并在 `exam.tex` 引用；一个母题只复制一次，共享小问的局部区域不重复嵌入。
- 对作业/自主录题扫描，现有 `app._selected_wrong_question_cards` 特意不把可能带手写答案的 `homework/manual` 原图塞进空白重做卷。此安全边界需保留：先从老师发布快照/母题图提取纯题目图；若只有可能含学生作答的原始扫描，则自动附带前需提供裁剪预览/一次性确认或“排除图片”选择，不能静默把手写答案复印进试卷。
- 图片路径做 owner/source 权限校验、裁剪范围与格式验证；项目只能包含当前学生可见的来源图片。移除来源权限后，已生成的私有项目按明确的快照保留策略处理，不生成公开链接。

### Package 扩展与复现

- 模板会自动声明基本排版依赖；学生仍可在 Workbench package 面板搜索并加入 TeX Live/CTAN package，或上传其项目级 `.sty/.cls`。不把 package 清单永久锁成应用代码中的固定 allowlist。
- package layer 构建在受控镜像和沙箱内执行，完成后以不可变版本 hash 缓存；`packages.lock / manifest` 记录 package 名称/版本、engine、TeX Live version、模板版本与源题 revision。之后重编译可复用相同环境。
- 自由扩包仍需安全边界：不允许编译任务任意出网或运行 shell escape；新增包在隔离包构建任务中下载/审核，编译 worker 仅读取已固定的包层和用户项目附件。

### 与现有实现的集成点与验收

- 复用 `student_wrong_questions.js` 的来源类型 + 母题 ID 选择、`student_wrong_question_routes.py` 的 normalize/ownership boundary 和 `selected_cards` 权限校验；不要再造一套接收客户端自报题干/答案的接口。
- 将现有临时 HTML 组卷设置表改为“创建 Workbench 项目”；创建成功后跳到项目的 `exam.tex`，并显示 sibling `solutions.tex`、生成清单和返回母题链接。
- 验收：跨学生题目拒绝；同母题只生成一个顶层编号；题型顺序稳定；题号连续且子题编号保留；题库图被复制且引用路径有效；敏感原始作答图需要裁剪/确认；答案解析与试卷题号一一对应；新增 package 后复编译成功；原题修订变化可提示 refresh/regenerate，而不静默覆盖学生编辑。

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
| **TeX Live worker（推荐目标）** | 正式多引擎编译与 package 扩展 | CTAN 页面说明其包含 TeX、pdfTeX、XeTeX、LuaTeX 等引擎和广泛宏包；符合 TeXPage 风格的 engine / TeX Live 版本选择 | 完整分发较大（CTAN 页面称 ISO 为数 GB）；需要异步 worker、按需安装、镜像/cache 和资源隔离 |
| **Tectonic（备选 / 原型）** | 快速验证 XeTeX → PDF | 自包含 XeTeX 引擎、自动解析并下载缺少的支持文件、缓存、MIT；冷启动后复用 cache 可更快 | 主引擎是 XeTeX，不能直接提供 TeXPage 页面列出的 pdfLaTeX/LuaLaTeX 选择；package/bundle 行为与完整 TeX Live 不等价，不作“所有 CTAN 包自由可用”承诺 |
| **SwiftLaTeX** | 浏览器内 WASM 编译备选 | PDFTeX/XeTeX WASM；编译在浏览器本地；可不上传源码 | 初次下载 TeX 文件可能较久；WYSIWYG 标注为 WIP；仓库采用 AGPL-3.0，接入前要做许可证评估；不作为首期生产依赖 |
| **KaTeX** | 行内 / 块级数学公式预览 | 快速、适合即时公式反馈；GradeLogy 已有 vendored KaTeX 使用基础 | 不是完整文档/PDF 编译器；只支持其声明的 TeX 子集 |
| **PDF.js** | PDF 页面渲染 | 浏览器端 PDF 解析和 canvas 页面渲染；Apache-2.0 | 是 viewer，不负责生成 PDF |
| **CodeMirror 6** | LaTeX 源码编辑器 | 模块化、可按需组装；MIT；适合先做源码、补全、诊断定位 | 需要选定/维护 LaTeX 语法高亮与 snippets；不是 PDF 引擎 |

TeXPage 自身的公开 release notes 还显示持续演进的 TeX Live 版本、文件树/布局/大纲、公式工具等；这说明“像 TeXPage”应落实为编辑器与 PDF 的紧密工作台，而不只是加一个编译 API。

## 推荐 MVP 契约

### 用户界面

- 三栏/双栏：左侧模板与文档列表，中间源码，右侧公式预览或 PDF 预览；窄屏切换为 tab。
- 编辑区先支持 `.tex` 主文档和少量安全附件（PNG/JPEG）；保存草稿与“编译 PDF”分离。
- 输入变化时可 debounce 做 KaTeX 公式预览；PDF 仅在显式编译成功后刷新。
- 编译失败显示截断、脱敏的行列诊断，不以部分/旧 PDF 伪装成功。
- 预设作文卷、讲义、答题纸模板；模板可给出推荐 package profile，但不能把宏包锁成永久硬编码 allowlist。自由编写 preamble 需要进入隔离 worker 编译并受资源限制。

### 服务边界

- `POST /api/latex/jobs` 接受当前用户有权访问的 document revision、engine、TeX Live version 与 package profile；返回 `202 + job_id`。
- worker 以非 root、每任务隔离的临时目录启动固定 TeX Live toolchain；不得拼接用户 shell 字符串。
- 首期建议限制：源码 ≤256 KiB、附件总量 ≤10 MiB、PDF ≤20 MiB、页数 ≤50、单次编译墙钟 ≤60 秒、内存/CPU 有硬上限；根据压测再调整。
- package profile 使用可版本化的 TeX Live package layer；新 CTAN 包通过受控镜像安装到不可变缓存，不在每个编译请求里直接运行 `tlmgr` 安装，也不硬编码包名 allowlist。用户上传的 package 文件作为项目资产纳入 revision。
- 禁用 shell escape；编译网络默认关闭。包安装任务单独运行且只能连接可信 CTAN mirror；包 layer 构建完成后再交给无网络的编译 worker。
- worker 只读 toolchain 与 package layer，单任务写独立 tmpfs；完成后清理临时源文件，PDF 使用 owner-scoped artifact 授权并设置短期保留期。
- 记录 job 状态、版本、耗时、退出码、PDF 大小；不把 LaTeX 全文、学生答案或完整日志写入普通应用日志。
- PDF.js 仅从同源、短期授权的 artifact endpoint 取文件，保留课程/题目访问控制。

### 安全和质量门槛

- 用户输入、模板、宏、package 源码、图片路径均为不可信内容；拒绝 `..` 路径、绝对路径、任意网络资源和越权 artifact id。
- KaTeX `trust:false`；给 `maxSize`、`maxExpand` 设有限值；不要把用户 HTML 扩展标记作为可信模板。
- 文件名规范化、内容类型和魔数双重验证；PDF 大小/页数检查；超时和取消需清理 worker 与临时文件。
- 编译服务对相同内容 hash 可复用短期缓存，但缓存 key 必须包含 engine/bundle/template version 和用户隔离范围。
- E2E / 自动化只用合成题与 stub；真实 7000 验收不得顺带测试任意宏包或外网抓取。

## 分阶段建议

1. **TeXPage 式编辑器壳**：文件树/大纲 + CodeMirror + 公式/符号/表格工具 + KaTeX 片段预览、模板和手动保存；PDF 编译仍走现有/单独阶段。
2. **完整 PDF worker**：先部署固定 TeX Live version + XeLaTeX 默认 engine，隔离编译、job 状态、日志定位、PDF.js 预览/下载；配 package cache/profile。
3. **自由扩展 packages**：CTAN mirror package layer 构建、用户自带 `.sty/.cls` 项目资产、LuaLaTeX/pdfLaTeX engine 选择、包与 engine 组合兼容表；按版本 pin 并回归中文字体、图表和常用学术模板。
4. **后续协作**：修订历史、课程内共享、PDF 版式/页眉/答题区模板。SwiftLaTeX 仅在明确需要浏览器本地离线编译且许可证评估通过后再评估。

## 在线资料（官方文档）

- Tectonic 项目与许可证、Unicode、bundle/cache：[tectonic-typesetting.github.io](https://tectonic-typesetting.github.io/en-US/)
- Tectonic 首次构建与缓存说明：[Build Your First Document](https://tectonic-typesetting.github.io/book/latest/getting-started/first-document.html)
- Tectonic bundle CLI：[bundle](https://tectonic-typesetting.github.io/book/latest/v2cli/bundle.html)
- SwiftLaTeX WASM 引擎、CTAN 拉取、WYSIWYG 状态与 AGPL-3.0：[swiftlatex.com](https://www.swiftlatex.com/)、[GitHub README](https://github.com/SwiftLaTeX/SwiftLaTeX)
- TeX Live 多引擎、宏包范围和发行包体积：[CTAN TeX Live 条目](https://ctan.org/pkg/texlive)；TeXPage 公开支持的引擎/TeX Live 版本见[产品页](https://texpage.com/)；其编辑器工具见[公式编辑器文档](https://texpage.com/docs/en/features/latex-math/)和[功能更新](https://texpage.com/docs/en/releases/)
- KaTeX 支持命令清单：[Supported Functions](https://katex.org/docs/supported.html)；不可信内容安全选项：[Security](https://katex.org/docs/security.html)、[Options](https://katex.org/docs/options.html)
- PDF.js 浏览器 PDF 解析/渲染及 Apache-2.0：[项目主页](https://mozilla.github.io/pdf.js/)、[示例](https://mozilla.github.io/pdf.js/examples/)
- CodeMirror 模块与 API 文档：[codemirror.net](https://codemirror.net/docs/)；MIT 许可证：[codemirror/dev LICENSE](https://github.com/codemirror/dev/blob/main/LICENSE)
