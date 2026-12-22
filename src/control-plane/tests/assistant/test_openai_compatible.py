"""The OpenAI-compatible adapter against a local HTTP server."""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters import openai_compatible
from app.adapters.openai_compatible import OpenAICompatibleChatModel
from app.core.exceptions import AppError

ALLOWED = frozenset({"localhost"})
ANSWER = {
    "choices": [{"message": {"role": "assistant", "content": "Hello"}}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 3},
}


class Provider:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], dict]] = []
        self.answers: list[tuple[int, bytes, dict[str, str]]] = []
        self.delay = 0.0
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                time.sleep(provider.delay)
                status, raw, headers = provider.answers.pop(0)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://localhost:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def answer(self, body, status: int = 200, **headers: str) -> None:
        self.answers.append((status, body if isinstance(body, bytes) else json.dumps(body).encode(), headers))


@pytest.fixture
def provider():
    instance = Provider()
    yield instance
    instance.server.shutdown()
    instance.server.server_close()


def _model(provider: Provider, key: str = "sk-key") -> OpenAICompatibleChatModel:
    return OpenAICompatibleChatModel(base_url=provider.url, api_key=key, model="m1", allowed_private_hosts=ALLOWED)


def _ask(model: OpenAICompatibleChatModel, tools=None, timeout: float = 5):
    return model.complete(
        messages=[{"role": "user", "content": "Hi"}], tools=tools or [], max_tokens=50, timeout=timeout
    )


def test_sends_the_request_and_reads_the_answer(provider: Provider) -> None:
    provider.answer(ANSWER)
    tools = [{"type": "function", "function": {"name": "t", "description": "d", "parameters": {"type": "object"}}}]
    reply = _ask(_model(provider), tools)
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("Hello", 12, 3)
    path, headers, body = provider.requests[0]
    assert path == "/v1/chat/completions"
    assert headers["authorization"] == "Bearer sk-key"
    assert body == {
        "model": "m1",
        "messages": [{"role": "user", "content": "Hi"}],
        "tools": tools,
        "tool_choice": "auto",
        "max_tokens": 50,
    }


def test_no_key_and_no_tools_send_neither(provider: Provider) -> None:
    provider.answer(ANSWER)
    _ask(_model(provider, key=""))
    _, headers, body = provider.requests[0]
    assert "authorization" not in headers
    assert "tools" not in body and "tool_choice" not in body


def test_azure_gets_its_own_key_header() -> None:
    model = OpenAICompatibleChatModel(
        base_url="https://acme.openai.azure.com/openai/v1", api_key="k", model="m", allowed_private_hosts=frozenset()
    )
    assert model._headers()["api-key"] == "k"
    assert "Authorization" not in model._headers()


def test_reads_tool_calls(provider: Provider) -> None:
    provider.answer(
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {"id": "a", "type": "function", "function": {"name": "x", "arguments": '{"n": 1}'}},
                            # Some servers leave out the id and send an object.
                            {"function": {"name": "y", "arguments": {"n": 2}}},
                        ],
                    }
                }
            ]
        }
    )
    reply = _ask(_model(provider))
    assert [(c.id, c.name, json.loads(c.arguments)) for c in reply.tool_calls] == [
        ("a", "x", {"n": 1}),
        ("call_1", "y", {"n": 2}),
    ]
    assert (reply.content, reply.prompt_tokens) == ("", 0)


def test_switches_to_max_completion_tokens_when_told(provider: Provider) -> None:
    provider.answer({"error": {"message": "Use 'max_completion_tokens' instead."}}, status=400)
    provider.answer(ANSWER)
    provider.answer(ANSWER)
    model = _model(provider)
    _ask(model)
    _ask(model)
    assert [("max_tokens" in body, "max_completion_tokens" in body) for *_, body in provider.requests] == [
        (True, False),
        (False, True),
        (False, True),
    ]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "assistant_provider_auth"),
        (404, "assistant_provider_model"),
        (429, "assistant_provider_rate_limited"),
        (500, "assistant_provider_error"),
    ],
)
def test_provider_errors_are_explained_without_their_text(provider: Provider, status: int, code: str, caplog) -> None:
    provider.answer({"error": {"message": "bad key sk-key"}}, status=status)
    with pytest.raises(AppError) as caught:
        _ask(_model(provider))
    assert caught.value.code == code
    # 401 and 403 mean "your session" and "your role" to the console.
    assert caught.value.status_code == 424
    assert "sk-key" not in caught.value.message + caplog.text


