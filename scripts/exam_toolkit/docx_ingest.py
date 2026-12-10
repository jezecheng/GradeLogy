"""Mechanical DOCX ingestion; never OCR, solve questions, or infer crop regions."""
import argparse
import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from PIL import Image

from scripts.exam_toolkit.pdf_ingest import inspect_pdf
from utilities import system_bank as bank

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "o": "urn:schemas-microsoft-com:office:office",
    "v": "urn:schemas-microsoft-com:vml",
}
MAX_DOCX_EXTRACT_BYTES = 256 * 1024 * 1024
MAX_XML_BYTES = 20 * 1024 * 1024


def _tag(prefix, name):
    return "{" + NS[prefix] + "}" + name


def _hash(path):
    with Path(path).open("rb") as stream:
        return bank._copy_and_hash(stream, limit=MAX_DOCX_EXTRACT_BYTES)


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _xml(archive, members, name):
    if name not in members or members[name].file_size > MAX_XML_BYTES:
        raise ValueError(f"Missing or oversized DOCX XML: {name}")
    raw = archive.read(name)
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("DOCX XML must not contain a DTD or entity declarations")
    return ET.fromstring(raw)


def inspect_docx(source, processing_dir):
    """Preserve bytes, ordered blocks, object references and original media.

    Block positions are logical DOCX locations, NOT asserted printed page numbers.
    MathType objects remain explicit placeholders with both OLE and preview refs.
    """
    source = Path(source).resolve(strict=True)
    if source.suffix.lower() != ".docx":
        raise ValueError("Expected a DOCX source")
    processing = Path(processing_dir).resolve()
    originals = processing / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    digest = _hash(source)
    preserved = originals / "exam.docx"
    if preserved.exists():
        if _hash(preserved) != digest:
            raise ValueError("Existing original DOCX differs; refusing to overwrite it")
    else:
        with source.open("rb") as incoming, preserved.open("xb") as target:
            bank._copy_and_hash(incoming, target, limit=MAX_DOCX_EXTRACT_BYTES)
    blocks, objects, drawings, assets, relations = [], [], [], {}, {}
    with zipfile.ZipFile(preserved) as archive:
        members = bank._members(archive, MAX_DOCX_EXTRACT_BYTES)
        if any(name.lower().endswith("vbaproject.bin") for name in members):
            raise ValueError("Macro-enabled content is not permitted in DOCX conversion")
        document = _xml(archive, members, "word/document.xml")
        rels = _xml(archive, members, "word/_rels/document.xml.rels")
        for rel in rels:
            rid, target = rel.get("Id"), rel.get("Target", "")
            external = rel.get("TargetMode") == "External"
            member = None if external else posixpath.normpath(posixpath.join("word", target))
            if member:
                bank._safe_member(member)
            relations[rid] = {"target": target, "member": member, "external": external, "type": rel.get("Type", "")}
        for name, entry in members.items():
            if entry.is_dir() or not name.startswith(("word/media/", "word/embeddings/")):
                continue
            destination = processing / "docx" / name.removeprefix("word/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            raw = archive.read(name)
            if destination.exists() and destination.read_bytes() != raw:
                raise ValueError(f"Existing DOCX asset differs: {name}")
            destination.write_bytes(raw)
            asset = {"member": name, "path": destination.relative_to(processing).as_posix(),
                     "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
                     "format": destination.suffix.lower().lstrip(".")}
            if asset["format"] in bank.IMAGE_EXTENSIONS:
                with Image.open(destination) as image:
                    asset["pixel_size"] = list(image.size)
                    image.verify()
            assets[name] = asset

        def reference(rid):
            rel = relations.get(rid, {})
            return {"relationship_id": rid, **rel, "asset": assets.get(rel.get("member"))}

        def text(node, location):
            if node.tag == _tag("w", "object"):
                ole = node.find(".//" + _tag("o", "OLEObject"))
                preview = node.find(".//" + _tag("v", "imagedata"))
                key = f"object_{len(objects) + 1:04d}"
                objects.append({"id": key, "location": location,
                                "program_id": ole.get("ProgID") if ole is not None else None,
                                "embedded": reference(ole.get(_tag("r", "id"))) if ole is not None else None,
                                "preview": reference(preview.get(_tag("r", "id"))) if preview is not None else None})
                return "[DOCX_OBJECT:" + key + "]"
            if node.tag in (_tag("m", "oMath"), _tag("m", "oMathPara")):
                key = f"object_{len(objects) + 1:04d}"
                objects.append({"id": key, "location": location, "program_id": "OMML",
                                "xml": ET.tostring(node, encoding="unicode")})
                return "[DOCX_FORMULA:" + key + "]"
            if node.tag == _tag("w", "drawing"):
                ids = []
                crop = node.find(".//" + _tag("a", "srcRect"))
                for blip in node.iter(_tag("a", "blip")):
                    rid = blip.get(_tag("r", "embed")) or blip.get(_tag("r", "link"))
                    key = f"drawing_{len(drawings) + 1:04d}"
                    item = {"id": key, "location": location, **reference(rid)}
                    if crop is not None:
                        item["word_src_rect"] = dict(crop.attrib)
                    drawings.append(item)
                    ids.append(key)
                return "".join("[DOCX_IMAGE:" + key + "]" for key in ids)
            if node.tag == _tag("v", "imagedata"):
                key = f"drawing_{len(drawings) + 1:04d}"
                drawings.append({"id": key, "location": location, "kind": "vml",
                                 **reference(node.get(_tag("r", "id")))})
                return "[DOCX_IMAGE:" + key + "]"
            if node.tag == _tag("w", "t"):
                return node.text or ""
            if node.tag in (_tag("w", "instrText"), _tag("w", "tabs")):
                return ""
            if node.tag == _tag("w", "tab"):
                return "\t"
            if node.tag in (_tag("w", "br"), _tag("w", "cr")):
                return "\n"
            return "".join(text(child, location) for child in node)

        body = document.find("w:body", NS)
        if body is None:
            raise ValueError("DOCX has no document body")
        for index, node in enumerate(body, 1):
            location = f"word/document.xml/body/{index}"
            if node.tag == _tag("w", "p"):
                properties = node.find("w:pPr", NS)
                blocks.append({"location": location, "kind": "paragraph", "text": text(node, location),
                               "properties_xml": ET.tostring(properties, encoding="unicode") if properties is not None else None})
            elif node.tag == _tag("w", "tbl"):
                rows = []
                for row_number, row in enumerate(node.findall("w:tr", NS), 1):
                    cells = []
                    for cell_number, cell in enumerate(row.findall("w:tc", NS), 1):
                        cell_location = f"{location}/row/{row_number}/cell/{cell_number}"
                        properties = cell.find("w:tcPr", NS)
                        cells.append({"location": cell_location,
                                      "text": "\n".join(text(p, cell_location) for p in cell.findall("w:p", NS)),
                                      "properties_xml": ET.tostring(properties, encoding="unicode") if properties is not None else None})
                    rows.append(cells)
                blocks.append({"location": location, "kind": "table", "rows": rows})
        fields = " ".join(n.text or "" for n in document.iter(_tag("w", "instrText")))
        unsafe_fields = bool(re.search(r"\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE)\b", fields, re.I))
    info = {"source": {"source_filename": source.name, "sha256": digest, "size_bytes": source.stat().st_size,
                       "preserved_copy": "originals/exam.docx"},
            "blocks": blocks, "objects": objects, "drawings": drawings,
            "assets": list(assets.values()), "relationships": relations,
            "unsafe_external_fields": unsafe_fields,
            "notes": ["DOCX block locations are not printed page numbers.",
                      "Object and formula placeholders require original PDF/preview inspection; they are not complete question text.",
                      "Media inventory includes formulas and decorative assets, not only necessary question figures."]}
    _write(processing / "docx-info.json", info)
    plain = []
    for block in blocks:
        plain.append("[" + block["location"] + "]")
        if block["kind"] == "paragraph":
            plain.append(block["text"])
        else:
            plain.extend("\t".join(cell["text"] for cell in row) for row in block["rows"])
    (processing / "docx-text.txt").write_text("\n".join(plain) + "\n", encoding="utf-8")
    return info


def _convert_word(source, target):
    script = Path(__file__).with_name("export_docx_pdf.applescript")
    if not Path("/Applications/Microsoft Word.app").is_dir():
        raise RuntimeError("Microsoft Word is unavailable; supply a verified PDF or a configured soffice binary")
    result = subprocess.run(["osascript", str(script), str(source), str(target)], capture_output=True,
                            text=True, timeout=240)
    if result.returncode:
        raise RuntimeError("Word export failed; do not bypass Automation/Office dialogs: " + result.stderr.strip())


def _convert_soffice(source, target, binary):
    binary = shutil.which(binary) or (binary if Path(binary).is_file() else None)
    if not binary:
        raise RuntimeError("Configured LibreOffice/soffice binary is unavailable")
    with tempfile.TemporaryDirectory(prefix=".lo-profile-", dir=target.parent) as profile:
        result = subprocess.run([binary, "-env:UserInstallation=" + Path(profile).as_uri(), "--headless",
                                 "--convert-to", "pdf", "--outdir", str(target.parent), str(source)],
                                capture_output=True, text=True, timeout=240)
        produced = target.parent / (source.stem + ".pdf")
        if result.returncode or not produced.is_file():
            raise RuntimeError("LibreOffice export failed: " + result.stderr.strip())
        produced.rename(target)


def ingest_docx(source, processing_dir, *, converter="word", soffice="soffice"):
    processing = Path(processing_dir).resolve()
    info = inspect_docx(source, processing)
    external_assets = [r for r in info["relationships"].values()
                       if r["external"] and not r["type"].endswith("/hyperlink")]
    if info["unsafe_external_fields"] or external_assets:
        raise ValueError("DOCX has external assets/fields; refuse automatic network retrieval during conversion")
    pdf = processing / "exam.pdf"
    provenance = processing / "source-info.json"
    if pdf.exists():
        old = json.loads(provenance.read_text(encoding="utf-8")) if provenance.exists() else {}
        if old.get("original_source", {}).get("sha256") != info["source"]["sha256"] or old.get("sha256") != _hash(pdf):
            raise ValueError("Existing PDF has no matching DOCX provenance; refusing to overwrite/reuse it")
    else:
        with tempfile.TemporaryDirectory(prefix=".docx-export-", dir=processing) as staging:
            stage = Path(staging)
            working = stage / (info["source"]["sha256"][:12] + "_exam.docx")
            shutil.copy2(processing / info["source"]["preserved_copy"], working)
            target = stage / "exam.pdf"
            if converter == "word":
                _convert_word(working, target)
            elif converter == "soffice":
                _convert_soffice(working, target, soffice)
            else:
                raise ValueError("Unknown DOCX converter")
            if not target.is_file() or not target.read_bytes().startswith(b"%PDF-"):
                raise ValueError("Conversion did not produce a PDF")
            with target.open("rb") as incoming, pdf.open("xb") as destination:
                bank._copy_and_hash(incoming, destination, limit=MAX_DOCX_EXTRACT_BYTES)
    if _hash(processing / info["source"]["preserved_copy"]) != info["source"]["sha256"]:
        raise ValueError("Original DOCX bytes changed")
    pdf_info = inspect_pdf(pdf, processing, scale=3.0, render_pages=False, extract_images=False)
    pdf_info.update(source_type="docx", original_source=info["source"], converter=converter,
                    docx_info="docx-info.json", docx_text="docx-text.txt",
                    hash_note="sha256/size_bytes refer to the derived PDF; original_source refers to the unchanged DOCX")
    _write(provenance, pdf_info)
    return pdf_info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("processing", type=Path)
    parser.add_argument("--inspect-only", action="store_true")
    parser.add_argument("--converter", choices=("word", "soffice"), default="word")
    parser.add_argument("--soffice", default="soffice")
    args = parser.parse_args()
    info = (inspect_docx(args.source, args.processing) if args.inspect_only else
            ingest_docx(args.source, args.processing, converter=args.converter, soffice=args.soffice))
    print(json.dumps({"source": info.get("original_source", info.get("source")),
                      "page_count": info.get("page_count"), "objects": len(info.get("objects", [])),
                      "assets": len(info.get("assets", []))}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
