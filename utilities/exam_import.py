"""小分表（成绩导入表）解析 & 学生 fuzzy mapping & 自动创建。

用法:
    from utilities.exam_import import parse_scorecard, match_or_create_students

    # 解析文件 → 学生逐题分数列表 + 列信息
    parsed = parse_scorecard(filepath)
    # parsed.rows: ScoreRow 列表；parsed.question_columns: [(列索引, 原卷题号)]

    # 学生匹配（fuzzy mapping + 自动创建）
    result = match_or_create_students(database, course_id, parsed.rows)
    # result: {"items": [...], "summary": {...}}；预览不写库或生成密码
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import secrets
from dataclasses import dataclass, field, asdict
from typing import Optional


class ScorecardError(ValueError):
    """输入无法安全解析、匹配或提交。"""


def cell_text(value):
    """保留文本学号的前导零；Excel 整数浮点值不带 .0 后缀。"""
    if value is None:
        return ""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def question_number(value):
    if isinstance(value, bool):
        return None
    text = cell_text(value)
    if not text.isdecimal():
        return None
    number = int(text)
    return number if number > 0 else None


def score_value(value):
    """空值是未知，不是零；分数必须有限、非负。"""
    if value is None or cell_text(value) in ("", "—", "-"):
        return None
    if isinstance(value, bool):
        raise ScorecardError("分数必须是数字")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ScorecardError("分数必须是数字") from exc
    if not math.isfinite(number) or number < 0:
        raise ScorecardError("分数必须是有限的非负数字")
    return number


def normalize_source_no_map(value):
    """数据库 JSON 和内存中的题号统一为正整数，忽略无效映射。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, info in value.items():
        number = question_number(key)
        if number is not None and isinstance(info, dict) and isinstance(info.get("key"), str) and info["key"]:
            result[number] = dict(info)
    return result


def build_source_no_map_from_scope(scope_candidates: list) -> dict:
    """当 exam.source_no_map 缺失或为空时，按 scope_candidates 的自然顺序为每道小题
    分配一个连续的正整数编号，让小分表逐题分数（1,2,3...N）能自动对上 scope_key。

    有子题的母题按子题逐个出一个编号；无子题的母题自己算一个。与 scope_question_options
    的扁平化顺序一致。返回 {题号: {"key": scope_key}}。
    """
    if not isinstance(scope_candidates, list) or not scope_candidates:
        return {}
    number = 0
    mapping = {}
    for parent in scope_candidates:
        if not isinstance(parent, dict):
            continue
        subs = parent.get("subquestions") or []
        if subs:
            for sub in subs:
                key = sub.get("key")
                if not key:
                    continue
                number += 1
                mapping[number] = {"key": key}
        else:
            key = parent.get("key")
            if not key:
                continue
            number += 1
            mapping[number] = {"key": key}
    return mapping


def normalize_score_row(raw):
    """统一 CSV/Excel/VLM/确认请求的值类型；不相信前端分数或缺考字段。"""
    if not isinstance(raw, dict):
        raise ScorecardError("学生成绩行必须是对象")
    name = cell_text(raw.get("name"))
    student_no = cell_text(raw.get("student_no"))
    if not name:
        raise ScorecardError("学生姓名不能为空")
    if len(name) > 100 or len(student_no) > 32:
        raise ScorecardError("姓名或学号过长")
    absent = raw.get("is_absent", False)
    if not isinstance(absent, bool):
        raise ScorecardError("缺考状态必须是布尔值")
    scores = raw.get("per_question") or {}
    if not isinstance(scores, dict):
        raise ScorecardError("逐题分数必须是对象")
    per = {}
    for key, value in scores.items():
        number = question_number(key)
        if number is None:
            raise ScorecardError("逐题题号必须是正整数")
        score = score_value(value)
        if score is not None:
            per[str(number)] = score
    return ScoreRow(student_name=name, student_no=student_no,
                    total_score=None if absent else score_value(raw.get("total_score")),
                    per_question={} if absent else per, is_absent=absent)


