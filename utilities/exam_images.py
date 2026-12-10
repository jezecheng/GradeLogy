"""Locate exam/answer figures by PDF image objects, text anchors and a vision model.

The model selects trusted candidate IDs, never filenames or crop coordinates.
Matching and applying are separate so callers can merge against the latest teacher
edits after a slow model request. This module does not open the application DB.
"""
import hashlib
import io
import json
import logging
import math
import os
import re
import tempfile
from collections import defaultdict

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont

import config as cfg
from .prompt_registry import get_prompt_text
from . import llm
from .pdfgrade import MAX_FILE_MB, MAX_PAGES, _image_part, render_page_jpeg
from .pdfium_runtime import PDFIUM_LOCK, close_pdfium_resource

log = logging.getLogger("gradelogy.exam_images")
IMAGE_FIELDS = ("stem_image", "answer_image")
FIGURE_KINDS = {"figure", "diagram", "photo", "plot", "circuit", "drawing", "apparatus"}

IMAGE_MATCH_PROMPT = get_prompt_text("exam.images.candidate_match")

# 扫描版 PDF 专用 prompt —— 没有独立图片候选对象，需要模型直接在整页上框选小图
SCAN_IMAGE_MATCH_PROMPT = get_prompt_text("exam.images.scan_page_match")


