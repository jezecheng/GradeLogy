"""Portable paper-processing AI history, kept separate from local AI billing."""
import copy
import json
import re
from datetime import datetime, timezone

from . import ai_debug
from .time_utils import BEIJING_TZ


HISTORY_FORMAT = "gradelogy-exam-ai-history-v1"
PAPER_OPERATIONS = ("exam_scope", "exam_analysis")
MAX_HISTORY_OPERATIONS = 1000
MAX_HISTORY_EVENTS = 10000
MAX_AI_PAYLOAD_BYTES = 128 * 1024 * 1024
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens",
                "cached_tokens", "reasoning_tokens")
_EVENT_TEXT = ("request_kind", "stage", "provider_request_id", "model", "finish_reason",
               "status", "error", "created_at", "request_sha256", "response_sha256", "debug_error")
_EVENT_NUMBERS = ("attempt", "call_index", "http_status", "latency_ms", "request_size",
                  "response_size") + TOKEN_FIELDS
_OPERATION_TEXT = ("source", "source_label", "operation_type", "model", "status",
                   "started_at", "finished_at", "error")


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _number(value, field):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError(f"AI 履历 {field} 必须是非负整数或 null")
    return value


def _text(value, field):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 16000:
        raise ValueError(f"AI 履历 {field} 文本无效或过长")
    return value


def _source_id(value):
    if value is None or (type(value) is int and value >= 0):
        return value
    if isinstance(value, str) and len(value) <= 512:
        return value
    raise ValueError("AI 履历来源 ID 无效")


def _summary(events, operation_count=0):
    result = {"operation_count": operation_count, "request_count": len(events),
              "unknown_usage_count": sum(event.get("total_tokens") is None for event in events),
              "unknown_prompt_count": sum(event.get("prompt_tokens") is None for event in events),
              "unknown_completion_count": sum(event.get("completion_tokens") is None for event in events)}
    for field in TOKEN_FIELDS:
        known = [event[field] for event in events if event.get(field) is not None]
        result[field] = sum(known) if known else None
    return result


def summarize_history(operations):
    events, models = [], {}
    for operation in operations:
        for event in operation.get("events", []):
            events.append(event)
            model = event.get("model") or operation.get("model") or "未知"
            models.setdefault(model, []).append(event)
    result = _summary(events, len(operations))
    result["models"] = [{"model": model, **_summary(items)} for model, items in sorted(models.items())]
    return result


