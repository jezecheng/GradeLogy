"""OpenAI-compatible SSE streaming and safe usage telemetry contracts."""

import io
import json
import urllib.error

import pytest

from utilities import llm


class _FakeResponse:
    def __init__(self, body, *, content_type="text/event-stream"):
        self._lines = list(body.splitlines(keepends=True))
        self.headers = {"content-type": content_type, "x-request-id": "stream-request-1"}
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def readline(self):
        return self._lines.pop(0) if self._lines else b""

    def read(self):
        return b"".join(self._lines)

    def getcode(self):
        return self.status


def _sse(payload):
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")


def test_chat_completion_stream_forwards_content_but_never_reasoning_or_payloads(monkeypatch):
    body = b"".join([
        _sse({"id": "provider-id", "model": "deepseek-4.1-flash", "choices": [
            {"delta": {"reasoning_content": "private CoT must not leak", "content": "答"},
             "finish_reason": None}]}),
        _sse({"model": "deepseek-4.1-flash", "choices": [
            {"delta": {"reasoning_content": "also private", "content": "案"},
             "finish_reason": None}]}),
        _sse({"choices": [{"delta": {}, "finish_reason": "stop"}],
              "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}),
        b"data: [DONE]\n\n",
    ])
    captured = {}
    usage_events = []

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse(body)

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    events = list(llm.chat_completion_stream(
        "https://offline.example/v1", "secret", {
            "model": "deepseek-4.1-flash", "messages": [{"role": "user", "content": "image prompt"}],
            "max_tokens": 32768,
        }, timeout=120, stage="assistant.image_problem_analysis",
        usage_hook=lambda event: usage_events.append(event)))

    sent = json.loads(captured["request"].data)
    assert sent["stream"] is True
    assert sent["max_tokens"] == 32768
    assert captured["request"].get_header("Accept") == "text/event-stream"
    assert captured["timeout"] == 120
    assert "private CoT" not in "".join(
        event.get("content", "") for event in events if event["type"] == "delta")
    assert [event["type"] for event in events].count("thinking") == 1
    assert all("private CoT" not in json.dumps(event, ensure_ascii=False) for event in events)
    assert "".join(event["content"] for event in events if event["type"] == "delta") == "答案"
    assert events[-1]["type"] == "done" and events[-1]["finish_reason"] == "stop"
    assert len(usage_events) == 2
    assert usage_events[-1]["status"] == "success"
    assert usage_events[-1]["completion_tokens"] == 2
    assert "first_content_ms" in usage_events[-1]["debug"]
    assert "first_reasoning_ms" in usage_events[-1]["debug"]
    assert usage_events[-1]["debug"]["reasoning_char_count"] > 0
    assert "private CoT" not in json.dumps(usage_events, ensure_ascii=False)
    assert all("request_body" not in event and "response_body" not in event
               for event in usage_events)
    assert all(event.get("_debug_secrets") == ("secret",) for event in usage_events)


def test_chat_completion_stream_preserves_ordered_multi_image_content_parts(monkeypatch):
    image_urls = [
        "data:image/png;base64,first-image-bytes",
        "data:image/jpeg;base64,second-image-bytes",
    ]
    content = [
        {"type": "text", "text": "分别讲解两道题，按图片顺序输出。"},
        *[{"type": "image_url", "image_url": {"url": url}} for url in image_urls],
    ]
    captured = {}
    body = b"".join([
        _sse({"choices": [{"delta": {"content": "第 1 题"}, "finish_reason": None}]}),
        _sse({"choices": [{"delta": {"content": "；第 2 题"}, "finish_reason": None}]}),
        _sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        b"data: [DONE]\n\n",
    ])

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse(body)

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    events = list(llm.chat_completion_stream("https://offline.example/v1", "secret", {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 4096,
    }))

    sent = json.loads(captured["request"].data)
    sent_content = sent["messages"][0]["content"]
    assert sent["stream"] is True
    assert [part["type"] for part in sent_content] == ["text", "image_url", "image_url"]
    assert [part["image_url"]["url"] for part in sent_content[1:]] == image_urls
    assert "".join(event["content"] for event in events if event["type"] == "delta") == \
        "第 1 题；第 2 题"
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("image_count", [1, 2, 10])
def test_chat_completion_stream_serializes_one_two_and_ten_synthetic_images_in_order(
        monkeypatch, image_count):
    image_urls = [f"data:image/png;base64,synthetic-image-{index:02d}"
                  for index in range(image_count)]
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _FakeResponse(b"".join([
            _sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": None}]}),
            _sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n\n",
        ]))

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    payload = {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": f"Analyze {image_count} synthetic images in order."},
            *[{"type": "image_url", "image_url": {"url": url}}
              for url in image_urls],
        ]}],
        "max_tokens": 2048,
    }

    events = list(llm.chat_completion_stream(
        "https://offline.example/v1", "synthetic-key", payload))

    sent = json.loads(captured["request"].data)
    parts = sent["messages"][0]["content"]
    assert sent["stream"] is True
    assert len(parts) == image_count + 1
    assert [part["type"] for part in parts] == ["text"] + ["image_url"] * image_count
    assert [part["image_url"]["url"] for part in parts[1:]] == image_urls
    assert sent["max_tokens"] == 2048
    assert "".join(event.get("content", "") for event in events
                    if event["type"] == "delta") == "ok"


