"""Prompts are loaded only from the versioned, source-controlled registry."""
from pathlib import Path

import pytest

from utilities import prompt_registry


def test_active_registry_entries_have_nonempty_versioned_files():
    records = prompt_registry.validate_registry()
    assert len(records) >= 25
    assert all(record.prompt_id and record.text.strip() for record in records)


def test_exam_prompts_are_file_backed_and_preserve_declared_version():
    record = prompt_registry.get_prompt("exam.deconstruct.pdf_split")
    assert "公共题干" in record.text
    assert Path("prompts/exam/deconstruct/pdf_split.md").read_text() == record.text


def test_prompt_path_traversal_and_unknown_ids_fail_closed(tmp_path):
    (tmp_path / "manifest.toml").write_text(
        '[prompts."bad.prompt"]\nfile="../outside.md"\nversion="1"\nactive=true\nvariables=[]\nschema="test"\n')
    with pytest.raises(RuntimeError, match="escapes"):
        prompt_registry.get_prompt("bad.prompt", root=tmp_path)
    with pytest.raises(KeyError):
        prompt_registry.get_prompt("missing.prompt")


def test_render_requires_exact_declared_variables(tmp_path):
    (tmp_path / "template.md").write_text("考点：{{ tags }}\n内容：{{ content }}")
    (tmp_path / "manifest.toml").write_text(
        '[prompts."test.render"]\nfile="template.md"\nactive=true\nvariables=["tags","content"]\nschema="test"\n')
    record = prompt_registry.render_prompt("test.render", root=tmp_path,
                                          tags="代数", content="含有 {{ ignored }} 文本")
    assert record.text == "考点：代数\n内容：含有 {{ ignored }} 文本"
    assert record.variables == ()
    with pytest.raises(ValueError, match="values mismatch"):
        prompt_registry.render_prompt("test.render", root=tmp_path, tags="代数")


def test_registry_rejects_manifest_placeholder_mismatch(tmp_path):
    (tmp_path / "template.md").write_text("考点：{{ tag }}")
    (tmp_path / "manifest.toml").write_text(
        '[prompts."test.bad"]\nfile="template.md"\nactive=true\nvariables=[]\nschema="test"\n')
    with pytest.raises(RuntimeError, match="variables mismatch"):
        prompt_registry.get_prompt("test.bad", root=tmp_path)
