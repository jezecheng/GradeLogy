"""Preserve and inspect a supplied PDF, then render pages and embedded assets.

This module intentionally contains no paper-specific source path, crop boxes,
question keys, answers, or exam data. Crop configuration comes from the current
paper's inspected pages and task data.
"""
import hashlib
import io
import json
import shutil
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image


def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def inspect_pdf(source, processing_dir, scale=3.0):
    """Copy source bytes unchanged; render pages and inventory PDF objects.

    Bboxes in the object inventory are normalized visible-page XYWH with a
    top-left origin. They identify PDF objects only; they are not crop approval.
    """
    source = Path(source).resolve(strict=True)
    processing = Path(processing_dir).resolve()
    for name in ("pages", "images/embedded", "native-text"):
        (processing / name).mkdir(parents=True, exist_ok=True)
    target = processing / "exam.pdf"
    source_hash = _digest(source)
    if target.exists():
        if _digest(target) != source_hash:
            raise ValueError("Existing exam.pdf differs from the supplied paper; refusing to overwrite it")
    else:
        shutil.copy2(source, target)

    info = {
        "source_filename": source.name,
        "sha256": source_hash,
        "size_bytes": source.stat().st_size,
        "preserved_copy": "exam.pdf",
        "renderer": "pypdfium2",
        "render_scale": scale,
        "pages": [],
        "text_layer_present": False,
        "vector_metafiles": [],
    }
    with pdfium.PdfDocument(str(target)) as document:
        info["page_count"] = len(document)
        for index in range(len(document)):
            page = document[index]
            width, height = page.get_size()
            textpage = page.get_textpage()
            text = textpage.get_text_range()
            char_count = textpage.count_chars()
            textpage.close()
            info["text_layer_present"] |= bool(char_count)
            text_name = f"native-text/page_{index + 1:02d}.txt"
            (processing / text_name).write_text(text, encoding="utf-8")
            bitmap = page.render(scale=scale)
            image = bitmap.to_pil().copy()
            bitmap.close()
            page_name = f"pages/page_{index + 1:02d}.png"
            image.convert("RGB").save(processing / page_name, format="PNG", optimize=True)

            objects = []
            for number, obj in enumerate(page.get_objects(), 1):
                bounds = list(obj.get_bounds())
                left, bottom, right, top = bounds
                entry = {
                    "index": number,
                    "pdfium_object_type": obj.type,
                    "pdf_bounds_points": bounds,
                    "visible_page_bbox": [left / width, 1 - top / height,
                                           (right - left) / width, (top - bottom) / height],
                }
                if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                    encoded = io.BytesIO()
                    obj.extract(encoded, fb_format="png")
                    encoded.seek(0)
                    with Image.open(encoded) as decoded:
                        raw_image = decoded.convert("RGB")
                    name = f"images/embedded/page_{index + 1:02d}_object_{number:02d}.png"
                    output = processing / name
                    raw_image.save(output, format="PNG", optimize=True)
                    entry.update(path=name, pixel_size=list(raw_image.size), filters=list(obj.get_filters()),
                                 sha256=_digest(output))
                objects.append(entry)
            info["pages"].append({
                "page": index + 1,
                "size_points": [width, height],
                "rendered_pixels": list(image.size),
                "rendered_image": page_name,
                "native_text_file": text_name,
                "native_text_chars": char_count,
                "objects": objects,
            })
            page.close()
    _write_json(processing / "source-info.json", info)
    return info
