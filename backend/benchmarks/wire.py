"""Model-request capture at the HTTP boundary, with o200k_base token and canonical-JSON byte measurement.

The benchmarked app runs the production chat model class (``create_native_chat_model``, a ``ChatOpenAI``) over an
``httpx.MockTransport``: every model request is recorded exactly as the provider would receive it (the serialized
``tools`` array, ``messages`` and ``tool_choice``), and a scripted step answers it. Nothing leaves the process.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from langchain_core.language_models.chat_models import BaseChatModel

from tianzhou_agent_platform.model_providers.factory import create_native_chat_model

FUNCTION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ENCODING = "o200k_base"
_ENCODING_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
MODEL_BASE_URL = "http://model.benchmark.invalid/v1"

# A scripted step answers one model request: ``(request body) -> assistant message`` ({content, tool_calls}).
Step = Callable[[dict[str, Any]], dict[str, Any]]


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def byte_size(text: str) -> int:
    return len(text.encode("utf-8"))


@lru_cache(maxsize=1)
def _encoding() -> Any:
    import tiktoken

    # tiktoken downloads an encoding it has not cached; the benchmark must never reach the network.
    key = hashlib.sha1(_ENCODING_URL.encode()).hexdigest()
    candidates: list[Path] = []
    for env_var in ("TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        if value := os.environ.get(env_var):
            candidates.append(Path(value))
    candidates.append(Path(tempfile.gettempdir()) / "data-gym-cache")
    if local_app_data := os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(local_app_data) / "Temp" / "data-gym-cache")
    candidates.append(Path("/tmp") / "data-gym-cache")

    cache = next((path for path in candidates if (path / key).is_file()), None)
    if cache is None:
        searched = ", ".join(str(path) for path in candidates)
        raise RuntimeError(
            f"The {ENCODING} encoding is not in the tiktoken cache ({searched}); the benchmark runs offline"
        )
    previous = os.environ.get("TIKTOKEN_CACHE_DIR")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
    try:
        return tiktoken.get_encoding(ENCODING)
    finally:
        if previous is None:
            os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = previous


def token_count(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=()))


def function_kind(name: str) -> str:
    """The capability kind a host function name encodes (``capabilities.function_name``: ``<kind>_<id>_<digest>``)."""
    if name.startswith("load_skill_"):
        return "skill"
    kind = name.split("_", 1)[0]
    return kind if kind in {"tool", "aina", "builtin", "mcp", "canvas"} else "other"


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return "" if content is None else str(content)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def call_metrics(raw_bytes: int, body: dict[str, Any]) -> dict[str, Any]:
    """Sizes of one model request as sent: tools, system prompt, messages and the whole body."""
    tools: list[dict[str, Any]] = list(body.get("tools") or [])
    messages: list[dict[str, Any]] = list(body.get("messages") or [])
    names = [str((tool.get("function") or {}).get("name") or "") for tool in tools]
    system = "\n".join(_text(item.get("content")) for item in messages if item.get("role") in {"system", "developer"})
    tools_json = canonical(tools)
    return {
        "tool_count": len(tools),
        "tools_by_kind": dict(sorted(Counter(function_kind(name) for name in names).items())),
        "tools_bytes": byte_size(tools_json),
        "tools_tokens": token_count(tools_json),
        "system_prompt_bytes": byte_size(system),
        "system_prompt_tokens": token_count(system),
        "message_count": len(messages),
        "messages_bytes": byte_size(canonical(messages)),
        "messages_tokens": token_count(canonical(messages)),
        "request_bytes": raw_bytes,
        "request_tokens": token_count(canonical(body)),
        "tool_choice": body.get("tool_choice"),
        # Short digests show whether a surface or prompt changed between reports.
        "tools_sha256": _sha(tools_json),
        "system_prompt_sha256": _sha(system),
        "message_roles": [item.get("role") for item in messages],
        "names_valid": all(FUNCTION_NAME.fullmatch(name) for name in names),
        "names_unique": len(set(names)) == len(names),
        "tools": [
            {
                "name": name,
                "kind": function_kind(name),
                "bytes": byte_size(canonical(tool)),
                "tokens": token_count(canonical(tool)),
            }
            for name, tool in zip(names, tools, strict=True)
        ],
    }


def reply(text: str) -> Step:
    def step(_body: dict[str, Any]) -> dict[str, Any]:
        return {"content": text}

    return step


def call(prefix: str, arguments: dict[str, Any], *, call_id: str) -> Step:
    """Call the advertised function whose name starts with ``prefix`` (names end with a digest)."""

    def step(body: dict[str, Any]) -> dict[str, Any]:
        advertised = [str((tool.get("function") or {}).get("name")) for tool in body.get("tools") or []]
        matches = [name for name in advertised if name.startswith(prefix)]
        if len(matches) != 1:
            raise AssertionError(f"Expected one advertised function starting with {prefix!r}, found {matches}")
        return {
            "content": "",
            "tool_calls": [
                {"id": call_id, "type": "function", "function": {"name": matches[0], "arguments": canonical(arguments)}}
            ],
        }

    return step


class WireCapture:
    """Records each model request body and answers it with the next scripted step."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._steps: list[Step] = []

    def script(self, *steps: Step) -> None:
        if self._steps:
            raise AssertionError(f"{len(self._steps)} scripted model responses were never requested")
        self._steps = list(steps)

    def pending(self) -> int:
        return len(self._steps)

    def take(self) -> list[dict[str, Any]]:
        taken, self.requests = self.requests, []
        return taken

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != httpx.URL(MODEL_BASE_URL).host or not request.url.path.endswith("/chat/completions"):
            return httpx.Response(403, json={"error": {"message": "Only the scripted benchmark model is reachable"}})
        raw = request.content
        body = json.loads(raw)
        self.requests.append({"raw_bytes": len(raw), "body": body})
        if not self._steps:
            return httpx.Response(500, json={"error": {"message": "The benchmark script has no response left"}})
        message = self._steps.pop(0)(body)
        tool_calls = message.get("tool_calls") or []
        finish = "tool_calls" if tool_calls else "stop"
        usage = {"prompt_tokens": token_count(canonical(body)), "completion_tokens": 1}
        usage["total_tokens"] = usage["prompt_tokens"] + 1
        if body.get("stream"):
            return _streamed(body["model"], message, finish, usage)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-benchmark",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": message.get("content") or "",
                            **({"tool_calls": tool_calls} if tool_calls else {}),
                        },
                        "finish_reason": finish,
                    }
                ],
                "usage": usage,
            },
        )


def _streamed(model: str, message: dict[str, Any], finish: str, usage: dict[str, int]) -> httpx.Response:
    delta: dict[str, Any] = {"role": "assistant", "content": message.get("content") or ""}
    if message.get("tool_calls"):
        delta["tool_calls"] = [{"index": index, **item} for index, item in enumerate(message["tool_calls"])]
    base = {"id": "chatcmpl-benchmark", "object": "chat.completion.chunk", "created": 0, "model": model}
    chunks = [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {**base, "choices": [], "usage": usage},
    ]
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def wire_model(http_client: httpx.AsyncClient) -> BaseChatModel:
    """The production chat model class, sending its requests through ``http_client`` (a ``WireCapture`` transport)."""
    return create_native_chat_model(
        model="benchmark-wire",
        api_key="benchmark",
        base_url=MODEL_BASE_URL,
        http_client=http_client,
        # Only the async client is used; this keeps the unused sync client from replacing httpx's transport.
        http_socket_options=(),
    )
