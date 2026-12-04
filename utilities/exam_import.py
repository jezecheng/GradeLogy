"""小分表（成绩导入表）解析 & 学生 fuzzy mapping & 自动创建。

用法:
    from utilities.exam_import import parse_scorecard, match_or_create_students

    # 解析文件 → 学生逐题分数列表 + 列信息
    rows, col_info = parse_scorecard(filepath)
    # rows: [{"姓名":"曹佳凌", "准考证号":"41230999", "总分":134.0, "per": {"1":1, "2":1, ..., "67":2}}]

    # 学生匹配（fuzzy mapping + 自动创建）
    result = match_or_create_students(database, course_id, rows)
    # result: {"matched": [...], "fuzzy": [...], "new": [...]}
"""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
from dataclasses import dataclass, field, asdict
from typing import Optional

# ---------------------------------------------------------------------------
# 1. 解析小分表文件（Excel / CSV）
# ---------------------------------------------------------------------------


@dataclass
class ScoreRow:
    student_name: str = ""
    student_no: str = ""       # 准考证号 / 学号
    total_score: Optional[float] = None
    exam_total: Optional[float] = None  # 卷面总分（如果有）
    per_question: dict = field(default_factory=dict)  # {"1": 1, "2": 0.5, "67": 2}
    is_absent: bool = False


@dataclass
class ScorecardParseResult:
    rows: list = field(default_factory=list)          # List[ScoreRow]
    question_columns: list = field(default_factory=list)  # ["1", "2", ..., "67"]
    name_col: int = 0
    student_no_col: int = 0
    total_col: int = -1
    notes: list = field(default_factory=list)


def parse_scorecard(filepath: str) -> ScorecardParseResult:
    """解析小分表，返回结构化的逐题分数行列表。

    支持 .xlsx / .xls / .csv。表头自动识别：
      - 姓名 列（匹配 "姓名" / "Name" / "学生姓名"）
      - 准考证号 列（匹配 "准考证" / "学号" / "考号" / student_no）
      - 总分 列（匹配 "总分" / "Total"）
      - 题号列：连续的纯数字表头（1,2,3,...,67）
    """
    result = ScorecardParseResult()

    # --- 1. 读取原始行 ---
    raw_rows = _read_file(filepath)
    if not raw_rows:
        result.notes.append("❌ 文件为空或无法读取")
        return result

    # --- 2. 找表头行 ---
    header_idx = _find_header_row(raw_rows)
    if header_idx is None:
        result.notes.append("❌ 未识别到表头行（需要包含「姓名」列）")
        return result

    headers = [str(c).strip() if c is not None else "" for c in raw_rows[header_idx]]

    # --- 3. 定位关键列 ---
    result.name_col = _find_col(headers, ["姓名", "name", "学生姓名"])
    result.student_no_col = _find_col(headers, ["准考证", "考号", "学号", "student_no", "准考证号"])
    result.total_col = _find_col(headers, ["总分", "total", "卷面总分", "150分值总分"])

    if result.name_col < 0:
        result.notes.append("❌ 未找到「姓名」列")
        return result

    # --- 4. 定位题号列（1,2,3...67 的连续数字列） ---
    for i, h in enumerate(headers):
        h_clean = re.sub(r"\s+", "", h)
        if h_clean.isdigit() and int(h_clean) >= 1:
            result.question_columns.append((i, int(h_clean)))
    result.question_columns.sort(key=lambda x: x[1])  # 按题号排序

    if not result.question_columns:
        result.notes.append("⚠️ 未识别到题号列（1,2,3...），可能是非逐题小分表")

    result.notes.append(
        f"✅ 识别到姓名列={result.name_col}, 准考证列={result.student_no_col}, "
        f"总分列={result.total_col}, 题号列={len(result.question_columns)} 个 "
        f"({min((q for _, q in result.question_columns), default='?')}~"
        f"{max((q for _, q in result.question_columns), default='?')})"
    )

    # --- 5. 逐行解析数据 ---
    for row_idx in range(header_idx + 1, len(raw_rows)):
        raw = raw_rows[row_idx]
        name = _cell(raw, result.name_col)
        if not name:
            continue  # 空行跳过

        no_str = _cell(raw, result.student_no_col) if result.student_no_col >= 0 else ""
        total_val = _cell(raw, result.total_col) if result.total_col >= 0 else None

        # 处理总分列里可能混着「缺考」
        is_absent = False
        total_score = None
        if total_val is not None:
            t = str(total_val).strip()
            if t in ("缺考", "0", "—", "-", ""):
                if t == "缺考":
                    is_absent = True
                total_score = 0.0 if is_absent else (float(t) if _is_number(t) else None)
            else:
                try:
                    total_score = float(t)
                except ValueError:
                    total_score = None

        # 逐题分数
        per_q = {}
        for col_idx, q_num in result.question_columns:
            val = _cell(raw, col_idx)
            if val is None:
                continue
            v_str = str(val).strip()
            if v_str == "" or v_str in ("—", "-"):
                continue
            try:
                # 处理 "1.5", "2", "0.5" 等
                per_q[str(q_num)] = float(v_str)
            except ValueError:
                # 可能是 "2 2" 或者奇怪格式
                # 取第一个数字部分
                m = re.search(r"[-]?\d+(?:\.\d+)?", v_str)
                if m:
                    try:
                        per_q[str(q_num)] = float(m.group())
                    except ValueError:
                        pass

        result.rows.append(ScoreRow(
            student_name=name.strip(),
            student_no=no_str.strip() if no_str else "",
            total_score=total_score,
            per_question=per_q,
            is_absent=is_absent,
        ))

    result.notes.append(f"✅ 解析 {len(result.rows)} 位学生成绩")
    return result


