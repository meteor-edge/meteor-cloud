"""Chat model adapter for any server with the OpenAI chat completions API.

The base URL is typed by an organization admin, so requests go through
``app.core.guarded_http``: public addresses only, unless the operator allowed the host.
"""

from __future__ import annotations

import http.client
import json
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

from app.core.exceptions import AppError, ValidationAppError
from app.core.guarded_http import (
    PRIVATE_URL_MESSAGE,
    AddressNotAllowedError,
    check_base_url,
    guarded_post,
    url_host,
)
from app.ports.llm import ChatReply, ChatToolCall

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 1_000_000
# Every few characters come with some 200 bytes around them.
MAX_STREAM_BYTES = 5_000_000
# Failed Dependency, not 5xx: a customer's wrong key must not look like a broken control plane in the alerts.
PROVIDER_FAILED = 424


class OpenAICompatibleChatModel:
    def __init__(self, *, base_url: str, api_key: str, model: str, allowed_private_hosts: frozenset[str]) -> None:
        self._url = f"{check_base_url(base_url, allowed_private_hosts)}/chat/completions"
        self._host = url_host(self._url)
        self._api_key = api_key
        self._model = model
        self._allowed_private_hosts = allowed_private_hosts
        # OpenAI's newer models refuse max_tokens; most other servers know only max_tokens.
        self._limit_field = "max_tokens"
        self._streams = True
        # Without this a stream does not say how many tokens it took. A few servers do not know it.
        self._stream_options: dict[str, Any] = {"stream_options": {"include_usage": True}}

    def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        timeout: float,
        on_text: Callable[[str], None] | None = None,
    ) -> ChatReply:
        body: dict[str, Any] = {"model": self._model, "messages": messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        deadline = time.monotonic() + timeout
        while True:
            options = {"stream": True, **self._stream_options} if on_text and self._streams else {}
            try:
                data = self._post({**body, **options, self._limit_field: max_tokens}, deadline, on_text)
                return _parse_reply(data)
            except _FieldRefused as refused:
                # Each at most once: _http_error only names a field that was sent.
                if refused.field == "max_tokens":
                    self._limit_field = "max_completion_tokens"
                elif refused.field == "stream_options":
                    self._stream_options = {}
                else:
                    self._streams = False

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "meteorcloud"}
        if self._api_key:
            if self._host.endswith(".azure.com"):
                headers["api-key"] = self._api_key
            else:
                headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _post(self, body: dict[str, Any], deadline: float, on_text: Callable[[str], None] | None) -> Any:
        """The answer as one JSON object, also when it came in pieces."""
        try:
            with guarded_post(
                self._url,
                body=json.dumps(body).encode(),
                headers=self._headers(),
                deadline=deadline,
                allowed_private_hosts=self._allowed_private_hosts,
            ) as response:
                status = response.status
                if status == 200 and response.headers.get_content_type() == "text/event-stream":
                    joined = _join(_events(response), on_text)
                    raw = b""
                else:
                    joined = None
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise _unreachable(exc) from exc
        if joined is not None:
            return joined
        if status != 200:
            raise self._http_error(status, raw[:4096].decode("utf-8", "replace"), body)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise _bad_answer()
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise _bad_answer() from exc
        if on_text and (content := _parse_reply(data).content):
            on_text(content)  # this server does not stream
        return data

    def _http_error(self, status: int, detail: str, body: dict[str, Any]) -> Exception:
        if status == 400 and "max_completion_tokens" in detail and "max_tokens" in body:
            return _FieldRefused("max_tokens")
        if status in (400, 422) and "stream_options" in detail and "stream_options" in body:
            return _FieldRefused("stream_options")
        if status in (400, 422) and "stream" in detail and "stream" in body:
            # Such as OpenAI's "Your organization must be verified to stream this model".
            return _FieldRefused("stream")
        # Some providers repeat (part of) the key in their error text.
        logger.warning("assistant provider answered HTTP %s (%s)", status, self._host)
        if status in (401, 403):
            return _failed("assistant_provider_auth", "The AI provider refused the API key. Check it in settings.")
        if status == 404:
            return _failed(
                "assistant_provider_model",
                "The AI provider does not know this model or address. Check the model and base URL in settings.",
            )
        if status == 429:
            return _failed(
                "assistant_provider_rate_limited",
                "The AI provider is limiting requests, or its account has no credit left. Try again later.",
            )
        return _failed("assistant_provider_error", f"The AI provider answered with an error (HTTP {status}).")


