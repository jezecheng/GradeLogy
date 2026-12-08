"""我的卡片：TSV 批量导入的解析、HTML 白名单消毒与默认格式。

默认导入格式为 3 列制表符分隔（可直接从 Anki 导出或 Excel 复制粘贴）：

    正面<TAB>背面<TAB>标签

- 首行可以是表头「正面 背面 标签」，会自动跳过。
- 一个文件一行一张卡；卡片内需要换行时用 <br>，不要用真实换行。
- 标签用空格分隔，可留空。
- 正面/背面支持轻量 HTML（<b> <i> <br> <sub> <sup> 等）与 $...$ LaTeX；
  其它标签、全部标签属性（含 on* 事件与 style）会被丢弃，避免执行脚本。
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

MAX_CARDS_PER_IMPORT = 500
MAX_FRONT_CHARS = 4000
MAX_BACK_CHARS = 20000
MAX_TAGS_CHARS = 300
MAX_SUBJECT_CHARS = 40

# 知识点考查式卡片模板：表头 + 两条示例（下载后可直接替换内容）
DEFAULT_TSV_TEMPLATE = (
    "正面\t背面\t标签\n"
    "返滴定+置换滴定测 Al³⁺ 时，加入 NH₄F 煮沸的作用是什么？后续滴加的 Zn²⁺ 标准溶液滴定的是什么物质？"
    "\t1. <b>NH₄F 作用</b>：F⁻ 与 Al³⁺ 生成更稳定的 [AlF₆]³⁻，将原先与 Al³⁺ 结合的 EDTA <b>定量置换（解蔽）</b>出来。"
    "<br>2. <b>滴定对象</b>：Zn²⁺ 标准溶液滴定的是<b>被置换出来的游离 EDTA</b>。\t分析化学 配位滴定 错题复盘\n"
    "在 pH=5~6 用二甲酚橙指示 EDTA 滴定 Zn²⁺ 时，加入 NH₄F 主要掩蔽哪三种常见金属离子？"
    "\t1. <b>Al³⁺</b>：生成稳定的 [AlF₆]³⁻ 配离子；<br>2. <b>Ca²⁺、Mg²⁺</b>：生成难溶的 CaF₂、MgF₂ 沉淀。\t分析化学 掩蔽剂 错题复盘\n"
)

_ALLOWED_TAGS = frozenset({
    "b", "strong", "i", "em", "u", "s", "del", "br", "p", "div", "span",
    "ul", "ol", "li", "sub", "sup", "code", "pre", "blockquote",
    "table", "thead", "tbody", "tr", "th", "td", "hr",
})
_VOID_TAGS = frozenset({"br", "hr"})


class _Sanitizer(HTMLParser):
    """按白名单重建 HTML：只保留允许的标签，丢弃所有属性与其它标签。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _VOID_TAGS:
            self.parts.append(f"<{tag}>")
        elif tag in _ALLOWED_TAGS:
            self.parts.append(f"<{tag}>")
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