# --- 解析辅助 ---

def _read_file(filepath: str) -> list:
    """读取 Excel 或 CSV，返回二维列表（字符串）。"""
    rows = []
    lower = filepath.lower()
    try:
        if lower.endswith((".xlsx", ".xlsm")):
            import openpyxl
            wb = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
            wb.close()
        elif lower.endswith(".xls"):
            # 老格式，openpyxl 不支持 .xls；尝试用 xlrd
            try:
                import xlrd
                wb = xlrd.open_workbook(filepath)
                ws = wb.sheet_by_index(0)
                for i in range(ws.nrows):
                    rows.append([ws.cell_value(i, j) for j in range(ws.ncols)])
            except ImportError:
                # 降级方案：openpyxl 不支持 .xls，告诉用户
                raise ImportError("需要安装 xlrd 才能读取 .xls 文件: pip install xlrd")
        else:
            # 按 CSV 处理
            encodings = ["utf-8-sig", "gbk", "utf-8"]
            for enc in encodings:
                try:
                    with open(filepath, encoding=enc) as f:
                        reader = csv.reader(f)
                        for row in reader:
                            rows.append(list(row))
                    break
                except UnicodeDecodeError:
                    continue
    except Exception:
        pass
    return rows


def _find_header_row(raw_rows: list, max_scan: int = 5) -> Optional[int]:
    """从前 N 行里找包含「姓名」的行作为表头。"""
    keywords = ("姓名", "name", "学生姓名")
    for i, row in enumerate(raw_rows[:max_scan]):
        cells = [str(c or "").strip() for c in row]
        for kw in keywords:
            if any(kw.lower() in c.lower() for c in cells):
                return i
    return None


def _find_col(headers: list, candidates: list) -> int:
    """在表头中找第一个匹配候选关键词的列索引。"""
    for cand in candidates:
        for i, h in enumerate(headers):
            if cand.lower() in str(h).lower():
                return i
    return -1


def _cell(row: list, idx: int):
    if idx < 0 or idx >= len(row):
        return None
    return row[idx]


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# 2. 学生 fuzzy mapping & 自动创建
# ---------------------------------------------------------------------------


@dataclass
class StudentMatchResult:
    """单个学生行的匹配结果。"""
    row_index: int
    name: str
    student_no: str
    status: str = "pending"   # "matched" | "fuzzy" | "new" | "error" | "pending"
    user_id: Optional[int] = None
    existing_course_enrolled: bool = False
    fuzzy_candidates: list = field(default_factory=list)  # [{user_id, name, student_no, score}]
    created_username: str = ""
    created_temp_password: str = ""
    note: str = ""


