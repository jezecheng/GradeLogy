"""多模型对比脚本的比对逻辑（不发起真实请求）。"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "model_compare", ROOT / "scripts" / "model_compare.py")
model_compare = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(model_compare)


def test_numbers_normalize_fractions_and_drop_duplicates():
    assert model_compare.numbers("$N(0, 148/7)$，$MN\\in[0, 344/7]$，又是 $148/7$") == {
        0.0, 21.142857, 49.142857}


def test_similarity_reports_numeric_overlap():
    assert model_compare.similarity({1.0, 2.0}, {1.0, 2.0}) == 1.0
    assert model_compare.similarity({1.0, 2.0}, {2.0, 3.0}) == 1 / 3
    assert model_compare.similarity({1.0}, {2.0}) == 0.0
    assert model_compare.similarity(set(), set()) == 1.0


def test_ask_one_turns_gateway_errors_into_comparable_rows(monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(model_compare.llm, "chat", broken)
    row = model_compare.ask_one(
        {"api_url": "https://offline.example/v1", "api_key": "test-key"},
        "model-a", "题干", 200, 5)

    assert row["model"] == "model-a"
    assert row["reply"] == ""
    assert "gateway down" in row["error"]
    assert row["numbers"] == []


def test_image_question_is_sent_as_data_url(tmp_path):
    image = tmp_path / "q.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")

    content = model_compare.question_content("求 $x$", str(image))

    assert content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[1] == {"type": "text", "text": "求 $x$"}