def _progress(hook, message, details=None):
    if hook:
        hook(message, details or {})


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _merge_image_boxes(boxes):
    groups = [{"box": box, "objects": 1} for box in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                a, b = groups[i]["box"], groups[j]["box"]
                shared = [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]
                if _area(shared) / max(1e-9, min(_area(a), _area(b))) >= 0.5:
                    groups[i] = {"box": _union([a, b]), "objects": groups[i]["objects"] + groups[j]["objects"]}
                    groups.pop(j)
                    changed = True
                    break
            if changed:
                break
    return sorted(groups, key=lambda item: (round(item["box"][1] / 10), item["box"][0]))


def _pixels(bounds, pdf_size, image_size):
    left, bottom, right, top = bounds
    pw, ph = pdf_size
    width, height = image_size
    return [left / pw * width, (ph - top) / ph * height,
            right / pw * width, (ph - bottom) / ph * height]


def _font():
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Menlo.ttc"):
        if os.path.isfile(path):
            return ImageFont.truetype(path, 16)
    try:
        return ImageFont.load_default(size=16)
    except TypeError:
        return ImageFont.load_default()


def question_index(questions):
    """Return key -> (question, parent), using the existing scope fallback keys."""
    indexed = {}
    for parent in questions or []:
        if not isinstance(parent, dict):
            continue
        key = str(parent.get("key") or parent.get("no") or "")
        if not key:
            continue
        indexed[key] = (parent, None)
        parts = parent.get("subquestions") or []
        for number, part in enumerate(parts if isinstance(parts, list) else [], 1):
            if isinstance(part, dict):
                indexed[str(part.get("key") or f"{key}.{number}")] = (part, parent)
    return indexed


def image_paths(question, field):
    paths = question.get(field + "s")
    paths = [p for p in paths if isinstance(p, str) and p] if isinstance(paths, list) else []
    primary = question.get(field)
    if isinstance(primary, str) and primary and primary not in paths:
        paths.insert(0, primary)
    return list(dict.fromkeys(paths))


def context_signature(question, parent, side):
    """稳定签名：只取题干结构和来源，不受答案文字或教师修改影响。

    side="stem" 和 side="answer" 的签名相同 —— 两者都由题干结构决定，
    答案区域/答案图片的位置只取决于题目标号和母题公共条件，
    不会因 OCR 提取到的 answer 文字或 solution 内容而改变。
    """
    values = [question.get("stem", ""), question.get("source_no", ""), (parent or {}).get("stem", "")]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _anchor_terms(text):
    # Native PDF text and model OCR often differ only in whitespace/LaTeX. Search
    # short Chinese phrases rather than requiring an exact whole-paragraph match.
    clean = re.sub(r"\$[^$]*\$", " ", str(text or ""))
    runs = re.findall(r"[\u4e00-\u9fff]{4,}", clean)
    terms = []
    for run in runs:
        for term in ([run] if len(run) <= 12 else [run[:12], run[-12:]]):
            if term not in terms:
                terms.append(term)
        if len(terms) >= 4:
            break
    return terms[:4]


def _find_text(textpage, term, pdf_size, image_size):
    out = []
    searcher = textpage.search(term)
    try:
        while len(out) < 2:
            occurrence = searcher.get_next()
            if occurrence is None:
                break
            start, count = occurrence
            boxes = [_pixels(textpage.get_charbox(i), pdf_size, image_size) for i in range(start, start + count)]
            boxes = [box for box in boxes if _area(box) > 0]
            if boxes:
                out.append([round(v, 1) for v in _union(boxes)])
    finally:
        close_pdfium_resource(searcher, "searcher", "exam-images")
    return out


def prepare_pdf_images(path, questions, side="stem", progress_hook=None):
    label = "试卷" if side == "stem" else "答案"
    if not path or not os.path.isfile(path) or os.path.splitext(path)[1].lower() != ".pdf":
        return None, f"{label} PDF 不存在或格式不支持"
    if os.path.getsize(path) > MAX_FILE_MB * 1024 * 1024:
        return None, f"{label} PDF 超过 {MAX_FILE_MB}MB"
    with open(path, "rb") as source:
        digest = hashlib.sha256(source.read()).hexdigest()
    indexed = question_index(questions)
    anchors = defaultdict(list)
    pages, candidates, captions, warnings = [], [], [], []
    native_count = 0
    scan_pages = []  # 整页扫描页（没有独立小图对象的页）
    with PDFIUM_LOCK:
        doc = None
        try:
            doc = pdfium.PdfDocument(path)
            if len(doc) > MAX_PAGES:
                return None, f"{label} PDF 超过 {MAX_PAGES} 页配图上限"
            for page_no in range(1, len(doc) + 1):
                page = bitmap = textpage = None
                try:
                    page = doc[page_no - 1]
                    bitmap = page.render(scale=2)
                    image = bitmap.to_pil().convert("RGB")
                    size, pdf_size = image.size, page.get_size()
                    textpage = page.get_textpage()
                    text = textpage.get_text_range() or ""
                    boxes = []
                    rotated = page.get_rotation() != 0
                    for obj in page.get_objects():
                        if obj.type != pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                            continue
                        native_count += 1
                        if rotated:
                            continue
                        l, b, r, t = obj.get_bounds()
                        box = [l, pdf_size[1] - t, r, pdf_size[1] - b]
                        if not all(math.isfinite(v) for v in box) or _area(box) <= 0:
                            continue
                        ratio = _area(box) / (pdf_size[0] * pdf_size[1])
                        if ratio > 0.85:
                            scan_pages.append(page_no)
                            warnings.append(f"{label}第 {page_no} 页为整页扫描图")
                            continue  # 跳过整页扫描图，后续由扫描模式 prompt 处理
                        boxes.append(box)
                    if rotated:
                        warnings.append(f"{label}第 {page_no} 页含旋转，暂不自动裁剪，需人工框选")
                    local = []
                    for number, group in enumerate(_merge_image_boxes(boxes), 1):
                        l, t, r, b = group["box"]
                        bbox = [round(l / pdf_size[0] * size[0], 1), round(t / pdf_size[1] * size[1], 1),
                                round(r / pdf_size[0] * size[0], 1), round(b / pdf_size[1] * size[1], 1)]
                        local.append({"id": f"p{page_no}_f{number}", "page": page_no, "bbox_px": bbox,
                                      "source_objects": group["objects"]})
                    candidates.extend(local)
                    if not rotated:
                        for key, (question, parent) in indexed.items():
                            terms = _anchor_terms(question.get("stem"))
                            if side == "answer":
                                terms += _anchor_terms(question.get("answer"))
                            original_no = str((parent or question).get("source_no") or (parent or question).get("no") or "")
                            number = re.match(r"\s*(\d+)", original_no)
                            # The source question heading is useful even when an
                            # answer consists entirely of an embedded formula.
                            if parent is None and number:
                                headers = [line.strip() for line in text.splitlines()
                                           if re.match(rf"\s*{re.escape(number.group(1))}[.．、]\s*", line)]
                                terms += [line[:24] for line in headers[:1]]
                            for term in list(dict.fromkeys(terms))[:9]:
                                for bbox in _find_text(textpage, term, pdf_size, size):
                                    anchors[key].append({"page": page_no, "text": term, "bbox_px": bbox})
                        # Only short text immediately under/inside a candidate is
                        # offered as a possible caption. The model still decides
                        # whether it is a title rather than unrelated question text.
                        textpage.count_rects()
                        for rect_no in range(textpage.count_rects()):
                            bounds = textpage.get_rect(rect_no)
                            caption = (textpage.get_text_bounded(*bounds) or "").strip()
                            if not caption or len(caption) > 32:
                                continue
                            bbox = _pixels(bounds, pdf_size, size)
                            if any(bbox[0] < item["bbox_px"][2] and bbox[2] > item["bbox_px"][0]
                                   and -8 <= bbox[1] - item["bbox_px"][3] <= 55 for item in local):
                                captions.append({"id": f"p{page_no}_c{len(captions) + 1}", "page": page_no,
                                                 "text": caption, "bbox_px": [round(v, 1) for v in bbox]})
                    draw = ImageDraw.Draw(image)
                    font = _font()
                    for item in local:
                        l, t, r, b = item["bbox_px"]
                        draw.rectangle((l, t, r, b), outline="#dc2626", width=2)
                        tag_width = draw.textbbox((0, 0), item["id"], font=font)[2] + 8
                        tag_top = max(0, t - 24)
                        draw.rectangle((l, tag_top, l + tag_width, tag_top + 23), fill="#dc2626")
                        draw.text((l + 4, tag_top + 1), item["id"], font=font, fill="white")
                    buf = io.BytesIO()
                    image.save(buf, format="JPEG", quality=88)
                    pages.append({"page": page_no, "width": size[0], "height": size[1], "jpeg": buf.getvalue()})
                    _progress(progress_hook, f"{label}：已读取第 {page_no}/{len(doc)} 页，发现 {len(local)} 个图片候选",
                              {"candidate_count": len(candidates), "pdf_pages": len(doc)})
                finally:
                    close_pdfium_resource(textpage, "textpage", path)
                    close_pdfium_resource(bitmap, "bitmap", path)
                    close_pdfium_resource(page, "page", path)
        except Exception:
            log.exception("考试配图 PDF 读取失败 path=%s side=%s", path, side)
            return None, f"{label} PDF 图片候选读取失败，可使用手动截图"
        finally:
            close_pdfium_resource(doc, "document", path)
    return {"sha256": digest, "pages": pages, "candidates": candidates, "captions": captions,
            "anchors": dict(anchors), "native_image_count": native_count,
            "scan_pages": scan_pages, "warnings": list(dict.fromkeys(warnings))}, ""


def _payload_questions(questions, prepared, side):
    def item(question, key):
        out = {"key": key, "no": question.get("no", ""), "source_no": question.get("source_no", ""),
               "stem": str(question.get("stem") or "")[:650], "anchors": prepared["anchors"].get(key, [])}
        if side == "answer":
            out["answer"] = str(question.get("answer") or "")[:650]
            out["solution"] = str(question.get("solution") or "")[:250]
        return out
    out = []
    for parent in questions or []:
        if not isinstance(parent, dict):
            continue
        key = str(parent.get("key") or parent.get("no") or "")
        row = item(parent, key)
        parts = parent.get("subquestions") or []
        row["subquestions"] = [item(part, str(part.get("key") or f"{key}.{i}"))
                               for i, part in enumerate(parts if isinstance(parts, list) else [], 1) if isinstance(part, dict)]
        out.append(row)
    return out


def _confidence(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0 <= number <= 100:
        return None
    if 0 < number <= 1 and (isinstance(value, float) or "." in str(value)):
        number *= 100
    # Never round a below-threshold decimal score upward into auto-attachment.
    return math.floor(number)


def locate_question_images(path, questions, api_url, api_key, model, *, side="stem", mode="split",
                           max_tokens=16384, usage_hook=None, progress_hook=None):
    if side not in ("stem", "answer"):
        return None, "不支持的配图来源"
    label = "试卷" if side == "stem" else "答案"
    prepared, error = prepare_pdf_images(path, questions, side, progress_hook)
    if error:
        return None, error
    result = {"side": side, "source_sha256": prepared["sha256"], "matches": [], "not_needed_keys": [],
              "candidate_count": len(prepared["candidates"]), "native_image_count": prepared["native_image_count"],
              "input_pages": 0, "request_count": 0, "ignored_formula_count": 0,
              "warnings": prepared["warnings"], "rejected_count": 0}
    scan_pages = prepared.get("scan_pages", [])
    indexed = question_index(questions)
    allowed = {key for key, (q, _) in indexed.items() if side == "stem" or not q.get("subquestions")}

    # 扫描模式：PDF 没有独立小图候选，但有整页扫描图，用视觉模型直接在整页上框选小图
    if not prepared["candidates"] and scan_pages:
        return _locate_scan_images(path, questions, prepared, api_url, api_key, model,
                                   result, side, mode, max_tokens, usage_hook, progress_hook)

    if not prepared["candidates"]:
        _progress(progress_hook, f"{label}：没有可独立定位的图片对象，保留手动截图入口")
        return result, ""
    figure_pages = {item["page"] for item in prepared["candidates"]}
    # Adjacent pages retain continuation context without sending an entire large
    # PDF when its figures occur on only a few pages.
    picked = [page for page in prepared["pages"] if any(abs(page["page"] - n) <= 1 for n in figure_pages)]
    request_data = {"source": label, "side": side, "document_mode": mode,
                    "questions": _payload_questions(questions, prepared, side), "allowed_keys": sorted(allowed),
                    "pages": [{k: page[k] for k in ("page", "width", "height")} for page in prepared["pages"]],
                    "candidates": prepared["candidates"], "caption_candidates": prepared["captions"]}
    content = [{"type": "text", "text": IMAGE_MATCH_PROMPT},
               {"type": "text", "text": json.dumps(request_data, ensure_ascii=False)}]
    for page in picked:
        content += [{"type": "text", "text": f"{label}原 PDF 第 {page['page']} 页（带候选 ID）："},
                    _image_part("image/jpeg", page["jpeg"])]
    result["input_pages"] = len(picked)
    result["request_count"] = 1
    _progress(progress_hook, f"{label}：正在匹配 {len(prepared['candidates'])} 个图片候选，并排除公式碎片",
              {"input_pages": len(picked), "candidate_count": len(prepared["candidates"])})
    page_info = f"p{','.join(str(p['page']) for p in picked[:5])}{'...' if len(picked) > 5 else ''}"
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=max_tokens,
                                    usage_hook=usage_hook, stage=f"exam_images.{side}:{page_info}")
    if error:
        return None, f"{label}配图匹配失败：{error}"
    data = llm.extract_json(reply)
    if not isinstance(data, dict) or not isinstance(data.get("matches"), list):
        return None, f"{label}配图结果格式无效" + ("（输出被截断）" if finish == "length" else "")
    candidates = {item["id"]: item for item in prepared["candidates"]}
    captions = {item["id"]: item for item in prepared["captions"]}
    sizes = {page["page"]: (page["width"], page["height"]) for page in prepared["pages"]}
    raw_ignored = data.get("ignored_candidates") or []
    raw_ignored = raw_ignored if isinstance(raw_ignored, list) else []
    ignored = {item.get("id") for item in raw_ignored
               if isinstance(item, dict) and item.get("kind") == "formula" and item.get("id") in candidates}
    result["ignored_formula_count"] = len(ignored)
    raw_not_needed = data.get("not_needed_keys") or []
    if isinstance(raw_not_needed, list):
        result["not_needed_keys"] = [key for key in raw_not_needed if isinstance(key, str) and key in allowed]
    seen = set()
    for raw in data["matches"]:
        if not isinstance(raw, dict):
            result["rejected_count"] += 1
            continue
        key = raw.get("key")
        ids, caption_ids = raw.get("candidate_ids"), raw.get("caption_ids") or []
        confidence = _confidence(raw.get("confidence"))
        if (not isinstance(key, str) or key not in allowed or key in seen or not isinstance(ids, list) or not ids
                or not isinstance(caption_ids, list) or not all(isinstance(i, str) and i in candidates for i in ids)
                or not all(isinstance(i, str) and i in captions for i in caption_ids)
                or any(i in ignored for i in ids) or raw.get("kind") not in FIGURE_KINDS
                or raw.get("status") not in ("matched", "uncertain") or confidence is None):
            result["rejected_count"] += 1
            continue
        pages = sorted({candidates[i]["page"] for i in ids})
        if any(captions[i]["page"] not in pages for i in caption_ids):
            result["rejected_count"] += 1
            continue
        regions = []
        for page_no in pages:
            boxes = [candidates[i]["bbox_px"] for i in ids if candidates[i]["page"] == page_no]
            boxes += [captions[i]["bbox_px"] for i in caption_ids if captions[i]["page"] == page_no]
            l, t, r, b = _union(boxes)
            w, h = sizes[page_no]
            # Small safety padding, clipped to the page. Coordinates are derived
            # exclusively from the trusted PDF candidates and text captions.
            l, t, r, b = max(0, l - 2), max(0, t - 2), min(w, r + 2), min(h, b + 2)
            if r <= l or b <= t:
                continue
            regions.append({"page": page_no, "box": [round(l / w, 6), round(t / h, 6),
                                                      round((r - l) / w, 6), round((b - t) / h, 6)]})
        if not regions:
            result["rejected_count"] += 1
            continue
        q, parent = indexed[key]
        result["matches"].append({"key": key, "status": raw["status"], "confidence": confidence,
                                   "kind": raw["kind"], "candidate_ids": list(dict.fromkeys(ids)),
                                   "regions": regions, "evidence": str(raw.get("evidence") or "")[:300],
                                   "context_signature": context_signature(q, parent, side)})
        seen.add(key)
    result["not_needed_keys"] = [key for key in result["not_needed_keys"] if key not in seen]
    if result["rejected_count"]:
        warning = f"{label}：{result['rejected_count']} 个关联结果未通过题号、图片 ID 或类型校验，未自动附图"
        result["warnings"].append(warning)
        _progress(progress_hook, "⚠ " + warning)
    _progress(progress_hook, f"{label}：匹配到 {len(result['matches'])} 处附图，排除 {len(ignored)} 个公式图片碎片",
              {"matched_count": len(result["matches"]), "ignored_formula_count": len(ignored)})
    return result, ""


def _locate_scan_images(path, questions, prepared, api_url, api_key, model,
                        result, side, mode, max_tokens, usage_hook, progress_hook):
    """扫描版 PDF 配图匹配 —— 没有独立小图对象，让模型直接在整页上框选。"""
    label = "试卷" if side == "stem" else "答案"
    indexed = question_index(questions)
    allowed = {key for key, (q, _) in indexed.items() if side == "stem" or not q.get("subquestions")}
    sizes = {page["page"]: (page["width"], page["height"]) for page in prepared["pages"]}
    scan_pages = prepared.get("scan_pages", [])

    _progress(progress_hook,
              f"{label}：检测到 {len(scan_pages)} 页整页扫描图，使用扫描模式自动框选附图",
              {"scan_pages": scan_pages})

    # 发送所有扫描页（以及相邻页以提供上下文）
    picked = [page for page in prepared["pages"]
              if any(abs(page["page"] - sp) <= 1 for sp in scan_pages)]

    request_data = {
        "source": label, "side": side, "document_mode": mode,
        "questions": _payload_questions(questions, prepared, side),
        "allowed_keys": sorted(allowed),
        "pages": [{k: page[k] for k in ("page", "width", "height")} for page in prepared["pages"]],
        "scan_pages": scan_pages,
    }
    content = [{"type": "text", "text": SCAN_IMAGE_MATCH_PROMPT},
               {"type": "text", "text": json.dumps(request_data, ensure_ascii=False)}]
    for page in picked:
        content += [{"type": "text", "text": f"{label}整页扫描 PDF 第 {page['page']} 页："},
                    _image_part("image/jpeg", page["jpeg"])]

    result["input_pages"] = len(picked)
    result["request_count"] = 1
    page_info = f"p{','.join(str(p['page']) for p in picked[:5])}{'...' if len(picked) > 5 else ''}"
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=max_tokens,
                                    usage_hook=usage_hook, stage=f"exam_images.scan.{side}:{page_info}")
    if error:
        return None, f"{label}扫描版配图匹配失败：{error}"
    data = llm.extract_json(reply)
    if not isinstance(data, dict) or not isinstance(data.get("matches"), list):
        return None, f"{label}扫描版配图结果格式无效" + ("（输出被截断）" if finish == "length" else "")

    raw_not_needed = data.get("not_needed_keys") or []
    if isinstance(raw_not_needed, list):
        result["not_needed_keys"] = [key for key in raw_not_needed if isinstance(key, str) and key in allowed]

    seen = set()
    for raw in data["matches"]:
        if not isinstance(raw, dict):
            result["rejected_count"] += 1
            continue
        key = raw.get("key")
        confidence = _confidence(raw.get("confidence"))
        raw_regions = raw.get("regions")
        if (not isinstance(key, str) or key not in allowed or key in seen
                or not isinstance(raw_regions, list) or not raw_regions
                or raw.get("kind") not in FIGURE_KINDS
                or raw.get("status") not in ("matched", "uncertain")
                or confidence is None):
            result["rejected_count"] += 1
            continue

        # 把模型返回的像素坐标 bbox_px 转换为归一化 box（裁剪函数需要）
        regions = []
        for reg in raw_regions:
            page_no = reg.get("page")
            bbox_px = reg.get("bbox_px")
            if not isinstance(page_no, int) or not isinstance(bbox_px, list) or len(bbox_px) != 4:
                result["rejected_count"] += 1
                continue
            if page_no not in sizes:
                continue
            w, h = sizes[page_no]
            l, t, r, b = bbox_px
            l, t, r, b = max(0, l - 2), max(0, t - 2), min(w, r + 2), min(h, b + 2)
            if r <= l or b <= t:
                continue
            regions.append({"page": page_no,
                            "box": [round(l / w, 6), round(t / h, 6),
                                    round((r - l) / w, 6), round((b - t) / h, 6)]})
        if not regions:
            result["rejected_count"] += 1
            continue
        q, parent = indexed[key]
        result["matches"].append({
            "key": key, "status": raw["status"], "confidence": confidence,
            "kind": raw["kind"], "candidate_ids": [],
            "regions": regions, "evidence": str(raw.get("evidence") or "")[:300],
            "context_signature": context_signature(q, parent, side)})
        seen.add(key)

    result["not_needed_keys"] = [key for key in result["not_needed_keys"] if key not in seen]
    if result["rejected_count"]:
        warning = f"{label}：扫描模式有 {result['rejected_count']} 个关联结果未通过校验"
        result["warnings"].append(warning)
        _progress(progress_hook, "⚠ " + warning)
    _progress(progress_hook,
              f"{label}扫描模式：匹配到 {len(result['matches'])} 处附图",
              {"matched_count": len(result["matches"])})
    return result, ""