def match_or_create_students(
    database,
    course_id: int,
    rows: list[ScoreRow],
    commit: bool = False,
) -> dict:
    """匹配小分表学生行到系统 users 表。

    Args:
        database: sqlite3 Connection（已开启 row_factory=sqlite3.Row）
        course_id: 课程 ID，用于检查 enrollments
        rows: parse_scorecard 返回的 ScoreRow 列表
        commit: True = 直接写库（创建学生 + 入班）；False = 只返回预览

    Returns:
        dict: {"items": [StudentMatchResult (as dict)], "summary": {...}}
    """
    from werkzeug.security import generate_password_hash

    # 先把现有学生查出来
    existing_users = database.execute(
        "SELECT id, username, display_name, student_no, role FROM users WHERE active=1"
    ).fetchall()
    existing_enrollments = set(
        r["student_id"] for r in database.execute(
            "SELECT student_id FROM enrollments WHERE course_id=?", (course_id,)
        ).fetchall()
    )

    items = []
    fuzzy_scores_cache = {}  # 避免同一行重复计算

    for idx, row in enumerate(rows):
        result = StudentMatchResult(row_index=idx, name=row.student_name, student_no=row.student_no)

        # --- 策略 1：student_no 精确匹配 ---
        if row.student_no:
            hit = None
            for u in existing_users:
                if u["student_no"] and str(u["student_no"]) == str(row.student_no):
                    hit = u
                    break
            if hit:
                result.status = "matched"
                result.user_id = hit["id"]
                result.existing_course_enrolled = hit["id"] in existing_enrollments
                result.note = f"准考证号匹配：{hit['display_name']}"
                items.append(asdict(result))
                continue

        # --- 策略 2：display_name 完全一致 ---
        if row.student_name:
            hit = None
            for u in existing_users:
                if u["display_name"] == row.student_name:
                    hit = u
                    break
            if hit:
                result.status = "matched"
                result.user_id = hit["id"]
                result.existing_course_enrolled = hit["id"] in existing_enrollments
                result.note = f"姓名精确匹配"
                items.append(asdict(result))
                continue

        # --- 策略 3：fuzzy 模糊匹配（字符重合度 >= 0.6） ---
        if row.student_name:
            candidates = []
            for u in existing_users:
                score = _name_similarity(row.student_name, u["display_name"])
                if score >= 0.6:
                    candidates.append({"user_id": u["id"], "name": u["display_name"],
                                       "student_no": u["student_no"], "score": round(score, 3)})
            candidates.sort(key=lambda x: -x["score"])
            if candidates and candidates[0]["score"] >= 0.85:
                # 高置信度自动匹配
                c = candidates[0]
                result.status = "matched"
                result.user_id = c["user_id"]
                result.existing_course_enrolled = c["user_id"] in existing_enrollments
                result.note = f"高置信度模糊匹配（{c['score']}）"
                items.append(asdict(result))
                continue
            elif candidates:
                result.status = "fuzzy"
                result.fuzzy_candidates = candidates[:3]  # 最多给 3 个候选
                result.note = f"模糊匹配到 {len(candidates)} 个候选，待教师确认"
                items.append(asdict(result))
                continue

        # --- 策略 4：无匹配 → 自动创建（仅 commit=True 时真正执行） ---
        result.status = "new"
        # 生成 username：优先 student_no，否则用姓名拼音（简易方案：用数字后缀避免冲突）
        if row.student_no:
            username = f"s_{row.student_no}"
        else:
            # 用 "s_" + 姓名 + 随机后缀
            import hashlib
            suffix = hashlib.md5(row.student_name.encode()).hexdigest()[:4]
            username = f"s_{suffix}"

        # 确保 username 唯一
        existing_names = {r["username"] for r in existing_users}
        base = username
        i = 1
        while username in existing_names:
            username = f"{base}_{i}"
            i += 1

        temp_pw = secrets.token_urlsafe(10)
        result.created_username = username
        result.created_temp_password = temp_pw

        if commit:
            try:
                database.execute(
                    "INSERT INTO users(username,password_hash,display_name,role,student_no,must_change_password)"
                    "VALUES(?,?,?, 'student', ?, 1)",
                    (username, generate_password_hash(temp_pw), row.student_name, row.student_no),
                )
                new_id = database.execute("SELECT last_insert_rowid()").fetchone()[0]
                result.user_id = new_id
                result.status = "new_created"
                # 入班
                database.execute(
                    "INSERT OR IGNORE INTO enrollments(course_id, student_id) VALUES(?, ?)",
                    (course_id, new_id),
                )
                existing_enrollments.add(new_id)
                existing_users.append({"id": new_id, "username": username,
                                       "display_name": row.student_name,
                                       "student_no": row.student_no, "role": "student"})
                result.note = f"自动创建学生账号 {username}，初始密码 {temp_pw}（首次登录强制修改）"
            except Exception as e:
                result.status = "error"
                result.note = f"创建失败：{e}"
        else:
            result.note = f"将创建账号 {username}（预览模式，未写库）"

        items.append(asdict(result))

    summary = {
        "total": len(items),
        "matched": sum(1 for it in items if it["status"] == "matched"),
        "fuzzy": sum(1 for it in items if it["status"] == "fuzzy"),
        "new": sum(1 for it in items if it["status"] in ("new", "new_created")),
        "error": sum(1 for it in items if it["status"] == "error"),
    }
    return {"items": items, "summary": summary}


