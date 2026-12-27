"""Rules (versioned definitions), alerts and their history, silences and notification integrations.

The engine in the data plane evaluates; this service decides who may change a rule, keeps
every version, owns the alert records people act on, and serves the engine its snapshot.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Float, Text, and_, case, cast, false, func, not_, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import JSONB, UUID, array
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.applications.models import Application
from app.audit.models import AuditEvent
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.secretbox import SecretBoxError, seal, unseal
from app.device_actions.service import DeviceActionService
from app.devices.models import Device, DeviceGroup, DeviceType
from app.devices.status import offline_cutoff
from app.identity.models import User
from app.mqtt.payloads import METRIC_NAME
from app.rules.definition import (
    FUNCTIONS,
    Problem,
    RuleDefinitionError,
    condition_hash,
    normalize_definition,
    scope_problems,
    severity_of,
    stream_warnings,
    validate_definition,
)
from app.rules.engine_client import RulesEngineClient
from app.rules.metrics import KNOWN_METRICS, numeric_metrics, reading_matches, spec_for
from app.rules.models import (
    ACTIVE_ALERT_STATUSES,
    ALERT_ACKNOWLEDGED,
    ALERT_FIRING,
    ALERT_RESOLVED,
    Alert,
    AlertEvent,
    AlertSilence,
    NotificationIntegration,
    Rule,
    RuleVersion,
)
from app.rules.schemas import (
    AlertSummary,
    AlertTransition,
    AlertTransitionResult,
    ChannelCapabilities,
    CommandResult,
    DeliveryDeviceState,
    DeliveryRequest,
    DeliveryResponse,
    DeliveryTestRequest,
    DeliveryTestResult,
    DevicePreview,
    EngineAction,
    IntegrationCreate,
    IntegrationResponse,
    IntegrationUpdate,
    LiveAlert,
    LiveDevice,
    LiveQuery,
    LiveResult,
    MatchingDevice,
    MetricResponse,
    ProblemResponse,
    RulesSnapshot,
    RuleTestRequest,
    SilenceCreate,
    SnapshotDevice,
    SnapshotRule,
    ValidationResult,
    check_integration,
)
from app.tenancy.models import Organization

# Device commands a rule may send, and the permission its author must hold. The
# control plane re-checks the author's current access when the command is delivered.
COMMAND_PERMISSIONS = {"reboot": "device.reboot", "shutdown": "device.reboot"}
PREVIEW_LIMIT = 200


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def scope_matches(scope: dict[str, Any], organization_id: uuid.UUID | None, device: Device) -> bool:
    """Python twin of engine.Rule.Matches, for previews and the API (the engine re-checks)."""
    kind = scope.get("type")
    if kind != "platform" and device.organization_id != organization_id:
        return False
    if kind == "device" and str(device.id) not in {str(d) for d in scope.get("device_ids") or []}:
        return False
    if kind == "group" and str(device.device_group_id) != str(scope.get("group_id")):
        return False
    if kind == "device_type" and str(device.device_type_id) != str(scope.get("device_type_id")):
        return False
    labels = device.labels or {}
    return all(str(labels.get(k)) == str(v) and k in labels for k, v in (scope.get("labels") or {}).items())


def _redacted_url(url: str) -> str:
    """The URL's scheme and host: its user, path and query may be the posting credential (Slack)."""
    if not url:
        return ""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}/…"