def test_chat_stream_allows_only_explicit_thinking_mode_options(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _FakeResponse(b"data: [DONE]\n\n")

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    list(llm.chat_stream(
        "https://offline.example/v1", "secret", "deepseek-flash", "synthetic math prompt",
        max_tokens=2048,
        request_options={"thinking": {"type": "enabled"}, "reasoning_effort": "low"}))

    sent = json.loads(captured["request"].data)
    assert sent["thinking"] == {"type": "enabled"}
    assert sent["reasoning_effort"] == "low"
    assert sent["max_tokens"] == 2048

    called = []
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *_args, **_kwargs: called.append(1))
    try:
        list(llm.chat_stream(
            "https://offline.example/v1", "secret", "deepseek-flash", "prompt",
            request_options={"api_key": "must-not-be-overridden"}))
    except ValueError as exc:
        assert "Unsupported" in str(exc)
    else:
        raise AssertionError("unsupported provider options must be rejected")
    assert called == []


def test_chat_completion_stream_accepts_gateways_that_ignore_stream_flag(monkeypatch):
    completion = {"model": "compat-model", "choices": [{
        "message": {"content": "full response"}, "finish_reason": "stop"}], "usage": {}}
    response = _FakeResponse(json.dumps(completion).encode("utf-8"),
                             content_type="application/json")
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *_args, **_kwargs: response)

    events = list(llm.chat_stream("https://offline.example/v1", "key", "compat-model",
                                  "prompt", stage="assistant.image_problem_analysis"))

    assert events[0] == {"type": "transport", "transport": "json_fallback"}
    assert events[1] == {"type": "delta", "content": "full response"}
    assert events[-1]["type"] == "done"
    assert events[-1]["finish_reason"] == "stop"
    assert events[-1]["transport"] == "json_fallback"
    assert isinstance(events[-1]["first_content_ms"], int)
    assert events[-1]["message"] == {"content": "full response", "tool_calls": []}


def test_chat_completion_stream_reassembles_tool_calls_without_exposing_arguments_as_text(monkeypatch):
    body = b"".join([
        _sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1",
              "type": "function", "function": {"name": "my_weak_", "arguments": '{"sub'}}]},
              "finish_reason": None}]}),
        _sse({"choices": [{"delta": {"tool_calls": [{"index": 0,
              "function": {"name": "points", "arguments": 'ject":"物理"}'}}]},
              "finish_reason": None}]}),
        _sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
        b"data: [DONE]\n\n",
    ])
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *_args, **_kwargs: _FakeResponse(body))

    events = list(llm.chat_completion_stream(
        "https://offline.example/v1", "key", {
            "model": "compat-model", "messages": [{"role": "user", "content": "分析薄弱点"}],
        }))

    assert not [event for event in events if event["type"] == "delta"]
    assert events[-1]["message"] == {
        "content": "",
        "tool_calls": [{"id": "call-1", "type": "function",
                        "function": {"name": "my_weak_points",
                                     "arguments": '{"subject":"物理"}'}}],
    }


def test_chat_completion_stream_marks_explicitly_unsupported_gateways_for_fallback(monkeypatch):
    error = urllib.error.HTTPError(
        "https://offline.example/v1/chat/completions", 400, "Bad Request",
        {"content-type": "application/json"},
        io.BytesIO(b'{"error":"stream not supported by this gateway"}'))
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(error))

    events = list(llm.chat_stream("https://offline.example/v1", "key", "compat-model",
                                  "prompt", stage="assistant.image_problem_analysis"))

    assert events[-1]["type"] == "error"
    assert events[-1]["error_code"] == "stream_unsupported"
    assert events[-1]["retryable"] is False
