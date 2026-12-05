"""将已经生成的单卷 ZIP 原样装入集合；离线校验，不访问数据库或 AI。"""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config as cfg
from utilities import system_bank as bank


def build_batch(output, papers, *, title="试卷集合", token_summary=None):
    output = Path(output)
    upload_limit = cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB") * 1024 * 1024
    extract_limit = cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB") * 1024 * 1024
    if not 1 <= len(papers) <= cfg.get("SYSTEM_BANK_MAX_BATCH_PAPERS"):
        raise bank.PackageError("集合卷数超过限制或未提供单卷包")
    title = bank._text(title, "集合标题", limit=200)
    budget = bank._BatchBudget(extract_limit)
    # 输出使用独占创建；预检失败或写入失败不覆盖用户已有文件。
    with tempfile.TemporaryDirectory(prefix=".import_build_", dir=output.parent) as staging:
        entries, sources = [], []
        for i, paper in enumerate(papers, 1):
            paper = Path(paper)
            if paper.suffix.lower() != ".zip":
                raise bank.PackageError("输入必须是标准单卷 ZIP")
            copied = Path(staging) / f"{i}.zip"
            with paper.open("rb") as source, copied.open("xb") as target:
                bank._copy_and_hash(source, target, limit=upload_limit)
            with copied.open("rb") as source:
                digest, manifest, members = bank.validate_single_package(source,
                    max_package_bytes=upload_limit, max_extract_bytes=extract_limit, budget=budget)
                bank._prepare_package(manifest, members, {})
            # 序号确保同名源文件也不会覆盖；内层原字节不变。
            name = re.sub(r"[\\/:\x00-\x1f\x7f]", "_", paper.name)[:160]
            path = f"papers/{i:03d}-{name}"
            bank._safe_member(path)
            entries.append({"path": path, "sha256": digest, "size_bytes": copied.stat().st_size})
            sources.append(copied)
        built = Path(staging) / "batch.zip"
        with zipfile.ZipFile(built, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("manifest.json", json.dumps({"format": bank.BATCH_FORMAT, "version": "1.0",
                "title": title, "papers": entries}, ensure_ascii=False, indent=2))
            archive.writestr("README.md", "GradeLogy 试卷集合：请使用系统题库 ZIP 导入口，各卷独立导入。\n")
            for entry, source in zip(entries, sources):
                archive.write(source, entry["path"])
            if token_summary is not None:
                summary = Path(staging) / "token-summary.csv"
                with open(token_summary, "rb") as source, summary.open("xb") as target:
                    bank._copy_and_hash(source, target, limit=upload_limit)
                archive.write(summary, "token-summary.csv")
        if built.stat().st_size > upload_limit:
            raise bank.PackageSafetyError("集合上传大小超过限制")
        with zipfile.ZipFile(built) as archive:
            members = bank._members(archive, extract_limit)
            bank._batch_entries(bank._manifest(archive, members, identify=True), members,
                                cfg.get("SYSTEM_BANK_MAX_BATCH_PAPERS"))
            bank._scan_archive(archive, members, budget)
        created = False
        try:
            with output.open("xb") as target, built.open("rb") as source:
                created = True
                bank._copy_and_hash(source, target, limit=upload_limit)
        except BaseException:
            if created:
                output.unlink()
            raise
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--title", default="试卷集合")
    parser.add_argument("--token-summary", help="附加已有 CSV，不推算未知用量")
    parser.add_argument("papers", nargs="+")
    args = parser.parse_args(argv)
    try:
        result = build_batch(args.output, args.papers, title=args.title, token_summary=args.token_summary)
    except (bank.PackageError, OSError, zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error) as exc:
        parser.exit(1, f"打包失败：{exc}\n")
    print(f"已生成集合：{result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