def _integration_view(row: NotificationIntegration, url: str) -> IntegrationResponse:
    return IntegrationResponse(
        id=row.id,
        organization_id=row.organization_id,
        kind=row.kind,
        name=row.name,
        url=url,
        recipients=list((row.config or {}).get("recipients") or []),
        chat_id=(row.config or {}).get("chat_id"),
        enabled=row.enabled,
        has_secret=row.secret_sealed is not None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _integration_config(kind: str, recipients: list[str] | None, chat_id: str | None) -> dict[str, Any]:
    if kind == "email":
        return {"recipients": list(dict.fromkeys(recipients or []))}
    if kind == "telegram":
        return {"chat_id": chat_id}
    return {}


class RuleService:
    def __init__(
        self, session: Session, *, settings: Settings | None = None, engine: RulesEngineClient | None = None
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self.engine = engine or RulesEngineClient(self.settings)
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    # ---- helpers --------------------------------------------------------

    def _authorize(self, actor: User, organization_id: uuid.UUID, permission: str):
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, permission)
        return membership

    def _rule(self, organization_id: uuid.UUID, rule_id: uuid.UUID) -> Rule:
        row = self.session.get(Rule, rule_id)
        if row is None or row.organization_id != organization_id or row.deleted_at is not None:
            raise NotFoundError("rule_not_found", "Rule was not found.")
        return row

    def _validate(self, organization_id: uuid.UUID, definition: dict[str, Any]) -> list[Problem]:
        """Schema problems first; only a well-formed rule has its references checked."""
        try:
            validate_definition(definition, allow_platform=False)
        except RuleDefinitionError as exc:
            return exc.problems
        problems: list[Problem] = []
        scope = definition["scope"]
        kind = scope["type"]
        if kind == "device":
            wanted = {str(d) for d in scope["device_ids"]}
            ids = {u for u in (_as_uuid(d) for d in wanted) if u is not None}
            found = {
                str(d)
                for d in self.session.scalars(
                    select(Device.id).where(Device.organization_id == organization_id, Device.id.in_(ids))
                )
            }
            for missing in sorted(wanted - found):
                problems.append(Problem("scope.device_ids", f"device {missing} is not in this organization"))
        elif kind == "group":
            group_id = _as_uuid(scope["group_id"])
            group = self.session.get(DeviceGroup, group_id) if group_id else None
            if group is None or group.organization_id != organization_id:
                problems.append(Problem("scope.group_id", "device group is not in this organization"))
        elif kind == "device_type":
            type_id = _as_uuid(scope["device_type_id"])
            device_type = self.session.get(DeviceType, type_id) if type_id else None
            if device_type is None or device_type.organization_id != organization_id:
                problems.append(Problem("scope.device_type_id", "device type is not in this organization"))
        if scope.get("application_id"):
            app_id = _as_uuid(scope["application_id"])
            application = self.session.get(Application, app_id) if app_id else None
            if application is None or application.organization_id != organization_id:
                problems.append(Problem("scope.application_id", "application is not in this organization"))
        for index, action in enumerate(definition.get("actions") or []):
            if action.get("type") == "command" and action.get("command") not in COMMAND_PERMISSIONS:
                problems.append(
                    Problem(f"actions[{index}].command", f"must be one of: {', '.join(sorted(COMMAND_PERMISSIONS))}")
                )
            integration_id = action.get("integration_id")
            if integration_id:
                ref = _as_uuid(integration_id)
                row = self.session.get(NotificationIntegration, ref) if ref else None
                if row is None or row.organization_id != organization_id:
                    problems.append(
                        Problem(f"actions[{index}].integration_id", "integration is not in this organization")
                    )
        return problems

    def _require_valid(self, organization_id: uuid.UUID, definition: dict[str, Any]) -> None:
        problems = self._validate(organization_id, definition)
        if problems:
            raise ValidationAppError("invalid_rule", str(RuleDefinitionError(problems)))

    def _require_action_rights(self, membership, definition: dict[str, Any]) -> None:
        for action in definition.get("actions") or []:
            if action.get("type") != "command":
                continue
            permission = COMMAND_PERMISSIONS[action["command"]]
            if not self.authz.has_permission(membership, permission):
                raise ForbiddenError(
                    "insufficient_permission",
                    f"A rule that sends the {action.get('command')!r} command needs the {permission} permission.",
                )

    def _require_rule_scope(self, membership, definition: dict[str, Any]) -> None:
        """A member limited to device groups may only manage rules that stay inside them."""
        if not self._covers(membership, definition):
            raise ForbiddenError(
                "rule_outside_scope", "The rule covers devices outside the device groups you have access to."
            )

    def _covers(self, membership, definition: dict[str, Any]) -> bool:
        """Whether every device of the rule is in the member's device groups."""
        scope = self.authz.scope_for(membership)
        if scope.mode == "organization":
            return True
        target = definition.get("scope") or {}
        allowed = False
        if target.get("type") == "group":
            allowed = _as_uuid(target.get("group_id")) in scope.device_group_ids
        elif target.get("type") == "device":
            ids = {_as_uuid(d) for d in target.get("device_ids") or []}
            found = self.session.scalars(
                select(Device.id).where(
                    Device.organization_id == membership.organization_id,
                    Device.id.in_(ids - {None}),
                    Device.device_group_id.in_(scope.device_group_ids),
                )
            )
            allowed = bool(ids) and set(found) == ids
        return allowed

    # ---- rules ----------------------------------------------------------

    def validate(self, *, actor: User, organization_id: uuid.UUID, definition: Any) -> ValidationResult:
        self._authorize(actor, organization_id, "rule.read")
        if not isinstance(definition, dict):
            return ValidationResult(valid=False, problems=[ProblemResponse(path="", message="must be an object")])
        definition = normalize_definition(definition)
        problems = self._validate(organization_id, definition)
        return ValidationResult(
            valid=not problems,
            problems=[ProblemResponse(path=p.path, message=p.message) for p in problems],
            warnings=[
                ProblemResponse(path=w.path, message=w.message)
                for w in stream_warnings(definition, app_events=self.settings.rules_app_events)
            ],
            condition_hash=None if problems else condition_hash(definition),
        )

    def preview_devices(self, *, actor: User, organization_id: uuid.UUID, definition: Any) -> DevicePreview:
        membership = self._authorize(actor, organization_id, "rule.read")
        scope = normalize_definition(definition).get("scope") if isinstance(definition, dict) else None
        problems = scope_problems(scope)
        if problems:
            raise ValidationAppError("invalid_scope", str(RuleDefinitionError(problems)))
        devices = self.session.scalars(
            self._enabled_devices(membership, organization_id, Device).order_by(Device.name, Device.id)
        )
        matched = [d for d in devices if scope_matches(scope, organization_id, d)]
        return DevicePreview(
            total=len(matched),
            devices=[
                MatchingDevice(id=d.id, name=d.name, device_group_id=d.device_group_id, device_type_id=d.device_type_id)
                for d in matched[:PREVIEW_LIMIT]
            ],
        )

    def list_rules(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        enabled: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Rule]:
        self._authorize(actor, organization_id, "rule.read")
        statement = select(Rule).where(Rule.organization_id == organization_id, Rule.deleted_at.is_(None))
        if enabled is not None:
            statement = statement.where(Rule.enabled.is_(enabled))
        return list(self.session.scalars(statement.order_by(Rule.name, Rule.id).limit(limit).offset(offset)))

    def get_rule(self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID) -> Rule:
        self._authorize(actor, organization_id, "rule.read")
        return self._rule(organization_id, rule_id)

    def definition_of(self, rule: Rule, version: int | None = None) -> dict[str, Any]:
        row = self.session.scalar(
            select(RuleVersion).where(
                RuleVersion.rule_id == rule.id, RuleVersion.version == (version or rule.current_version)
            )
        )
        return row.definition if row is not None else {}

    def list_versions(self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID) -> list[RuleVersion]:
        self._authorize(actor, organization_id, "rule.read")
        rule = self._rule(organization_id, rule_id)
        return list(
            self.session.scalars(
                select(RuleVersion).where(RuleVersion.rule_id == rule.id).order_by(RuleVersion.version.desc())
            )
        )

    def check_new_rule(self, *, actor: User, organization_id: uuid.UUID, definition: dict[str, Any]) -> dict[str, Any]:
        """Raises what ``create_rule`` would raise, without saving. Returns the normalized definition."""
        membership = self._authorize(actor, organization_id, "rule.create")
        definition = normalize_definition(definition)
        self._require_valid(organization_id, definition)
        self._require_action_rights(membership, definition)
        self._require_rule_scope(membership, definition)
        return definition

    def check_rule_change(
        self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID, definition: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Raises what ``update_rule`` (or, without a definition, ``set_enabled``) would raise, without saving."""
        membership = self._authorize(actor, organization_id, "rule.update")
        rule = self._rule(organization_id, rule_id)
        if definition is None:
            definition = self.definition_of(rule)
        else:
            definition = normalize_definition(definition)
            self._require_valid(organization_id, definition)
            self._require_action_rights(membership, definition)
            self._require_rule_scope(membership, definition)
        self._require_rule_scope(membership, self.definition_of(rule))
        return definition

    def create_rule(self, *, actor: User, organization_id: uuid.UUID, definition: dict[str, Any]) -> Rule:
        definition = self.check_new_rule(actor=actor, organization_id=organization_id, definition=definition)
        rule = Rule(
            organization_id=organization_id,
            name=definition["name"],
            enabled=definition.get("enabled", True),
            current_version=1,
            scope_type=definition["scope"]["type"],
            severity=severity_of(definition),
            created_by_user_id=actor.id,
        )
        self.session.add(rule)
        self.session.flush()
        self.session.add(RuleVersion(rule_id=rule.id, version=1, definition=definition, created_by_user_id=actor.id))
        self.audit.record(
            action="rule.create",
            resource_type="rule",
            actor=actor,
            organization_id=organization_id,
            resource_id=rule.id,
            metadata={"name": rule.name, "version": 1, "condition_hash": condition_hash(definition)},
        )
        self.session.commit()
        return rule

    def update_rule(
        self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID, definition: dict[str, Any]
    ) -> Rule:
        definition = self.check_rule_change(
            actor=actor, organization_id=organization_id, rule_id=rule_id, definition=definition
        )
        rule = self._rule(organization_id, rule_id)
        previous = self.definition_of(rule)
        version = rule.current_version + 1
        self.session.add(
            RuleVersion(rule_id=rule.id, version=version, definition=definition, created_by_user_id=actor.id)
        )
        rule.current_version = version
        rule.name = definition["name"]
        rule.enabled = definition.get("enabled", True)
        rule.scope_type = definition["scope"]["type"]
        rule.severity = severity_of(definition)
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("rule_version_conflict", "The rule was changed meanwhile; reload and retry.") from exc
        self.audit.record(
            action="rule.update",
            resource_type="rule",
            actor=actor,
            organization_id=organization_id,
            resource_id=rule.id,
            metadata={
                "version": version,
                "state_reset": condition_hash(previous) != condition_hash(definition),
            },
        )
        self.session.commit()
        return rule

    def set_enabled(self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID, enabled: bool) -> Rule:
        membership = self._authorize(actor, organization_id, "rule.update")
        rule = self._rule(organization_id, rule_id)
        self._require_rule_scope(membership, self.definition_of(rule))
        if rule.enabled != enabled:
            rule.enabled = enabled
            self.audit.record(
                action="rule.enable" if enabled else "rule.disable",
                resource_type="rule",
                actor=actor,
                organization_id=organization_id,
                resource_id=rule.id,
            )
            self.session.commit()
        return rule

    def delete_rule(self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID) -> None:
        """Soft delete: the rule leaves the snapshot (its alerts resolve as rule_removed); history stays."""
        membership = self._authorize(actor, organization_id, "rule.delete")
        rule = self._rule(organization_id, rule_id)
        self._require_rule_scope(membership, self.definition_of(rule))
        rule.deleted_at = datetime.now(UTC)
        rule.enabled = False
        self.audit.record(
            action="rule.delete",
            resource_type="rule",
            actor=actor,
            organization_id=organization_id,
            resource_id=rule.id,
            metadata={"name": rule.name},
        )
        self.session.commit()

    # ---- alerts ---------------------------------------------------------

    def list_alerts(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        status: str | None = None,
        active: bool | None = None,
        rule_id: uuid.UUID | None = None,
        device_id: uuid.UUID | None = None,
        severity: str | None = None,
        search: str = "",
        metric: str = "",
        before: datetime | None = None,
        before_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[tuple[Alert, str]]:
        membership = self._authorize(actor, organization_id, "alert.read")
        statement = self._visible(
            membership,
            select(Alert, func.coalesce(Device.name, Alert.subject, ""))
            .outerjoin(Device, Device.id == Alert.device_id)
            .where(Alert.organization_id == organization_id),
            combined=True,
        )
        if search.strip():
            statement = statement.where(
                or_(
                    func.coalesce(Device.name, Alert.subject, "").icontains(search.strip(), autoescape=True),
                    Alert.rule_name.icontains(search.strip(), autoescape=True),
                )
            )
        if metric:
            # Values are keyed by field, or by function(field) for aggregates.
            functions = [f"{fn}({metric})" for fn in FUNCTIONS]
            statement = statement.where(Alert.trigger_values.has_any(array([metric, *functions])))
        if status:
            statement = statement.where(Alert.status == status)
        if active is not None:
            statement = statement.where(
                Alert.status.in_(ACTIVE_ALERT_STATUSES) if active else Alert.status == ALERT_RESOLVED
            )
        if rule_id:
            statement = statement.where(Alert.rule_id == rule_id)
        if device_id:
            statement = statement.where(Alert.device_id == device_id)
        if severity:
            statement = statement.where(Alert.severity == severity)
        if before is not None:
            if before_id is not None:
                statement = statement.where(
                    or_(Alert.fired_at < before, and_(Alert.fired_at == before, Alert.id < before_id))
                )
            else:
                statement = statement.where(Alert.fired_at < before)
        rows = self.session.execute(statement.order_by(Alert.fired_at.desc(), Alert.id.desc()).limit(limit)).all()
        self._with_current_silence(organization_id, [alert for alert, _ in rows])
        return [(alert, name) for alert, name in rows]

    def alert_summary(self, *, actor: User, organization_id: uuid.UUID) -> AlertSummary:
        membership = self._authorize(actor, organization_id, "alert.read")
        rows = self.session.execute(
            self._visible(
                membership,
                select(Alert.rule_id, Alert.device_id, Alert.severity, Alert.status).outerjoin(
                    Device, Device.id == Alert.device_id
                ),
                combined=True,
            ).where(Alert.organization_id == organization_id, Alert.status.in_(ACTIVE_ALERT_STATUSES))
        ).all()
        return AlertSummary(
            firing=sum(r.status == ALERT_FIRING for r in rows),
            acknowledged=sum(r.status == ALERT_ACKNOWLEDGED for r in rows),
            devices=len({r.device_id for r in rows if r.device_id}),
            by_severity=dict(Counter(r.severity for r in rows)),
            by_rule=dict(Counter(r.rule_id for r in rows)),
        )

    def _visible(self, membership, statement, *, combined: bool = False):
        """Limit a statement that joins devices to the member's device groups. ``combined``:
        it joins alerts too, and one without a device shows to those who may see all its devices."""
        scope = self.authz.scope_for(membership)
        if scope.mode == "device_groups":
            visible = Device.device_group_id.in_(scope.device_group_ids)
            if combined:
                combined_visible = self._sees_combined(membership.organization_id, scope.device_group_ids)
                visible = or_(visible, and_(Alert.device_id.is_(None), combined_visible))
            statement = statement.where(visible)
        return statement

    @staticmethod
    def _sees_combined(organization_id: uuid.UUID, group_ids: tuple[uuid.UUID, ...]):
        """Whether an alert without a device is on one of these groups, or on chosen devices
        that all are in them now: devices move between groups while an alert is open."""
        target = RuleVersion.definition["scope"]
        # Once for all alerts, not for each.
        chosen = (
            select(RuleVersion.rule_id, RuleVersion.version)
            .join(Rule, Rule.id == RuleVersion.rule_id)
            .where(
                Rule.organization_id == organization_id,
                target["type"].astext == "device",
                target["combine"].astext.is_not(None),
            )
        )
        id_ = func.jsonb_array_elements_text(target["device_ids"]).table_valued("value", name="chosen")
        inside = (
            chosen.join(id_, true())
            .outerjoin(Device, Device.id == cast(id_.c.value, UUID(as_uuid=True)))  # a deleted one is in no group
            .group_by(RuleVersion.rule_id, RuleVersion.version)
            .having(func.bool_and(func.coalesce(Device.device_group_id.in_(group_ids), false())))
        )
        version = tuple_(Alert.rule_id, Alert.rule_version)
        return or_(version.in_(inside), and_(Alert.device_group_id.in_(group_ids), version.not_in(chosen)))

    def _alert_subject(self, membership, alert: Alert) -> str | None:
        """What the alert is on, None when the member may not see it."""
        return self.session.scalar(
            self._visible(
                membership,
                select(func.coalesce(Device.name, Alert.subject, ""))
                .select_from(Alert)
                .outerjoin(Device, Device.id == Alert.device_id)
                .where(Alert.id == alert.id),
                combined=True,
            )
        )

    def _combined_subject(
        self, organization_id: uuid.UUID, definition: dict[str, Any]
    ) -> tuple[str, uuid.UUID | None] | None:
        """Name and group of the devices a rule watches as one; None when it does not."""
        scope = definition.get("scope") or {}
        combine = scope.get("combine")
        if not combine:
            return None
        name, group_id = "All devices", None
        if scope.get("type") == "group":
            group = self.session.get(DeviceGroup, _as_uuid(scope.get("group_id")))
            name = "Device group"
            if group is not None and group.organization_id == organization_id:
                name, group_id = group.name, group.id
        elif scope.get("type") == "device_type":
            device_type = self.session.get(DeviceType, _as_uuid(scope.get("device_type_id")))
            name = device_type.name if device_type and device_type.organization_id == organization_id else "Device type"
        elif scope.get("type") == "device":
            ids = {_as_uuid(d) for d in scope.get("device_ids") or []}
            name = f"{len(ids)} device{'' if len(ids) == 1 else 's'}"
            groups = set(
                self.session.scalars(
                    select(Device.device_group_id).where(Device.organization_id == organization_id, Device.id.in_(ids))
                )
            )
            # Devices of one group: whoever sees that group sees the alert.
            group_id = groups.pop() if len(groups) == 1 else None
        return f"{name} ({combine})", group_id

    def _version_definition(self, rule_id: uuid.UUID, version: int) -> dict[str, Any]:
        return (
            self.session.scalar(
                select(RuleVersion.definition).where(RuleVersion.rule_id == rule_id, RuleVersion.version == version)
            )
            or {}
        )

    def _alert(self, organization_id: uuid.UUID, alert_id: uuid.UUID, *, lock: bool = False) -> Alert:
        row = self.session.get(Alert, alert_id, with_for_update=lock, populate_existing=lock)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("alert_not_found", "Alert was not found.")
        return row

    def get_alert(
        self, *, actor: User, organization_id: uuid.UUID, alert_id: uuid.UUID
    ) -> tuple[Alert, str, list[AlertEvent]]:
        membership = self._authorize(actor, organization_id, "alert.read")
        alert = self._alert(organization_id, alert_id)
        name = self._alert_subject(membership, alert)
        if name is None:
            raise NotFoundError("alert_not_found", "Alert was not found.")
        self._with_current_silence(organization_id, [alert])
        events = list(
            self.session.scalars(
                select(AlertEvent).where(AlertEvent.alert_id == alert.id).order_by(AlertEvent.at, AlertEvent.id)
            )
        )
        return alert, name, events

    def acknowledge(self, *, actor: User, organization_id: uuid.UUID, alert_id: uuid.UUID) -> Alert:
        membership = self._authorize(actor, organization_id, "alert.acknowledge")
        # Locked, so a resolve that arrives meanwhile is not overwritten.
        alert = self._alert(organization_id, alert_id, lock=True)
        if self._alert_subject(membership, alert) is None:
            raise NotFoundError("alert_not_found", "Alert was not found.")
        self._with_current_silence(organization_id, [alert])
        if alert.status == ALERT_ACKNOWLEDGED:
            return alert
        if alert.status == ALERT_RESOLVED:
            raise ConflictError("alert_resolved", "The alert is already resolved.")
        now = datetime.now(UTC)
        alert.status = ALERT_ACKNOWLEDGED
        alert.acknowledged_at = now
        alert.acknowledged_by_user_id = actor.id
        self.session.add(
            AlertEvent(alert_id=alert.id, transition="acknowledged", actor_type="user", actor_id=str(actor.id), at=now)
        )
        self.audit.record(
            action="alert.acknowledge",
            resource_type="alert",
            actor=actor,
            organization_id=organization_id,
            resource_id=alert.id,
            metadata={
                "rule_id": str(alert.rule_id),
                "device_id": str(alert.device_id) if alert.device_id else None,
            },
        )
        self.session.commit()
        return alert

    # ---- silences -------------------------------------------------------

    def _active_silences(
        self,
        organization_id: uuid.UUID,
        at: datetime,
        until: datetime | None = None,
        *,
        of: tuple[uuid.UUID, int | None] | None = None,
    ) -> list[AlertSilence]:
        """The silences in force at that time, or at some time until the later one. For a message,
        "of" is the rule and version it comes from, which can be older than the rule is now."""
        rows = self.session.scalars(
            select(AlertSilence).where(
                AlertSilence.organization_id == organization_id,
                AlertSilence.starts_at <= (until or at),
                AlertSilence.ends_at > at,
            )
        )
        return [s for s in rows if self._still_covered(s, of[1] if of and of[0] == s.rule_id else None)]

    def _still_covered(self, silence: AlertSilence, version: int | None) -> bool:
        """A member limited to device groups may silence a rule on nothing but those. When the
        rule gets other devices, their messages are not that member's to hold."""
        if silence.device_group_ids is None or silence.rule_id is None or silence.device_id is not None:
            return True
        rule = self.session.get(Rule, silence.rule_id)
        if rule is None:
            return False
        definitions = [self.definition_of(rule)]
        if version not in (None, rule.current_version):
            definitions.append(self._version_definition(rule.id, version))
        return all(self._within(silence, d.get("scope") or {}) for d in definitions)

    def _within(self, silence: AlertSilence, target: dict[str, Any]) -> bool:
        if target.get("type") == "group":
            return str(target.get("group_id")).lower() in silence.device_group_ids
        if target.get("type") != "device":
            return False
        groups = self.session.scalars(
            select(Device.device_group_id).where(
                Device.organization_id == silence.organization_id,
                Device.id.in_({_as_uuid(d) for d in target.get("device_ids") or []} - {None}),
            )
        )
        return all(str(g) in silence.device_group_ids for g in groups)

    @staticmethod
    def _silenced(silences: list[AlertSilence], rule_id: uuid.UUID, device_id: uuid.UUID | None) -> bool:
        return any(
            (s.rule_id is None or s.rule_id == rule_id) and (s.device_id is None or s.device_id == device_id)
            for s in silences
        )

    def _with_current_silence(self, organization_id: uuid.UUID, alerts: list[Alert]) -> list[Alert]:
        """Set the silenced flag of active alerts from the silences in force now, because a
        silence starts and ends without any write. A resolved alert keeps what it had."""
        active = [a for a in alerts if a.status in ACTIVE_ALERT_STATUSES]
        if active:
            silences = self._active_silences(organization_id, datetime.now(UTC))
            for alert in active:
                alert.silenced = self._silenced(silences, alert.rule_id, alert.device_id)
        return alerts

    def _refresh_silenced(self, organization_id: uuid.UUID) -> None:
        silences = self._active_silences(organization_id, datetime.now(UTC))
        for alert in self.session.scalars(
            select(Alert).where(Alert.organization_id == organization_id, Alert.status.in_(ACTIVE_ALERT_STATUSES))
        ):
            alert.silenced = self._silenced(silences, alert.rule_id, alert.device_id)

    def list_silences(
        self, *, actor: User, organization_id: uuid.UUID, include_expired: bool = False
    ) -> list[AlertSilence]:
        self._authorize(actor, organization_id, "alert.read")
        statement = select(AlertSilence).where(AlertSilence.organization_id == organization_id)
        if not include_expired:
            statement = statement.where(AlertSilence.ends_at > datetime.now(UTC))
        return list(self.session.scalars(statement.order_by(AlertSilence.ends_at.desc()).limit(200)))

    def _require_silence_scope(self, membership, device_id: uuid.UUID | None, rule_id: uuid.UUID | None) -> None:
        """A member limited to device groups may only silence a device of theirs, or a rule on
        nothing but those: any other silence without a device holds the messages of every group."""
        if self.authz.scope_for(membership).mode == "organization":
            return
        rule = self.session.get(Rule, rule_id) if rule_id and not device_id else None
        if rule is not None and self._covers(membership, self.definition_of(rule)):
            return
        device = self.session.get(Device, device_id) if device_id else None
        if device is None or not self.authz.allows_device_group(membership, device.device_group_id):
            raise ForbiddenError("silence_outside_scope", "Choose a device of the device groups you have access to.")

    def create_silence(self, *, actor: User, organization_id: uuid.UUID, payload: SilenceCreate) -> AlertSilence:
        membership = self._authorize(actor, organization_id, "alert.silence")
        self._require_silence_scope(membership, payload.device_id, payload.rule_id)
        scope = self.authz.scope_for(membership)
        if payload.rule_id is not None:
            self._rule(organization_id, payload.rule_id)
        if payload.device_id is not None:
            device = self.session.get(Device, payload.device_id)
            if device is None or device.organization_id != organization_id:
                raise NotFoundError("device_not_found", "Device was not found.")
        now = datetime.now(UTC)
        starts_at = payload.starts_at or now
        if payload.ends_at <= max(starts_at, now):
            raise ValidationAppError("invalid_silence", "ends_at must be in the future and after starts_at.")
        row = AlertSilence(
            organization_id=organization_id,
            rule_id=payload.rule_id,
            device_id=payload.device_id,
            device_group_ids=[str(g) for g in scope.device_group_ids] if scope.mode == "device_groups" else None,
            comment=payload.comment,
            starts_at=starts_at,
            ends_at=payload.ends_at,
            created_by_user_id=actor.id,
        )
        self.session.add(row)
        self.session.flush()
        self._refresh_silenced(organization_id)
        self.audit.record(
            action="alert.silence",
            resource_type="alert_silence",
            actor=actor,
            organization_id=organization_id,
            resource_id=row.id,
            metadata={
                "rule_id": str(payload.rule_id) if payload.rule_id else None,
                "device_id": str(payload.device_id) if payload.device_id else None,
                "ends_at": payload.ends_at.isoformat(),
            },
        )
        self.session.commit()
        return row

    def delete_silence(self, *, actor: User, organization_id: uuid.UUID, silence_id: uuid.UUID) -> None:
        membership = self._authorize(actor, organization_id, "alert.silence")
        row = self.session.get(AlertSilence, silence_id)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("silence_not_found", "Silence was not found.")
        self._require_silence_scope(membership, row.device_id, row.rule_id)
        self.session.delete(row)
        self.session.flush()
        self._refresh_silenced(organization_id)
        self.audit.record(
            action="alert.unsilence",
            resource_type="alert_silence",
            actor=actor,
            organization_id=organization_id,
            resource_id=silence_id,
        )
        self.session.commit()

    # ---- notification integrations -------------------------------------

    def list_integrations(self, *, actor: User, organization_id: uuid.UUID) -> list[IntegrationResponse]:
        membership = self._authorize(actor, organization_id, "rule.read")
        manager = self.authz.has_permission(membership, "integration.manage")
        rows = self.session.scalars(
            select(NotificationIntegration)
            .where(NotificationIntegration.organization_id == organization_id)
            .order_by(NotificationIntegration.name)
        )
        return [_integration_view(row, self._url(row) if manager else _redacted_url(row.url)) for row in rows]

    def _seal(self, row: NotificationIntegration, secret: str | None) -> None:
        row.secret_sealed = seal(self.settings, secret, context=f"integration:{row.id}") if secret else None

    def _seal_url(self, row: NotificationIntegration, url: str) -> None:
        row.url = _redacted_url(url)
        row.url_sealed = seal(self.settings, url, context=f"integration-url:{row.id}") if url else None

    def _url(self, row: NotificationIntegration) -> str:
        if row.url_sealed is None:
            return row.url  # no URL, or a row older than sealing
        try:
            return unseal(self.settings, row.url_sealed, context=f"integration-url:{row.id}")
        except SecretBoxError as exc:
            raise ConflictError("integration_secret_unreadable", "The integration URL cannot be read.") from exc

    def _unseal(self, row: NotificationIntegration) -> str | None:
        if row.secret_sealed is None:
            return None
        try:
            return unseal(self.settings, row.secret_sealed, context=f"integration:{row.id}")
        except SecretBoxError as exc:
            raise ConflictError("integration_secret_unreadable", "The integration secret cannot be read.") from exc

    def channel_capabilities(self, *, actor: User, organization_id: uuid.UUID) -> ChannelCapabilities:
        self._authorize(actor, organization_id, "rule.read")
        try:
            channels = self.engine.engine().get("channels") or {}
        except AppError:
            return ChannelCapabilities(engine=False, email=False)
        return ChannelCapabilities(engine=True, email=bool(channels.get("email")))

    def test_integration(
        self, *, actor: User, organization_id: uuid.UUID, integration_id: uuid.UUID
    ) -> DeliveryTestResult:
        """Send a sample alert through an integration now, even when it is switched off."""
        self._authorize(actor, organization_id, "integration.manage")
        row = self._integration(organization_id, integration_id)
        result = self.engine.test_delivery(
            {
                "organization_id": str(organization_id),
                "integration_id": str(row.id),
            }
        )
        self.audit.record(
            action="integration.test",
            resource_type="notification_integration",
            actor=actor,
            organization_id=organization_id,
            resource_id=row.id,
            outcome="success" if result.get("delivered") else "failure",
        )
        self.session.commit()
        return DeliveryTestResult(delivered=bool(result.get("delivered")), error=result.get("error"))

    # ---- metrics and live device state ----------------------------------

    def _enabled_devices(self, membership, organization_id: uuid.UUID, *columns):
        return self._visible(
            membership, select(*columns).where(Device.organization_id == organization_id, Device.is_enabled.is_(True))
        )

    def _authorize_devices(self, actor: User, organization_id: uuid.UUID):
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require_role_permission(membership, "device.read")
        return membership

    def list_metrics(self, *, actor: User, organization_id: uuid.UUID, search: str = "") -> list[MetricResponse]:
        """Every known metric plus whatever the organization's devices report."""
        membership = self._authorize_devices(actor, organization_id)
        # CASE, not WHERE: PostgreSQL may otherwise expand or cast before it filters.
        snapshot = case((func.jsonb_typeof(Device.mqtt_metrics) == "object", Device.mqtt_metrics))
        entry = func.jsonb_each(snapshot).table_valued("key", "value")
        number = case(
            (func.jsonb_typeof(cast(entry.c.value, JSONB)) == "number", cast(cast(entry.c.value, Text), Float))
        )
        rows = self.session.execute(
            self._enabled_devices(
                membership, organization_id, entry.c.key, func.count(number), func.min(number), func.max(number)
            )
            .select_from(Device)
            .join(entry, true())
            .group_by(entry.c.key)
        ).all()
        seen = {key: (count, low, high) for key, count, low, high in rows if count and METRIC_NAME.match(key)}
        known = [m.field for m in KNOWN_METRICS]
        others = sorted(set(seen) - set(known))
        words = search.lower().split()
        out = []
        for field in [*known, *others]:
            spec = spec_for(field)
            text = f"{field} {spec.label} {spec.group} {spec.description}".lower()
            if not all(word in text for word in words):
                continue
            count, low, high = seen.get(field, (0, None, None))
            out.append(
                MetricResponse(
                    field=field,
                    label=spec.label,
                    unit=spec.unit,
                    group=spec.group,
                    description=spec.description,
                    suggested_operator=spec.operator,
                    suggested_value=spec.threshold,
                    devices=count,
                    min=low,
                    max=high,
                )
            )
        return out[:1000]

    def live_devices(self, *, actor: User, organization_id: uuid.UUID, query: LiveQuery) -> LiveResult:
        membership = self._authorize_devices(actor, organization_id)
        online_after = offline_cutoff(offline_threshold_seconds=self.settings.device_offline_threshold_seconds)
        fresh = Device.mqtt_metrics_at >= datetime.now(UTC) - timedelta(minutes=query.fresh_minutes)
        active = (
            select(Alert.id)
            .where(
                Alert.organization_id == organization_id,
                Alert.device_id == Device.id,
                Alert.status.in_(ACTIVE_ALERT_STATUSES),
                self.authz.has_permission(membership, "alert.read"),
            )
            .exists()
        )
        where = []
        if query.search.strip():
            where.append(Device.name.icontains(query.search.strip(), autoescape=True))
        if query.state != "any":
            online = func.coalesce(Device.last_seen_at >= online_after, False)
            where.append(online if query.state == "online" else not_(online))
        if query.alerts != "any":
            where.append(active if query.alerts == "active" else not_(active))
        if query.group_id:
            where.append(Device.device_group_id == query.group_id)
        if query.device_type_id:
            where.append(Device.device_type_id == query.device_type_id)
        if query.conditions:
            tests = [reading_matches(c.field, c.operator, c.value, c.max) for c in query.conditions]
            where.append(and_(fresh, and_(*tests) if query.match == "all" else or_(*tests)))
        total = self.session.scalar(self._enabled_devices(membership, organization_id, func.count(Device.id)))
        matching = self.session.scalar(
            self._enabled_devices(membership, organization_id, func.count(Device.id)).where(*where)
        )
        rows = self.session.execute(
            self._enabled_devices(
                membership,
                organization_id,
                Device.id,
                Device.name,
                Device.device_group_id,
                Device.device_type_id,
                func.coalesce(Device.last_seen_at >= online_after, False).label("online"),
                func.coalesce(fresh, False).label("fresh"),
                Device.mqtt_metrics,
                Device.mqtt_metrics_at,
            )
            .where(*where)
            # Devices with alerts first, then by name.
            .order_by(case((active, 0), else_=1), func.lower(Device.name), Device.id)
            .limit(query.limit)
            .offset(query.offset)
        ).all()
        alerts: dict[uuid.UUID, list[LiveAlert]] = {}
        if rows and self.authz.has_permission(membership, "alert.read"):
            for alert in self.session.scalars(
                select(Alert)
                .where(
                    Alert.organization_id == organization_id,
                    Alert.device_id.in_([row.id for row in rows]),
                    Alert.status.in_(ACTIVE_ALERT_STATUSES),
                )
                .order_by(Alert.fired_at.desc())
            ):
                alerts.setdefault(alert.device_id, []).append(
                    LiveAlert(
                        id=alert.id,
                        rule_id=alert.rule_id,
                        rule_name=alert.rule_name,
                        severity=alert.severity,
                        status=alert.status,
                    )
                )
        return LiveResult(
            total=total or 0,
            matching=matching or 0,
            devices=[
                LiveDevice(
                    id=row.id,
                    name=row.name,
                    device_group_id=row.device_group_id,
                    device_type_id=row.device_type_id,
                    online=row.online,
                    metrics_at=row.mqtt_metrics_at,
                    fresh=row.fresh,
                    metrics=numeric_metrics(row.mqtt_metrics),
                    alerts=alerts.get(row.id, []),
                )
                for row in rows
            ],
        )

    def create_integration(
        self, *, actor: User, organization_id: uuid.UUID, payload: IntegrationCreate
    ) -> IntegrationResponse:
        self._authorize(actor, organization_id, "integration.manage")
        row = NotificationIntegration(
            id=uuid.uuid4(),
            organization_id=organization_id,
            kind=payload.kind,
            name=payload.name.strip(),
            url="",
            config=_integration_config(payload.kind, payload.recipients, payload.chat_id),
            enabled=payload.enabled,
            created_by_user_id=actor.id,
        )
        self._seal(row, payload.secret)
        self._seal_url(row, str(payload.url) if payload.url else "")
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("integration_exists", "An integration with this name already exists.") from exc
        self.audit.record(
            action="integration.create",
            resource_type="notification_integration",
            actor=actor,
            organization_id=organization_id,
            resource_id=row.id,
            metadata={"kind": row.kind, "name": row.name},
        )
        self.session.commit()
        return _integration_view(row, self._url(row))

    def _integration(self, organization_id: uuid.UUID, integration_id: uuid.UUID) -> NotificationIntegration:
        row = self.session.get(NotificationIntegration, integration_id)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("integration_not_found", "Integration was not found.")
        return row

    def update_integration(
        self, *, actor: User, organization_id: uuid.UUID, integration_id: uuid.UUID, payload: IntegrationUpdate
    ) -> IntegrationResponse:
        self._authorize(actor, organization_id, "integration.manage")
        row = self._integration(organization_id, integration_id)
        changed = sorted(payload.model_fields_set - {"secret"})
        if payload.name is not None:
            row.name = payload.name.strip()
        sent = payload.model_fields_set
        config = row.config or {}
        url = str(payload.url) if payload.url is not None else self._url(row)
        recipients = payload.recipients if payload.recipients is not None else config.get("recipients")
        chat_id = payload.chat_id if payload.chat_id is not None else config.get("chat_id")
        if "secret" in sent:
            secret = payload.secret or None
        else:
            secret = self._unseal(row) if sent & {"url", "recipients", "chat_id"} else None
        if sent & {"url", "recipients", "chat_id", "secret"}:
            try:
                check_integration(row.kind, url=url, recipients=recipients, chat_id=chat_id, secret=secret)
            except ValueError as exc:
                raise ValidationAppError("invalid_integration", f"{exc}.") from exc
            self._seal_url(row, url)
            row.config = _integration_config(row.kind, recipients, chat_id)
        if payload.enabled is not None:
            row.enabled = payload.enabled
        if "secret" in sent:
            self._seal(row, payload.secret or None)
            changed.append("secret")
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("integration_exists", "An integration with this name already exists.") from exc
        self.audit.record(
            action="integration.update",
            resource_type="notification_integration",
            actor=actor,
            organization_id=organization_id,
            resource_id=row.id,
            metadata={"fields": changed},
        )
        self.session.commit()
        return _integration_view(row, self._url(row))

    def delete_integration(self, *, actor: User, organization_id: uuid.UUID, integration_id: uuid.UUID) -> None:
        self._authorize(actor, organization_id, "integration.manage")
        row = self._integration(organization_id, integration_id)
        key = str(row.id)
        for rule in self.session.scalars(
            select(Rule).where(Rule.organization_id == organization_id, Rule.deleted_at.is_(None))
        ):
            if any(a.get("integration_id") == key for a in self.definition_of(rule).get("actions") or []):
                raise ConflictError("integration_in_use", f"Rule {rule.name!r} still uses this integration.")
        self.session.delete(row)
        self.audit.record(
            action="integration.delete",
            resource_type="notification_integration",
            actor=actor,
            organization_id=organization_id,
            resource_id=key,
        )
        self.session.commit()

    # ---- engine-facing --------------------------------------------------

    def snapshot(self) -> RulesSnapshot:
        """Every enabled rule at its current version, and the device index. Version is a content hash."""
        rows = self.session.execute(
            select(Rule, RuleVersion)
            .join(RuleVersion, and_(RuleVersion.rule_id == Rule.id, RuleVersion.version == Rule.current_version))
            .where(Rule.enabled.is_(True), Rule.deleted_at.is_(None))
            .order_by(Rule.id)
        ).all()
        rules = []
        for rule, version in rows:
            definition = copy.deepcopy(version.definition)
            # The rule row's switch is authoritative; the engine reads the definition's.
            definition["enabled"] = True
            rules.append(
                SnapshotRule(
                    id=rule.id, organization_id=rule.organization_id, version=version.version, definition=definition
                )
            )
        devices = [
            SnapshotDevice(
                id=d.id,
                organization_id=d.organization_id,
                group_id=d.device_group_id,
                device_type_id=d.device_type_id,
                labels={str(k): str(v) for k, v in (d.labels or {}).items()},
            )
            for d in self.session.scalars(select(Device).where(Device.is_enabled.is_(True)).order_by(Device.id))
        ]
        body = json.dumps(
            {
                "rules": [r.model_dump(mode="json") for r in rules],
                "devices": [d.model_dump(mode="json") for d in devices],
            },
            sort_keys=True,
        )
        return RulesSnapshot(version=hashlib.sha256(body.encode()).hexdigest()[:32], rules=rules, devices=devices)

    def apply_transitions(self, items: list[AlertTransition]) -> list[AlertTransitionResult]:
        """Create or resolve alert records from the engine's ``alert`` actions. Replays are no-ops."""
        results = []
        for item in items:
            savepoint = self.session.begin_nested()
            try:
                result = self._apply_one(item)
                savepoint.commit()
            except IntegrityError:
                # A concurrent delivery of the same transition won the race.
                savepoint.rollback()
                result = AlertTransitionResult(idempotency_key=item.idempotency_key, alert_id=None, status="duplicate")
            results.append(result)
        self.session.commit()
        return results

    def _apply_one(self, item: AlertTransition) -> AlertTransitionResult:
        key = item.idempotency_key
        seen = self.session.scalar(select(AlertEvent).where(AlertEvent.idempotency_key == key))
        if seen is not None:
            alert = self.session.get(Alert, seen.alert_id)
            if alert is not None:
                self._with_current_silence(alert.organization_id, [alert])
            return AlertTransitionResult(
                idempotency_key=key, alert_id=seen.alert_id, status="duplicate", silenced=bool(alert and alert.silenced)
            )
        if self._engine_target(item) is None:
            # Never let an engine message attach an alert to another tenant's rule or device.
            return AlertTransitionResult(
                idempotency_key=key, alert_id=None, status="ignored", detail="rule or device not in organization"
            )
        ev = item.event
        base = select(Alert).where(
            Alert.rule_id == item.rule_id, Alert.device_id == item.device_id, Alert.fingerprint == ev.fingerprint
        )
        if ev.transition == "firing":
            return self._fire(item, base)
        if not ev.fingerprint:
            # The episode is over: in per_event mode it may have opened further alerts.
            further = select(Alert).where(
                Alert.rule_id == item.rule_id,
                Alert.device_id == item.device_id,
                Alert.episode == ev.episode,
                Alert.fingerprint != "",
                Alert.status.in_(ACTIVE_ALERT_STATUSES),
            )
            for other in self.session.scalars(further).all():
                self._resolve(
                    other, ev.at, ev.reason or "condition_cleared", key=None, values=ev.values, event_id=ev.event_id
                )
        alert = self.session.scalar(base.where(Alert.episode == ev.episode).order_by(Alert.fired_at.desc()))
        if alert is None:
            return AlertTransitionResult(idempotency_key=key, alert_id=None, status="ignored", detail="no such alert")
        if alert.status == ALERT_RESOLVED:
            return AlertTransitionResult(
                idempotency_key=key, alert_id=alert.id, status="duplicate", silenced=alert.silenced
            )
        self._resolve(alert, ev.at, ev.reason or "condition_cleared", key=key, values=ev.values, event_id=ev.event_id)
        return AlertTransitionResult(idempotency_key=key, alert_id=alert.id, status="applied", silenced=alert.silenced)

    def _fire(self, item: AlertTransition, base) -> AlertTransitionResult:
        ev = item.event
        active = self.session.scalar(base.where(Alert.status.in_(ACTIVE_ALERT_STATUSES)))
        if active is not None:
            if active.episode == ev.episode:
                self._with_current_silence(item.organization_id, [active])
                return AlertTransitionResult(
                    idempotency_key=item.idempotency_key,
                    alert_id=active.id,
                    status="duplicate",
                    silenced=active.silenced,
                )
            # The resolve of an older episode never arrived: close it before opening the new one.
            self._resolve(active, ev.at, "superseded", key=None, values={}, event_id=None)
            self.session.flush()
        silences = self._active_silences(item.organization_id, ev.at, of=(item.rule_id, item.rule_version))
        silenced = self._silenced(silences, item.rule_id, item.device_id)
        subject = None
        if item.device_id is None:
            subject = self._combined_subject(
                item.organization_id, self._version_definition(item.rule_id, item.rule_version)
            )
        alert = Alert(
            organization_id=item.organization_id,
            rule_id=item.rule_id,
            rule_version=item.rule_version,
            rule_name=item.rule_name,
            device_id=item.device_id,
            subject=subject[0] if subject else None,
            device_group_id=subject[1] if subject else None,
            episode=ev.episode,
            fingerprint=ev.fingerprint,
            severity=item.severity,
            status=ALERT_FIRING,
            silenced=silenced,
            fired_at=ev.at,
            trigger_event_id=ev.event_id,
            trigger_values=ev.values,
        )
        self.session.add(alert)
        self.session.flush()
        self.session.add(
            AlertEvent(
                alert_id=alert.id,
                transition="firing",
                actor_type="engine",
                at=ev.at,
                event_id=ev.event_id,
                values=ev.values,
                idempotency_key=item.idempotency_key,
            )
        )
        self.session.flush()
        return AlertTransitionResult(
            idempotency_key=item.idempotency_key, alert_id=alert.id, status="applied", silenced=silenced
        )

    def _resolve(
        self,
        alert: Alert,
        at: datetime,
        reason: str,
        *,
        key: str | None,
        values: dict[str, Any],
        event_id: str | None,
    ) -> None:
        alert.status = ALERT_RESOLVED
        alert.resolved_at = at
        alert.resolve_reason = reason
        self.session.add(
            AlertEvent(
                alert_id=alert.id,
                transition="resolved",
                actor_type="engine",
                at=at,
                reason=reason,
                event_id=event_id,
                values=values,
                idempotency_key=key,
            )
        )
        self.session.flush()

    # ---- rule tests and evaluation status (proxied to the rule processor) ----

    def test_rule(self, *, actor: User, organization_id: uuid.UUID, payload: RuleTestRequest) -> dict[str, Any]:
        self._authorize(actor, organization_id, "rule.read")
        payload = payload.model_copy(update={"definition": normalize_definition(payload.definition)})
        self._require_valid(organization_id, payload.definition)
        return self.engine.simulate(payload.model_dump(mode="json", exclude_none=True))

    def evaluation_status(
        self, *, actor: User, organization_id: uuid.UUID, rule_id: uuid.UUID, after: str = "", limit: int = 100
    ) -> dict[str, Any]:
        membership = self._authorize(actor, organization_id, "rule.read")
        rule = self._rule(organization_id, rule_id)
        result = self.engine.status(str(rule.id), after=after, limit=limit)
        if self.authz.scope_for(membership).mode != "organization":
            # Fill the page with devices the member may see, so a short page still means the end.
            page, shown = result.get("devices") or [], []
            # The row of all its devices as one, unless it still is of an older version's devices.
            covers = self._covers(membership, self.definition_of(rule))
            while page:
                ids = {u for u in (_as_uuid(d.get("device_id")) for d in page) if u}
                visible = set(
                    self.session.scalars(
                        self._visible(
                            membership,
                            select(Device.id).where(Device.organization_id == organization_id, Device.id.in_(ids)),
                        )
                    )
                )
                shown += [
                    d
                    for d in page
                    if _as_uuid(d.get("device_id")) in visible
                    or (not d.get("device_id") and covers and d.get("rule_version") == rule.current_version)
                ]
                if not page[-1].get("device_id") or len(page) < limit or len(shown) >= limit:
                    break
                page = self.engine.status(str(rule.id), after=page[-1]["device_id"], limit=limit).get("devices") or []
            result["devices"] = shown[:limit]
        return {"rule_id": str(rule.id), "current_version": rule.current_version, "enabled": rule.enabled, **result}

    # ---- dispatcher-facing --------------------------------------------------

    def _engine_target(self, item: AlertTransition | EngineAction) -> tuple[Rule, Device | None] | None:
        """The rule and device of an engine message, if both are the organization's. Without a
        device, only an organization's own rule (it watches its devices as one)."""
        rule = self.session.get(Rule, item.rule_id)
        if rule is None or rule.organization_id not in (None, item.organization_id):
            return None
        if item.device_id is None:
            return (rule, None) if rule.organization_id is not None else None
        device = self.session.get(Device, item.device_id)
        if device is None or device.organization_id != item.organization_id:
            return None
        return rule, device

    def _engine_rule_and_device(self, item: EngineAction) -> tuple[Rule, Device | None]:
        target = self._engine_target(item)
        if target is None:
            raise NotFoundError("rule_or_device_not_found", "Rule or device is not in this organization.")
        return target

    def delivery(self, payload: DeliveryRequest) -> DeliveryResponse:
        """Where a webhook goes, only if the integration belongs to the action's organization."""
        row = self.session.get(NotificationIntegration, payload.integration_id)
        if row is None or row.organization_id != payload.organization_id:
            raise NotFoundError("integration_not_found", "Integration was not found.")
        secret = self._unseal(row) or ""
        organization = self.session.get(Organization, payload.organization_id)
        of = (payload.rule_id, payload.rule_version)
        silences = self._active_silences(payload.organization_id, payload.at, of=of)
        return DeliveryResponse(
            organization_id=payload.organization_id,
            url=self._url(row),
            kind=row.kind,
            secret=secret,
            enabled=row.enabled,
            silenced=self._silenced(silences, payload.rule_id, payload.device_id),
            config=row.config or {},
            device_name=self._delivery_subject(payload),
            organization_name=organization.name if organization else "",
            devices=self._delivery_devices(payload),
        )

    def _delivery_subject(self, payload: DeliveryRequest) -> str:
        if payload.device_id is not None:
            device = self.session.get(Device, payload.device_id)
            return device.name if device and device.organization_id == payload.organization_id else ""
        rule = self.session.get(Rule, payload.rule_id)
        if rule is None or rule.organization_id != payload.organization_id:
            return ""
        # A change of the rule ends its alert with the new version, which has other devices.
        recorded = self.session.scalar(
            select(Alert.subject).where(
                Alert.rule_id == rule.id, Alert.device_id.is_(None), Alert.episode == payload.episode
            )
        )
        if recorded:
            return recorded
        definition = self.definition_of(rule)
        if payload.rule_version is not None:
            definition = self._version_definition(rule.id, payload.rule_version)
        subject = self._combined_subject(payload.organization_id, definition)
        return subject[0] if subject else ""

    def test_delivery(self, payload: DeliveryTestRequest) -> DeliveryResponse:
        """Where a test message of an integration goes, even when it is switched off."""
        row = self._integration(payload.organization_id, payload.integration_id)
        organization = self.session.get(Organization, payload.organization_id)
        return DeliveryResponse(
            organization_id=payload.organization_id,
            url=self._url(row),
            kind=row.kind,
            secret=self._unseal(row) or "",
            enabled=True,
            silenced=False,
            config=row.config or {},
            device_name="Example device",
            organization_name=organization.name if organization else "",
        )

    def _delivery_devices(self, payload: DeliveryRequest) -> list[DeliveryDeviceState]:
        if not payload.devices:
            return []
        names = dict(
            self.session.execute(
                select(Device.id, Device.name).where(
                    Device.organization_id == payload.organization_id,
                    Device.id.in_({d.device_id for d in payload.devices if d.device_id}),
                )
            ).all()
        )
        if any(d.device_id is None for d in payload.devices):
            names[None] = self._delivery_subject(payload.model_copy(update={"device_id": None}))
        # Silences active at any of the devices' times, then each checked at its own.
        times = [d.at for d in payload.devices]
        of = (payload.rule_id, payload.rule_version)
        silences = self._active_silences(payload.organization_id, min(times), max(times), of=of)
        return [
            DeliveryDeviceState(
                name=names.get(d.device_id, ""),
                silenced=self._silenced(
                    [s for s in silences if s.starts_at <= d.at < s.ends_at], payload.rule_id, d.device_id
                ),
            )
            for d in payload.devices
        ]

    def run_command(self, item: EngineAction) -> CommandResult:
        """Send a rule's device command as its author, with the console's permission and scope checks."""
        rule, device = self._engine_rule_and_device(item)
        if device is None:
            raise ValidationAppError("command_needs_device", "A command needs one device.")
        command = item.action.get("command")
        if command not in COMMAND_PERMISSIONS:
            raise ValidationAppError("unsupported_command", f"Rules cannot send the {command!r} command.")
        # Whoever wrote this version: an edit must not run with the first author's rights.
        author_id = self.session.scalar(
            select(RuleVersion.created_by_user_id).where(
                RuleVersion.rule_id == rule.id, RuleVersion.version == item.rule_version
            )
        )
        author = self.session.get(User, author_id) if author_id else None
        if author is None or not author.is_active:
            raise ForbiddenError("rule_author_inactive", "The rule's author can no longer send commands.")
        metadata = {
            "rule_id": str(rule.id),
            "rule_version": item.rule_version,
            "device_id": str(device.id),
            "command": command,
            "episode": item.event.episode,
            "idempotency_key": item.idempotency_key,
        }
        actions = DeviceActionService(self.session, self.settings)
        try:
            if command == "reboot":
                actions.reboot(actor=author, organization_id=device.organization_id, device_id=device.id)
            else:
                actions.shutdown(actor=author, organization_id=device.organization_id, device_id=device.id)
        except ConflictError as exc:
            # A restart or shut-down already waits (a redelivery of this very command, or another one).
            self.session.rollback()
            return CommandResult(status="skipped", detail=exc.code)
        except ForbiddenError:
            self.session.rollback()
            self.audit.record(
                action="rule.command",
                resource_type="rule",
                actor_type="rule",
                actor_id=rule.id,
                organization_id=device.organization_id,
                resource_id=rule.id,
                outcome="denied",
                metadata=metadata,
            )
            self.session.commit()
            raise
        self.audit.record(
            action="rule.command",
            resource_type="rule",
            actor_type="rule",
            actor_id=rule.id,
            organization_id=device.organization_id,
            resource_id=rule.id,
            metadata=metadata,
        )
        self.session.commit()
        return CommandResult(status="sent")

    def platform_event(self, item: EngineAction) -> None:
        """Record a rule's platform event in the audit log; replays of one key are recorded once."""
        rule, device = self._engine_rule_and_device(item)
        exists = self.session.scalar(
            select(AuditEvent.id).where(
                AuditEvent.action == "rule.event",
                AuditEvent.resource_id == str(rule.id),
                AuditEvent.metadata_["idempotency_key"].astext == item.idempotency_key,
            )
        )
        if exists is not None:
            return
        self.audit.record(
            action="rule.event",
            resource_type="rule",
            actor_type="rule",
            actor_id=rule.id,
            organization_id=item.organization_id,
            resource_id=rule.id,
            metadata={
                "idempotency_key": item.idempotency_key,
                "rule_version": item.rule_version,
                "rule_name": item.rule_name,
                "device_id": str(device.id) if device else None,
                "severity": item.severity,
                "transition": item.event.transition,
                "episode": item.event.episode,
                "values": item.event.values,
                "params": item.action.get("params") or {},
            },
        )
        self.session.commit()
