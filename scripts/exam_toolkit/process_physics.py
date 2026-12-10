"""Reusable fast scanned-paper ingestion, packaging and task-session metering."""
import argparse
import copy
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT))
from scripts.exam_toolkit.pdf_ingest import inspect_pdf, render_pdf_page
from utilities import system_bank as bank
from utilities.exam_package import validate_exam_package


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parts(questions):
    return [part for mother in questions for part in bank.walk_parts(mother)]


def ingest(source, root, *, docx_converter="word", soffice="soffice"):
    # Rendering and object inventory are paper-agnostic. Crop boxes and keys
    # must come from this task's inspected pages and model-produced task data.
    if source.suffix.lower() == ".docx":
        from scripts.exam_toolkit.docx_ingest import ingest_docx
        return ingest_docx(source, root / "processing", converter=docx_converter, soffice=soffice)
    return inspect_pdf(source, root / "processing", scale=3.0)


def usage(session, root):
    # Call only after the subagent completion notification. No progress polling.
    result = subprocess.run(["opencode", "api", "get", f"/api/session/{session}"], capture_output=True, text=True, check=True, timeout=30)
    metadata = json.loads(result.stdout)["data"]
    times = metadata.get("time", {})
    if times.get("busy", 0) > times.get("idle", 0):
        raise ValueError("Subagent has not completed")
    tokens = metadata.get("tokens") or {}
    model = metadata.get("model") or {}
    record = {"session_id": session, "model": f"{model.get('providerID', '')}/{model.get('id', '')}",
              "variant": model.get("variant"), "input_tokens": tokens.get("input"), "output_tokens": tokens.get("output"),
              "reasoning_tokens": tokens.get("reasoning"), "cache_read_tokens": (tokens.get("cache") or {}).get("read"),
              "cache_write_tokens": (tokens.get("cache") or {}).get("write"),
              "source": "OpenCode V2 completed-session counters; not a provider-verified invoice",
              "scope": "Only this paper's subagent; parent conversation excluded; raw counters not summed to avoid overlap"}
    record["opencode_cost_usd_reported"] = metadata.get("cost")
    prices_path = root / "pricing-snapshot.json"
    if prices_path.exists():
        snapshot = load(prices_path)
        prices = snapshot["models"].get(record["model"])
        if prices and all(record[field] is not None for field in ("input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens")):
            breakdown = {kind: float(Decimal(str(record[field])) * Decimal(str(prices[kind])) / Decimal(1000000))
                         for kind, field in (("input", "input_tokens"), ("output", "output_tokens"), ("reasoning", "reasoning_tokens"), ("cache_read", "cache_read_tokens"), ("cache_write", "cache_write_tokens"))}
            record.update(unit_prices_usd_per_million=prices, cost_breakdown_usd=breakdown,
                          calculated_cost_usd=round(sum(breakdown.values()), 8), pricing_source=snapshot["source"],
                          cost_note="按HAI配置单价估算；非供应商实账单。输入与缓存分开计，可见输出与推理分别按输出单价计；不包含主会话。")
    write(root / "token-usage.json", record)
    return record


