"""Data export destinations and exports, and what the export-worker reads and reports."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import case, func, or_, select, update
from sqlalchemy import true as sa_true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.applications.models import Application
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.core.secretbox import SecretBoxError, seal, unseal
from app.exports.models import DataExport, ExportDestination
from app.exports.schemas import (
    ConnectionTestResult,
    DestinationConnection,
    DestinationCreate,
    DestinationUpdate,
    ExportCreate,
    ExportFailure,
    ExportProgress,
    ExportsSnapshot,
    ExportUpdate,
    WorkerDestination,
    WorkerExport,
    WorkerHold,
)
from app.exports.worker_client import ExportWorkerClient
from app.identity.models import User

READ = "export.read"
MANAGE = "export.manage"
# What the worker runs. Paused and draft exports are left alone (and retention no longer waits for them).
RUNNING_STATES = ("active", "failing")
# Set by the snapshot; only saving the destination's key again clears it.
UNREADABLE_KEY_ERROR = "The destination's secret key cannot be read. Enter it again."
_CONNECTION_FIELDS = ("endpoint_url", "region", "bucket", "prefix", "path_style", "access_key_id", "secret_access_key")


def _check_pii(row: DataExport) -> None:
    if row.include_data and any(c.get("hash") for c in row.columns):
        raise ValidationAppError(
            "export_hashed_with_payload",
            "Hashed columns need include_data false: the raw payload would still hold the values.",
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _short(error: str | None, limit: int = 300) -> str | None:
    return None if error is None else error[:limit]


class ExportService:
    def __init__(
        self,
        session: Session,
        *,
        settings: Settings | None = None,
        worker: ExportWorkerClient | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self.worker = worker or ExportWorkerClient(self.settings)
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    # ---- helpers ------------------------------------------------------------

    def _authorize(self, actor: User, organization_id: uuid.UUID, permission: str) -> None:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, permission)

    def _destination(self, organization_id: uuid.UUID, destination_id: uuid.UUID) -> ExportDestination:
        row = self.session.get(ExportDestination, destination_id)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("export_destination_not_found", "Export destination was not found.")
        return row

    def _export(self, organization_id: uuid.UUID, export_id: uuid.UUID, *, lock: bool = False) -> DataExport:
        # lock: row lock until commit, so worker reports and application deletion wait for an edit.
        row = self.session.get(DataExport, export_id, with_for_update=lock, populate_existing=lock)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("export_not_found", "Export was not found.")
        return row

    def _seal(self, row: ExportDestination, secret: str) -> None:
        row.secret_sealed = seal(self.settings, secret, context=f"export-destination:{row.id}")

    def _secret(self, row: ExportDestination) -> str:
        try:
            return unseal(self.settings, row.secret_sealed, context=f"export-destination:{row.id}")
        except SecretBoxError as exc:
            raise AppError(
                "export_destination_secret_unreadable",
                "The stored secret key cannot be read (was SECRETS_ENCRYPTION_KEY changed?). Enter it again.",
                status_code=409,
            ) from exc

    def _connection(self, row: ExportDestination, secret: str | None = None) -> DestinationConnection:
        return DestinationConnection(
            endpoint_url=row.endpoint_url,
            region=row.region,
            bucket=row.bucket,
            prefix=row.prefix,
            path_style=row.path_style,
            access_key_id=row.access_key_id,
            secret_access_key=secret if secret is not None else self._secret(row),
        )

    def _run_test(self, organization_id: uuid.UUID, connection: DestinationConnection) -> ConnectionTestResult:
        result = self.worker.test_destination(
            {"organization_id": str(organization_id), "destination": connection.model_dump()}
        )
        return ConnectionTestResult(ok=bool(result.get("ok")), error=_short(result.get("error")))

    def _check_applications(self, organization_id: uuid.UUID, application_ids: list[uuid.UUID]) -> None:
        if not application_ids:
            return
        known = set(
            self.session.scalars(
                select(Application.id)
                .where(Application.organization_id == organization_id, Application.id.in_(application_ids))
                # Held until commit: a deletion of one of them waits, then sees this edit.
                .with_for_update(read=True)
            )
        )
        missing = [str(a) for a in application_ids if a not in known]
        if missing:
            raise ValidationAppError(
                "unknown_application", f"These applications are not in the organization: {', '.join(missing)}"
            )

    def _record(self, action: str, actor: User, row: ExportDestination | DataExport, **metadata: Any) -> None:
        self.audit.record(
            action=action,
            resource_type="export_destination" if isinstance(row, ExportDestination) else "data_export",
            actor=actor,
            organization_id=row.organization_id,
            resource_id=row.id,
            metadata={"name": row.name, **metadata},
        )

    def capabilities(self, *, actor: User, organization_id: uuid.UUID) -> bool:
        self._authorize(actor, organization_id, READ)
        return self.worker.configured

    # ---- destinations ---------------------------------------------------------

    def list_destinations(self, *, actor: User, organization_id: uuid.UUID) -> list[ExportDestination]:
        self._authorize(actor, organization_id, READ)
        return list(
            self.session.scalars(
                select(ExportDestination)
                .where(ExportDestination.organization_id == organization_id)
                .order_by(ExportDestination.name)
            )
        )

    def get_destination(
        self, *, actor: User, organization_id: uuid.UUID, destination_id: uuid.UUID
    ) -> ExportDestination:
        self._authorize(actor, organization_id, READ)
        return self._destination(organization_id, destination_id)

    def test_connection(
        self, *, actor: User, organization_id: uuid.UUID, payload: DestinationConnection
    ) -> ConnectionTestResult:
        """Test a bucket before saving it. Nothing is stored."""
        self._authorize(actor, organization_id, MANAGE)
        return self._run_test(organization_id, payload)

    def create_destination(
        self, *, actor: User, organization_id: uuid.UUID, payload: DestinationCreate
    ) -> ExportDestination:
        """Save a destination only once the worker could write to it."""
        self._authorize(actor, organization_id, MANAGE)
        result = self._run_test(organization_id, payload)
        if not result.ok:
            raise ValidationAppError("destination_test_failed", f"Could not write to the bucket: {result.error}")
        row = ExportDestination(
            id=uuid.uuid4(),
            organization_id=organization_id,
            name=payload.name.strip(),
            endpoint_url=payload.endpoint_url,
            region=payload.region,
            bucket=payload.bucket,
            prefix=payload.prefix,
            path_style=payload.path_style,
            access_key_id=payload.access_key_id,
            last_tested_at=_now(),
            last_test_ok=True,
            created_by_user_id=actor.id,
        )
        self._seal(row, payload.secret_access_key)
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("export_destination_exists", "A destination with this name already exists.") from exc
        self._record("export_destination.create", actor, row, bucket=row.bucket)
        self.session.commit()
        self.session.refresh(row)
        return row

    def update_destination(
        self, *, actor: User, organization_id: uuid.UUID, destination_id: uuid.UUID, payload: DestinationUpdate
    ) -> ExportDestination:
        """A change to how the bucket is reached is tested before it is saved."""
        self._authorize(actor, organization_id, MANAGE)
        row = self._destination(organization_id, destination_id)
        sent = {name for name in payload.model_fields_set if getattr(payload, name) is not None}
        if sent & set(_CONNECTION_FIELDS):
            current = self._connection(row, payload.secret_access_key).model_dump()
            current.update({name: getattr(payload, name) for name in sent & set(_CONNECTION_FIELDS)})
            connection = DestinationConnection(**current)
            result = self._run_test(organization_id, connection)
            if not result.ok:
                raise ValidationAppError("destination_test_failed", f"Could not write to the bucket: {result.error}")
            for name in ("endpoint_url", "region", "bucket", "prefix", "path_style", "access_key_id"):
                setattr(row, name, getattr(connection, name))
            self._seal(row, connection.secret_access_key)
            row.last_tested_at, row.last_test_ok, row.last_test_error = _now(), True, None
            # The key works again: the worker's next good window brings its exports back to active.
            self.session.execute(
                update(DataExport)
                .where(DataExport.destination_id == row.id, DataExport.last_error == UNREADABLE_KEY_ERROR)
                .values(last_error=None)
                .execution_options(synchronize_session=False)
            )
        if payload.name is not None:
            row.name = payload.name.strip()
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("export_destination_exists", "A destination with this name already exists.") from exc
        # The secret's value is never audited, only that it changed.
        self._record("export_destination.update", actor, row, fields=sorted(sent))
        self.session.commit()
        self.session.refresh(row)
        return row

    def retest_destination(
        self, *, actor: User, organization_id: uuid.UUID, destination_id: uuid.UUID
    ) -> ConnectionTestResult:
        self._authorize(actor, organization_id, MANAGE)
        row = self._destination(organization_id, destination_id)
        result = self._run_test(organization_id, self._connection(row))
        row.last_tested_at, row.last_test_ok, row.last_test_error = _now(), result.ok, result.error
        self.audit.record(
            action="export_destination.test",
            resource_type="export_destination",
            actor=actor,
            organization_id=organization_id,
            resource_id=row.id,
            outcome="success" if result.ok else "failure",
            metadata={"name": row.name},
        )
        self.session.commit()
        return result

    def delete_destination(self, *, actor: User, organization_id: uuid.UUID, destination_id: uuid.UUID) -> None:
        self._authorize(actor, organization_id, MANAGE)
        row = self._destination(organization_id, destination_id)
        used = self.session.scalar(
            select(func.count()).select_from(DataExport).where(DataExport.destination_id == row.id)
        )
        if used:
            raise ConflictError(
                "export_destination_in_use", f"{used} export(s) write to this destination. Delete them first."
            )
        self._record("export_destination.delete", actor, row)
        self.session.delete(row)
        self.session.commit()

    # ---- exports --------------------------------------------------------------

    def list_exports(
        self, *, actor: User, organization_id: uuid.UUID, application_id: uuid.UUID | None = None
    ) -> list[DataExport]:
        """All exports, or those that include one application (every export with no list includes it)."""
        self._authorize(actor, organization_id, READ)
        rows = list(
            self.session.scalars(
                select(DataExport).where(DataExport.organization_id == organization_id).order_by(DataExport.name)
            )
        )
        if application_id is not None:
            rows = [r for r in rows if not r.application_ids or str(application_id) in r.application_ids]
        return rows

    def get_export(self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        self._authorize(actor, organization_id, READ)
        return self._export(organization_id, export_id)

    def _activate(self, row: DataExport) -> None:
        destination = self.session.get(ExportDestination, row.destination_id)
        if destination is None or not destination.last_test_ok:
            raise ConflictError(
                "export_destination_untested",
                "The destination's last connection test failed. Fix it and test it again before activating.",
            )
        if not self.worker.configured:
            raise AppError(
                "export_worker_not_configured",
                "Data export is not set up on this installation (EXPORT_WORKER_URL).",
                status_code=503,
            )
        if row.application_ids:
            live = self.session.scalar(
                select(func.count())
                .select_from(Application)
                .where(
                    Application.organization_id == row.organization_id,
                    Application.id.in_([uuid.UUID(a) for a in row.application_ids]),
                )
            )
            if not live:
                raise ConflictError(
                    "export_applications_deleted",
                    "Every application on this export was deleted. Choose applications before activating.",
                )
        row.state = "active"
        row.last_error = None

    def create_export(self, *, actor: User, organization_id: uuid.UUID, payload: ExportCreate) -> DataExport:
        self._authorize(actor, organization_id, MANAGE)
        self._destination(organization_id, payload.destination_id)
        self._check_applications(organization_id, payload.application_ids)
        now = _now()
        start_at = payload.start_at or now
        if start_at.tzinfo is None:
            raise ValidationAppError(
                "invalid_start_at", "start_at needs a time zone, for example 2026-12-01T00:00:00Z."
            )
        if start_at > now:
            raise ValidationAppError("invalid_start_at", "start_at must not be in the future.")
        row = DataExport(
            id=uuid.uuid4(),
            organization_id=organization_id,
            destination_id=payload.destination_id,
            name=payload.name.strip(),
            application_ids=[str(a) for a in payload.application_ids],
            streams=payload.streams,
            schedule=payload.schedule,
            format=payload.format,
            columns=[c.model_dump() for c in payload.columns],
            # Hashed fields keep the raw payload out unless the request says otherwise (then refused below).
            include_data=payload.include_data
            if "include_data" in payload.model_fields_set
            else not any(c.hash for c in payload.columns),
            hash_salt=secrets.token_hex(16),
            state="draft",
            start_at=start_at,
            created_by_user_id=actor.id,
        )
        _check_pii(row)
        if payload.activate:
            self._activate(row)
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("export_exists", "An export with this name already exists.") from exc
        self._record("export.create", actor, row, state=row.state, schedule=row.schedule, format=row.format)
        self.session.commit()
        self.session.refresh(row)
        return row

    def update_export(
        self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID, payload: ExportUpdate
    ) -> DataExport:
        """Changes apply from the next window; files already written stay as they are."""
        self._authorize(actor, organization_id, MANAGE)
        row = self._export(organization_id, export_id, lock=True)
        before = SimpleNamespace(
            destination_id=row.destination_id,
            application_ids=list(row.application_ids),
            streams=list(row.streams),
            columns=list(row.columns),
            include_data=row.include_data,
        )
        if payload.destination_id is not None and payload.destination_id != row.destination_id:
            destination = self._destination(organization_id, payload.destination_id)
            if row.state in RUNNING_STATES and not destination.last_test_ok:
                raise ConflictError(
                    "export_destination_untested",
                    "That destination's last connection test failed. Fix it and test it again first.",
                )
            row.destination_id = payload.destination_id
        if payload.application_ids is not None:
            # Ids already on the export may belong to applications deleted since; only new ones are checked.
            stored = {uuid.UUID(a) for a in row.application_ids}
            self._check_applications(organization_id, [a for a in payload.application_ids if a not in stored])
            row.application_ids = [str(a) for a in payload.application_ids]
        if payload.streams is not None:
            row.streams = payload.streams
        if payload.columns is not None:
            # From the next window on; readers merge files by column name (union_by_name).
            row.columns = [c.model_dump() for c in payload.columns]
        if payload.include_data is not None:
            row.include_data = payload.include_data
        _check_pii(row)
        if (
            row.destination_id != before.destination_id
            or list(row.application_ids) != before.application_ids
            or list(row.streams) != before.streams
            or list(row.columns) != before.columns
            or row.include_data != before.include_data
        ):
            # A window the worker started with the old settings is ignored when it reports, and is
            # written again with the new ones.
            row.generation = row.generation + 1
        if payload.schedule is not None and payload.schedule != row.schedule:
            if row.files_total > 0:
                # Hourly and daily files use different partition folders (hour=HH): mixing
                # them in one tree breaks readers that infer partitions.
                raise ConflictError(
                    "export_schedule_locked",
                    "The schedule cannot change once files are written. Create a new export instead.",
                )
            if row.exported_until is not None and payload.schedule == "daily":
                # Only empty windows so far: start again at midnight so daily windows stay whole days.
                row.exported_until = row.exported_until.replace(hour=0, minute=0, second=0, microsecond=0)
            row.schedule = payload.schedule
        if payload.format is not None and payload.format != row.format:
            if row.state != "draft":
                # One format per file tree: readers pick files by folder or extension. Once an export
                # has run, a window may be on its way in the old format, so only drafts can change.
                raise ConflictError(
                    "export_format_locked",
                    "The file format can only change before the export is first switched on. "
                    "Create a new export instead.",
                )
            row.format = payload.format
        if payload.name is not None:
            row.name = payload.name.strip()
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("export_exists", "An export with this name already exists.") from exc
        self._record("export.update", actor, row, fields=sorted(payload.model_fields_set))
        self.session.commit()
        self.session.refresh(row)
        return row

    def activate_export(self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        """Switch on a draft, or resume a paused export where it stopped."""
        self._authorize(actor, organization_id, MANAGE)
        row = self._export(organization_id, export_id)
        if row.state in RUNNING_STATES:
            return row
        previous = row.state
        self._activate(row)
        self._record("export.activate", actor, row, previous=previous)
        self.session.commit()
        self.session.refresh(row)
        return row

    def pause_export(self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        self._authorize(actor, organization_id, MANAGE)
        row = self._export(organization_id, export_id)
        if row.state == "draft":
            raise ConflictError("export_not_active", "A draft export is not running; activate it first.")
        if row.state == "paused":
            return row
        row.state = "paused"
        self._record("export.pause", actor, row)
        self.session.commit()
        self.session.refresh(row)
        return row

    def reexport(
        self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID, from_time: datetime
    ) -> DataExport:
        """Moves the watermark back: the worker writes every window from ``from_time`` on again.

        File names are fixed per window, so rewritten windows replace their files. Data older than
        app retention is no longer stored; those windows are written with what is left.
        """
        self._authorize(actor, organization_id, MANAGE)
        # Locked: a second re-export or a worker report waits, then sees this one's watermark.
        row = self._export(organization_id, export_id, lock=True)
        if from_time.tzinfo is None:
            from_time = from_time.replace(tzinfo=UTC)
        from_time = from_time.astimezone(UTC)
        if from_time < row.start_at:
            raise ConflictError("export_before_start", "That is before the export's start time.")
        # Files are named per whole window: start at the window that holds from_time.
        from_time = from_time.replace(minute=0, second=0, microsecond=0)
        if row.schedule == "daily":
            from_time = from_time.replace(hour=0)
        if row.exported_until is None or from_time >= row.exported_until:
            raise ConflictError(
                "export_nothing_to_reexport",
                "Nothing has been exported from that time yet; the export will get there by itself.",
            )
        generation = self.session.execute(
            update(DataExport)
            .where(DataExport.id == row.id)
            .values(exported_until=from_time, generation=DataExport.generation + 1)
            .returning(DataExport.generation)
        ).scalar_one()
        self._record("export.reexport", actor, row, from_time=from_time.isoformat(), generation=generation)
        self.session.commit()
        self.session.refresh(row)
        return row

    def delete_export(self, *, actor: User, organization_id: uuid.UUID, export_id: uuid.UUID) -> None:
        """Stops the export. Files already in the bucket are the customer's and stay there."""
        self._authorize(actor, organization_id, MANAGE)
        row = self._export(organization_id, export_id)
        self._record("export.delete", actor, row)
        self.session.delete(row)
        self.session.commit()

    # ---- export-worker (internal) ---------------------------------------------

    def snapshot(self) -> ExportsSnapshot:
        """Running exports with their destinations' keys. Only for the worker (internal token)."""
        rows = self.session.execute(
            select(DataExport, ExportDestination)
            .join(ExportDestination, ExportDestination.id == DataExport.destination_id)
            .where(DataExport.state.in_(RUNNING_STATES))
            .order_by(DataExport.id)
        ).all()
        exports: list[WorkerExport] = []
        holds: list[WorkerHold] = []
        unreadable: set[uuid.UUID] = set()
        for export, destination in rows:
            try:
                secret = self._secret(destination)
            except AppError:
                # The export cannot run until someone enters the key again: say so where users look.
                unreadable.add(export.id)
                holds.append(WorkerHold(id=export.id, since=export.exported_until or export.start_at))
                destination.last_test_ok = False
                destination.last_test_error = "The stored secret key cannot be read. Enter it again."
                # Conditional, so a pause committed since the SELECT above is kept.
                self.session.execute(
                    update(DataExport)
                    .where(DataExport.id == export.id, DataExport.state.in_(RUNNING_STATES))
                    .values(
                        state="failing",
                        last_error=UNREADABLE_KEY_ERROR,
                        last_error_at=_now(),
                    )
                    .execution_options(synchronize_session=False)
                )
                continue
            exports.append(
                WorkerExport(
                    id=export.id,
                    organization_id=export.organization_id,
                    destination_id=destination.id,
                    application_ids=[uuid.UUID(a) for a in export.application_ids],
                    streams=list(export.streams),
                    schedule=export.schedule,
                    state=export.state,
                    start_at=export.start_at,
                    exported_until=export.exported_until,
                    generation=export.generation,
                    format=export.format,
                    columns=list(export.columns),
                    include_data=export.include_data,
                    hash_salt=export.hash_salt,
                    destination=WorkerDestination(
                        endpoint_url=destination.endpoint_url,
                        region=destination.region,
                        bucket=destination.bucket,
                        prefix=destination.prefix,
                        path_style=destination.path_style,
                        access_key_id=destination.access_key_id,
                        secret_access_key=secret,
                    ),
                )
            )
        # The version covers what the worker acts on, progress excluded (it reports that itself).
        digest = hashlib.sha256()
        for item in exports:
            digest.update(json.dumps(item.model_dump(mode="json", exclude={"exported_until"}), sort_keys=True).encode())
        for hold in holds:
            digest.update(json.dumps(hold.model_dump(mode="json"), sort_keys=True).encode())
        if unreadable:
            self.session.commit()
        return ExportsSnapshot(version=digest.hexdigest()[:32], generated_at=_now(), exports=exports, holds=holds)

    def report_progress(self, export_id: uuid.UUID, payload: ExportProgress) -> None:
        """Conditional statements, so a pause at the same moment is never overwritten."""
        if self.session.get(DataExport, export_id) is None:
            raise NotFoundError("export_not_found", "Export was not found.")
        # A window from before a re-export is ignored: those files are being written again. The
        # generation is also in each WHERE, so a re-export committed meanwhile is never undone.
        same = (
            DataExport.generation == payload.generation if payload.generation is not None else sa_true()
        )
        # Only a failing export goes back to active; a paused one stays paused.
        recovered = self.session.execute(
            update(DataExport)
            .where(
                DataExport.id == export_id,
                DataExport.state == "failing",
                same,
                # A key that cannot be read stays an error until someone enters it again.
                DataExport.last_error.is_distinct_from(UNREADABLE_KEY_ERROR),
            )
            .values(state="active", last_error=None)
            .returning(DataExport.organization_id, DataExport.name)
        ).first()
        moves = or_(DataExport.exported_until.is_(None), DataExport.exported_until < payload.exported_until)
        self.session.execute(
            update(DataExport)
            .where(DataExport.id == export_id, same)
            .values(
                # An active export that writes again has no error left; paused and failing ones keep theirs.
                last_error=case((DataExport.state == "active", None), else_=DataExport.last_error),
                # The watermark only moves forward (a re-exported old window leaves it).
                exported_until=func.greatest(
                    func.coalesce(DataExport.exported_until, payload.exported_until), payload.exported_until
                ),
                # Counted only when the window moves the watermark: a report sent again (its
                # answer was lost) or an older window written again is not counted twice.
                rows_total=DataExport.rows_total + case((moves, payload.rows), else_=0),
                bytes_total=DataExport.bytes_total + case((moves, payload.bytes), else_=0),
                files_total=DataExport.files_total + case((moves, payload.files), else_=0),
                last_success_at=_now(),
            )
        )
        if recovered is not None:
            self.audit.record(
                action="export.recovered",
                resource_type="data_export",
                organization_id=recovered.organization_id,
                resource_id=export_id,
                actor_type="service",
                actor_id="export-worker",
                metadata={"name": recovered.name},
            )
        self.session.commit()

    def report_failure(self, export_id: uuid.UUID, payload: ExportFailure) -> None:
        if self.session.get(DataExport, export_id) is None:
            raise NotFoundError("export_not_found", "Export was not found.")
        # A late failure for a paused or draft export is dropped: it would outlive the next good run.
        self.session.execute(
            update(DataExport)
            .where(
                DataExport.id == export_id,
                DataExport.state.in_(RUNNING_STATES),
                DataExport.last_error.is_distinct_from(UNREADABLE_KEY_ERROR),
            )
            .values(last_error=payload.error, last_error_at=_now())
        )
        # Only an active export becomes failing; the WHERE makes a concurrent pause win.
        changed = self.session.execute(
            update(DataExport)
            .where(DataExport.id == export_id, DataExport.state == "active")
            .values(state="failing")
            .returning(DataExport.organization_id, DataExport.name)
        ).first()
        if changed is not None:
            self.audit.record(
                action="export.failing",
                resource_type="data_export",
                organization_id=changed.organization_id,
                resource_id=export_id,
                outcome="failure",
                actor_type="service",
                actor_id="export-worker",
                metadata={"name": changed.name, "error": payload.error[:300]},
            )
        self.session.commit()
