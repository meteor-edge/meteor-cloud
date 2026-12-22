"""The organization's AI provider: address, model, sealed key and token budget."""

from __future__ import annotations

import urllib.parse
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.assistant.models import AssistantSettings, AssistantUsage
from app.assistant.schemas import (
    AssistantStatus,
    ProviderFields,
    ProviderTestResult,
    SettingsResponse,
    SettingsUpdate,
)
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, ValidationAppError
from app.core.guarded_http import check_base_url, parse_allowed_hosts, url_host
from app.core.secretbox import SecretBoxError, seal, unseal
from app.identity.models import User
from app.ports.llm import ChatModel, ChatReply

USE = "assistant.use"
MANAGE = "assistant.manage"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"

# (base_url, api_key, model) -> model client
ChatModelFactory = Callable[[str, str, str], ChatModel]


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


class _WatchedModel:
    """Reports after each request whether the provider answered."""

    def __init__(self, model: ChatModel, report: Callable[[bool], None]) -> None:
        self._model = model
        self._report = report

    def complete(self, **request: Any) -> ChatReply:
        try:
            reply = self._model.complete(**request)
        except AppError as exc:
            if exc.code.startswith("assistant_provider_"):
                self._report(False)
            raise
        self._report(True)
        return reply


class AssistantSettingsService:
    def __init__(self, session: Session, *, settings: Settings, model_factory: ChatModelFactory) -> None:
        self.session = session
        self.settings = settings
        self.model_factory = model_factory
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    # ---- helpers ------------------------------------------------------------

    def _context(self, organization_id: uuid.UUID) -> str:
        return f"assistant-key:{organization_id}"

    def _row(self, organization_id: uuid.UUID, *, lock: bool = False) -> AssistantSettings | None:
        return self.session.get(
            AssistantSettings, organization_id, with_for_update=lock or None, populate_existing=lock
        )

    def _saved_key(self, row: AssistantSettings | None) -> str:
        if row is None or row.api_key_sealed is None:
            return ""
        try:
            return unseal(self.settings, row.api_key_sealed, context=self._context(row.organization_id))
        except SecretBoxError as exc:
            raise AppError(
                "assistant_key_unreadable",
                "The stored API key cannot be read (was SECRETS_ENCRYPTION_KEY changed?). Enter it again.",
                status_code=409,
            ) from exc

    def _check_url(self, url: str | None) -> str | None:
        if url is None:
            return None
        checked = check_base_url(url, parse_allowed_hosts(self.settings.assistant_allowed_private_hosts))
        return None if checked == DEFAULT_BASE_URL else checked

    def _require_key_for_new_host(self, row: AssistantSettings | None, base_url: str | None) -> None:
        """A saved key is only ever sent to the server it was saved for."""
        if row is None or row.api_key_sealed is None:
            return
        if _origin(base_url or DEFAULT_BASE_URL) != _origin(row.base_url or DEFAULT_BASE_URL):
            raise ValidationAppError(
                "assistant_key_required", "Enter the API key again: the base URL now points at another server."
            )

    def _available(self, row: AssistantSettings | None) -> bool:
        if row is None or not row.enabled:
            return False
        # Only a server of one's own (Ollama) may need no key.
        return row.api_key_sealed is not None or (
            row.base_url is not None
            and url_host(row.base_url) in parse_allowed_hosts(self.settings.assistant_allowed_private_hosts)
        )

    def _connected(self, row: AssistantSettings | None) -> bool | None:
        return row.connected if row is not None and self._available(row) else None

    def _watched(self, model: ChatModel, row: AssistantSettings) -> ChatModel:
        """The model with the saved settings: what happens with it is what members are shown."""
        organization_id, seen = row.organization_id, row.updated_at

        def report(ok: bool) -> None:
            self.session.execute(
                update(AssistantSettings)
                .where(
                    AssistantSettings.organization_id == organization_id,
                    AssistantSettings.updated_at == seen,  # not for settings saved in the meantime
                    AssistantSettings.connected.is_distinct_from(ok),
                )
                .values(connected=ok, updated_at=AssistantSettings.updated_at)
                .execution_options(synchronize_session=False)
            )
            self.session.commit()

        return _WatchedModel(model, report)

    # ---- API ------------------------------------------------------------------

    def status(self, *, actor: User, organization_id: uuid.UUID) -> AssistantStatus:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, USE)
        row = self._row(organization_id)
        return AssistantStatus(
            available=self._available(row),
            connected=self._connected(row),
            can_manage=self.authz.has_permission(membership, MANAGE),
        )

    def _require_manage(self, actor: User, organization_id: uuid.UUID) -> None:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, MANAGE)

    def get(self, *, actor: User, organization_id: uuid.UUID) -> SettingsResponse:
        self._require_manage(actor, organization_id)
        return self._response(organization_id, self._row(organization_id))

    def _response(self, organization_id: uuid.UUID, row: AssistantSettings | None) -> SettingsResponse:
        return SettingsResponse(
            enabled=row.enabled if row else False,
            available=self._available(row),
            connected=self._connected(row),
            base_url=row.base_url if row else None,
            model=row.model if row else None,
            default_base_url=DEFAULT_BASE_URL,
            default_model=DEFAULT_MODEL,
            api_key_set=bool(row and row.api_key_sealed is not None),
            api_key_last4=row.api_key_last4 if row else None,
            daily_token_budget=row.daily_token_budget if row else None,
            default_daily_token_budget=self.settings.assistant_daily_token_budget,
            tokens_used_today=self.tokens_used_today(organization_id),
            updated_at=row.updated_at if row else None,
        )

    def update(self, *, actor: User, organization_id: uuid.UUID, payload: SettingsUpdate) -> SettingsResponse:
        self._require_manage(actor, organization_id)
        sent = payload.model_fields_set
        new_key = payload.api_key.get_secret_value() if payload.api_key else None
        base_url = self._check_url(payload.base_url) if "base_url" in sent else None

        # Two admins saving for the first time must not collide on the primary key.
        self.session.execute(insert(AssistantSettings).values(organization_id=organization_id).on_conflict_do_nothing())
        row = self._row(organization_id, lock=True)
        assert row is not None
        changed: list[str] = []
        if "base_url" in sent and base_url != row.base_url:
            if new_key is None and not payload.clear_api_key:
                self._require_key_for_new_host(row, base_url)
            row.base_url = base_url
            changed.append("base_url")
        if "model" in sent and payload.model != row.model:
            row.model = payload.model
            changed.append("model")
        if payload.enabled is not None and payload.enabled != row.enabled:
            row.enabled = payload.enabled
            changed.append("enabled")
        if "daily_token_budget" in sent and payload.daily_token_budget != row.daily_token_budget:
            row.daily_token_budget = payload.daily_token_budget
            changed.append("daily_token_budget")
        if new_key is not None:
            row.api_key_sealed = seal(self.settings, new_key, context=self._context(organization_id))
            # The end of a short key would be most of it.
            row.api_key_last4 = new_key[-4:] if len(new_key) >= 12 else None
            changed.append("api_key")
        elif payload.clear_api_key and row.api_key_sealed is not None:
            row.api_key_sealed = None
            row.api_key_last4 = None
            changed.append("api_key")
        if {"base_url", "model", "api_key"} & set(changed):
            row.connected = None
        if changed:
            row.updated_by_user_id = actor.id
            self.audit.record(
                action="assistant.settings.update",
                resource_type="assistant_settings",
                actor=actor,
                organization_id=organization_id,
                resource_id=organization_id,
                metadata={"changed": changed, "enabled": row.enabled, "base_url": row.base_url, "model": row.model},
            )
        self.session.commit()
        return self._response(organization_id, row)

    def test(self, *, actor: User, organization_id: uuid.UUID, payload: ProviderFields) -> ProviderTestResult:
        """Ask the provider one tiny question with the typed settings. Nothing is stored."""
        self._require_manage(actor, organization_id)
        row = self._row(organization_id)
        try:
            base_url = self._check_url(payload.base_url)
            if payload.api_key is not None:
                key = payload.api_key.get_secret_value()
            else:
                self._require_key_for_new_host(row, base_url)
                key = self._saved_key(row)
            model = self.model_factory(base_url or DEFAULT_BASE_URL, key, payload.model or DEFAULT_MODEL)
            if row and payload.api_key is None and (base_url, payload.model) == (row.base_url, row.model):
                model = self._watched(model, row)
            self.session.commit()  # no database connection held while the provider answers
            model.complete(
                messages=[{"role": "user", "content": "Reply with OK."}],
                tools=[],
                # Reasoning models spend tokens before they answer; a small limit fails them.
                max_tokens=1024,
                timeout=min(self.settings.assistant_provider_timeout_seconds, 30.0),
                on_text=lambda _text: None,  # as a stream, which is how questions are answered
            )
        except AppError as exc:
            return ProviderTestResult(ok=False, error=exc.message)
        return ProviderTestResult(ok=True)

    # ---- for the chat ---------------------------------------------------------

    def for_chat(self, organization_id: uuid.UUID) -> ChatModel:
        """The organization's model, if it is set up and today's budget is not used up."""
        row = self._row(organization_id)
        if row is None or not self._available(row):
            raise ConflictError("assistant_not_available", "The AI assistant is not set up for this organization.")
        budget = row.daily_token_budget
        if budget is None:
            budget = self.settings.assistant_daily_token_budget
        if self.tokens_used_today(organization_id) >= budget:
            midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            raise AppError(
                "assistant_budget_exhausted",
                "Your organization has used its AI tokens for today. They reset at midnight UTC.",
                status_code=429,
                headers={"Retry-After": str(int((midnight - datetime.now(UTC)).total_seconds()) + 1)},
            )
        model = self.model_factory(row.base_url or DEFAULT_BASE_URL, self._saved_key(row), row.model or DEFAULT_MODEL)
        return self._watched(model, row)

    def tokens_used_today(self, organization_id: uuid.UUID) -> int:
        return int(
            self.session.scalar(
                select(
                    func.coalesce(func.sum(AssistantUsage.prompt_tokens + AssistantUsage.completion_tokens), 0)
                ).where(
                    AssistantUsage.organization_id == organization_id,
                    AssistantUsage.day == datetime.now(UTC).date(),
                )
            )
            or 0
        )
