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
