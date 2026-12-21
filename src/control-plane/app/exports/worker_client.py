"""HTTP client for the export-worker's internal API (destination tests)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from app.core.config import Settings
from app.core.exceptions import AppError


class ExportWorkerClient:
    def __init__(self, settings: Settings) -> None:
        self._base = settings.export_worker_url.rstrip("/")
        self._token = settings.export_worker_token
        self._timeout = 30.0

    @property
    def configured(self) -> bool:
        return bool(self._base and self._token)

    def test_destination(self, body: dict[str, Any]) -> dict[str, Any]:
        """Write and delete a small object in the bucket: ``{"ok": bool, "error": str | None}``."""
        return self._request("POST", "/internal/exports/test-destination", body)

    def _request(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if not self.configured:
            raise AppError(
                "export_worker_not_configured",
                "Data export is not set up on this installation (EXPORT_WORKER_URL, EXPORT_WORKER_TOKEN).",
                status_code=503,
            )
        request = urllib.request.Request(
            f"{self._base}{path}",
            data=json.dumps(body, default=str).encode() if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "X-Export-Worker-Token": self._token},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            raise AppError(
                "export_worker_error", f"The export worker returned HTTP {exc.code}.", status_code=502
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AppError("export_worker_unreachable", "The export worker is unreachable.", status_code=503) from exc
