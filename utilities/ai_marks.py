# -*- coding: utf-8 -*-
"""AI 厂商/模型标记：系统题库与课程考试的试卷、母题共用。

标记以 JSON 列表保存，允许多个模型同时标记同一份试卷或母题。
厂商图标来自 @lobehub/icons-static-svg（MIT），放在 static/ai-logos/。
"""
import json
import re
from datetime import datetime

AI_VENDORS = (
    {"id": "openai", "name": "OpenAI", "logo": "openai.svg",
     "models": ("GPT-5", "GPT-4.1", "GPT-4o", "o3")},
    {"id": "anthropic", "name": "Anthropic", "logo": "claude.svg",
     "models": ("Claude Opus 4.5", "Claude Sonnet 4.5", "Claude Haiku 4.5")},
    {"id": "google", "name": "Google", "logo": "gemini.svg",
     "models": ("Gemini 3.8 Flash", "Gemini 3 Pro", "Gemini 3 Flash", "Gemini 2.5 Pro")},
    {"id": "deepseek", "name": "DeepSeek", "logo": "deepseek.svg",
     "models": ("DeepSeek V4 Pro", "DeepSeek V4 Flash", "DeepSeek V3.2")},
    {"id": "alibaba", "name": "阿里云通义", "logo": "qwen.svg",
     "models": ("Qwen3-Max", "Qwen3-VL", "Qwen2.5-VL")},
    {"id": "moonshot", "name": "月之暗面 Kimi", "logo": "kimi.svg",
     "models": ("Kimi K3", "Kimi K2")},
    {"id": "zhipu", "name": "智谱 AI", "logo": "zhipu.svg",
     "models": ("GLM-5", "GLM-4.6", "GLM-4.5V")},
    {"id": "bytedance", "name": "字节豆包", "logo": "doubao.svg",
     "models": ("Doubao Seed 1.6", "Doubao 1.5 Pro", "Doubao 1.5 Vision")},
    {"id": "baidu", "name": "百度文心", "logo": "baidu.svg",
     "models": ("ERNIE 5.0", "ERNIE 4.5")},
    {"id": "tencent", "name": "腾讯混元", "logo": "hunyuan.svg",
     "models": ("Hunyuan Vision", "Hunyuan TurboS")},
    {"id": "minimax", "name": "MiniMax", "logo": "minimax.svg",
     "models": ("MiniMax M3", "MiniMax M2")},
    {"id": "xai", "name": "xAI", "logo": "grok.svg",
     "models": ("Grok 4", "Grok 4 Fast")},
    {"id": "meta", "name": "Meta", "logo": "meta.svg",
     "models": ("Llama 4 Maverick", "Llama 4 Scout")},
    {"id": "mistral", "name": "Mistral AI", "logo": "mistral.svg",
     "models": ("Mistral Large 3", "Mistral Medium 3")},
)

VENDOR_BY_ID = {vendor["id"]: vendor for vendor in AI_VENDORS}
_ALIASES = {
    "openai": "openai", "gpt": "openai", "chatgpt": "openai",
    "anthropic": "anthropic", "claude": "anthropic",
    "google": "google", "gemini": "google", "gemma": "google",
    "deepseek": "deepseek",
    "qwen": "alibaba", "alibaba": "alibaba", "tongyi": "alibaba", "通义": "alibaba",
    "kimi": "moonshot", "moonshot": "moonshot",
    "zhipu": "zhipu", "glm": "zhipu", "chatglm": "zhipu",
    "doubao": "bytedance", "bytedance": "bytedance", "seed": "bytedance",
    "baidu": "baidu", "ernie": "baidu", "文心": "baidu",
    "hunyuan": "tencent", "tencent": "tencent", "混元": "tencent",
    "minimax": "minimax", "abab": "minimax",
    "grok": "xai", "xai": "xai",
    "meta": "meta", "llama": "meta",
    "mistral": "mistral", "mixtral": "mistral",
}
_MODEL_HINTS = (
    ("openai", ("gpt", "chatgpt", "o1-", "o3-", "o4-")),
    ("anthropic", ("claude",)),
    ("google", ("gemini", "gemma", "bard")),
    ("deepseek", ("deepseek",)),
    ("alibaba", ("qwen", "tongyi", "通义")),
    ("moonshot", ("kimi", "moonshot")),
    ("zhipu", ("glm", "zhipu", "chatglm")),
    ("bytedance", ("doubao", "豆包")),
    ("baidu", ("ernie", "文心")),
    ("tencent", ("hunyuan", "混元")),
    ("minimax", ("minimax", "abab")),
    ("xai", ("grok",)),
    ("meta", ("llama",)),
    ("mistral", ("mistral", "mixtral")),
)
SOURCE_LABELS = {"manual": "手动标记", "review": "答案核对", "grade": "作业批改",
                 "generate": "资料生成（非答案核验）", "tagify": "知识点标签生成"}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def vendor_id(value):
    """把厂商 ID、中文名或模型名统一成厂商 ID；无法识别时返回 other。"""
    key = str(value or "").strip().lower()
    if not key:
        return ""
    if key in VENDOR_BY_ID:
        return key
    if key in _ALIASES:
        return _ALIASES[key]
    for vid, hints in _MODEL_HINTS:
        if any(hint in key for hint in hints):
            return vid
    return "other"


