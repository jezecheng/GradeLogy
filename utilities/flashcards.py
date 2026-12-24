"""我的卡片：TSV 批量导入的解析、HTML 白名单消毒与默认格式。

默认导入格式为 3 列制表符分隔（可直接从 Anki 导出或 Excel 复制粘贴）：

    正面<TAB>背面<TAB>标签

- 首行可以是表头「正面 背面 标签」，会自动跳过。
- 一个文件一行一张卡；卡片内需要换行时用 <br>，不要用真实换行。
- 标签用空格分隔，可留空。
- 正面/背面支持轻量 HTML（<b> <i> <br> <sub> <sup> 等）与 $...$ LaTeX；
  <span> 上的 color、font-weight、font-size 会按白名单保留（可做红色重点标记），
  其它标签、事件属性（on*）、url() 等会被丢弃，避免执行脚本。
"""
from __future__ import annotations

import hashlib
import html
import re
from html.parser import HTMLParser

MAX_CARDS_PER_IMPORT = 500
MAX_FRONT_CHARS = 4000
MAX_BACK_CHARS = 20000
MAX_TAGS_CHARS = 300
MAX_SUBJECT_CHARS = 40
MAX_DECK_NAME_CHARS = 40

# 学段是卡组属性而非物理目录：与学科、课程一样只用于筛选。
STAGES = ("小学", "初中", "高中", "大学", "通用")
STAGE_CHOICES = STAGES
DECK_SCOPES = ("system", "personal")

TSV_HEADER = "正面\t背面\t标签"

# 示例卡片：知识点考查式，同时演示 HTML 排版与 $...$ LaTeX 公式。
# 页面在无卡片时用它做翻转演示，也允许下载后修改再导入。
SAMPLE_CARD = {
    "front": ("返滴定 + 置换滴定测定 $\\mathrm{Al}^{3+}$ 时，加入 NH₄F 煮沸的作用是什么？"
              "后续的 $\\mathrm{Zn}^{2+}$ 标准溶液滴定的是什么物质？"),
    "back": ("1. <b>NH₄F 作用</b>：F⁻ 与 Al³⁺ 生成更稳定的 [AlF₆]³⁻，"
             "把原先与 Al³⁺ 结合的 EDTA <b>定量置换（解蔽）</b>出来。"
             "<br>2. <b>滴定对象</b>：Zn²⁺ 标准溶液滴定的是<b>被置换出的游离 EDTA</b>，"
             "由 $n(\\mathrm{Al}^{3+})=n(\\mathrm{Zn}^{2+})$ 算得铝含量。"),
    "tags": "分析化学 配位滴定 错题复盘",
}


def tsv_line(card: dict) -> str:
    """把一张卡序列化为一行 TSV；单元格内的真实换行压成空格。"""
    return "\t".join(" ".join(str(card.get(key, "")).splitlines())
                     for key in ("front", "back", "tags"))


# 单张示例卡（可直接下载、修改、手动导入）；模板与页面示例共用这一张。
SAMPLE_TSV = f"{TSV_HEADER}\n{tsv_line(SAMPLE_CARD)}\n"

DEFAULT_TSV_TEMPLATE = SAMPLE_TSV

_ALLOWED_TAGS = frozenset({
    "b", "strong", "i", "em", "u", "s", "del", "br", "p", "div", "span",
    "ul", "ol", "li", "sub", "sup", "code", "pre", "blockquote",
    "table", "thead", "tbody", "tr", "th", "td", "hr",
})
_VOID_TAGS = frozenset({"br", "hr"})

# span 上允许保留的内联样式：只用颜色/字重/字号，值必须匹配白名单，其余属性一律丢弃。
_STYLE_VALUE_RULES = {
    "color": re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|rgba?\(\s*[\d.,%\s]+\))$"),
    "font-weight": re.compile(r"^(normal|bold|bolder|lighter|[1-9]00)$"),
    "font-size": re.compile(r"^\d{1,3}(?:\.\d+)?(?:px|em|rem|%)$"),
}


def _safe_style(value) -> str:
    """把 style 收窄成白名单声明；含 url()、expression 等一律不保留。"""
    kept = []
    for chunk in str(value or "").split(";"):
        prop, _, raw = chunk.partition(":")
        prop = prop.strip().lower()
        raw = raw.strip()
        rule = _STYLE_VALUE_RULES.get(prop)
        if rule and rule.match(raw):
            kept.append(f"{prop}:{raw}")
    return ";".join(kept)