@pytest.mark.parametrize(
    "raw",
    [b"<html>", b"{}", b'{"choices": []}', b'{"choices": [{"message": null}]}', b"[]", b"[" * 200_000],
)
def test_unreadable_answers(provider: Provider, raw: bytes) -> None:
    provider.answer(raw)
    with pytest.raises(AppError) as caught:
        _ask(_model(provider))
    assert caught.value.code == "assistant_provider_error"


def test_answers_are_limited_in_size(provider: Provider, monkeypatch) -> None:
    monkeypatch.setattr(openai_compatible, "MAX_RESPONSE_BYTES", 20)
    provider.answer(ANSWER)
    with pytest.raises(AppError) as caught:
        _ask(_model(provider))
    assert caught.value.code == "assistant_provider_error"


def test_timeout_and_unreachable(provider: Provider) -> None:
    provider.delay = 0.5
    provider.answer(ANSWER)
    with pytest.raises(AppError) as caught:
        _ask(_model(provider), timeout=0.1)
    assert caught.value.code == "assistant_provider_timeout"

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    model = OpenAICompatibleChatModel(
        base_url=f"http://localhost:{port}", api_key="", model="m", allowed_private_hosts=ALLOWED
    )
    with pytest.raises(AppError) as caught:
        _ask(model)
    assert caught.value.code == "assistant_provider_unreachable"


def test_a_dripping_server_is_cut_off() -> None:
    """Every byte arrives well within the socket timeout; the whole answer never does."""
    with socket.create_server(("127.0.0.1", 0)) as server:

        def drip() -> None:
            peer, _ = server.accept()
            with peer, contextlib.suppress(OSError):
                peer.recv(65536)
                for byte in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 200:
                    peer.sendall(bytes([byte]))
                    time.sleep(0.05)

        threading.Thread(target=drip, daemon=True).start()
        model = OpenAICompatibleChatModel(
            base_url=f"http://localhost:{server.getsockname()[1]}", api_key="", model="m", allowed_private_hosts=ALLOWED
        )
        started = time.monotonic()
        with pytest.raises(AppError) as caught:
            _ask(model, timeout=0.3)
    assert caught.value.code == "assistant_provider_timeout"
    assert time.monotonic() - started < 2


def test_a_stalled_name_lookup_is_cut_off(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: release.wait(10) and [])
    model = OpenAICompatibleChatModel(
        base_url="https://api.example.com/v1", api_key="k", model="m", allowed_private_hosts=frozenset()
    )
    started = time.monotonic()
    with pytest.raises(AppError) as caught:
        _ask(model, timeout=0.2)
    release.set()
    assert caught.value.code == "assistant_provider_timeout"
    assert time.monotonic() - started < 2


def test_redirects_are_not_followed(provider: Provider) -> None:
    provider.answer(b"", status=302, Location=provider.url)
    with pytest.raises(AppError):
        _ask(_model(provider))
    assert len(provider.requests) == 1


def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch) -> None:
    """Checked on the connection itself, so DNS cannot answer differently after a check."""
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
    )
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("must not connect"))
    model = OpenAICompatibleChatModel(
        base_url="https://rebind.example.com/v1", api_key="k", model="m", allowed_private_hosts=frozenset()
    )
    with pytest.raises(AppError) as caught:
        _ask(model)
    assert caught.value.code == "base_url_private"


def test_environment_proxies_are_ignored(provider: Provider, monkeypatch) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    provider.answer(ANSWER)
    assert _ask(_model(provider)).content == "Hello"


# ---- streaming ------------------------------------------------------------------------


def _chunk(delta: dict | None = None, finish: str | None = None, **more) -> str:
    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
    return f"data: {json.dumps({'choices': choices, **more})}\n\n"


def _stream(provider: Provider, *chunks: str) -> None:
    provider.answer("".join(chunks).encode(), **{"Content-Type": "text/event-stream; charset=utf-8"})


def _ask_streaming(model: OpenAICompatibleChatModel):
    pieces: list[str] = []
    reply = model.complete(messages=[], tools=[], max_tokens=50, timeout=5, on_text=pieces.append)
    return reply, pieces