def _display_model(vendor, model):
    """去掉与厂商重复的前缀，例如 google/gemini-3-pro → gemini-3-pro。"""
    text = str(model or "").strip()
    if "/" in text:
        prefix, rest = text.split("/", 1)
        if rest.strip() and vendor_id(prefix) in (vendor, "other"):
            return rest.strip()
    return text


def _mark_key(model):
    """去重键：忽略大小写、空格、连字符差异，避免同一模型重复标记。"""
    return re.sub(r"[\s\-_]+", "", str(model or "").lower())


def make_mark(vendor="", model="", source="manual", by="", at=""):
    model = str(model or "").strip()
    if not model:
        return None
    vid = vendor_id(vendor) or vendor_id(model) or "other"
    catalog = VENDOR_BY_ID.get(vid)
    return {
        "vendor": vid,
        "vendor_name": catalog["name"] if catalog else "其他",
        "logo": catalog["logo"] if catalog else "generic.svg",
        "model": _display_model(vid, model),
        "source": source if source in SOURCE_LABELS else "manual",
        "by": str(by or "").strip(),
        "at": str(at or "").strip() or _now(),
    }


def normalize(raw):
    """把数据库里的 JSON 或旧格式列表转成去重后的标记列表。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    marks, seen = [], set()
    for item in raw:
        if isinstance(item, dict):
            mark = make_mark(item.get("vendor"), item.get("model"),
                             source=item.get("source") or "manual",
                             by=item.get("by") or "", at=item.get("at") or "")
        else:
            mark = make_mark(model=item)
        if not mark:
            continue
        key = (mark["vendor"], _mark_key(mark["model"]))
        if key in seen:
            continue
        seen.add(key)
        marks.append(mark)
    return marks


def dump(marks):
    return json.dumps(marks, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def union(*groups):
    """按厂商 + 模型取并集；先出现的标记保留来源、操作者与时间。"""
    return normalize([mark for group in groups for mark in normalize(group)])


def difference(marks, other):
    keys = {(mark["vendor"], _mark_key(mark["model"])) for mark in normalize(other)}
    return [mark for mark in normalize(marks) if (mark["vendor"], _mark_key(mark["model"])) not in keys]


def add(marks, vendor="", model="", source="manual", by=""):
    """追加一个标记；已存在同一厂商+模型时返回 changed=False。"""
    current = normalize(marks)
    mark = make_mark(vendor, model, source=source, by=by)
    if not mark:
        return current, False
    key = (mark["vendor"], _mark_key(mark["model"]))
    if any((item["vendor"], _mark_key(item["model"])) == key for item in current):
        return current, False
    return current + [mark], True


def remove(marks, vendor="", model=""):
    current = normalize(marks)
    vid = vendor_id(vendor) or vendor_id(model)
    target = _mark_key(_display_model(vid, model))
    kept = [item for item in current
            if not (item["vendor"] == vid and _mark_key(item["model"]) == target)]
    return kept, len(kept) != len(current)


def split_selection(value):
    """下拉菜单按钮值 vendor|model → (vendor, model)。"""
    vendor, _, model = str(value or "").partition("|")
    return vendor.strip(), model.strip()


def is_catalog_model(vendor, model):
    """手动下拉只接受目录内的厂商和模型，避免写入拼写错误。"""
    vid = vendor_id(vendor)
    catalog = VENDOR_BY_ID.get(vid)
    if not catalog:
        return False
    return str(model or "").strip().lower() in {m.lower() for m in catalog["models"]}


def source_label(mark):
    return SOURCE_LABELS.get(mark.get("source"), "标记")