class _Sanitizer(HTMLParser):
    """按白名单重建 HTML：保留允许的标签，仅 span 保留受限的 color/字重/字号。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _VOID_TAGS:
            self.parts.append(f"<{tag}>")
        elif tag in _ALLOWED_TAGS:
            style = _safe_style(dict(attrs).get("style")) if tag == "span" else ""
            attrs_html = f' style="{html.escape(style)}"' if style else ""
            self.parts.append(f"<{tag}{attrs_html}>")
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag not in _ALLOWED_TAGS or tag in _VOID_TAGS or tag not in self.stack:
            return
        while self.stack:
            opened = self.stack.pop()
            self.parts.append(f"</{opened}>")
            if opened == tag:
                break

    def handle_data(self, data):
        self.parts.append(html.escape(data, quote=False))

    def close(self):
        super().close()
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")


def sanitize_html(value) -> str:
    """白名单消毒：保留排版标签与文本，移除脚本、事件属性、外链等。"""
    parser = _Sanitizer()
    parser.feed(str(value or ""))
    parser.close()
    return "".join(parser.parts).strip()


_TAG_RE = re.compile(r"<[^>]*>")


def plain_text(value, limit: int = 120) -> str:
    """去掉标签后的纯文本摘要，仅用于列表展示。"""
    text = html.unescape(_TAG_RE.sub(" ", str(value or "")))
    text = " ".join(text.split())
    if limit and len(text) > limit:
        return text[:limit] + "…"
    return text


def content_hash(front_html, back_html, template="basic") -> str:
    """卡片内容的稳定指纹，用于同一卡组内导入去重。

    忽略标签与多余空白，只比较最终呈现的文本与模板，避免同一道题
    因 HTML 写法不同被重复导入。
    """
    text = f"{template} {plain_text(front_html, 0)} {plain_text(back_html, 0)}"
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def lint_card(front_html, back_html) -> list[str]:
    """发布/创建前的轻量质量门禁，返回可读提示（不阻断保存）。

    依据 SuperMemo 20 Rules 与 Anki 社区实践：一张卡只考一个点、
    正面保持简短、答案尽量自足，避免把整段讲义塞进一张卡。
    """
    warnings: list[str] = []
    front = plain_text(front_html, 0)
    back = plain_text(back_html, 0)
    if len(front) < 2:
        warnings.append("正面过短，建议写成一个明确的问题")
    if len(front) > 160:
        warnings.append(f"正面 {len(front)} 字，建议拆成多张更小的卡片")
    if len(back) > 1200:
        warnings.append(f"背面 {len(back)} 字，建议提炼关键结论，把推导放到解析里")
    if front.count("？") + front.count("?") > 1:
        warnings.append("正面包含多个问号，可能一次考了多个知识点")
    return warnings


def parse_tsv(text) -> tuple[list[dict], list[str]]:
    """解析默认 TSV：正面 / 背面 / 标签。返回 (卡片列表, 错误说明列表)。"""
    cards: list[dict] = []
    errors: list[str] = []
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return [], ["导入内容为空"]

    first_line_checked = False
    for lineno, line in enumerate(raw.split("\n"), 1):
        if not line.strip():
            continue
        cols = line.split("\t")
        if not first_line_checked:
            first_line_checked = True
            if (len(cols) >= 2
                    and cols[0].strip().lower() in ("正面", "front")
                    and cols[1].strip().lower() in ("背面", "back")):
                continue
        if len(cols) < 2:
            errors.append(f"第 {lineno} 行缺少制表符分隔，应为「正面⇥背面⇥标签」")
            continue
        front = cols[0].strip()
        back = cols[1].strip()
        tags = " ".join(" ".join(cols[2:]).split())
        if not front:
            errors.append(f"第 {lineno} 行正面为空，已跳过")
            continue
        if not back:
            errors.append(f"第 {lineno} 行背面为空，已跳过")
            continue
        if len(front) > MAX_FRONT_CHARS:
            errors.append(f"第 {lineno} 行正面超过 {MAX_FRONT_CHARS} 字，已跳过")
            continue
        if len(back) > MAX_BACK_CHARS:
            errors.append(f"第 {lineno} 行背面超过 {MAX_BACK_CHARS} 字，已跳过")
            continue
        cards.append({"front": front, "back": back, "tags": tags[:MAX_TAGS_CHARS]})
        if len(cards) >= MAX_CARDS_PER_IMPORT:
            errors.append(f"单次最多导入 {MAX_CARDS_PER_IMPORT} 张，后续行未导入")
            break
    if not cards and not errors:
        errors.append("没有解析到有效卡片")
    return cards, errors


# ---------- 复习调度（简化 SM-2，对齐 Anki 的卡片状态） ----------
DAY_SECONDS = 86400
LEARNING_STEPS_MIN = (10, 24 * 60)  # 10 分钟 → 1 天；校园场景不做分钟级反复
GRADUATING_INTERVAL_DAYS = 3.0
EASY_INTERVAL_DAYS = 5.0
MAX_INTERVAL_DAYS = 180.0
INITIAL_EASE = 2.5
MIN_EASE = 1.3
MATURE_INTERVAL_DAYS = 21
LEECH_LAPSES = 8
DAILY_NEW_LIMIT = 20

RATINGS = ("again", "hard", "good", "easy")
RATING_LABELS = {"again": "忘记", "hard": "困难", "good": "良好", "easy": "简单"}


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _state_of(card):
    state = str(card.get("state") or "new")
    return state if state in ("new", "learning", "relearning", "review") else "new"


def _finish_review(interval, ease, now):
    interval = max(1.0, min(MAX_INTERVAL_DAYS, round(interval, 1)))
    return {"state": "review", "step": 0, "interval_days": interval,
            "ease": max(MIN_EASE, round(ease, 2)),
            "due_at": now + int(round(interval * DAY_SECONDS))}


def _stay_in_steps(state, step, minutes, interval, ease, now):
    return {"state": state, "step": step, "interval_days": interval,
            "ease": max(MIN_EASE, round(ease, 2)),
            "due_at": now + int(minutes * 60)}


def schedule(card, rating, now):
    """按评分返回下一状态字段（state/step/interval_days/ease/due_at）。

    card 需要包含 state、step、interval_days、ease；其余字段不参与计算。
    """
    if rating not in RATINGS:
        raise ValueError(f"未知评分：{rating}")
    state = _state_of(card)
    step = max(0, int(_num(card.get("step"), 0)))
    interval = max(0.0, _num(card.get("interval_days"), 0.0))
    ease = max(MIN_EASE, _num(card.get("ease"), INITIAL_EASE))
    steps = LEARNING_STEPS_MIN

    if state == "review":
        if rating == "again":
            return {"state": "relearning", "step": 0, "interval_days": interval,
                    "ease": max(MIN_EASE, round(ease - 0.2, 2)),
                    "due_at": now + steps[0] * 60}
        if rating == "hard":
            return _finish_review(interval * 1.2, ease - 0.15, now)
        if rating == "easy":
            return _finish_review(interval * ease * 1.3, ease + 0.15, now)
        return _finish_review(interval * ease, ease, now)

    # 新卡、学习中、重学中：按学习步骤推进
    step = 0 if state == "new" else min(step, len(steps) - 1)
    working_state = "learning" if state == "new" else state
    if rating == "again":
        return _stay_in_steps(working_state, 0, steps[0], interval, ease, now)
    if rating == "hard":
        return _stay_in_steps(working_state, step, steps[step], interval, ease, now)
    if rating == "good" and step + 1 < len(steps):
        return _stay_in_steps(working_state, step + 1, steps[step + 1], interval, ease, now)
    # 学习最后一步选「良好」或任意步骤选「简单」→ 毕业
    if state == "relearning":
        graduate = max(1.0, interval * 0.5)
    else:
        graduate = EASY_INTERVAL_DAYS if rating == "easy" else GRADUATING_INTERVAL_DAYS
    return _finish_review(graduate, ease, now)


def _wait_text(seconds):
    minutes = int(round(max(0, seconds) / 60))
    if minutes < 60:
        return f"{minutes} 分钟后" if minutes else "现在"
    if minutes < 24 * 60:
        return f"{int(round(minutes / 60))} 小时后"
    days = int(round(minutes / (24 * 60)))
    return "明天" if days == 1 else f"{days} 天后"


def preview_labels(card, now):
    """四个评分按钮上的「下次再见」提示，如 {'good': '明天', ...}。"""
    return {rating: _wait_text(schedule(card, rating, now)["due_at"] - now)
            for rating in RATINGS}


def due_text(due_at, now):
    """到期时间的人话描述：现在 / 3 分钟后 / 逾期 2 天。"""
    if due_at is None:
        return "未安排"
    diff = int(due_at) - now
    if diff > 0:
        return _wait_text(diff)
    overdue_days = (now - int(due_at)) // DAY_SECONDS
    return "现在" if overdue_days < 1 else f"逾期 {overdue_days} 天"


def state_label(card):
    if card.get("suspended"):
        return "已暂停"
    state = _state_of(card)
    if state == "new":
        return "新卡"
    if state == "learning":
        return "学习中"
    if state == "relearning":
        return "重学中"
    return "已熟练" if _num(card.get("interval_days")) >= MATURE_INTERVAL_DAYS else "复习中"


def state_class(card):
    if card.get("suspended"):
        return "is-suspended"
    state = _state_of(card)
    if state == "review":
        return "is-mastered" if _num(card.get("interval_days")) >= MATURE_INTERVAL_DAYS else "is-review"
    return {"new": "is-new", "learning": "is-learning", "relearning": "is-relearning"}.get(state, "is-new")


def is_due(card, now):
    """到期待复习（不含新卡与已暂停）；due_at 缺失按立即到期处理。"""
    if card.get("suspended"):
        return False
    state = _state_of(card)
    if state == "new":
        return False
    if card.get("due_at") is None:
        return True
    return int(card["due_at"]) <= now
