"""HTTP client for the application data plane's internal API (contracts/data-plane-v1.md)."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any

from app.core.config import Settings
from app.core.exceptions import AppError

# A download may take a while: the data plane counts the rows, then streams them.
DOWNLOAD_TIMEOUT_SECONDS = 120.0


class DataPlaneHttpApi:
    def __init__(self, settings: Settings) -> None:
        self._base = settings.data_plane_api_url.rstrip("/")
        self._token = settings.data_plane_internal_token
        self._timeout = 10.0

    def create_command(self, body: dict[str, Any]) -> dict[str, Any]:
        result = self._request("POST", "/internal/v1/commands", body)
        assert result is not None
        return result

    def get_command(self, *, organization_id: uuid.UUID, command_id: uuid.UUID) -> dict[str, Any] | None:
        return self._request(
            "GET", f"/internal/v1/organizations/{organization_id}/commands/{command_id}", None, missing_ok=True
        )

    def get_device_metrics(
        self, *, organization_id: uuid.UUID, device_id: uuid.UUID, params: dict[str, str]
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        result = self._request(
            "GET", f"/internal/v1/organizations/{organization_id}/devices/{device_id}/metrics?{query}", None
        )
        assert result is not None
        return result

    def get_device_app_streams(
        self, *, organization_id: uuid.UUID, device_id: uuid.UUID, params: dict[str, str]
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        path = f"/internal/v1/organizations/{organization_id}/devices/{device_id}/app-streams?{query}"
        result = self._request("GET", path, None, not_supported_ok=True)
        assert result is not None
        return result

    def get_device_app_metrics(
        self, *, organization_id: uuid.UUID, device_id: uuid.UUID, params: dict[str, str]
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        path = f"/internal/v1/organizations/{organization_id}/devices/{device_id}/app-metrics?{query}"
        result = self._request("GET", path, None, not_supported_ok=True)
        assert result is not None
        return result

    def open_device_app_metrics_csv(
        self, *, organization_id: uuid.UUID, device_id: uuid.UUID, params: dict[str, str]
    ) -> Iterator[bytes]:
        query = urllib.parse.urlencode(params)
        path = f"/internal/v1/organizations/{organization_id}/devices/{device_id}/app-metrics.csv?{query}"
        request = urllib.request.Request(
            f"{self._base}{path}", method="GET", headers={"X-Data-Plane-Internal-Token": self._token}
        )
        try:
            response = urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            raise self._error(exc, not_supported_ok=True) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AppError("data_plane_unreachable", "The data plane is unreachable.", status_code=503) from exc

        # Read the first chunk here, so a failure before any byte reaches the
        # console is an AppError (a proper error status), not a cut-off file.
        try:
            first = response.read(64 * 1024)
        except (OSError, http.client.HTTPException) as exc:
            response.close()
            raise AppError(
                "data_plane_unreachable", "The data plane stopped sending the file.", status_code=503
            ) from exc

        def chunks() -> Iterator[bytes]:
            # A body cut off later raises here, so the client's download fails too.
            with response:
                chunk = first
                while chunk:
                    yield chunk
                    chunk = response.read(64 * 1024)

        return chunks()

    def metric_catalog(self, *, organization_id: uuid.UUID, body: dict[str, Any]) -> dict[str, Any]:
        return self._metrics(organization_id, "catalog", body)

    def metrics_query(self, *, organization_id: uuid.UUID, body: dict[str, Any]) -> dict[str, Any]:
        return self._metrics(organization_id, "query", body)

    def metrics_latest(self, *, organization_id: uuid.UUID, body: dict[str, Any]) -> dict[str, Any]:
        return self._metrics(organization_id, "latest", body)

    def metrics_window(self, *, organization_id: uuid.UUID, body: dict[str, Any]) -> dict[str, Any]:
        return self._metrics(organization_id, "window", body)

    def metric_retention(self) -> dict[str, int]:
        result = self._request("GET", "/internal/v1/metrics/retention", None, not_supported_ok=True)
        assert result is not None
        return result

    def _metrics(self, organization_id: uuid.UUID, what: str, body: dict[str, Any]) -> dict[str, Any]:
        path = f"/internal/v1/organizations/{organization_id}/metrics/{what}"
        result = self._request("POST", path, body, not_supported_ok=True)
        assert result is not None
        return result

    def write_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        result = self._request("POST", "/internal/v1/events", {"events": events})
        assert result is not None
        return result

    def list_events(self, *, organization_id: uuid.UUID, params: dict[str, str]) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        result = self._request("GET", f"/internal/v1/organizations/{organization_id}/events?{query}", None)
        assert result is not None
        return result

    def online_devices(self, *, organization_id: uuid.UUID, params: dict[str, str]) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        result = self._request("GET", f"/internal/v1/organizations/{organization_id}/devices/online?{query}", None)
        assert result is not None
        return result

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        *,
        missing_ok: bool = False,
        not_supported_ok: bool = False,
    ) -> dict[str, Any] | None:
        request = urllib.request.Request(
            f"{self._base}{path}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "X-Data-Plane-Internal-Token": self._token},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise self._error(exc, not_supported_ok=not_supported_ok) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AppError("data_plane_unreachable", "The data plane is unreachable.", status_code=503) from exc

    @staticmethod
    def _error(exc: urllib.error.HTTPError, *, not_supported_ok: bool) -> AppError:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            pass
        if exc.code == 501 and not_supported_ok:
            # The data plane's store lacks the feature (app charts without ClickHouse).
            return AppError(
                "data_plane_not_supported", detail or "The data plane does not support this.", status_code=501
            )
        status = exc.code if 400 <= exc.code < 500 else 502
        return AppError("data_plane_error", detail or f"The data plane returned HTTP {exc.code}.", status_code=status)