def normalize_history(value):
    """Whitelist portable fields; never trust imported totals, owners or disk paths."""
    if not isinstance(value, dict) or value.get("format") != HISTORY_FORMAT:
        raise ValueError("AI 履历格式无效")
    operations = value.get("operations", [])
    if not isinstance(operations, list) or len(operations) > MAX_HISTORY_OPERATIONS:
        raise ValueError("AI 履历操作数量超限或格式无效")
    output, event_count = [], 0
    for source in operations:
        if not isinstance(source, dict):
            raise ValueError("AI 履历操作必须是对象")
        operation = {field: _text(source.get(field), field) for field in _OPERATION_TEXT}
        operation["operation_type"] = operation["operation_type"] or "exam_processing"
        if operation["operation_type"] not in PAPER_OPERATIONS + ("exam_processing",):
            raise ValueError("考试资料包只支持试卷处理履历，不包含学生答卷批改")
        operation["source_operation_id"] = _source_id(source.get("source_operation_id"))
        events = source.get("events", [])
        if not isinstance(events, list):
            raise ValueError("AI 履历请求列表无效")
        event_count += len(events)
        if event_count > MAX_HISTORY_EVENTS:
            raise ValueError("AI 履历请求数量超限")
        operation["events"] = []
        for raw in events:
            if not isinstance(raw, dict):
                raise ValueError("AI 履历请求必须是对象")
            event = {field: _text(raw.get(field), field) for field in _EVENT_TEXT}
            event.update({field: _number(raw.get(field), field) for field in _EVENT_NUMBERS})
            event["source_event_id"] = _source_id(raw.get("source_event_id"))
            for field in ("usage", "pricing"):
                item = raw.get(field)
                if item is not None and not isinstance(item, dict):
                    raise ValueError(f"AI 履历 {field} 必须是对象或 null")
                if item is not None:
                    json_bytes(item)  # Reject non-finite values without inventing replacements.
                event[field] = copy.deepcopy(item)
            event["files"] = {}
            files = raw.get("files", {})
            if not isinstance(files, dict) or set(files) - {"request", "response"}:
                raise ValueError("AI 履历载荷引用无效")
            for kind, descriptor in files.items():
                if not isinstance(descriptor, dict):
                    raise ValueError("AI 履历载荷描述无效")
                path = descriptor.get("path", "")
                if not isinstance(path, str) or not re.fullmatch(
                        r"ai_payloads/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:json|bin)", path):
                    raise ValueError("AI 履历载荷路径无效")
                size = _number(descriptor.get("size"), "payload size")
                digest = descriptor.get("sha256", "")
                if (size is None or size > MAX_AI_PAYLOAD_BYTES or not isinstance(digest, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                    raise ValueError("AI 履历载荷大小或 SHA-256 无效")
                event["files"][kind] = {"path": path, "size": size, "sha256": digest}
            statuses = raw.get("payload_status", {})
            if not isinstance(statuses, dict):
                raise ValueError("AI 履历载荷状态无效")
            event["payload_status"] = {kind: _text(statuses.get(kind), "payload_status")
                                       for kind in ("request", "response")}
            operation["events"].append(event)
        operation["summary"] = _summary(operation["events"])
        output.append(operation)
    result = {"format": HISTORY_FORMAT, "operations": output,
              "summary": summarize_history(output)}
    return result


def _portable_time(value, zone):
    if not value:
        return ""
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=zone)
        return timestamp.astimezone(BEIJING_TZ).isoformat()
    except ValueError:
        return str(value)


def load_imported_history(exam):
    stored = dict(exam).get("ai_history") or ""
    return json.loads(stored) if stored else {"format": HISTORY_FORMAT, "operations": []}


def collect_exam_history(exam, db=None, teacher_id=None):
    """Return display/export metadata and separately authorized payload sources.

    Imported operations stay on the exam, not in ai_operations/ai_usage_events;
    re-exporting never bills them again or exposes foreign IDs as local IDs.
    """
    exam = dict(exam)
    stored = load_imported_history(exam)
    history = normalize_history(stored)
    payloads = {}
    imported = stored.get("_import", {})
    for operation_index, operation in enumerate(history["operations"]):
        operation["origin"] = "imported"
        for event_index, event in enumerate(operation["events"]):
            raw = stored["operations"][operation_index]["events"][event_index]
            for kind in event["files"]:
                path = (raw.get("files", {}).get(kind) or {}).get("stored_path")
                payloads[operation_index, event_index, kind] = {
                    "kind": "imported", "namespace": imported.get("namespace"), "path": path,
                    "allowed": teacher_id is not None and imported.get("teacher_id") == teacher_id}
    if db is not None and exam.get("id") is not None:
        params = [exam["id"], f"exam:{exam['id']}", *PAPER_OPERATIONS]
        sql = "SELECT * FROM ai_operations WHERE (exam_id=? OR resource_key=?) AND operation_type IN (?,?)"
        if teacher_id is not None:
            sql += " AND teacher_id=?"
            params.append(teacher_id)
        rows = db.execute(sql + " ORDER BY id LIMIT ?", params + [MAX_HISTORY_OPERATIONS + 1]).fetchall()
        if len(rows) + len(history["operations"]) > MAX_HISTORY_OPERATIONS:
            raise ValueError("AI 履历操作数量超限")
        event_count = sum(len(operation["events"]) for operation in history["operations"])
        for row in rows:
            row = dict(row)
            operation = {field: row.get(field) for field in _OPERATION_TEXT}
            operation.update(source="gradelogy", source_operation_id=row["id"], events=[])
            for field in ("started_at", "finished_at"):
                operation[field] = _portable_time(row.get(field), BEIJING_TZ)
            operation_index = len(history["operations"])
            events = db.execute("SELECT * FROM ai_usage_events WHERE operation_id=? "
                                "ORDER BY COALESCE(call_index,id),attempt,id LIMIT ?",
                                (row["id"], MAX_HISTORY_EVENTS - event_count + 1)).fetchall()
            event_count += len(events)
            if event_count > MAX_HISTORY_EVENTS:
                raise ValueError("AI 履历请求数量超限")
            for event_index, event_row in enumerate(events):
                event_row = dict(event_row)
                event = {field: event_row.get(field) for field in _EVENT_TEXT + _EVENT_NUMBERS}
                event["source_event_id"] = event_row["id"]
                event["created_at"] = _portable_time(event_row.get("created_at"), timezone.utc)
                for field in ("usage", "pricing"):
                    event[field] = json.loads(event_row[field + "_json"]) if event_row.get(field + "_json") else None
                for kind in ("request", "response"):
                    path = event_row.get(kind + "_path")
                    if path:
                        payloads[operation_index, event_index, kind] = {
                            "kind": "local", "operation_id": row["id"], "path": path, "allowed": True}
                operation["events"].append(event)
            history["operations"].append(operation)
    origins = [operation.get("origin", "local") for operation in history["operations"]]
    history = normalize_history(history)
    for operation, origin in zip(history["operations"], origins):
        operation["origin"] = origin
    for source in payloads.values():
        source["available"] = False
        if source.get("allowed"):
            try:
                resolve_history_payload(source)
                source["available"] = True
            except OSError:
                pass
    return history, payloads


def resolve_history_payload(source):
    if not source.get("allowed"):
        raise PermissionError("原始载荷仅允许操作教师或导入教师访问")
    if source["kind"] == "local":
        return ai_debug.resolve_payload(source["operation_id"], source.get("path"))
    return ai_debug.resolve_exam_payload(source.get("namespace"), source.get("path"))


def history_size_estimate(history, payloads):
    """Uncompressed metadata/available payload bytes, not a promised ZIP size."""
    metadata_bytes = len(json_bytes(normalize_history(history)))
    payload_bytes = 0
    for operation_index, operation in enumerate(history["operations"]):
        for event_index, event in enumerate(operation["events"]):
            for kind in ("request", "response"):
                source = payloads.get((operation_index, event_index, kind))
                if source and source.get("allowed") and source.get("available"):
                    descriptor = event.get("files", {}).get(kind, {})
                    payload_bytes += descriptor.get("size", event.get(kind + "_size")) or 0
    return {"metadata_bytes": metadata_bytes, "payload_bytes": payload_bytes}