def prepare_import_rows(payload):
    """保留过滤前的行号，空勾选不能降级为全部导入。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list) or not payload["rows"]:
        raise ScorecardError("没有可导入的学生行")
    raw_rows = payload["rows"]

    def index_value(value):
        text = cell_text(value)
        if isinstance(value, bool) or not text.isdecimal() or not 0 <= int(text) < len(raw_rows):
            raise ScorecardError("学生匹配行号无效")
        return int(text)

    selected = payload.get("include_rows", list(range(len(raw_rows))))
    if not isinstance(selected, list):
        raise ScorecardError("导入行选择必须是列表")
    indices = sorted({index_value(value) for value in selected})
    if not indices:
        raise ScorecardError("请至少勾选一位学生")
    local_indices = {original: local for local, original in enumerate(indices)}
    rows = [normalize_score_row(raw_rows[index]) for index in indices]
    match_items = payload.get("match_items", [])
    if not isinstance(match_items, list):
        raise ScorecardError("学生匹配信息必须是列表")
    choices = {}
    for item in match_items:
        if not isinstance(item, dict):
            raise ScorecardError("学生匹配信息无效")
        index = index_value(item.get("row_index"))
        if index not in local_indices:
            continue
        if item.get("status") not in ("fuzzy_confirmed", "matched"):
            continue
        uid = question_number(item.get("user_id"))
        if uid is None:
            raise ScorecardError("学生账号编号无效")
        local = local_indices[index]
        if local in choices and choices[local] != uid:
            raise ScorecardError("同一行有冲突的学生选择")
        choices[local] = uid
    return rows, indices, choices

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
    student_no_col: int = -1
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
    try:
        raw_rows = _read_file(str(filepath))
    except (OSError, ValueError, ImportError) as exc:
        result.notes.append(f"❌ 读取失败：{exc}")
        return result
    if not raw_rows:
        result.notes.append("❌ 文件为空或无法读取")
        return result

    # --- 2. 找表头行 ---
    header_idx = _find_header_row(raw_rows)
    if header_idx is None:
        result.notes.append("❌ 未识别到表头行（需要包含「姓名」列）")
        return result

    headers = [cell_text(c) for c in raw_rows[header_idx]]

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
        number = question_number(h_clean)
        if number is not None:
            if any(q == number for _, q in result.question_columns):
                result.notes.append("❌ 小分表存在重复题号列")
                return result
            result.question_columns.append((i, number))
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
        name = cell_text(_cell(raw, result.name_col))
        if not name:
            continue  # 空行跳过

        no_str = cell_text(_cell(raw, result.student_no_col))
        total_val = _cell(raw, result.total_col) if result.total_col >= 0 else None

        is_absent = cell_text(total_val) == "缺考"
        try:
            result.rows.append(normalize_score_row({
                "name": name, "student_no": no_str,
                "total_score": None if is_absent else total_val,
                "is_absent": is_absent,
                "per_question": {} if is_absent else {
                    str(q_num): _cell(raw, col_idx) for col_idx, q_num in result.question_columns},
            }))
        except ScorecardError as exc:
            result.rows.clear()
            result.notes.append(f"❌ 第 {row_idx + 1} 行：{exc}")
            return result

    result.notes.append(f"✅ 解析 {len(result.rows)} 位学生成绩")
    return result


# --- 解析辅助 ---

def _read_file(filepath: str) -> list:
    """读取 Excel/CSV；读取失败必须反馈，不能伪装成空文件。"""
    lower = filepath.lower()
    try:
        if lower.endswith((".xlsx", ".xlsm")):
            import openpyxl
            wb = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
            try:
                return [list(row) for row in wb.active.iter_rows(values_only=True)]
            finally:
                wb.close()
        elif lower.endswith(".xls"):
            # 老格式，openpyxl 不支持 .xls；尝试用 xlrd
            try:
                import xlrd
                wb = xlrd.open_workbook(filepath)
                try:
                    ws = wb.sheet_by_index(0)
                    return [[ws.cell_value(i, j) for j in range(ws.ncols)] for i in range(ws.nrows)]
                finally:
                    wb.release_resources()
            except ImportError:
                # 降级方案：openpyxl 不支持 .xls，告诉用户
                raise ImportError("需要安装 xlrd 才能读取 .xls 文件: pip install xlrd")
        else:
            # 按 CSV 处理
            encodings = ["utf-8-sig", "gb18030"]
            for enc in encodings:
                try:
                    with open(filepath, encoding=enc) as f:
                        return list(csv.reader(f))
                except UnicodeDecodeError:
                    continue
    except ImportError as exc:
        raise ScorecardError("Excel 读取依赖缺失，请安装 requirements.txt") from exc
    except Exception as exc:
        raise ScorecardError("无法读取文件，请检查格式、编码或文件是否损坏") from exc
    raise ScorecardError("CSV 编码无法识别，请使用 UTF-8 或 GB18030")


def _find_header_row(raw_rows: list, max_scan: int = 5) -> Optional[int]:
    """从前 N 行里找包含「姓名」的行作为表头。"""
    keywords = ("姓名", "name", "学生姓名")
    for i, row in enumerate(raw_rows[:max_scan]):
        cells = [cell_text(c) for c in row]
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
    student_choices: dict | None = None,
) -> dict:
    """匹配启用的学生；提交时校验候选、建号/入班，事务由调用方提交。

    student_choices 的 key 是本次 rows 的索引，不是过滤前的原始索引。
    预览不生成密码；密码仅随成功创建的结果返回，不写进说明或日志。
    """
    from werkzeug.security import generate_password_hash
    existing_users = database.execute(
        "SELECT id, username, display_name, student_no, role FROM users "
        "WHERE active=1 AND role='student' ORDER BY id"
    ).fetchall()
    users_by_id = {u["id"]: u for u in existing_users}
    # 唯一用户名必须考虑所有角色及停用账号，而不仅是匹配候选。
    usernames = {r[0] for r in database.execute("SELECT username FROM users")}
    existing_enrollments = set(
        r["student_id"] for r in database.execute(
            "SELECT student_id FROM enrollments WHERE course_id=?", (course_id,)
        ).fetchall()
    )

    prepared = [normalize_score_row({
        "name": row.student_name, "student_no": row.student_no,
        "total_score": row.total_score, "per_question": row.per_question,
        "is_absent": row.is_absent,
    }) for row in rows]
    items = []
    for idx, row in enumerate(prepared):
        result = StudentMatchResult(row_index=idx, name=row.student_name, student_no=row.student_no)
        exact = [u for u in existing_users if row.student_no and cell_text(u["student_no"]) == row.student_no]
        by_number = bool(exact)
        if not exact:
            exact = [u for u in existing_users if u["display_name"] == row.student_name]
        conflict = bool(exact and not by_number and row.student_no and any(
            u["student_no"] and cell_text(u["student_no"]) != row.student_no for u in exact))
        candidates = [{"user_id": u["id"], "name": u["display_name"], "student_no": u["student_no"],
                       "score": 1.0} for u in exact]
        automatic = len(exact) == 1 and not conflict
        if not exact:
            candidates = [{"user_id": u["id"], "name": u["display_name"], "student_no": u["student_no"],
                           "score": round(_name_similarity(row.student_name, u["display_name"]), 3)}
                          for u in existing_users
                          if _name_similarity(row.student_name, u["display_name"]) >= 0.6]
            candidates.sort(key=lambda c: (-c["score"], c["user_id"]))
            automatic = bool(candidates and candidates[0]["score"] >= 0.85 and
                             (len(candidates) == 1 or candidates[0]["score"] - candidates[1]["score"] >= 0.1))
        if automatic:
            result.status = "matched"
            result.user_id = candidates[0]["user_id"]
            result.existing_course_enrolled = result.user_id in existing_enrollments
            result.note = "学号匹配" if by_number else "姓名匹配"
        elif candidates:
            result.status = "fuzzy"
            result.fuzzy_candidates = candidates[:3]
            result.note = "姓名/学号有歧义，请明确选择学生"
        else:
            result.status = "new"
            import hashlib
            base = f"s_{row.student_no}" if row.student_no else f"s_{hashlib.md5(row.student_name.encode()).hexdigest()[:4]}"
            username, suffix = base, 1
            while username in usernames:
                username = f"{base}_{suffix}"
                suffix += 1
            usernames.add(username)
            result.created_username = username
            result.note = f"将创建账号 {username}（预览未写库）"
        items.append(asdict(result))

    choices = student_choices or {}
    if not isinstance(choices, dict):
        raise ScorecardError("学生匹配选择无效")
    for index, user_id in choices.items():
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(items):
            raise ScorecardError("学生匹配行号无效")
        uid = question_number(user_id)
        item = items[index]
        allowed = {c["user_id"] for c in item["fuzzy_candidates"]}
        if item["status"] == "matched":
            allowed.add(item["user_id"])
        if uid not in users_by_id or uid not in allowed:
            raise ScorecardError("所选账号不是当前行的有效学生候选")
        item.update(status="matched", user_id=uid,
                    existing_course_enrolled=uid in existing_enrollments, note="教师已确认匹配")

    if commit:
        if any(item["status"] == "fuzzy" for item in items):
            raise ScorecardError("存在尚未确认的学生匹配，请选择候选或取消该行")
        identities = [("id", item["user_id"]) if item["user_id"] else
                      ("new", item["student_no"] or item["name"]) for item in items]
        if len(set(identities)) != len(identities):
            raise ScorecardError("同一学生重复出现，请只保留一行")
        if not database.execute("SELECT 1 FROM courses WHERE id=?", (course_id,)).fetchone():
            raise ScorecardError("课程不存在")
        if not database.in_transaction:
            database.execute("BEGIN")
        database.execute("SAVEPOINT scorecard_students")
        try:
            for item in items:
                if item["status"] == "new":
                    password = secrets.token_urlsafe(10)
                    cursor = database.execute(
                        "INSERT INTO users(username,password_hash,display_name,role,student_no,must_change_password) "
                        "VALUES(?,?,?,'student',?,1)",
                        (item["created_username"], generate_password_hash(password), item["name"], item["student_no"]))
                    item.update(status="new_created", user_id=cursor.lastrowid,
                                created_temp_password=password, note="已创建学生账号，首次登录需修改密码")
                database.execute("INSERT OR IGNORE INTO enrollments(course_id,student_id) VALUES(?,?)",
                                 (course_id, item["user_id"]))
            database.execute("RELEASE SAVEPOINT scorecard_students")
        except Exception:
            database.execute("ROLLBACK TO SAVEPOINT scorecard_students")
            database.execute("RELEASE SAVEPOINT scorecard_students")
            raise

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

请识别表格中的每一行学生成绩，输出严格的 JSON。

⚠️ 关键区分：小分表常常把「原始答案列（写 A/B/C/D 或 AB、CD 等字母）」和「分数列（写 0/0.5/1/1.5/2/3 等数字）」排成两列甚至交替出现。
- **分数列才放进 question_cols**，分数必须是数字（整数或小数）
- **原始答案列（字母）一律跳过**，不要放进 question_cols，不要编造
- 如何判断某一列是答案列还是分数列：看这一列所有非空单元格的内容——如果大多是 A/B/C/D/AB/CD 等字母组合，就是答案列，跳过；如果大多是 0-9 数字，才是分数列
- 表头里题号 1,2,3... 连续出现两次（比如第 2 列和第 4 列表头都写 "1"）时，只有数字那一列算分数列，字母那一列跳过
- 如果整张表每行题号列值全是 A/B/C/D（没有数字），说明这张表只含答案不含分数，notes 里提醒"未找到任何分数列，无法登分"，question_cols 留空

```json
{
  "notes": ["识别出的情况说明，包括跳过了哪些答案列"],
  "columns": {
    "name_col": 0,       // 姓名所在列（0 起索引）
    "student_no_col": 1, // 准考证/学号列（-1 表示无）
    "total_col": 2,      // 总分列（-1 表示无）
    "question_cols": [    // 只包含分数列，跳过答案列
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
      "per_question": {"1": 1, "2": 1, "3": 0.5, "4": 2}
    }
  ]
}
```

严格要求：
1. **只认数字进 per_question**：分数是整数或小数（如 1, 0.5, 2, 1.5），字母一律不落进 per_question
2. **缺考**：总分栏写"缺考"的行 → is_absent=true，per_question 可以留空
3. **模糊/无法识别**：分数写 null，不要编造数字
4. **空行跳过**：姓名列为空的行不要输出
5. **逐题分数列**：表头是连续数字 1,2,3...N 的列；但如果该列实际值里大多是字母（A/B/C/D），即使表头是数字也判定为"答案列"并跳过
6. 输出严格 JSON，不要 markdown，不要多余解释
"""