def _save_crop(path, region, digest, storage_dir, relative_dir):
    identity = json.dumps([digest, region], sort_keys=True).encode()
    name = "auto_" + hashlib.sha256(identity).hexdigest()[:24] + ".jpg"
    relative = "/".join((relative_dir.strip("/"), name))
    root = os.path.realpath(storage_dir)
    destination = os.path.realpath(os.path.join(root, *relative.split("/")))
    if os.path.commonpath((root, destination)) != root:
        raise ValueError("裁剪图片目录非法")
    if os.path.exists(destination):
        with Image.open(destination) as image:
            image.verify()
        return relative
    data = render_page_jpeg(path, region["page"], scale=2, quality=88, box=region["box"])
    if not data:
        raise ValueError("PDF 配图裁剪失败")
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(destination), prefix=".auto-image-", delete=False) as output:
            temp_name = output.name
            output.write(data)
        os.replace(temp_name, destination)
        temp_name = None
    finally:
        if temp_name and os.path.isfile(temp_name):
            os.unlink(temp_name)
    return relative


def apply_image_matches(questions, reference_questions, result, path, storage_dir, relative_dir,
                        *, threshold=None, progress_hook=None):
    """Update image fields only; preserve manual pictures and changed text.

    Callers must additionally check that the exam still references the same PDF
    and use an optimistic DB update so concurrent edits are not overwritten.
    """
    side = result["side"]
    field = "stem_image" if side == "stem" else "answer_image"
    threshold = int(threshold if threshold is not None else cfg.get("EXAM_IMAGE_AUTO_ATTACH_CONFIDENCE", 90))
    threshold = max(1, min(100, threshold))
    indexed, reference = question_index(questions), question_index(reference_questions)
    summary = {"attached": 0, "pending": 0, "manual_preserved": 0, "stale_skipped": 0, "failed": 0}
    try:
        with open(path, "rb") as source:
            current_digest = hashlib.sha256(source.read()).hexdigest()
    except OSError:
        summary["failed"] = len(result["matches"])
        _progress(progress_hook, "原 PDF 暂时无法读取，附图未保存，可手动截图补充")
        return summary
    if current_digest != result["source_sha256"]:
        summary["stale_skipped"] = len(result["matches"])
        _progress(progress_hook, "原 PDF 已变更，旧配图结果未写回")
        return summary
    for match in result["matches"]:
        key = match["key"]
        if key not in indexed:
            summary["stale_skipped"] += 1
            continue
        question, parent = indexed[key]
        if context_signature(question, parent, side) != match["context_signature"]:
            summary["stale_skipped"] += 1
            continue
        if image_paths(question, field) and question.get(field + "_source") != "auto":
            summary["manual_preserved"] += 1
            continue
        meta = {"confidence": match["confidence"], "evidence": match["evidence"],
                "source_sha256": result["source_sha256"], "page": match["regions"][0]["page"],
                "regions": match["regions"], "kind": match["kind"], "candidate_ids": match["candidate_ids"]}
        if match["status"] != "matched" or match["confidence"] < threshold:
            meta["status"] = "low_confidence" if match["status"] == "matched" else "uncertain"
            question[field + "_meta"] = meta
            summary["pending"] += 1
            _progress(progress_hook, f"题目 {question.get('no', key)}：{match['confidence']}% 配图信心未达到自动附图条件，可手动截图")
            continue
        try:
            paths = [_save_crop(path, region, result["source_sha256"], storage_dir, relative_dir)
                     for region in match["regions"]]
        except (OSError, ValueError, Image.DecompressionBombError):
            log.exception("考试附图保存失败 key=%s side=%s", key, side)
            meta["status"] = "save_failed"
            question[field + "_meta"] = meta
            summary["failed"] += 1
            continue
        question[field] = paths[0]
        if len(paths) > 1:
            question[field + "s"] = paths
        else:
            question.pop(field + "s", None)
        question[field + "_source"] = "auto"
        meta["status"] = "attached"
        question[field + "_meta"] = meta
        if side == "stem":
            question["needs_image"] = True
        summary["attached"] += 1
        _progress(progress_hook, f"题目 {question.get('no', key)}：{match['confidence']}% 配图信心，已自动附加{'题干' if side == 'stem' else '答案'}图片")
    for key in result.get("not_needed_keys", []):
        if key not in indexed or key not in reference:
            continue
        q, parent = indexed[key]
        old, old_parent = reference[key]
        if context_signature(q, parent, side) != context_signature(old, old_parent, side):
            continue
        if image_paths(q, field):
            continue
        q[field + "_meta"] = {"status": "not_needed", "source_sha256": result["source_sha256"]}
        if side == "stem" and not image_paths(parent or {}, field):
            q["needs_image"] = False
    return summary