def _name_similarity(a: str, b: str) -> float:
    """简易字符重合度：两字符集交集 / 并集（Jaccard）。"""
    a = re.sub(r"\s+", "", a)
    b = re.sub(r"\s+", "", b)
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    inter = sa & sb
    union = sa | sb
    return len(inter) / len(union)


# ---------------------------------------------------------------------------
# 图片 OCR：小分表拍屏 / 纸质小分表扫描 → VLM 识别表格
# ---------------------------------------------------------------------------

SCORECARD_IMAGE_PROMPT = """你是阅卷助理。附件是一张小分表的照片或扫描图。

请识别表格中的每一行学生成绩，输出严格的 JSON：

```json
{
  "notes": ["识别出的情况说明"],
  "columns": {
    "name_col": 0,       // 姓名所在列（0 起索引）
    "student_no_col": 1, // 准考证/学号列（-1 表示无）
    "total_col": 2,      // 总分列（-1 表示无）
    "question_cols": [    // 逐题分数列 [{col: 3, num: 1}, {col: 4, num: 2}, ...]
      {"col": 3, "num": 1},
      {"col": 4, "num": 2}
    ]
  },
  "rows": [
    {
      "name": "曹佳凌",
      "student_no": "41230999",
      "total_score": 134.0,
      "is_absent": false,
      "per_question": {"1": 1, "2": 1, "3": 0.5, ..., "67": 2}
    }
  ]
}
```

严格要求：
1. **只认数字**：分数是整数或小数（如 1, 0.5, 2, 1.5）
2. **缺考**：总分栏写"缺考"的行 → is_absent=true，per_question 可以留空
3. **模糊/无法识别**：分数写 null，不要编造
4. **空行跳过**：姓名列为空的行不要输出
5. **逐题分数列**：表头是连续数字 1,2,3...N 的列；非数字表头（如"总分"、"语法词汇"）的列不要放 question_cols
6. 输出严格 JSON，不要 markdown，不要多余解释
"""