def draw_answer(item, figure, destination):
    font_path = os.environ.get("GRADELOGY_CJK_FONT")
    candidates = [font_path] if font_path else []
    candidates.extend([
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simsun.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ])
    font = None
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            font = ImageFont.truetype(candidate, 24)
            break
    if font is None:
        raise RuntimeError("No CJK font found; install a CJK font or set GRADELOGY_CJK_FONT")
    if item["kind"] == "circuit":
        image = Image.new("RGB", (900, 520), "white")
        draw = ImageDraw.Draw(image)
        draw.font = font
        draw.line([(130, 190), (130, 420), (430, 420)], fill="black", width=4)
        draw.line([(470, 420), (780, 420), (780, 190)], fill="black", width=4)
        draw.line([(440, 390), (440, 450)], fill="black", width=4)
        draw.line([(465, 405), (465, 435)], fill="black", width=4)
        draw.line([(130, 190), (200, 190)], fill="black", width=4)
        draw.line([(200, 190), (255, 165)], fill="black", width=4)
        draw.line([(260, 190), (320, 190)], fill="black", width=4)
        draw.ellipse((320, 160, 380, 220), outline="black", width=3)
        draw.text((345, 180), "A", fill="black")
        draw.line([(380, 190), (420, 190)], fill="black", width=4)
        draw.rectangle((420, 175, 510, 205), outline="black", width=3)
        draw.line([(465, 135), (465, 190)], fill="black", width=3)
        draw.line([(450, 175), (465, 190), (480, 175)], fill="black", width=3)
        draw.line([(510, 190), (610, 190)], fill="black", width=4)
        draw.ellipse((610, 160, 670, 220), outline="black", width=3)
        draw.line([(620, 170), (660, 210)], fill="black", width=3)
        draw.line([(620, 210), (660, 170)], fill="black", width=3)
        draw.line([(670, 190), (780, 190)], fill="black", width=4)
        draw.line([(570, 190), (570, 80), (610, 80)], fill="black", width=3)
        draw.ellipse((610, 50, 670, 110), outline="black", width=3)
        draw.text((635, 70), "V", fill="black")
        draw.line([(670, 80), (710, 80), (710, 190)], fill="black", width=3)
        draw.text((210, 130), "S", fill="black")
        draw.text((455, 215), "R", fill="black")
        draw.text((635, 230), "L", fill="black")
        if item.get("voltmeter_reversed") or item.get("ammeter_reversed"):
            a_left, a_right = ("－", "＋") if item.get("ammeter_reversed") else ("＋", "－")
            v_left, v_right = ("－", "＋") if item.get("voltmeter_reversed") else ("＋", "－")
            draw.text((292, 145), a_left, fill="black")
            draw.text((383, 145), a_right, fill="black")
            draw.text((580, 45), v_left, fill="black")
            draw.text((683, 45), v_right, fill="black")
    else:
        if figure is None:
            image = Image.new("RGB", tuple(item.get("canvas", [1000, 700])), "white")
        else:
            with Image.open(figure) as source:
                image = source.convert("RGB")
        draw = ImageDraw.Draw(image)
        for overlay in item.get("overlays", []):
            points = [(round(x * image.width), round(y * image.height)) for x, y in overlay["points"]]
            color = overlay.get("color", "red")
            if overlay["kind"] == "cross":
                x, y = points[0]
                draw.line([(x-10,y-10),(x+10,y+10)], fill=color, width=4)
                draw.line([(x-10,y+10),(x+10,y-10)], fill=color, width=4)
            elif overlay["kind"] == "text":
                pass
            elif overlay["kind"] == "ellipse":
                draw.ellipse([points[0], points[1]], outline=color, width=4)
            else:
                draw.line(points, fill=color, width=4)
                if overlay["kind"] == "arrow":
                    import math
                    x, y = points[-1]
                    angle = math.atan2(y-points[-2][1], x-points[-2][0])
                    draw.polygon([(x,y),(x-16*math.cos(angle-.5),y-16*math.sin(angle-.5)),(x-16*math.cos(angle+.5),y-16*math.sin(angle+.5))], fill=color)
            if overlay.get("label"):
                x, y = points[0]
                label = re.sub(r"\\(?:text|mathrm)\{([^{}]*)\}", r"\1", overlay["label"])
                label = label.replace("$", "").replace("{", "").replace("}", "").replace("_", "")
                dx, dy = overlay.get("label_offset", [8, 8])
                draw.text((x+dx, y+dy), label, font=font, fill=color, anchor=overlay.get("label_anchor", "la"))
    image.save(destination, format="PNG", optimize=True)


