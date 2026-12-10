"""Targeted, synthetic DOCX ingestion/packaging tests; no Word or AI calls."""
import hashlib
import io
import json
import zipfile

import pytest
from PIL import Image

from scripts.exam_toolkit.docx_ingest import inspect_docx
from scripts.exam_toolkit.pdf_ingest import inspect_pdf, render_pdf_page
from scripts.exam_toolkit.process_physics import build


def make_docx(path, *, bad_xml=False):
    image = io.BytesIO()
    Image.new("RGB", (20, 10), "white").save(image, format="PNG")
    xml = '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"
       xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <w:body><w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>
       <w:r><w:t>1. 合成题</w:t><w:drawing><a:blip r:embed="rImg"/>
       <a:srcRect l="10000" r="0" t="0" b="0"/></w:drawing></w:r></w:p>
       <w:p><w:r><w:object><v:shape><v:imagedata r:id="rPreview"/></v:shape>
       <o:OLEObject ProgID="Equation.DSMT4" r:id="rOle"/></w:object></w:r></w:p>
       <w:p><m:oMath><m:r><m:t>x+1</m:t></m:r></m:oMath></w:p>
       <w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>
       <w:p><w:r><w:t>合成表格</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
      </w:body></w:document>'''
    if bad_xml:
        xml = '<!DOCTYPE w:document [<!ENTITY bad "bad">]>' + xml
    relations = '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rImg" Type="image" Target="media/figure.png"/>
      <Relationship Id="rPreview" Type="image" Target="media/preview.wmf"/>
      <Relationship Id="rOle" Type="oleObject" Target="embeddings/object.bin"/>
      </Relationships>'''
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/_rels/document.xml.rels", relations)
        archive.writestr("word/media/figure.png", image.getvalue())
        archive.writestr("word/media/preview.wmf", b"synthetic-preview-not-rendered")
        archive.writestr("word/embeddings/object.bin", b"synthetic-object-not-executed")
    return path


def test_docx_keeps_objects_and_order(tmp_path):
    source = make_docx(tmp_path / "source.docx")
    processing = tmp_path / "processing"
    info = inspect_docx(source, processing)
    assert (processing / "originals/exam.docx").read_bytes() == source.read_bytes()
    assert [b["kind"] for b in info["blocks"]] == ["paragraph", "paragraph", "paragraph", "table"]
    assert "[DOCX_IMAGE:drawing_0001]" in info["blocks"][0]["text"]
    assert "numId" in info["blocks"][0]["properties_xml"]
    assert info["objects"][0]["program_id"] == "Equation.DSMT4"
    assert info["objects"][0]["preview"]["asset"]["path"] == "docx/media/preview.wmf"
    assert info["objects"][0]["embedded"]["asset"]["path"] == "docx/embeddings/object.bin"
    assert info["objects"][1]["program_id"] == "OMML"
    assert info["drawings"][0]["word_src_rect"]["l"] == "10000"
    assert "gridSpan" in info["blocks"][3]["rows"][0][0]["properties_xml"]
    assert info["source"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_docx_does_not_overwrite_another_original(tmp_path):
    source = make_docx(tmp_path / "source.docx")
    processing = tmp_path / "processing"
    inspect_docx(source, processing)
    source.write_bytes(b"different-source")
    with pytest.raises(ValueError, match="differs"):
        inspect_docx(source, processing)


def test_docx_rejects_dtd(tmp_path):
    source = make_docx(tmp_path / "source.docx", bad_xml=True)
    with pytest.raises(ValueError, match="DTD"):
        inspect_docx(source, tmp_path / "processing")


def test_lazy_pdf_render(tmp_path):
    source = tmp_path / "source.pdf"
    Image.new("RGB", (100, 100), "white").save(source, format="PDF")
    processing = tmp_path / "processing"
    info = inspect_pdf(source, processing, render_pages=False, extract_images=False)
    assert info["page_count"] == 1
    assert info["pages"][0]["rendered_image"] is None
    assert not list((processing / "pages").glob("*.png"))
    assert render_pdf_page(processing, 1).is_file()
    with pytest.raises(ValueError, match="exceeds"):
        render_pdf_page(processing, 2)


def test_docx_native_crop_and_original_in_package(tmp_path, monkeypatch):
    source = make_docx(tmp_path / "source.docx")
    root = tmp_path / "paper"
    processing = root / "processing"
    docx = inspect_docx(source, processing)
    Image.new("RGB", (100, 100), "white").save(processing / "exam.pdf", format="PDF")
    info = inspect_pdf(processing / "exam.pdf", processing, render_pages=False, extract_images=False)
    info.update(source_type="docx", original_source=docx["source"], converter="synthetic-test")
    (processing / "source-info.json").write_text(json.dumps(info), encoding="utf-8")
    (processing / "images").mkdir(exist_ok=True)
    data = {"model": "synthetic-test-model", "package_filename": "合成数学一模.zip",
            "exam": {"title": "合成数学一模", "subject": "数学", "year": 2026,
                     "exam_type": "一模", "full_score": 1},
            "figures": [{"id": "fig", "asset": "docx/media/figure.png", "bbox": [0.1, 0.2, 0.5, 0.4],
                         "filename": "figure.png", "keys": ["q0"]}], "answer_drawings": [],
            "questions": [{"key": "q0", "no": "1", "stem": "合成题", "full_score": 1,
                           "answer": "合成答案", "solution": "合成解析", "difficulty": 1,
                           "difficulty_reason": "合成难度", "tags": ["合成"], "method": "合成方法",
                           "method_tags": ["合成"], "scoring_points": [{"point": "合成评分", "score": 1}],
                           "grading_rules": {"partial_credit": "合成", "common_errors": "合成",
                                             "equivalent_answers": "合成"}, "subquestions": []}]}
    (processing / "paper-data.json").write_text(json.dumps(data), encoding="utf-8")
    import scripts.exam_toolkit.process_physics as processor
    monkeypatch.setattr(processor, "PROJECT", tmp_path)
    report = build(root)
    assert report["status"] == "passed"
    assert not list((processing / "pages").glob("*.png"))
    with Image.open(processing / "images/figure.png") as crop:
        assert crop.size == (10, 4)
    with zipfile.ZipFile(root / "合成数学一模.zip") as archive:
        assert archive.read("originals/exam.docx") == source.read_bytes()
        assert "processing/source-info.json" in archive.namelist()
        assert "processing/docx-info.json" in archive.namelist()
        assert "processing/docx-text.txt" in archive.namelist()
        assert "processing/figure-map.json" in archive.namelist()
        assert archive.testzip() is None
