"""上传文件名与内容校验回归；仅使用内存中的合成文件。"""
import io
import unittest
from pathlib import Path
from unittest import mock

try:
    import _env_bootstrap  # noqa: F401
except ImportError:
    from tests import _env_bootstrap  # noqa: F401

from werkzeug.datastructures import FileStorage

from utilities import uploads


class UploadValidationTest(unittest.TestCase):
    def upload(self, filename, content=b"%PDF-1.4\nsynthetic test file", **kwargs):
        storage = FileStorage(stream=io.BytesIO(content), filename=filename, **kwargs)
        self.addCleanup(storage.close)
        return storage

    def test_chinese_and_unicode_pdf_names_keep_their_extension(self):
        for original in ("试卷.pdf", "答案.PDF", "初三物理11月试卷.pdf", "📄.pdf"):
            with self.subTest(filename=original):
                storage = self.upload(original)
                filename = uploads._validate_upload(storage)
                self.assertTrue(filename.endswith(".pdf"))
                self.assertTrue(uploads.allowed_file(filename))
                self.assertRegex(filename, r"^[A-Za-z0-9_.-]+$")
                self.assertEqual(storage.stream.tell(), 0)
                self.assertTrue(storage.stream.read().startswith(b"%PDF-1.4"))

    def test_all_supported_image_extensions_survive_chinese_names(self):
        heads = {
            "png": b"\x89PNG\r\n\x1a\nsynthetic image",
            "jpg": b"\xff\xd8\xffsynthetic image",
            "jpeg": b"\xff\xd8\xffsynthetic image",
            "webp": b"RIFF\x00\x00\x00\x00WEBPsynthetic image",
        }
        for ext, content in heads.items():
            with self.subTest(extension=ext):
                filename = uploads._validate_upload(self.upload(f"试卷.{ext.upper()}", content))
                self.assertTrue(filename.endswith(f".{ext}"))
                self.assertTrue(uploads.allowed_file(filename))

    def test_storage_filename_cannot_contain_path_components(self):
        for original in ("../../试卷.pdf", r"C:\fakepath\试卷.pdf"):
            with self.subTest(filename=original):
                filename = uploads._validate_upload(self.upload(original))
                self.assertEqual(Path(filename).name, filename)
                self.assertNotIn("/", filename)
                self.assertNotIn("\\", filename)
                self.assertTrue(filename.endswith(".pdf"))

    def test_original_extension_must_be_supported_before_sanitizing(self):
        for original in ("试卷", "pdf", "", "paper.pdf.exe", "paper.pdｆ", "paper.pdf "):
            with self.subTest(filename=original):
                with self.assertRaisesRegex(ValueError, "只支持 png / jpg / webp / pdf 文件"):
                    uploads._validate_upload(self.upload(original))

    def test_renamed_non_pdf_content_is_still_rejected(self):
        storage = self.upload("试卷.pdf", b"<html>not a PDF</html>")
        with self.assertRaisesRegex(ValueError, "文件内容与扩展名不符"):
            uploads._validate_upload(storage)
        self.assertEqual(storage.stream.tell(), 0)

    def test_file_size_limit_is_still_enforced(self):
        storage = self.upload("试卷.pdf", content_length=1024 * 1024 + 1)
        with mock.patch.object(uploads.cfg, "get", return_value=1):
            with self.assertRaisesRegex(ValueError, "单个文件不能超过 1MB"):
                uploads._validate_upload(storage)

    def test_correction_image_keeps_chinese_filename_extension(self):
        storage = self.upload("订正.png", b"\x89PNG\r\n\x1a\nsynthetic image")
        filename = uploads._validate_correction_image(storage)
        self.assertTrue(filename.endswith(".png"))
        self.assertEqual(storage.stream.tell(), 0)

    def test_correction_upload_still_rejects_pdf(self):
        with self.assertRaisesRegex(ValueError, "订正图片只支持 png / jpg / webp 格式"):
            uploads._validate_correction_image(self.upload("订正.pdf"))


if __name__ == "__main__":
    unittest.main()