def parse_scorecard_image(filepath: str, api_url: str = "", api_key: str = "",
                          model: str = "") -> ScorecardParseResult:
    """用 VLM 识别小分表图片。

    Args:
        filepath: 图片路径 (.png/.jpg/.jpeg/.webp)
        api_url, api_key, model: VLM 配置。为空时从环境变量或 config 读取。

    Returns:
        ScorecardParseResult — 与 parse_scorecard 同构，可直接喂给 match_or_create_students
    """
    import base64 as _b64
    import json as _json

    result = ScorecardParseResult()

    # 1. 读图片 → base64 → image_url part
    try:
        with open(filepath, "rb") as f:
            img_data = f.read()
    except Exception as e:
        result.notes.append(f"❌ 无法读取图片：{e}")
        return result

    if not img_data:
        result.notes.append("❌ 图片文件为空")
        return result

    ext = filepath.rsplit(".", 1)[-1].lower()
    mime_map = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "webp": "image/webp", "bmp": "image/bmp"}
    mime = mime_map.get(ext, "image/jpeg")
    b64 = _b64.b64encode(img_data).decode()
    img_part = {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

    # 2. 确认 API 配置
    if not api_url or not api_key or not model:
        try:
            from utilities.llm_config import get_vlm_config
            cfg = get_vlm_config()
            api_url = api_url or cfg.get("api_url", "")
            api_key = api_key or cfg.get("api_key", "")
            model = model or cfg.get("model", "")
        except ImportError:
            pass
    if not api_url or not api_key or not model:
        result.notes.append("❌ 未配置 VLM API，无法识别图片小分表")
        return result

    # 3. 调用 VLM
    from . import llm as _llm
    content = [{"type": "text", "text": SCORECARD_IMAGE_PROMPT}, img_part]
    reply, finish, error = _llm.chat(
        api_url, api_key, model, content,
        max_tokens=16384, timeout=180, retries=1,
        stage="scorecard_image_ocr",
    )

    if error:
        result.notes.append(f"❌ VLM 调用失败：{error}")
        return result
    if not reply:
        result.notes.append("❌ VLM 返回为空")
        return result

    # 4. 解析 JSON
    try:
        # 去掉可能的 markdown code fence
        cleaned = reply.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-z]*\n?", "", cleaned)
            cleaned = re.sub(r"\n?```$", "", cleaned)
        data = _json.loads(cleaned)
    except Exception as e:
        result.notes.append(f"❌ JSON 解析失败：{e}\n原始回复前200字：{reply[:200]}")
        return result

    # 5. 转成 ScorecardParseResult
    cols = data.get("columns", {})
    result.name_col = cols.get("name_col", 0)
    result.student_no_col = cols.get("student_no_col", -1)
    result.total_col = cols.get("total_col", -1)
    result.question_columns = [(c["col"], c["num"]) for c in cols.get("question_cols", [])
                               if isinstance(c, dict) and "col" in c and "num" in c]

    for note in data.get("notes", []):
        result.notes.append(f"ℹ️ {note}")

    for raw in data.get("rows", []):
        per = {}
        for k, v in (raw.get("per_question") or {}).items():
            if v is not None:
                try:
                    per[str(k)] = float(v)
                except (TypeError, ValueError):
                    pass
        total = raw.get("total_score")
        try:
            total = float(total) if total is not None else None
        except (TypeError, ValueError):
            total = None

        result.rows.append(ScoreRow(
            student_name=str(raw.get("name", "") or "").strip(),
            student_no=str(raw.get("student_no", "") or "").strip(),
            total_score=total,
            is_absent=bool(raw.get("is_absent", False)),
            per_question=per,
        ))

    result.notes.append(f"✅ VLM 识别 {len(result.rows)} 位学生，{len(result.question_columns)} 个题号列")
    return result


# ---------------------------------------------------------------------------
# 2. 结构一致性检查 — 小分表题号 vs 试卷 scope 结构
# ---------------------------------------------------------------------------


@dataclass
class StructureMatchResult:
    """小分表题号列 ↔ 试卷 scope source_no_map 的匹配结果。"""
    status: str = "exact"          # exact | partial | no_match
    total_scope_questions: int = 0  # scope 里的题目总数
    total_scorecard_cols: int = 0   # 小分表里的题号列数
    matched: list = field(default_factory=list)     # [{q_num, scope_key, parent_hint, ok, reason}]
    missing_in_scorecard: list = field(default_factory=list)  # scope 有但小分表没的题号
    extra_in_scorecard: list = field(default_factory=list)    # 小分表有但 scope 没的题号
    coverage: float = 0.0          # 匹配率 = matched / scope_total
    manual_mapping_available: bool = True  # 是否允许手动 mapping（scope 里有题目就能 map）