def parse_scorecard_image(filepath: str, api_url: str = "", api_key: str = "",
                          model: str = "") -> ScorecardParseResult:
    """用 VLM 识别小分表图片。

    Args:
        filepath: 图片路径 (.png/.jpg/.jpeg/.webp)
        api_url, api_key, model: 必须显式传入；页面路由负责解析当前教师配置。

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

    # 模型输出与人工确认请求使用相同数值校验，不把 HTML/任意字符串当题号。
    try:
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise ScorecardError("VLM 表格结果格式无效")
        cols = data.get("columns") or {}
        if not isinstance(cols, dict) or not isinstance(cols.get("question_cols", []), list):
            raise ScorecardError("VLM 列信息格式无效")
        for field, default in (("name_col", 0), ("student_no_col", -1), ("total_col", -1)):
            index = cell_text(cols.get(field, default))
            if index != "-1" and not index.isdecimal():
                raise ScorecardError("VLM 列索引无效")
            setattr(result, field, int(index))
        for column in cols.get("question_cols", []):
            if not isinstance(column, dict):
                raise ScorecardError("VLM 题号列无效")
            number = question_number(column.get("num"))
            index = cell_text(column.get("col"))
            if number is None or not index.isdecimal():
                raise ScorecardError("VLM 题号列必须使用数字")
            result.question_columns.append((int(index), number))
        if len({num for _, num in result.question_columns}) != len(result.question_columns):
            raise ScorecardError("VLM 返回重复题号列")

        # --- 后处理：把 VLM 误收进来的"答案列（ABCD/字母）"清洗掉 ---
        _drop_answer_columns(data["rows"], result)

        for raw in data["rows"]:
            if not isinstance(raw, dict):
                raise ScorecardError("VLM 学生成绩行无效")
            if cell_text(raw.get("name")):
                result.rows.append(normalize_score_row(raw))
        for note in data.get("notes") or []:
            if isinstance(note, str):
                result.notes.append(f"ℹ️ {note}")
    except (ScorecardError, TypeError) as exc:
        result.rows.clear()
        result.notes.append(f"❌ VLM 结果无效：{exc}")
        return result

    result.notes.append(f"✅ VLM 识别 {len(result.rows)} 位学生，{len(result.question_columns)} 个题号列")
    return result


def _looks_like_answer_value(value) -> bool:
    """判断一个单元格值是否像 A/B/C/D/AB/CD 等原始答案（非分数）。"""
    if value is None:
        return False
    text = cell_text(value)
    if not text:
        return False
    if text in ("—", "-", "/"):
        return False
    # 分数特征：能被 float() 解析；答案特征：字母/字母组合（允许加数字序号如 A1）
    try:
        float(text)
        return False  # 能转数字 → 分数，不是答案
    except (TypeError, ValueError):
        pass
    # 只含 A-Za-z0-9+/，且至少有一个字母；同时不是"缺考""免考"等
    if re.fullmatch(r"[A-Za-z0-9+\-]{1,8}", text) and re.search(r"[A-Za-z]", text):
        return True
    return False


def _drop_answer_columns(raw_rows: list, result: "ScorecardParseResult") -> None:
    """按题号聚合：如果某题号在所有行里 ≥30% 非空值像原始答案（ABCD），就把这列整体移除。

    VLM 有时会把"原始答案列"也当成分数列收进来，分数里混着 A/B/C/D 会让 normalize_score_row
    抛异常；这里先扫一遍把污染列剔掉，并在 notes 里告诉老师哪些列被跳过了。
    """
    total_by_num: dict[int, list[tuple[str, object]]] = {}
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        scores = raw.get("per_question") or {}
        if not isinstance(scores, dict):
            continue
        for key, value in scores.items():
            num = question_number(key)
            if num is None:
                continue
            total_by_num.setdefault(num, []).append((key, value))

    drop_nums: list[int] = []
    for num, items in total_by_num.items():
        non_empty = [(k, v) for k, v in items if cell_text(v)]
        if not non_empty:
            continue
        answer_like = [(k, v) for k, v in non_empty if _looks_like_answer_value(v)]
        # 超过 30% 非空值是答案形式 → 这列整体判定为答案列
        if len(answer_like) / len(non_empty) >= 0.3:
            drop_nums.append(num)

    if not drop_nums:
        return
    drop_set = set(drop_nums)
    result.notes.append(
        f"⚠️ 自动识别并跳过了 {len(drop_nums)} 个原始答案列（题号 {', '.join(str(n) for n in sorted(drop_nums))}），"
        f"这些列的值是 A/B/C/D 等字母而非分数。")
    # 同时从 question_columns 和每行 per_question 里移除
    result.question_columns = [(col, num) for col, num in result.question_columns
                               if num not in drop_set]
    for raw in raw_rows:
        scores = raw.get("per_question") or {}
        if isinstance(scores, dict):
            raw["per_question"] = {k: v for k, v in scores.items()
                                  if question_number(k) is None or question_number(k) not in drop_set}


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
    sn_map = normalize_source_no_map(source_no_map)

    # scope 侧的题号集合
    scope_q_nums = set(sn_map.keys())
    # 小分表侧的题号集合
    sc_q_nums = {number for _, q in scorecard_question_cols if (number := question_number(q)) is not None}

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
            for index, sub in enumerate(subs, 1):
                key = sub.get("key", "")
                if not key:
                    continue
                source_no = question_number(sub.get("source_no"))
                label_parts = [f"{p_no}.{index}"]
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
            source_no = question_number(parent.get("source_no"))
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
