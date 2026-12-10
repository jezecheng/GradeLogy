"""Load source-controlled prompts from the repository's prompts/ directory."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tomllib


PROMPT_ROOT = Path(__file__).resolve().parents[1] / "prompts"
_TOKEN = re.compile(r"\{\{\s*([a-zA-Z][a-zA-Z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class PromptRecord:
    prompt_id: str
    text: str
    variables: tuple[str, ...]
    schema: str


def _manifest_data(root: Path = PROMPT_ROOT) -> dict:
    path = root / "manifest.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RuntimeError(f"Prompt manifest could not be loaded: {exc}") from exc
    return data


def _manifest(root: Path = PROMPT_ROOT) -> dict:
    prompts = _manifest_data(root).get("prompts")
    if not isinstance(prompts, dict):
        raise RuntimeError("prompts/manifest.toml must contain [prompts.<id>] entries")
    return prompts


def get_prompt(prompt_id: str, *, root: Path = PROMPT_ROOT) -> PromptRecord:
    prompts = _manifest(root)
    entry = prompts.get(prompt_id)
    if not isinstance(entry, dict) or entry.get("active") is not True:
        raise KeyError(f"Unknown or inactive prompt: {prompt_id}")
    relative = entry.get("file")
    if not isinstance(relative, str) or not relative:
        raise RuntimeError(f"Prompt {prompt_id} has no file")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise RuntimeError(f"Prompt {prompt_id} escapes the prompts directory")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Prompt {prompt_id} file could not be loaded: {exc}") from exc
    if not text.strip():
        raise RuntimeError(f"Prompt {prompt_id} is empty")
    variables = entry.get("variables", [])
    if not isinstance(variables, list) or any(not isinstance(v, str) for v in variables):
        raise RuntimeError(f"Prompt {prompt_id} has an invalid variables declaration")
    used = set(_TOKEN.findall(text))
    declared = set(variables)
    if used != declared:
        raise RuntimeError(f"Prompt {prompt_id} variables mismatch: used={sorted(used)}, declared={sorted(declared)}")
    return PromptRecord(
        prompt_id=prompt_id,
        text=text,
        variables=tuple(variables),
        schema=str(entry.get("schema") or "legacy"),
    )


def get_prompt_text(prompt_id: str) -> str:
    """Compatibility accessor while legacy call sites migrate to PromptRecord."""
    return get_prompt(prompt_id).text


def render_prompt(prompt_id: str, *, root: Path = PROMPT_ROOT, **values) -> PromptRecord:
    """Render only declared {{name}} placeholders; never evaluate template code."""
    record = get_prompt(prompt_id, root=root)
    missing = set(record.variables) - set(values)
    extra = set(values) - set(record.variables)
    if missing or extra:
        raise ValueError(f"Prompt {prompt_id} values mismatch: missing={sorted(missing)}, extra={sorted(extra)}")
    rendered = _TOKEN.sub(lambda match: str(values[match.group(1)]), record.text)
    return PromptRecord(record.prompt_id, rendered, (), record.schema)


def render_prompt_text(prompt_id: str, *, root: Path = PROMPT_ROOT, **values) -> str:
    return render_prompt(prompt_id, root=root, **values).text


def validate_registry(*, root: Path = PROMPT_ROOT) -> list[PromptRecord]:
    """Load and validate every active prompt; suitable for startup tests and CI."""
    records = []
    for prompt_id, entry in sorted(_manifest(root).items()):
        if not isinstance(entry, dict):
            raise RuntimeError(f"Prompt {prompt_id} manifest entry must be a table")
        if entry.get("active"):
            records.append(get_prompt(prompt_id, root=root))
    return records


def load_prompt_data(relative: str, *, root: Path = PROMPT_ROOT):
    """Load structured, source-controlled prompt rules/subject variants."""
    allowed = _manifest_data(root).get("data_files", {})
    if relative not in allowed.values():
        raise KeyError(f"Unregistered prompt data file: {relative}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise RuntimeError("Prompt data path escapes the prompts directory")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Prompt data file could not be loaded: {exc}") from exc