def check_structure_match(
    source_no_map: dict,
    scorecard_question_cols: list,
    scope_candidates: list = None,
) -> StructureMatchResult:
    """比对小分表的题号列和试卷 scope 的 source_no_map。

    Args:
        source_no_map: exams.source_no_map 解析后的 dict
        scorecard_question_cols: question_columns [(col_idx, q_num), ...]
        scope_candidates: 可选，传进来可以列出母题结构帮助教师理解

    Returns:
        StructureMatchResult — 前端据此决定是自动关联、提示手动映射还是整体取消
    """
    result = StructureMatchResult()
    sn_map = source_no_map or {}

    # scope 侧的题号集合
    scope_q_nums = set(sn_map.keys())
    # 小分表侧的题号集合
    sc_q_nums = {q for _, q in scorecard_question_cols}

    result.total_scope_questions = len(scope_q_nums)
    result.total_scorecard_cols = len(sc_q_nums)

    if not scope_q_nums and not sc_q_nums:
        result.status = "exact"
        result.coverage = 1.0
        return result
    if not scope_q_nums:
        result.status = "no_match"
        result.coverage = 0.0
        return result
    if not sc_q_nums:
        # 小分表没识别到题号列 → 允许手动 mapping
        result.status = "no_match"
        result.coverage = 0.0
        return result

    # 找交集/差集
    common = scope_q_nums & sc_q_nums
    missing = scope_q_nums - sc_q_nums  # scope 有，小分表没
    extra = sc_q_nums - scope_q_nums      # 小分表有，scope 没

    result.missing_in_scorecard = sorted(missing)
    result.extra_in_scorecard = sorted(extra)

    for q_num in sorted(common):
        info = sn_map[q_num]
        result.matched.append({
            "q_num": q_num,
            "scope_key": info["key"],
            "parent_hint": info.get("parent_hint", ""),
            "is_listening": info.get("is_listening", False),
            "ok": True,
            "reason": "",
        })

    result.coverage = round(len(common) / max(len(scope_q_nums), 1), 3)

    # 三档判定
    if not missing and not extra:
        result.status = "exact"
    elif len(common) >= len(scope_q_nums) * 0.5:
        result.status = "partial"
    else:
        result.status = "no_match"

    # 手动 mapping：scope 里有题目就允许 map（不管小分表是什么结构）
    result.manual_mapping_available = bool(scope_q_nums)
    return result


# ---------------------------------------------------------------------------
# 3. scope 题目下拉选项（给前端手动 mapping 用）
# ---------------------------------------------------------------------------


def scope_question_options(scope_candidates: list) -> list:
    """把 scope_candidates 扁平化成 [{"key":"q0.1", "label":"1.1 [小问hint]", "parent_hint":"母题hint", "source_no":1}, ...]。

    前端手动 mapping 时，每道小分表题目从这个列表里选 scope 题目。
    """
    options = []
    if not scope_candidates:
        return options
    for parent in scope_candidates:
        p_hint = parent.get("hint", "")
        p_no = parent.get("no", "")
        subs = parent.get("subquestions") or []
        if subs:
            for sub in subs:
                key = sub.get("key", "")
                if not key:
                    continue
                source_no = int(sub.get("source_no")) if sub.get("source_no", "").isdigit() else None
                label_parts = [f"{p_no}.{len([s for s in subs[:subs.index(sub)] if s.get('key')])+1}"]
                if source_no:
                    label_parts.append(f"题号{source_no}")
                label_parts.append(f"[{sub.get('hint','') or p_hint}]")
                options.append({
                    "key": key,
                    "label": " ".join(label_parts),
                    "parent_hint": p_hint,
                    "parent_no": p_no,
                    "source_no": source_no,
                    "hint": sub.get("hint", ""),
                })
        else:
            key = parent.get("key", "")
            if not key:
                continue
            source_no = int(parent.get("source_no")) if parent.get("source_no", "").isdigit() else None
            label = f"{key} [{p_hint}]"
            if source_no:
                label = f"题号{source_no} " + label
            options.append({
                "key": key,
                "label": label,
                "parent_hint": p_hint,
                "parent_no": p_no,
                "source_no": source_no,
                "hint": "",
            })
    # 按 source_no 排序（有 source_no 的优先，无的放最后）
    options.sort(key=lambda o: (o["source_no"] is None, o["source_no"] or 99999))
    return options