class _FieldRefused(Exception):
    """The server does not take this field of the request."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def _events(response: http.client.HTTPResponse) -> Iterator[dict[str, Any]]:
    """The JSON objects of an event stream. One that ends without [DONE] or a finish reason was cut off."""
    size, finished = 0, False
    while line := response.readline(MAX_RESPONSE_BYTES + 1):
        size += len(line)
        if size > MAX_STREAM_BYTES or len(line) > MAX_RESPONSE_BYTES:
            raise _bad_answer()
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            return
        try:
            event = json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise _bad_answer() from exc
        if not isinstance(event, dict) or event.get("error"):
            raise _bad_answer()
        yield event
        finished = finished or any(choice.get("finish_reason") for choice in event.get("choices") or [])
    if not finished:
        raise http.client.IncompleteRead(b"")


def _join(events: Iterator[dict[str, Any]], on_text: Callable[[str], None] | None) -> dict[str, Any]:
    """The pieces of a streamed answer as the object an answer without streaming has."""
    text: list[str] = []
    calls: list[dict[str, Any]] = []
    places: dict[Any, dict[str, Any]] = {}
    usage: Any = None
    try:
        for event in events:
            usage = event.get("usage") or usage
            for choice in (event.get("choices") or [])[:1]:
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content and isinstance(content, str):
                    text.append(content)
                    if on_text:
                        on_text(content)
                for piece in delta.get("tool_calls") or []:
                    function = piece.get("function") or {}
                    place, id_ = piece.get("index"), piece.get("id")
                    if place is None:
                        place = id_ or len(calls)
                    if piece.get("index") is None and not id_ and not function.get("name") and calls:
                        call = calls[-1]  # the rest of the one before
                    else:
                        call = places.get(place)
                    # Some servers send whole calls, without an index or all with the same one.
                    if call is None or (id_ and call["id"] and id_ != call["id"]):
                        call = places[place] = {"id": None, "function": {"name": "", "arguments": ""}}
                        calls.append(call)
                    call["id"] = call["id"] or id_
                    call["function"]["name"] = call["function"]["name"] or function.get("name") or ""
                    if function.get("arguments"):
                        call["function"]["arguments"] += _arguments(function["arguments"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise _bad_answer() from exc
    return {"choices": [{"message": {"content": "".join(text), "tool_calls": calls}}], "usage": usage}


def _failed(code: str, message: str) -> AppError:
    return AppError(code, message, status_code=PROVIDER_FAILED)


def _bad_answer() -> AppError:
    return _failed("assistant_provider_error", "The AI provider sent an answer that could not be read.")


def _unreachable(exc: Exception) -> AppError:
    if isinstance(exc, AddressNotAllowedError):
        return ValidationAppError(
            "base_url_private",
            PRIVATE_URL_MESSAGE,
        )
    if isinstance(exc, TimeoutError):
        return _failed("assistant_provider_timeout", "The AI provider took too long to answer.")
    return _failed("assistant_provider_unreachable", "The AI provider cannot be reached.")


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _parse_reply(data: Any) -> ChatReply:
    try:
        message = data["choices"][0]["message"]
        calls = [
            ChatToolCall(
                id=str(call.get("id") or f"call_{index}"),
                name=str(call["function"]["name"]),
                arguments=_arguments(call["function"].get("arguments")),
            )
            for index, call in enumerate(message.get("tool_calls") or [])
        ]
        content = message.get("content") or ""
        usage = data.get("usage") or {}
        return ChatReply(
            content=content if isinstance(content, str) else "",
            tool_calls=calls,
            prompt_tokens=_count(usage.get("prompt_tokens")),
            completion_tokens=_count(usage.get("completion_tokens")),
        )
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise _bad_answer() from exc


def _arguments(value: Any) -> str:
    """Text, as the API says; some servers send the object itself."""
    if isinstance(value, str):
        return value or "{}"
    return json.dumps(value or {})
