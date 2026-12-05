# 测试套件 141 个失败修复计划

> **历史基线说明（2026-12-05 补注）**：下文保留 `0756c33` 时的诊断与计划，不表示当前仍有这些失败。`d270173` 的本轮修改前验证为 **604 passed / 133 subtests passed**。当前新增缺陷、补测和发布门槛见[文档与测试审计](../docs/documentation-audit-2026-12-05.md)与[测试指南](../docs/testing.md)，不再以“失败降到个位数”验收。

**日期**: 2026-12-05
**基线 commit**: `0756c33` (feat/multi-subject-phase1 最新)
**当前状态**: 141 failed / 474 passed / 122 subtests passed

## 一、失败分类与根因

| # | 类别 | 数量 | 涉及文件 | 根因 |
|---|------|------|----------|------|
| A | **fixture 间共享全局 DB 路径** | ~60 | test_tag_routes.py(42), test_review_regressions.py(37), test_student_weak_points.py(7), test_exam_uploads.py(4) | 各类 fixture 都调 `app_module.init_db()` 指向 config.DB_PATH，谁最后跑谁破坏 DB，后续 fixture `sqlite3.OperationalError: no such table: users`。**单独跑全过，合跑挂**。 |
| B | **exam_analysis.py 空值防护缺失** | 13 | test_exam_analysis.py | `utilities/exam_analysis.py:367` AI 返回 None 时未检查直接下标 → `TypeError: 'NoneType' object is not subscriptable` |
| C | **test_page_errors.py fixture 未登录** | 24 | test_page_errors.py | fixture 建了 DB 数据但测试 client.get() 时未先登录，AuthGuard 全部返回 302 redirect（断言期望 200/404）。已修完 TypeError + schema NOT NULL，只剩这个。 |
| D | **exam_images KeyError 'stem_image'** | 3 | test_exam_images.py | 旧断言期望 `scope["stem_image"]` 字段名，我们新加的扫描模式可能改了返回结构；需确认是测试过时还是生产代码有回归 |
| E | **预先存在的其它失败** | ~14 | — | 待逐个确认 |

### 验证证据

```bash
# A 类：单跑全过，合跑挂
pytest tests/test_tag_routes.py -x --tb=line    → 42 passed
pytest tests/ -q --tb=no | grep test_tag_routes → 42 failed, 全是 no such table: users

# B 类：单独跑也挂
pytest "tests/test_exam_analysis.py::ExamAnalysisTest::test_analysis_does_not_overwrite_manual_scoring_edits" --tb=short
# → TypeError: 'NoneType' object is not subscriptable
# → /utilities/exam_analysis.py:367
```

## 二、修复顺序（按影响面 + 工作量）

### P0 — exam_analysis.py 空值防护（13 个失败，5 行代码）

**改动**：`utilities/exam_analysis.py:367` 之前的函数返回值检查

```python
# 找到第 367 行附近的代码，在任何 result[xxx] 下标访问之前加：
result = result or {}
if not isinstance(result, dict) or not result:
    return None  # 或 continue，视上下文而定
```

**验证**：跑 `tests/test_exam_analysis.py::ExamAnalysisTest::test_analysis_does_not_overwrite_manual_scoring_edits` 不再 TypeError。

### P1 — 测试 fixture 独立临时库（~60 个失败）

**改动模式**：把以下文件的 fixture 从 `app_module.init_db()` 改成 `db.init_db()` + `tempfile.mkstemp()`：

| 文件 | 当前模式 | 目标模式 |
|------|----------|----------|
| tests/test_tag_routes.py | `app_module.init_db()` | 仿 test_page_errors.py |
| tests/test_review_regressions.py | `a.database.init_db()` | 同上 |
| tests/test_student_weak_points.py | 同上 | 同上 |
| tests/test_exam_uploads.py | 同上 | 同上 |

**参考正确范例**（tests/test_page_errors.py fixture app）：

```python
@pytest.fixture
def app():
    import app as main_app
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    main_app.app.config['TESTING'] = True
    main_app.app.config['DB_PATH'] = db_path
    main_app.app.config['WTF_CSRF_ENABLED'] = False
    with main_app.app.app_context():
        import db
        db.init_db()  # upload_migrator=None, db_path 从 app.config 取
        # ... 补 teacher/student/course/lecture/exam 等种子数据 ...
    yield main_app.app
    os.unlink(db_path)
```

**注意**：
- 不要让 upload_migrator 跑（传 None），测试没上传文件结构
- 每个 fixture 末尾 `os.unlink(db_path)` 清理
- 已有临时库隔离的测试（test_page_errors.py）**不用改**

### P2 — test_page_errors.py 补登录 fixture（24 个 302 → 应变 200）

**改动**：fixture client 增加登录 helper：

```python
@pytest.fixture
def logged_in_client(app):
    client = app.test_client()
    client.post('/login', data={'username': 'teacher', 'password': 'teacher123'})
    return client

# 各测试方法里把 client 换成 logged_in_client
# 或者在现有 client fixture 里加条件登录（更激进）
```

### P3 — exam_images KeyError 'stem_image'（3 个，需先诊断）

**改动前先确认**：
```bash
pytest tests/test_exam_images.py -x --tb=long -k "stem_image"
```
- 如果是测试期望旧字段而生产代码没变：改测试断言
- 如果是扫描模式改了返回结构（新增了 scan_image 字段但漏了 stem_image）：修生产代码

### P4 — 确认剩余 ~14 个失败

P0-P3 修完后跑 `pytest tests/ --tb=line -q`，看剩下的类型，再分类处理。

## 三、验收标准

```bash
# 最终状态
pytest tests/ --tb=no -q
# 目标: failed 从 141 降到个位数（≤ 10），且失败不是 fixture 污染或空值防护类

# 关键单测回归
pytest tests/test_page_errors.py -q        # 期望: 24 failed(302) 变 24 passed
pytest tests/test_tag_routes.py -q         # 期望: 42 passed  (合跑也一样)
pytest tests/test_exam_analysis.py -q      # 期望: 13 passed (不再 NoneType)
pytest tests/test_exam_images.py -q        # 期望: 3 passed  (KeyError 消失)
```

## 四、改动原则

1. **每次只修一类**：P0 → P1 → P2 → P3，每步提交一次，单独验证
2. **不碰生产逻辑以外的**：fixture 改动只在 `tests/` 目录，生产代码改动只加空值防护
3. **commit message 格式**：
   ```
   fix(test): P0 exam_analysis.py 加空值防护
   fix(test): P1 test_tag_routes fixture 改独立临时库
   fix(test): P2 test_page_errors 补登录 fixture
   ```

## 五、快速参考

```bash
# 一键重跑全部
.venv/bin/python -m pytest tests/ --tb=line -q

# 只看失败列表
.venv/bin/python -m pytest tests/ --tb=no -q 2>&1 | grep "^FAILED"

# 单独验证某类
.venv/bin/python -m pytest tests/test_tag_routes.py -q
.venv/bin/python -m pytest tests/test_exam_analysis.py -q
.venv/bin/python -m pytest tests/test_page_errors.py -q
.venv/bin/python -m pytest tests/test_exam_images.py -q
```
