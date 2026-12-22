"""Chat model adapter for any server with the OpenAI chat completions API.

The base URL is typed by an organization admin, so requests go through
``app.core.guarded_http``: public addresses only, unless the operator allowed the host.
"""

from __future__ import annotations

import http.client
import json
import logging
import time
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

    def complete(
        self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int, timeout: float
    ) -> ChatReply:
        body: dict[str, Any] = {"model": self._model, "messages": messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        deadline = time.monotonic() + timeout
        try:
            data = self._post({**body, self._limit_field: max_tokens}, deadline)
        except _LimitFieldRefused:
            self._limit_field = "max_completion_tokens"
            data = self._post({**body, self._limit_field: max_tokens}, deadline)
        return _parse_reply(data)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "meteorcloud"}
        if self._api_key:
            if self._host.endswith(".azure.com"):
                headers["api-key"] = self._api_key
            else:
                headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _post(self, body: dict[str, Any], deadline: float) -> Any:
        try:
            with guarded_post(
                self._url,
                body=json.dumps(body).encode(),
                headers=self._headers(),
                deadline=deadline,
                allowed_private_hosts=self._allowed_private_hosts,
            ) as response:
                status = response.status
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise _unreachable(exc) from exc
        if status != 200:
            raise self._http_error(status, raw[:4096].decode("utf-8", "replace"), body)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise _bad_answer()
        try:
            return json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise _bad_answer() from exc

    def _http_error(self, status: int, detail: str, body: dict[str, Any]) -> Exception:
        if status == 400 and "max_completion_tokens" in detail and "max_tokens" in body:
            return _LimitFieldRefused()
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


class _LimitFieldRefused(Exception):
    """The model wants max_completion_tokens instead of max_tokens."""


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
