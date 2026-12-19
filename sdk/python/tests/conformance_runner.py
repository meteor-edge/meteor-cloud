#!/usr/bin/env python3
"""Conformance runner for the Python SDK.

The shared harness (sdk/conformance) starts this with a resolved case file and a
result path. It drives the SDK through the case's steps and writes what each step
returned; the harness compares. Protocol: sdk/conformance/README.md.

    conformance_runner.py --capabilities
    conformance_runner.py <case.json> <result.json>
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from datetime import timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import meteorcloud  # noqa: E402
from meteorcloud import Config, Message, MeteorClient  # noqa: E402
from meteorcloud import exceptions as exc  # noqa: E402

CAPABILITIES = ["live", "commands", "ws_commands"]

ERROR_CLASSES: list[tuple[type[BaseException], str]] = [
    (exc.ConfigurationError, "configuration"),
    (exc.AuthenticationError, "authentication"),
    (exc.PermissionDeniedError, "permission"),
    (exc.ValidationError, "validation"),
    (exc.NotFoundError, "not_found"),
    (exc.RateLimitedError, "rate_limited"),
    (exc.UnavailableError, "unavailable"),
    (exc.PublishError, "publish"),
    (exc.CommandTimeoutError, "command_timeout"),
    (exc.CommandError, "command"),
    (exc.ClientClosedError, "closed"),
    (TimeoutError, "timeout"),
]


class Unsupported(Exception):
    pass


def error_of(err: BaseException) -> dict[str, Any]:
    cls = next((name for kind, name in ERROR_CLASSES if isinstance(err, kind)), "other")
    return {"class": cls, "code": getattr(err, "code", "") or "", "message": str(err)}


def iso(value: Any) -> Any:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def event_dict(e: meteorcloud.Event) -> dict[str, Any]:
    return {"id": e.id, "stream": e.stream, "kind": e.kind, "type": e.type, "data": e.data,
            "application": e.application, "device_id": e.device_id, "environment": e.environment,
            "organization_id": e.organization_id, "seq": e.seq, "time": iso(e.time)}


def command_dict(c: meteorcloud.Command) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "payload": c.payload, "state": c.state, "application": c.application,
            "device_id": c.device_id, "result": c.result, "error": c.error, "attempts": c.attempts}


class Runner:
    def __init__(self, case: dict[str, Any]) -> None:
        self.context = case["context"]
        self.clients: dict[str, MeteorClient] = {}
        self.last_cursor: str | None = None
        self.last_command: str | None = None

    def client(self, name: str) -> MeteorClient:
        if name not in self.clients:
            spec = self.context["clients"][name]
            self.clients[name] = MeteorClient(
                endpoint=spec["endpoint"], token=spec.get("token"), token_file=spec.get("token_file"),
                retry_time=spec["retry_time"], timeout=spec["timeout"],
                subscription_buffer=spec.get("buffer", 1000))
        return self.clients[name]

    def streams(self, step: dict[str, Any]) -> Any:
        client = self.client(step["client"])
        kind = step.get("kind", "telemetry")
        return {"telemetry": client.telemetry, "event": client.events, "inference": client.inference}[kind]

    def run_steps(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.run_step(step) for step in steps]

    def run_step(self, step: dict[str, Any]) -> dict[str, Any]:
        outcome: dict[str, Any] = {"op": step["op"]}
        start = time.monotonic()
        try:
            handler = getattr(self, "op_" + step["op"], None)
            if handler is None:
                raise Unsupported(step["op"])
            outcome["value"] = handler(step, outcome)
        except Unsupported as err:
            outcome["error"] = {"class": "unsupported", "code": str(err), "message": f"op {err} not supported"}
        except BaseException as err:  # noqa: BLE001 - every error is an outcome
            outcome["error"] = error_of(err)
        outcome["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        return outcome

    # ---- ops -----------------------------------------------------------------

    def op_configure(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        cfg = Config.from_env(step.get("env", {}))
        return {"endpoint": cfg.endpoint, "token_file": cfg.token_file, "has_token": bool(cfg.token),
                "timeout": cfg.timeout, "retry_time": cfg.retry_time, "allow_insecure": cfg.allow_insecure}

    def op_whoami(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        me = self.client(step["client"]).whoami()
        return {"organization_id": me.organization_id, "application": me.application,
                "application_id": me.application_id, "environment": me.environment, "device_id": me.device_id,
                "permissions": me.permissions}

    def op_publish(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        result = self.streams(step).publish(step["stream"], step["data"], time=step.get("time"), id=step.get("id"),
                                            seq=step.get("seq"), type=step.get("type"))
        return {"id": result.id, "status": result.status}

    def op_publish_many(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        items: list[Any] = []
        if "generate" in step:
            gen = step["generate"]
            items = [{**gen.get("data", {}), "i": i} for i in range(gen["count"])]
        items += step.get("items", [])
        for m in step.get("messages", []):
            items.append(Message(m["data"], time=m.get("time"), id=m.get("id"), seq=m.get("seq"),
                                 type=m.get("type")))
        results = self.streams(step).publish_many(step["stream"], items)
        statuses: dict[str, int] = {}
        for r in results:
            statuses[r.status] = statuses.get(r.status, 0) + 1
        return {"count": len(results), "statuses": statuses,
                "results": [{"id": r.id, "status": r.status, "error_code": r.error_code} for r in results]}

    @staticmethod
    def _filters(step: dict[str, Any]) -> dict[str, Any]:
        return {k: step[k] for k in ("start", "end", "device_id", "application", "where") if k in step}

    def op_query(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        cursor = step.get("cursor")
        if cursor == "$last":
            cursor = self.last_cursor
        page = self.streams(step).query(step["stream"], limit=step.get("limit", 100), order=step.get("order", "asc"),
                                        cursor=cursor, **self._filters(step))
        self.last_cursor = page.next_cursor
        return {"events": [event_dict(e) for e in page.events], "next_cursor": page.next_cursor}

    def op_query_all(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        filters = self._filters(step)
        if "order" in step:
            filters["order"] = step["order"]
        events = self.streams(step).query_all(step["stream"], page_size=step.get("page_size", 500),
                                              max_events=step.get("max_events"), **filters)
        return {"events": [event_dict(e) for e in events]}

    def op_aggregate(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        buckets = self.streams(step).aggregate(
            step["stream"], step.get("field"), function=step.get("function", "avg"), bucket=step.get("bucket", "1m"),
            **self._filters(step))
        return {"buckets": [{"start": iso(b.start), "value": b.value, "count": b.count} for b in buckets]}

    def op_subscribe(self, step: dict[str, Any], outcome: dict[str, Any]) -> Any:
        outcome["during"] = []
        sub = self.streams(step).subscribe(step["stream"], device_id=step.get("device_id"),
                                           application=step.get("application"))
        events: list[dict[str, Any]] = []
        try:
            outcome["during"] = self.run_steps(step.get("during", []))
            deadline = time.monotonic() + step.get("timeout_ms", 5000) / 1000
            delay = step.get("read_delay_ms", 0) / 1000
            while len(events) < step.get("count", 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    events.append(event_dict(sub.get(timeout=remaining)))
                except TimeoutError:
                    break
                if delay:
                    time.sleep(delay)
            if step.get("hold_ms"):
                time.sleep(step["hold_ms"] / 1000)
        finally:
            sub.close()
        return {"events": events}

    def op_send_command(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        command = self.client(step["client"]).commands.send(
            step["application"], step["name"], step.get("payload"), device_id=step.get("device_id"),
            timeout=step.get("timeout_s"), expires_in=step.get("expires_in_s"), max_attempts=step.get("max_attempts"),
            idempotency_key=step.get("idempotency_key"))
        self.last_command = command.id
        return command_dict(command)

    def _command_id(self, step: dict[str, Any]) -> str:
        cid = step.get("id", "$last")
        return self.last_command if cid == "$last" else cid

    def op_get_command(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        return command_dict(self.client(step["client"]).commands.get(self._command_id(step)))

    def op_wait_command(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        timeout = step.get("timeout_ms")
        command = self.client(step["client"]).commands.wait(
            self._command_id(step), timeout=None if timeout is None else timeout / 1000)
        return command_dict(command)

    def op_call_command(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        result = self.client(step["client"]).commands.call(
            step["application"], step["name"], step.get("payload"), device_id=step.get("device_id"),
            timeout=step.get("timeout_s", 60))
        return {"result": result}

    def op_handle_commands(self, step: dict[str, Any], outcome: dict[str, Any]) -> Any:
        outcome["during"] = []
        client = self.client(step["client"])
        calls: list[dict[str, Any]] = []
        lock = threading.Lock()

        def make(spec: dict[str, Any]) -> Any:
            def handle(command: meteorcloud.Command) -> Any:
                with lock:
                    calls.append({"name": command.name, "id": command.id, "payload": command.payload})
                if spec.get("sleep_ms"):
                    time.sleep(spec["sleep_ms"] / 1000)
                if "fail" in spec:
                    raise RuntimeError(spec["fail"])
                if spec.get("echo"):
                    return command.payload
                return spec.get("result")
            return handle

        for name, spec in step.get("handlers", {}).items():
            client.commands.register(name, make(spec))
        client.start()
        try:
            outcome["during"] = self.run_steps(step.get("during", []))
            deadline = time.monotonic() + step.get("timeout_ms", 5000) / 1000
            while time.monotonic() < deadline:
                with lock:
                    if len(calls) >= step.get("count", 1):
                        break
                time.sleep(0.02)
            if step.get("hold_ms"):
                time.sleep(step["hold_ms"] / 1000)
        finally:
            client.close()
            self.clients.pop(step["client"], None)
        with lock:
            return {"calls": list(calls)}

    def op_harness(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        body = json.dumps({"action": step["action"], "client": step.get("client", ""),
                           "content": step.get("content", "")}).encode()
        request = urllib.request.Request(self.context["control"] + "/action", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    def op_sleep(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        time.sleep(step["ms"] / 1000)
        return None

    def op_close(self, step: dict[str, Any], _: dict[str, Any]) -> Any:
        client = self.clients.pop(step["client"], None)
        if client is not None:
            client.close()
        return None

    def close(self) -> None:
        for client in self.clients.values():
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def main(argv: list[str]) -> int:
    if argv[1:] == ["--capabilities"]:
        print(json.dumps(CAPABILITIES))
        return 0
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    case = json.loads(Path(argv[1]).read_text())
    runner = Runner(case)
    try:
        steps = runner.run_steps(case["steps"])
    finally:
        runner.close()
    Path(argv[2]).write_text(json.dumps({"steps": steps}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