def test_streams_text_and_counts_tokens(provider: Provider) -> None:
    _stream(
        provider,
        ": comment\n\n",
        _chunk({"role": "assistant", "content": ""}),
        _chunk({"content": "Hel"}),
        _chunk({"content": "lo ü"}, usage=None),
        _chunk({}, "stop"),
        _chunk(usage={"prompt_tokens": 12, "completion_tokens": 3}),
        "data: [DONE]\n\n",
    )
    reply, pieces = _ask_streaming(_model(provider))
    assert (reply.content, pieces) == ("Hello ü", ["Hel", "lo ü"])
    assert (reply.prompt_tokens, reply.completion_tokens) == (12, 3)
    body = provider.requests[0][2]
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize(
    "deltas",
    [
        [  # in pieces, by index
            {"index": 0, "id": "a", "function": {"name": "one", "arguments": ""}},
            {"index": 0, "function": {"arguments": '{"x":'}},
            {"index": 0, "function": {"arguments": "1}"}},
            {"index": 1, "id": "b", "function": {"name": "two", "arguments": "{}"}},
        ],
        [  # whole, without an index
            {"id": "a", "function": {"name": "one", "arguments": '{"x":1}'}},
            {"id": "b", "function": {"name": "two", "arguments": "{}"}},
        ],
        [  # in pieces, without an index
            {"id": "a", "function": {"name": "one", "arguments": ""}},
            {"function": {"arguments": '{"x":'}},
            {"function": {"arguments": "1}"}},
            {"id": "b", "function": {"name": "two", "arguments": "{}"}},
        ],
        [  # whole, all with the same index
            {"index": 0, "id": "a", "function": {"name": "one", "arguments": '{"x":1}'}},
            {"index": 0, "id": "b", "function": {"name": "two", "arguments": "{}"}},
        ],
    ],
)
def test_streamed_tool_calls(provider: Provider, deltas) -> None:
    # Ends without [DONE], but with a finish reason.
    _stream(provider, *(_chunk({"tool_calls": [delta]}) for delta in deltas), _chunk({}, "tool_calls"))
    reply, _ = _ask_streaming(_model(provider))
    assert [(call.id, call.name, call.arguments) for call in reply.tool_calls] == [
        ("a", "one", '{"x":1}'),
        ("b", "two", "{}"),
    ]


@pytest.mark.parametrize(
    ("chunks", "code"),
    [
        ([_chunk({"content": "Hel"})], "assistant_provider_unreachable"),
        (["data: {nope\n\n"], "assistant_provider_error"),
        (['data: {"error": {"message": "sk-key is bad"}}\n\n'], "assistant_provider_error"),
        (['data: {"choices": [1]}\n\n'], "assistant_provider_error"),
    ],
)
def test_broken_streams(provider: Provider, chunks, code: str) -> None:
    _stream(provider, *chunks)
    with pytest.raises(AppError) as caught:
        _ask_streaming(_model(provider))
    assert caught.value.code == code and "sk-key" not in caught.value.message


def test_streams_are_limited_in_size(provider: Provider, monkeypatch) -> None:
    monkeypatch.setattr("app.adapters.openai_compatible.MAX_STREAM_BYTES", 300)
    _stream(provider, *[_chunk({"content": "x" * 50})] * 10, "data: [DONE]\n\n")
    with pytest.raises(AppError) as caught:
        _ask_streaming(_model(provider))
    assert caught.value.code == "assistant_provider_error"


def test_servers_that_do_not_stream_or_know_the_options(provider: Provider) -> None:
    provider.answer({"error": {"message": "Unknown field: stream_options"}}, status=400)
    provider.answer({"error": {"message": "Use max_completion_tokens instead"}}, status=400)
    provider.answer(ANSWER, **{"Content-Type": "application/json"})
    reply, pieces = _ask_streaming(_model(provider))
    assert (reply.content, pieces) == ("Hello", ["Hello"])
    last = provider.requests[-1][2]
    assert "stream_options" not in last and last["max_completion_tokens"] == 50


def test_models_that_may_not_be_streamed(provider: Provider) -> None:
    refused = "Your organization must be verified to stream this model."
    provider.answer({"error": {"message": refused, "param": "stream"}}, status=400)
    provider.answer(ANSWER, **{"Content-Type": "application/json"})
    reply, pieces = _ask_streaming(_model(provider))
    assert (reply.content, pieces) == ("Hello", ["Hello"]) and "stream" not in provider.requests[-1][2]