def build(root, session=None):
    root = root.resolve()
    processing = root / "processing"
    data = load(processing / "paper-data.json")
    tokens = usage(session, root) if session else None
    model = (tokens or {}).get("model") or data.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("paper-data.json must record the model actually used for answer generation")
    caution = f"参考答案由 {model} 生成，非官方答案，可能存在识别或推理错误；请谨慎使用，并经教师核验。"
    description = data["exam"].get("description") or ""
    if caution not in description:
        data["exam"]["description"] = description + "\n" + caution
    source = load(processing / "source-info.json")
    questions = copy.deepcopy(data["questions"])
    indexed = {part["key"]: part for part in parts(questions)}
    figure_paths = {}
    figure_corrections = load(processing / "figure-corrections.json") if (processing / "figure-corrections.json").exists() else {}
    for original in data["figures"]:
        figure = dict(original, **figure_corrections.get(original["id"], {}))
        if figure.get("asset"):
            original_asset = (processing / figure["asset"]).resolve(strict=True)
            if not original_asset.is_relative_to(processing.resolve()):
                raise ValueError("DOCX figure asset must be inside processing")
        else:
            original_asset = render_pdf_page(processing, figure["page"])
        with Image.open(original_asset) as page:
            x,y,w,h = figure["bbox"]
            crop = page.crop((round(x*page.width),round(y*page.height),round((x+w)*page.width),round((y+h)*page.height)))
            target = processing / "images" / figure["filename"]
            crop.convert("RGB").save(target, format="PNG", optimize=True)
        figure_paths[figure["id"]] = target
        ref = "images/" + figure["filename"]
        for part in indexed.values():
            part["stem_images"] = [value for value in part.get("stem_images", []) if value != ref]
        for key in figure["keys"]:
            indexed[key].setdefault("stem_images", [])
            if ref not in indexed[key]["stem_images"]:
                indexed[key]["stem_images"].append(ref)
    corrections = load(processing / "asset-corrections.json") if (processing / "asset-corrections.json").exists() else {}
    extra_drawings = load(processing / "extra-answer-drawings.json") if (processing / "extra-answer-drawings.json").exists() else []
    for index, original in enumerate(data.get("answer_drawings", []) + extra_drawings, 1):
        item = dict(original, **corrections.get(original["key"], {}))
        existing = indexed[item["key"]].get("answer_images") or []
        name = item.get("filename", Path(existing[0]).name if existing else f"answer_{index:02d}.png")
        draw_answer(item, figure_paths.get(item.get("figure_id")), processing / "images" / name)
        indexed[item["key"]]["answer_images"] = ["images/" + name]
    leaves = [part for part in indexed.values() if not part.get("subquestions")]
    for part in leaves:
        reason = re.sub(r"\\(?:text|mathrm)\{([^{}]*)\}", r"\1", part.get("difficulty_reason", ""))
        part["difficulty_reason"] = reason.replace("$", "").replace("\\Omega", "Ω")
        for field in ("answer", "solution", "difficulty_reason", "method"):
            assert isinstance(part.get(field), str) and part[field].strip(), (part["key"],field)
        assert 1 <= part["difficulty"] <= 5
        assert 1 <= len(part["tags"]) <= 6 and 1 <= len(part["method_tags"]) <= 5
        assert "$" not in part["difficulty_reason"]
        assert sum(Decimal(str(p["score"])) for p in part["scoring_points"]) == Decimal(str(part["full_score"]))
        assert all(field in part["grading_rules"] for field in ("partial_credit","common_errors","equivalent_answers"))
        part.update(confirmed=False, inputs_confirmed=False, ai_generated=True, analysis_model=model)
        if part.get("status") == "needs_review" or "无法确定" in part["answer"]:
            part["analysis_status"] = "needs_review"
            part["analysis_reason"] = part.get("analysis_reason") or "缺少必要资料或答案存在不确定性，请教师核验。"
    assert sum(Decimal(str(p["full_score"])) for p in leaves) == Decimal(str(data["exam"]["full_score"]))
    for mother in questions:
        if mother.get("subquestions"):
            mother["difficulty"] = None
            assert sum(Decimal(str(p["full_score"])) for p in bank.walk_parts(mother) if not p.get("subquestions")) == Decimal(str(mother["full_score"]))
    bank._metadata(data["exam"], {})
    bank._questions(questions)
    members, mapping = {"exam.pdf": processing / "exam.pdf"}, {}
    for part in indexed.values():
        for field in ("stem_images", "answer_images"):
            refs = part.get(field) or []
            for ref in refs:
                bank._safe_member(ref)
                path = (processing / ref).resolve(strict=True)
                assert path.is_relative_to(processing.resolve())
                with Image.open(path) as image:
                    image.verify()
                arcname = f"images/{digest(path)[:12]}_{path.name}"
                mapping[ref], members[arcname] = arcname, path
            part[field] = [mapping[ref] for ref in refs]
    assert digest(members["exam.pdf"]) == source["sha256"]
    original_docx = source.get("original_source") if source.get("source_type") == "docx" else None
    if original_docx:
        path = (processing / original_docx["preserved_copy"]).resolve(strict=True)
        assert path.is_relative_to(processing.resolve()) and digest(path) == original_docx["sha256"]
        members["originals/exam.docx"] = path
    manifest = {"version":"1.1", "exam":data["exam"], "files":{"exam_pdf":"exam.pdf","answer_pdf":None},
                "questions":questions,"images":sorted(set(mapping.values())),"warnings":data.get("warnings",[])}
    if tokens:
        manifest["external_usage"] = tokens
    if original_docx:
        manifest["original_source"] = original_docx
    pdf_label = "转换预览PDF" if original_docx else "原PDF"
    reference_note = "参考资料来源与缺失情况见下列说明" if original_docx else "无官方答案"
    readme = (f"# {data['exam']['title']}\n\n{data['exam']['subject']} → {data['exam']['year']} → {data['exam']['exam_type']}。"
              f"满分{data['exam']['full_score']}，{len(questions)}母题，{len(leaves)}最终作答项。\n\n"
               f"在系统题库导入ZIP，分类表单留空。{reference_note}，全部题解及小问评分为{model}参考建议，未教师确认。\n\n"
              + "\n".join("- "+warning for warning in data.get("warnings",[]))
               + f"\n\n{pdf_label} SHA-256：{source['sha256']}；字节数：{source['size_bytes']}。\n")
    if original_docx:
        readme += (f"\nDOCX原件：originals/exam.docx；SHA-256：{original_docx['sha256']}；"
                   f"字节数：{original_docx['size_bytes']}。上述PDF为{source['converter']}转换预览，非原始输入文件。\n")
    package_name = data.get("package_filename") or (root.name + "-bank.zip")
    bank._safe_member(package_name)
    if "/" in package_name or not package_name.lower().endswith(".zip"):
        raise ValueError("package_filename must be a ZIP basename")
    package = root / package_name
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False))
        archive.writestr("README.md",readme)
        archive.writestr("processing/transcription.json",json.dumps(data.get("transcription",[]),ensure_ascii=False,indent=2))
        if original_docx:
            archive.writestr("processing/source-info.json", json.dumps(source, ensure_ascii=False, indent=2))
            for artifact in ("docx-info.json", "docx-text.txt"):
                path = processing / artifact
                if path.is_file():
                    archive.write(path, "processing/" + artifact)
            archive.writestr("processing/figure-map.json", json.dumps([
                dict(original, **figure_corrections.get(original["id"], {})) for original in data["figures"]
            ], ensure_ascii=False, indent=2))
        for name,path in members.items():
            bank._safe_member(name)
            archive.write(path,name)
    with package.open("rb") as stream:
        valid,error = validate_exam_package(stream)
        assert valid,error
    # Use the actual bank validators and asset copy/magic checks, no teaching DB.
    with zipfile.ZipFile(package) as archive, tempfile.TemporaryDirectory(prefix=".asset-check-",dir=processing) as scratch:
        assert archive.testzip() is None
        entries = bank._members(archive,500*1024*1024)
        loaded = bank._manifest(archive,entries)
        normalized = bank._questions(loaded["questions"])
        assets,_ = bank._assets(loaded,normalized,entries)
        for asset in assets:
            bank._copy_asset(archive,asset,scratch,500*1024*1024)
    report = {"status":"passed", "validation":"shared package + system-bank validators, CRC, asset headers/hashes, score sums; no regression suite or live DB",
              "mothers":len(questions),"items":len(leaves),"images":len(manifest["images"]),"full_score":data["exam"]["full_score"],
              "zip_path":str(package.relative_to(PROJECT)),"zip_bytes":package.stat().st_size,"zip_sha256":digest(package),"tokens":tokens}
    write(root / "manifest.json",manifest)
    write(root / "validation-report.json",report)
    (root / "README.md").write_text(readme,encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return report


def summarize_batch(root):
    """Bundle already-completed papers and actual per-session usage, without AI."""
    from scripts.build_exam_batch import build_batch
    root = root.resolve()
    info = load(root / "batch-info.json")
    rows, papers = [], []
    for entry in info["papers"]:
        paper_root = (root.parent / entry["root"]).resolve()
        assert paper_root.is_relative_to(root.parent.resolve())
        report = load(paper_root / "validation-report.json")
        assert report["status"] == "passed"
        package = PROJECT / report["zip_path"]
        assert digest(package) == report["zip_sha256"]
        tokens = report.get("tokens") or {}
        rows.append({"paper":entry["label"], "subject":entry["subject"], "model":tokens.get("model"),
                     "mothers":report["mothers"], "items":report["items"], "full_score":report["full_score"],
                     **{field:tokens.get(field) for field in ("input_tokens","output_tokens","reasoning_tokens","cache_read_tokens","cache_write_tokens","calculated_cost_usd","opencode_cost_usd_reported")},
                     "zip_path":report["zip_path"]})
        papers.append(package)
    fields = list(rows[0])
    csv_path = root / "token-summary.csv"
    with csv_path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    total = {}
    for field in ("input_tokens","output_tokens","reasoning_tokens","cache_read_tokens","cache_write_tokens","calculated_cost_usd"):
        values = [row[field] for row in rows]
        total[field] = None if any(value is None for value in values) else sum(values)
    if total["calculated_cost_usd"] is not None:
        total["calculated_cost_usd"] = round(total["calculated_cost_usd"], 8)
    package = root / (root.name + "-bank.zip")
    build_batch(package, papers, title=info["title"], token_summary=csv_path)
    pricing_path = root / "pricing-snapshot.json"
    summary = {"papers":rows,"totals":total,"batch_zip_path":str(package.relative_to(PROJECT)),
               "batch_zip_bytes":package.stat().st_size,"batch_zip_sha256":digest(package),
               "pricing":load(pricing_path) if pricing_path.exists() else None,
               "billing_scope":"仅按各卷usage记录已有估算汇总；没有随任务提供费率快照时费用保持未知，不套用默认模型费率。"}
    write(root / "batch-summary.json", summary)
    text = ["# 试卷批量处理与 Token 费用汇总\n\n",
            "各卷模型与 Token 由对应 usage 记录声明；本工具不猜测未记录的模型/用量，不自动套用服务商费率。\n\n",
            "配置费率估算不是供应商核验账单；未提供费率快照时费用为未知。\n\n",
            "| 试卷 | 输入 | 输出 | 推理 | 缓存读 | 缓存写 | 已记录估算USD |\n|---|---:|---:|---:|---:|---:|---:|\n"]
    for row in rows:
        numbers = ["未知" if row[field] is None else f"{row[field]:,}" for field in ("input_tokens","output_tokens","reasoning_tokens","cache_read_tokens","cache_write_tokens")]
        cost = "未知" if row["calculated_cost_usd"] is None else f"{row['calculated_cost_usd']:.6f}"
        text.append("| "+" | ".join([row["paper"], *numbers, cost])+" |\n")
    text.append("\n费用小计只累加各卷 usage 记录中的已给估算值；任何未知项均不填零。另行发生的主会话费用须独立记录。\n")
    text.append("\n使用者仍须检查各卷简介中的模型声明、非官方答案警告及材料缺失提示。\n")
    (root / "cost-summary.md").write_text("".join(text),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--ingest",type=Path)
    parser.add_argument("--docx-converter", choices=("word", "soffice"), default="word")
    parser.add_argument("--soffice", default="soffice")
    parser.add_argument("--render-page", type=int, action="append", default=[], help="只渲染指定页，供公式视觉识别或区域定位")
    parser.add_argument("--session")
    parser.add_argument("--bundle",action="store_true")
    args = parser.parse_args()
    args.root.mkdir(parents=True,exist_ok=True)
    if args.render_page:
        paths = [str(render_pdf_page(args.root / "processing", page)) for page in args.render_page]
        print(json.dumps({"rendered_pages": paths}, ensure_ascii=False, indent=2))
    elif args.bundle:
        summarize_batch(args.root)
    elif args.ingest:
        info = ingest(args.ingest,args.root,docx_converter=args.docx_converter,soffice=args.soffice)
        print(json.dumps({"pages":info["page_count"],"bytes":info["size_bytes"],"sha256":info["sha256"]}))
    else:
        build(args.root,args.session)
