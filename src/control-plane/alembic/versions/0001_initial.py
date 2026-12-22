"""Initial schema: every table, plus the permission catalog and system roles.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-22 00:00:00.000000

Squashed from the former 0001-0009 chain (no production installs existed). For a database
that still has that chain, see docs/development.md.

The catalog is frozen here rather than read from app.authorization: a migration must do
the same thing whenever it runs, whatever the application code says later. Change the
catalog with a new migration.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSIONS: tuple[tuple[str, str, str, str], ...] = (
    ("alert", "acknowledge", "Acknowledge alerts", "Mark firing alerts as acknowledged."),
    ("alert", "read", "View alerts", "List alerts, their history and silences."),
    ("alert", "silence", "Silence alerts", "Hold notifications for matching alerts for a while."),
    ("application", "command", "Send application commands", "Send commands to running applications."),
    ("application", "create", "Create applications", "Register applications for the data plane."),
    (
        "application",
        "credential",
        "Manage application credentials",
        "Create, rotate and revoke data-plane credentials for applications.",
    ),
    ("application", "delete", "Delete applications", "Delete applications and their credentials."),
    ("application", "read", "View applications", "List applications and their credentials."),
    ("application", "update", "Update applications", "Change application details and stream permissions."),
    ("artifact", "create", "Upload artifacts", "Upload new artifact versions."),
    ("artifact", "delete", "Delete artifacts", "Delete artifacts and their stored objects."),
    (
        "artifact",
        "publish",
        "Publish OS images",
        "Show OS images in Meteor Imager, where anyone who can reach the server can download them.",
    ),
    ("artifact", "read", "View artifacts", "List and download artifacts."),
    ("artifact", "update", "Update artifacts", "Edit artifact metadata."),
    ("deployment", "cancel", "Cancel deployments", "Cancel in-progress deployments."),
    ("deployment", "create", "Create deployments", "Start deployments."),
    ("deployment", "read", "View deployments", "List and open deployments."),
    ("deployment", "rollback", "Rollback deployments", "Roll back a deployment."),
    (
        "deployment",
        "uninstall",
        "Uninstall deployments",
        "Remove a deployment's software from its devices: containers, images, units and files, and its data if asked.",
    ),
    ("device", "create", "Create devices", "Create registration tokens and approve enrollment."),
    ("device", "delete", "Delete devices", "Remove devices within scope."),
    ("device", "logs", "View device logs", "Read service, container and system logs on a device."),
    (
        "device",
        "network",
        "Device Wi-Fi and connection",
        "See which networks a device uses and add, change or remove its Wi-Fi. A wrong network can take it offline.",
    ),
    ("device", "read", "View devices", "List and open devices within scope."),
    ("device", "reboot", "Restart and shut down devices", "Restart or shut down a device from the console."),
    ("device", "shell", "Open device terminal", "Open a browser SSH session to a device."),
    ("device", "update", "Update devices", "Edit device metadata, type, group, and enablement."),
    (
        "device",
        "update_agent",
        "Update device agent",
        "Order meteorcli on a device to install the latest published release.",
    ),
    (
        "device",
        "users",
        "Manage device SSH users",
        "Change a user's password or add an SSH user on a device. As sensitive as a shell session.",
    ),
    ("device_group", "create", "Create device groups", "Create new device groups."),
    ("device_group", "delete", "Delete device groups", "Delete device groups within scope."),
    ("device_group", "read", "View device groups", "List and open device groups within scope."),
    ("device_group", "update", "Update device groups", "Edit device groups within scope."),
    ("device_type", "create", "Create device types", "Create hardware models."),
    ("device_type", "delete", "Delete device types", "Delete device types."),
    (
        "device_type",
        "host_access",
        "Set stack host access",
        "Choose what stacks may use of a device type's devices: device files, host paths, host network, privileged.",
    ),
    ("device_type", "read", "View device types", "List and open device types."),
    ("device_type", "update", "Update device types", "Edit device types."),
    ("endpoint", "create", "Create endpoints", "Register public application hostnames."),
    ("endpoint", "delete", "Delete endpoints", "Remove public application endpoints."),
    ("endpoint", "read", "View endpoints", "List and open public application endpoints."),
    ("endpoint", "update", "Update endpoints", "Change or disable public application endpoints."),
    ("enrollment_key", "manage", "Manage enrollment API keys", "Create and revoke enrollment API keys."),
    ("enrollment_key", "read", "View enrollment API keys", "List enrollment API keys."),
    (
        "export",
        "manage",
        "Manage data exports",
        "Add buckets with their keys, and create, switch on, pause and delete exports of app data.",
    ),
    ("export", "read", "View data exports", "See where app data is exported, and each export's status."),
    ("image", "delete", "Delete images", "Delete container images from the organization's registry."),
    ("image", "push", "Push images", "Push container images to the organization's registry."),
    ("image", "read", "View images", "List and pull container images."),
    (
        "integration",
        "manage",
        "Manage notification integrations",
        "Add, change and remove the webhooks rules deliver to, including their signing secrets.",
    ),
    ("member", "invite", "Invite members", "Add people to the organization as members."),
    ("member", "read", "View members", "List members and open their access details."),
    ("member", "remove", "Remove members", "Remove a member from the organization."),
    ("member", "update", "Update members", "Change a member's role or access scope."),
    ("mqtt", "test", "Use MQTT test tools", "Publish and listen in the organization MQTT test UI."),
    ("organization", "delete", "Delete organization", "Permanently delete the organization."),
    ("organization", "read", "View organization", "See the organization overview and non-ownership settings."),
    ("organization", "update", "Update organization", "Change the organization name, description, and settings."),
    ("rule", "create", "Create rules", "Create alerting and automation rules."),
    ("rule", "delete", "Delete rules", "Delete rules. Their alert history stays."),
    ("rule", "read", "View rules", "List rules, their versions and matching devices."),
    ("rule", "update", "Update rules", "Change, enable and disable rules. Every save is a new version."),
    ("software", "manage", "Manage device software", "Restart, stop and start software deployed to a device."),
    ("team", "create", "Create teams", "Create new teams."),
    ("team", "delete", "Delete teams", "Delete teams. Members stay in the organization."),
    ("team", "read", "View teams", "List teams and see who is on them."),
    ("team", "update", "Update teams", "Rename teams and add or remove their members."),
)

SYSTEM_ROLES: tuple[tuple[str, str, str], ...] = (
    ("owner", "Owner", "Full control of the organization, including ownership and membership."),
    ("admin", "Admin", "Full operational access and membership management, without deleting the organization."),
    ("operator", "Operator", "Monitor and operate devices and deployments within assigned scope."),
    (
        "developer",
        "Developer",
        "Manage device types, artifacts, and deployments with limited production device control.",
    ),
    ("viewer", "Viewer", "Read-only access to organization resources within assigned scope."),
)

SYSTEM_ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "owner": (
        "alert.acknowledge",
        "alert.read",
        "alert.silence",
        "application.command",
        "application.create",
        "application.credential",
        "application.delete",
        "application.read",
        "application.update",
        "artifact.create",
        "artifact.delete",
        "artifact.publish",
        "artifact.read",
        "artifact.update",
        "deployment.cancel",
        "deployment.create",
        "deployment.read",
        "deployment.rollback",
        "deployment.uninstall",
        "device.create",
        "device.delete",
        "device.logs",
        "device.network",
        "device.read",
        "device.reboot",
        "device.shell",
        "device.update",
        "device.update_agent",
        "device.users",
        "device_group.create",
        "device_group.delete",
        "device_group.read",
        "device_group.update",
        "device_type.create",
        "device_type.delete",
        "device_type.host_access",
        "device_type.read",
        "device_type.update",
        "endpoint.create",
        "endpoint.delete",
        "endpoint.read",
        "endpoint.update",
        "enrollment_key.manage",
        "enrollment_key.read",
        "export.manage",
        "export.read",
        "image.delete",
        "image.push",
        "image.read",
        "integration.manage",
        "member.invite",
        "member.read",
        "member.remove",
        "member.update",
        "mqtt.test",
        "organization.delete",
        "organization.read",
        "organization.update",
        "rule.create",
        "rule.delete",
        "rule.read",
        "rule.update",
        "software.manage",
        "team.create",
        "team.delete",
        "team.read",
        "team.update",
    ),
    "admin": (
        "alert.acknowledge",
        "alert.read",
        "alert.silence",
        "application.command",
        "application.create",
        "application.credential",
        "application.delete",
        "application.read",
        "application.update",
        "artifact.create",
        "artifact.delete",
        "artifact.publish",
        "artifact.read",
        "artifact.update",
        "deployment.cancel",
        "deployment.create",
        "deployment.read",
        "deployment.rollback",
        "deployment.uninstall",
        "device.create",
        "device.delete",
        "device.logs",
        "device.network",
        "device.read",
        "device.reboot",
        "device.shell",
        "device.update",
        "device.update_agent",
        "device.users",
        "device_group.create",
        "device_group.delete",
        "device_group.read",
        "device_group.update",
        "device_type.create",
        "device_type.delete",
        "device_type.host_access",
        "device_type.read",
        "device_type.update",
        "endpoint.create",
        "endpoint.delete",
        "endpoint.read",
        "endpoint.update",
        "enrollment_key.manage",
        "enrollment_key.read",
        "export.manage",
        "export.read",
        "image.delete",
        "image.push",
        "image.read",
        "integration.manage",
        "member.invite",
        "member.read",
        "member.remove",
        "member.update",
        "mqtt.test",
        "organization.read",
        "organization.update",
        "rule.create",
        "rule.delete",
        "rule.read",
        "rule.update",
        "software.manage",
        "team.create",
        "team.delete",
        "team.read",
        "team.update",
    ),
    "operator": (
        "alert.acknowledge",
        "alert.read",
        "alert.silence",
        "application.command",
        "application.read",
        "artifact.read",
        "deployment.cancel",
        "deployment.create",
        "deployment.read",
        "device.create",
        "device.logs",
        "device.read",
        "device.update",
        "device_group.read",
        "device_type.read",
        "endpoint.create",
        "endpoint.delete",
        "endpoint.read",
        "endpoint.update",
        "export.read",
        "image.read",
        "mqtt.test",
        "organization.read",
        "rule.read",
        "software.manage",
        "team.read",
    ),
    "developer": (
        "alert.acknowledge",
        "alert.read",
        "alert.silence",
        "application.command",
        "application.create",
        "application.credential",
        "application.delete",
        "application.read",
        "application.update",
        "artifact.create",
        "artifact.delete",
        "artifact.read",
        "artifact.update",
        "deployment.cancel",
        "deployment.create",
        "deployment.read",
        "deployment.rollback",
        "device.logs",
        "device.read",
        "device_group.read",
        "device_type.create",
        "device_type.delete",
        "device_type.read",
        "device_type.update",
        "endpoint.create",
        "endpoint.delete",
        "endpoint.read",
        "endpoint.update",
        "export.read",
        "image.push",
        "image.read",
        "integration.manage",
        "mqtt.test",
        "organization.read",
        "rule.create",
        "rule.delete",
        "rule.read",
        "rule.update",
        "team.read",
    ),
    "viewer": (
        "alert.read",
        "application.read",
        "artifact.read",
        "deployment.read",
        "device.read",
        "device_group.read",
        "device_type.read",
        "endpoint.read",
        "export.read",
        "image.read",
        "organization.read",
        "rule.read",
    ),
}


def _seed_authorization_catalog() -> None:
    permission_ids = {f"{resource}.{action}": uuid.uuid4() for resource, action, _, _ in PERMISSIONS}
    role_ids = {key: uuid.uuid4() for key, _, _ in SYSTEM_ROLES}
    permissions = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("resource", sa.String()),
        sa.column("action", sa.String()),
        sa.column("label", sa.String()),
        sa.column("description", sa.Text()),
    )
    roles = sa.table(
        "roles",
        sa.column("id", sa.UUID()),
        sa.column("organization_id", sa.UUID()),
        sa.column("key", sa.String()),
        sa.column("name", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("is_system", sa.Boolean()),
    )
    role_permissions = sa.table(
        "role_permissions",
        sa.column("role_id", sa.UUID()),
        sa.column("permission_id", sa.UUID()),
    )
    op.bulk_insert(
        permissions,
        [
            {
                "id": permission_ids[f"{resource}.{action}"],
                "resource": resource,
                "action": action,
                "label": label,
                "description": description,
            }
            for resource, action, label, description in PERMISSIONS
        ],
    )
    op.bulk_insert(
        roles,
        [
            {
                "id": role_ids[key],
                "organization_id": None,
                "key": key,
                "name": name,
                "description": description,
                "is_system": True,
            }
            for key, name, description in SYSTEM_ROLES
        ],
    )
    op.bulk_insert(
        role_permissions,
        [
            {"role_id": role_ids[key], "permission_id": permission_ids[name]}
            for key, names in SYSTEM_ROLE_PERMISSIONS.items()
            for name in names
        ],
    )


def upgrade() -> None:
    op.create_table(
        "app_certificates",
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("ready", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("domain"),
    )
    op.create_table(
        "device_public_ids",
        sa.Column("public_id", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("public_id"),
    )
    op.create_table(
        "permissions",
        sa.Column("resource", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("resource", "action", name="uq_permissions_resource_action"),
    )
    op.create_table(
        "platform_event_outbox",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=True),
        sa.Column("stream", sa.String(length=128), nullable=False),
        sa.Column("type", sa.String(length=128), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_platform_event_outbox_created_at", "platform_event_outbox", ["created_at"], unique=False)
    op.create_table(
        "registry_signing_keys",
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("public_jwk", sa.Text(), nullable=False),
        sa.Column("sealed_private_key", sa.LargeBinary(), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_id", name="uq_registry_signing_keys_key_id"),
    )
    op.create_table(
        "users",
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("is_superuser", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("token_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="users_email_key"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=False)
    op.create_table(
        "organizations",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="organizations_slug_key"),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=False)
    op.create_table(
        "applications",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("slug", sa.String(length=63), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("permissions", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("rate_limit_per_second", sa.Integer(), nullable=True),
        sa.Column("rate_limit_burst", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "slug", name="uq_applications_org_slug"),
    )
    op.create_index("ix_applications_organization_id", "applications", ["organization_id"], unique=False)
    op.create_table(
        "artifacts",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "os_image",
                "os_update",
                "docker",
                "docker_compose",
                "systemd",
                name="artifact_kind",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "source",
            sa.Enum("file", "registry_image", "external_image", name="artifact_source", native_enum=False, length=32),
            server_default="file",
            nullable=False,
        ),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("content_type", sa.String(length=255), nullable=True),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("image_ref", sa.String(length=512), nullable=True),
        sa.Column("image_digest", sa.String(length=71), nullable=True),
        sa.Column("tag_moved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("platforms", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("published", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("NOT published OR kind = 'os_image'", name="ck_artifacts_published_os_image"),
        sa.CheckConstraint(
            "source <> 'file' OR (storage_key IS NOT NULL AND file_name IS NOT NULL AND checksum_sha256 IS NOT NULL)",
            name="ck_artifacts_file_source",
        ),
        sa.CheckConstraint(
            "source <> 'registry_image' OR image_digest IS NOT NULL", name="ck_artifacts_registry_image_digest"
        ),
        sa.CheckConstraint(
            "source = 'file' OR (image_ref IS NOT NULL AND storage_key IS NULL AND kind IN ('docker', 'os_update'))",
            name="ck_artifacts_image_source",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_artifacts_org_kind", "artifacts", ["organization_id", "kind"], unique=False)
    op.create_index(
        "ix_artifacts_org_kind_name_version",
        "artifacts",
        ["organization_id", "kind", sa.literal_column("lower(name)"), sa.literal_column("lower(version)")],
        unique=False,
    )
    op.create_index("ix_artifacts_organization_id", "artifacts", ["organization_id"], unique=False)
    op.create_index("ix_artifacts_storage_key", "artifacts", ["storage_key"], unique=False)
    op.create_index(
        "uq_artifacts_registry_image",
        "artifacts",
        [
            "organization_id",
            "kind",
            sa.literal_column("lower(name)"),
            sa.literal_column("lower(version)"),
            "image_digest",
        ],
        unique=True,
        postgresql_where=sa.text("source = 'registry_image'"),
    )
    op.create_table(
        "audit_events",
        sa.Column("organization_id", sa.UUID(), nullable=True),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("actor_type", sa.String(length=32), nullable=True),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("resource_type", sa.String(length=80), nullable=False),
        sa.Column("resource_id", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_events_actor_user_id", "audit_events", ["actor_user_id"], unique=False)
    op.create_index(
        "ix_audit_events_organization_id_created_at", "audit_events", ["organization_id", "created_at"], unique=False
    )
    op.create_index("ix_audit_events_resource", "audit_events", ["resource_type", "resource_id"], unique=False)
    op.create_table(
        "device_groups",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("labels", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_device_groups_org_name"),
        sa.UniqueConstraint("organization_id", "slug", name="uq_device_groups_org_slug"),
    )
    op.create_index("ix_device_groups_organization_id", "device_groups", ["organization_id"], unique=False)
    op.create_table(
        "device_type_catalog_offers",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("organization_id", "key"),
    )
    op.create_table(
        "device_types",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("manufacturer", sa.String(length=120), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("architecture", sa.String(length=64), nullable=True),
        sa.Column("family", sa.String(length=32), nullable=True),
        sa.Column("badge", sa.String(length=6), nullable=True),
        sa.Column("capabilities", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_device_types_org_name"),
        sa.UniqueConstraint("organization_id", "slug", name="uq_device_types_org_slug"),
    )
    op.create_index("ix_device_types_organization_id", "device_types", ["organization_id"], unique=False)
    op.create_table(
        "export_destinations",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=16), server_default="s3", nullable=False),
        sa.Column("endpoint_url", sa.String(length=2048), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("bucket", sa.String(length=63), nullable=False),
        sa.Column("prefix", sa.String(length=512), server_default="", nullable=False),
        sa.Column("path_style", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("access_key_id", sa.String(length=256), nullable=False),
        sa.Column("secret_sealed", sa.LargeBinary(), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_test_error", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_export_destinations_org_name"),
    )
    op.create_index("ix_export_destinations_organization_id", "export_destinations", ["organization_id"], unique=False)
    op.create_table(
        "notification_integrations",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("url_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("secret_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_notification_integrations_org_name"),
    )
    op.create_index(
        "ix_notification_integrations_organization_id", "notification_integrations", ["organization_id"], unique=False
    )
    op.create_table(
        "organization_previous_slugs",
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("slug"),
    )
    op.create_index(
        "ix_organization_previous_slugs_organization_id",
        "organization_previous_slugs",
        ["organization_id"],
        unique=False,
    )
    op.create_table(
        "organization_signing_keys",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("key_id", sa.String(length=32), nullable=False),
        sa.Column("public_key", sa.String(length=64), nullable=False),
        sa.Column("sealed_private_key", sa.LargeBinary(), nullable=False),
        sa.Column("endorsed_by", sa.String(length=32), nullable=True),
        sa.Column("endorsement", sa.String(length=128), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_id"),
    )
    op.create_index(
        op.f("ix_organization_signing_keys_organization_id"),
        "organization_signing_keys",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "uq_organization_signing_keys_active",
        "organization_signing_keys",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL"),
    )
    op.create_table(
        "registry_namespaces",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("name"),
        sa.UniqueConstraint("organization_id", name="uq_registry_namespaces_organization_id"),
    )
    op.create_table(
        "registry_tokens",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("access", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=32), nullable=False),
        sa.Column("repository_prefix", sa.String(length=200), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(kind = 'personal') = (user_id IS NOT NULL)", name="ck_registry_tokens_kind_user"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_registry_tokens_token_hash"),
    )
    op.create_index("ix_registry_tokens_organization_id", "registry_tokens", ["organization_id"], unique=False)
    op.create_index("ix_registry_tokens_user_id", "registry_tokens", ["user_id"], unique=False)
    op.create_table(
        "roles",
        sa.Column("organization_id", sa.UUID(), nullable=True),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "key", name="uq_roles_org_key", postgresql_nulls_not_distinct=True),
    )
    op.create_index("ix_roles_organization_id", "roles", ["organization_id"], unique=False)
    op.create_table(
        "rules",
        sa.Column("organization_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_rules_organization_id", "rules", ["organization_id"], unique=False)
    op.create_table(
        "teams",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_teams_org_name"),
    )
    op.create_index(op.f("ix_teams_organization_id"), "teams", ["organization_id"], unique=False)
    op.create_table(
        "artifact_device_types",
        sa.Column("artifact_id", sa.UUID(), nullable=False),
        sa.Column("device_type_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_type_id"], ["device_types.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("artifact_id", "device_type_id"),
    )
    op.create_index(
        "ix_artifact_device_types_device_type_id", "artifact_device_types", ["device_type_id"], unique=False
    )
    op.create_table(
        "container_images",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("repository", sa.String(length=255), nullable=False),
        sa.Column("tag", sa.String(length=128), nullable=False),
        sa.Column("digest", sa.String(length=71), nullable=False),
        sa.Column("media_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("platforms", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pushed_by_token_id", sa.UUID(), nullable=True),
        sa.Column("artifact_digest", sa.String(length=71), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pushed_by_token_id"], ["registry_tokens.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "repository", "tag", name="uq_container_images_repository_tag"),
    )
    op.create_index(
        "ix_container_images_organization_id_digest", "container_images", ["organization_id", "digest"], unique=False
    )
    op.create_table(
        "data_exports",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("application_ids", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("streams", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("schedule", sa.String(length=16), server_default="hourly", nullable=False),
        sa.Column("format", sa.String(length=16), server_default="parquet", nullable=False),
        sa.Column("columns", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("include_data", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("hash_salt", sa.String(length=64), server_default="", nullable=False),
        sa.Column("state", sa.String(length=16), server_default="draft", nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exported_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generation", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rows_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("bytes_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("files_total", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["destination_id"], ["export_destinations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_data_exports_org_name"),
    )
    op.create_index("ix_data_exports_destination_id", "data_exports", ["destination_id"], unique=False)
    op.create_index("ix_data_exports_organization_id", "data_exports", ["organization_id"], unique=False)
    op.create_table(
        "deployments",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("artifact_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("workload_key", sa.String(length=255), nullable=False),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("overrides", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("target", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column(
            "rollout",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default='{"strategy": "immediate"}',
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="in_progress", nullable=False),
        sa.Column("provider", sa.String(length=32), server_default="native", nullable=False),
        sa.Column("provider_ref", sa.String(length=255), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("rollback_of_deployment_id", sa.UUID(), nullable=True),
        sa.Column("uninstalled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rollback_of_deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_deployments_artifact_id", "deployments", ["artifact_id"], unique=False)
    op.create_index("ix_deployments_org_status", "deployments", ["organization_id", "status"], unique=False)
    op.create_index("ix_deployments_organization_id", "deployments", ["organization_id"], unique=False)
    op.create_index("ix_deployments_provider_ref", "deployments", ["provider", "provider_ref"], unique=False)
    op.create_table(
        "enrollment_api_keys",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("key_prefix", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=False),
        sa.Column("auto_approve", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("auto_approve_device_type_id", sa.UUID(), nullable=True),
        sa.Column("auto_approve_device_group_id", sa.UUID(), nullable=True),
        sa.Column(
            "auto_approve_allowlist", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
        sa.Column("auto_approve_max", sa.Integer(), nullable=True),
        sa.Column("auto_approve_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("auto_approve_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["auto_approve_device_group_id"], ["device_groups.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["auto_approve_device_type_id"], ["device_types.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash", name="uq_enrollment_api_keys_key_hash"),
    )
    op.create_index("ix_enrollment_api_keys_organization_id", "enrollment_api_keys", ["organization_id"], unique=False)
    op.create_table(
        "organization_memberships",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="active", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["role_id"], ["roles.id"], name="fk_organization_memberships_role_id_roles", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_membership_org_user"),
    )
    op.create_index(
        op.f("ix_organization_memberships_organization_id"),
        "organization_memberships",
        ["organization_id"],
        unique=False,
    )
    op.create_index(op.f("ix_organization_memberships_role_id"), "organization_memberships", ["role_id"], unique=False)
    op.create_index(op.f("ix_organization_memberships_user_id"), "organization_memberships", ["user_id"], unique=False)
    op.create_table(
        "registration_tokens",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=32), nullable=False),
        sa.Column("device_type_id", sa.UUID(), nullable=True),
        sa.Column("device_group_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("use_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["device_group_id"], ["device_groups.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["device_type_id"], ["device_types.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_registration_tokens_token_hash"),
    )
    op.create_index("ix_registration_tokens_organization_id", "registration_tokens", ["organization_id"], unique=False)
    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("permission_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["permission_id"], ["permissions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("role_id", "permission_id"),
    )
    op.create_table(
        "rule_versions",
        sa.Column("rule_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["rule_id"], ["rules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("rule_id", "version", name="uq_rule_versions_rule_version"),
    )
    op.create_table(
        "access_bindings",
        sa.Column("membership_id", sa.UUID(), nullable=False),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("scope_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["membership_id"], ["organization_memberships.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "membership_id",
            "scope_type",
            "scope_id",
            name="uq_access_bindings_membership_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_access_bindings_membership_id", "access_bindings", ["membership_id"], unique=False)
    op.create_index("ix_access_bindings_scope", "access_bindings", ["scope_type", "scope_id"], unique=False)
    op.create_table(
        "deployment_secrets",
        sa.Column("deployment_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("sealed_value", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("deployment_id", "name"),
    )
    op.create_table(
        "devices",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("public_id", sa.String(length=16), nullable=False),
        sa.Column("device_type_id", sa.UUID(), nullable=True),
        sa.Column("device_group_id", sa.UUID(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("serial_number", sa.String(length=255), nullable=True),
        sa.Column("mac_addresses", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("hostname", sa.String(length=255), nullable=True),
        sa.Column("os_name", sa.String(length=255), nullable=True),
        sa.Column("os_version", sa.String(length=255), nullable=True),
        sa.Column("kernel_version", sa.String(length=255), nullable=True),
        sa.Column("architecture", sa.String(length=64), nullable=True),
        sa.Column("hardware_model", sa.String(length=255), nullable=True),
        sa.Column("cpu_model", sa.String(length=255), nullable=True),
        sa.Column("cpu_cores", sa.Integer(), nullable=True),
        sa.Column("memory_mb", sa.Integer(), nullable=True),
        sa.Column("local_ip", sa.String(length=64), nullable=True),
        sa.Column("agent_version", sa.String(length=32), nullable=True),
        sa.Column("labels", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("credential_hash", sa.String(length=64), nullable=True),
        sa.Column("credential_prefix", sa.String(length=32), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reregistration_allowed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("previous_credential_hash", sa.String(length=64), nullable=True),
        sa.Column("previous_credential_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("registration_token_id", sa.UUID(), nullable=True),
        sa.Column("mqtt_status", sa.String(length=16), nullable=True),
        sa.Column("mqtt_status_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("mqtt_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("mqtt_metrics_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_group_id"], ["device_groups.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["device_type_id"], ["device_types.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["public_id"], ["device_public_ids.public_id"], name="fk_devices_public_id", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["registration_token_id"], ["registration_tokens.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("credential_hash", name="uq_devices_credential_hash"),
        sa.UniqueConstraint("public_id", name="uq_devices_public_id"),
    )
    op.create_index("ix_devices_org_device_group_id", "devices", ["organization_id", "device_group_id"], unique=False)
    op.create_index("ix_devices_org_device_type_id", "devices", ["organization_id", "device_type_id"], unique=False)
    op.create_index("ix_devices_org_last_seen_at", "devices", ["organization_id", "last_seen_at"], unique=False)
    op.create_index("ix_devices_org_serial_number", "devices", ["organization_id", "serial_number"], unique=False)
    op.create_index("ix_devices_organization_id", "devices", ["organization_id"], unique=False)
    op.create_table(
        "team_members",
        sa.Column("team_id", sa.UUID(), nullable=False),
        sa.Column("membership_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["membership_id"], ["organization_memberships.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("team_id", "membership_id"),
    )
    op.create_index(op.f("ix_team_members_membership_id"), "team_members", ["membership_id"], unique=False)
    op.create_table(
        "alert_silences",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("rule_id", sa.UUID(), nullable=True),
        sa.Column("device_id", sa.UUID(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rule_id"], ["rules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_alert_silences_org_ends", "alert_silences", ["organization_id", "ends_at"], unique=False)
    op.create_table(
        "alerts",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("rule_id", sa.UUID(), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("rule_name", sa.String(length=200), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("episode", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), server_default="", nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("silenced", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("fired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_by_user_id", sa.UUID(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolve_reason", sa.String(length=32), nullable=True),
        sa.Column("trigger_event_id", sa.String(length=64), nullable=True),
        sa.Column("trigger_values", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["acknowledged_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rule_id"], ["rules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_alerts_device_id", "alerts", ["device_id"], unique=False)
    op.create_index("ix_alerts_org_fired", "alerts", ["organization_id", "fired_at"], unique=False)
    op.create_index("ix_alerts_rule_id", "alerts", ["rule_id"], unique=False)
    op.create_index(
        "uq_alerts_active",
        "alerts",
        ["rule_id", "device_id", "fingerprint"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved'"),
    )
    op.create_table(
        "application_credentials",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=True),
        sa.Column("environment", sa.String(length=32), server_default="production", nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("workload_key", sa.String(length=255), nullable=True),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_application_credentials_token_hash"),
    )
    op.create_index(
        "ix_application_credentials_application_id", "application_credentials", ["application_id"], unique=False
    )
    op.create_index("ix_application_credentials_device_id", "application_credentials", ["device_id"], unique=False)
    op.create_index(
        "ix_application_credentials_organization_id", "application_credentials", ["organization_id"], unique=False
    )
    op.create_table(
        "deployment_devices",
        sa.Column("deployment_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("previous_deployment_id", sa.UUID(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("desired_revision", sa.Integer(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["previous_deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("deployment_id", "device_id", name="uq_deployment_devices_deployment_device"),
    )
    op.create_index("ix_deployment_devices_deployment_id", "deployment_devices", ["deployment_id"], unique=False)
    op.create_index(
        "ix_deployment_devices_deployment_status", "deployment_devices", ["deployment_id", "status"], unique=False
    )
    op.create_index("ix_deployment_devices_device_id", "deployment_devices", ["device_id"], unique=False)
    op.create_table(
        "device_actions",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("from_version", sa.String(length=32), nullable=True),
        sa.Column("username", sa.String(length=32), nullable=True),
        sa.Column("module", sa.String(length=64), nullable=True),
        sa.Column("workload_key", sa.String(length=255), nullable=True),
        sa.Column("service", sa.String(length=255), nullable=True),
        sa.Column("delete_data", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=True),
        sa.Column("deployment_id", sa.UUID(), nullable=True),
        sa.Column("sudo", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("authorized_key", sa.Text(), nullable=True),
        sa.Column("password_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("requested_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_device_actions_device_id", "device_actions", ["device_id"], unique=False)
    op.create_table(
        "device_commands",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_device_commands_device_id", "device_commands", ["device_id"], unique=False)
    op.create_index("ix_device_commands_organization_id", "device_commands", ["organization_id"], unique=False)
    op.create_table(
        "device_connectivity",
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=32), server_default="wireguard", nullable=False),
        sa.Column("wg_public_key", sa.String(length=64), nullable=True),
        sa.Column("wg_address", postgresql.INET(), nullable=True),
        sa.Column("ssh_user", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("last_handshake_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ssh_host_key", sa.String(length=2048), nullable=True),
        sa.Column("ssh_auth", sa.String(length=16), nullable=True),
        sa.Column("last_ssh_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_ssh_error", sa.String(length=255), nullable=True),
        sa.Column("last_ssh_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("device_id"),
        sa.UniqueConstraint("wg_address", name="uq_device_connectivity_wg_address"),
        sa.UniqueConstraint("wg_public_key", name="uq_device_connectivity_wg_public_key"),
    )
    op.create_index("ix_device_connectivity_organization_id", "device_connectivity", ["organization_id"], unique=False)
    op.create_index("ix_device_connectivity_status", "device_connectivity", ["status"], unique=False)
    op.create_table(
        "device_enrollment_requests",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("api_key_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("claim_secret_hash", sa.String(length=64), nullable=False),
        sa.Column("claim_secret_prefix", sa.String(length=32), nullable=False),
        sa.Column("requested_name", sa.String(length=255), nullable=True),
        sa.Column("assigned_name", sa.String(length=255), nullable=True),
        sa.Column("device_type_id", sa.UUID(), nullable=True),
        sa.Column("device_group_id", sa.UUID(), nullable=True),
        sa.Column("serial_number", sa.String(length=255), nullable=True),
        sa.Column("mac_addresses", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("hostname", sa.String(length=255), nullable=True),
        sa.Column("os_name", sa.String(length=255), nullable=True),
        sa.Column("os_version", sa.String(length=255), nullable=True),
        sa.Column("kernel_version", sa.String(length=255), nullable=True),
        sa.Column("architecture", sa.String(length=64), nullable=True),
        sa.Column("hardware_model", sa.String(length=255), nullable=True),
        sa.Column("cpu_model", sa.String(length=255), nullable=True),
        sa.Column("cpu_cores", sa.Integer(), nullable=True),
        sa.Column("memory_mb", sa.Integer(), nullable=True),
        sa.Column("local_ip", sa.String(length=64), nullable=True),
        sa.Column("labels", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("reviewed_by_user_id", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("auto_approved", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("device_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["api_key_id"], ["enrollment_api_keys.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_group_id"], ["device_groups.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_type_id"], ["device_types.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_device_enrollment_requests_org_status",
        "device_enrollment_requests",
        ["organization_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_device_enrollment_requests_organization_id", "device_enrollment_requests", ["organization_id"], unique=False
    )
    op.create_table(
        "device_mqtt_credentials",
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("password_hash", sa.String(length=64), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("device_id"),
    )
    op.create_table(
        "device_shell_sessions",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("ticket_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("kind", sa.String(length=16), server_default="shell", nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ticket_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ticket_hash", name="uq_device_shell_sessions_ticket_hash"),
    )
    op.create_index("ix_device_shell_sessions_device_id", "device_shell_sessions", ["device_id"], unique=False)
    op.create_index(
        "ix_device_shell_sessions_organization_id", "device_shell_sessions", ["organization_id"], unique=False
    )
    op.create_table(
        "device_software",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("workload_key", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("desired_deployment_id", sa.UUID(), nullable=True),
        sa.Column("desired_revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("desired_spec", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("installed_deployment_id", sa.UUID(), nullable=True),
        sa.Column("installed_version", sa.String(length=64), nullable=True),
        sa.Column("health", sa.String(length=32), server_default="unknown", nullable=False),
        sa.Column("sync_status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("progress_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("phase", sa.String(length=32), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_by_user", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["desired_deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["installed_deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "workload_key", name="uq_device_software_device_workload"),
    )
    op.create_index(
        "ix_device_software_desired_deployment_id", "device_software", ["desired_deployment_id"], unique=False
    )
    op.create_index("ix_device_software_device_id", "device_software", ["device_id"], unique=False)
    op.create_index(
        "ix_device_software_installed_deployment_id", "device_software", ["installed_deployment_id"], unique=False
    )
    op.create_index("ix_device_software_organization_id", "device_software", ["organization_id"], unique=False)
    op.create_table(
        "device_wifi_networks",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("ssid", sa.String(length=64), nullable=False),
        sa.Column("security", sa.String(length=16), nullable=False),
        sa.Column("hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("connect_now", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("password_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("password_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "ssid", name="uq_device_wifi_networks_device_ssid"),
    )
    op.create_index("ix_device_wifi_networks_device_id", "device_wifi_networks", ["device_id"], unique=False)
    op.create_table(
        "device_wifi_status",
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("supported", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("unsupported_reason", sa.String(length=255), nullable=True),
        sa.Column("connected_ssid", sa.String(length=64), nullable=True),
        sa.Column("signal_percent", sa.Integer(), nullable=True),
        sa.Column("interface", sa.String(length=32), nullable=True),
        sa.Column("wired_connected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("saved_networks", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("uplink_type", sa.String(length=16), nullable=True),
        sa.Column("uplink_interface", sa.String(length=32), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("device_id"),
    )
    op.create_table(
        "alert_events",
        sa.Column("alert_id", sa.UUID(), nullable=False),
        sa.Column("transition", sa.String(length=16), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=True),
        sa.Column("event_id", sa.String(length=64), nullable=True),
        sa.Column("values", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["alert_id"], ["alerts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_alert_events_idempotency_key"),
    )
    op.create_index("ix_alert_events_alert_id", "alert_events", ["alert_id", "at"], unique=False)
    op.create_table(
        "application_endpoints",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("deployment_id", sa.UUID(), nullable=True),
        sa.Column("device_software_id", sa.UUID(), nullable=True),
        sa.Column("workload_key", sa.String(length=255), nullable=True),
        sa.Column("hostname", sa.String(length=255), nullable=False),
        sa.Column("protocol", sa.String(length=16), server_default="http", nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("availability", sa.String(length=32), server_default="unknown", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("port >= 1 AND port <= 65535", name="ck_application_endpoints_port"),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_software_id"], ["device_software.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hostname", name="uq_application_endpoints_hostname"),
    )
    op.create_index("ix_application_endpoints_device_id", "application_endpoints", ["device_id"], unique=False)
    op.create_index(
        "ix_application_endpoints_organization_id", "application_endpoints", ["organization_id"], unique=False
    )
    op.create_index(
        "uq_application_endpoints_device_port_enabled",
        "application_endpoints",
        ["device_id", "port"],
        unique=True,
        postgresql_where=sa.text("enabled IS TRUE"),
    )

    _seed_authorization_catalog()


def downgrade() -> None:
    op.drop_index(
        "uq_application_endpoints_device_port_enabled",
        table_name="application_endpoints",
        postgresql_where=sa.text("enabled IS TRUE"),
    )
    op.drop_index("ix_application_endpoints_organization_id", table_name="application_endpoints")
    op.drop_index("ix_application_endpoints_device_id", table_name="application_endpoints")
    op.drop_table("application_endpoints")
    op.drop_index("ix_alert_events_alert_id", table_name="alert_events")
    op.drop_table("alert_events")
    op.drop_table("device_wifi_status")
    op.drop_index("ix_device_wifi_networks_device_id", table_name="device_wifi_networks")
    op.drop_table("device_wifi_networks")
    op.drop_index("ix_device_software_organization_id", table_name="device_software")
    op.drop_index("ix_device_software_installed_deployment_id", table_name="device_software")
    op.drop_index("ix_device_software_device_id", table_name="device_software")
    op.drop_index("ix_device_software_desired_deployment_id", table_name="device_software")
    op.drop_table("device_software")
    op.drop_index("ix_device_shell_sessions_organization_id", table_name="device_shell_sessions")
    op.drop_index("ix_device_shell_sessions_device_id", table_name="device_shell_sessions")
    op.drop_table("device_shell_sessions")
    op.drop_table("device_mqtt_credentials")
    op.drop_index("ix_device_enrollment_requests_organization_id", table_name="device_enrollment_requests")
    op.drop_index("ix_device_enrollment_requests_org_status", table_name="device_enrollment_requests")
    op.drop_table("device_enrollment_requests")
    op.drop_index("ix_device_connectivity_status", table_name="device_connectivity")
    op.drop_index("ix_device_connectivity_organization_id", table_name="device_connectivity")
    op.drop_table("device_connectivity")
    op.drop_index("ix_device_commands_organization_id", table_name="device_commands")
    op.drop_index("ix_device_commands_device_id", table_name="device_commands")
    op.drop_table("device_commands")
    op.drop_index("ix_device_actions_device_id", table_name="device_actions")
    op.drop_table("device_actions")
    op.drop_index("ix_deployment_devices_device_id", table_name="deployment_devices")
    op.drop_index("ix_deployment_devices_deployment_status", table_name="deployment_devices")
    op.drop_index("ix_deployment_devices_deployment_id", table_name="deployment_devices")
    op.drop_table("deployment_devices")
    op.drop_index("ix_application_credentials_organization_id", table_name="application_credentials")
    op.drop_index("ix_application_credentials_device_id", table_name="application_credentials")
    op.drop_index("ix_application_credentials_application_id", table_name="application_credentials")
    op.drop_table("application_credentials")
    op.drop_index("uq_alerts_active", table_name="alerts", postgresql_where=sa.text("status <> 'resolved'"))
    op.drop_index("ix_alerts_rule_id", table_name="alerts")
    op.drop_index("ix_alerts_org_fired", table_name="alerts")
    op.drop_index("ix_alerts_device_id", table_name="alerts")
    op.drop_table("alerts")
    op.drop_index("ix_alert_silences_org_ends", table_name="alert_silences")
    op.drop_table("alert_silences")
    op.drop_index(op.f("ix_team_members_membership_id"), table_name="team_members")
    op.drop_table("team_members")
    op.drop_index("ix_devices_organization_id", table_name="devices")
    op.drop_index("ix_devices_org_serial_number", table_name="devices")
    op.drop_index("ix_devices_org_last_seen_at", table_name="devices")
    op.drop_index("ix_devices_org_device_type_id", table_name="devices")
    op.drop_index("ix_devices_org_device_group_id", table_name="devices")
    op.drop_table("devices")
    op.drop_table("deployment_secrets")
    op.drop_index("ix_access_bindings_scope", table_name="access_bindings")
    op.drop_index("ix_access_bindings_membership_id", table_name="access_bindings")
    op.drop_table("access_bindings")
    op.drop_table("rule_versions")
    op.drop_table("role_permissions")
    op.drop_index("ix_registration_tokens_organization_id", table_name="registration_tokens")
    op.drop_table("registration_tokens")
    op.drop_index(op.f("ix_organization_memberships_user_id"), table_name="organization_memberships")
    op.drop_index(op.f("ix_organization_memberships_role_id"), table_name="organization_memberships")
    op.drop_index(op.f("ix_organization_memberships_organization_id"), table_name="organization_memberships")
    op.drop_table("organization_memberships")
    op.drop_index("ix_enrollment_api_keys_organization_id", table_name="enrollment_api_keys")
    op.drop_table("enrollment_api_keys")
    op.drop_index("ix_deployments_provider_ref", table_name="deployments")
    op.drop_index("ix_deployments_organization_id", table_name="deployments")
    op.drop_index("ix_deployments_org_status", table_name="deployments")
    op.drop_index("ix_deployments_artifact_id", table_name="deployments")
    op.drop_table("deployments")
    op.drop_index("ix_data_exports_organization_id", table_name="data_exports")
    op.drop_index("ix_data_exports_destination_id", table_name="data_exports")
    op.drop_table("data_exports")
    op.drop_index("ix_container_images_organization_id_digest", table_name="container_images")
    op.drop_table("container_images")
    op.drop_index("ix_artifact_device_types_device_type_id", table_name="artifact_device_types")
    op.drop_table("artifact_device_types")
    op.drop_index(op.f("ix_teams_organization_id"), table_name="teams")
    op.drop_table("teams")
    op.drop_index("ix_rules_organization_id", table_name="rules")
    op.drop_table("rules")
    op.drop_index("ix_roles_organization_id", table_name="roles")
    op.drop_table("roles")
    op.drop_index("ix_registry_tokens_user_id", table_name="registry_tokens")
    op.drop_index("ix_registry_tokens_organization_id", table_name="registry_tokens")
    op.drop_table("registry_tokens")
    op.drop_table("registry_namespaces")
    op.drop_index(
        "uq_organization_signing_keys_active",
        table_name="organization_signing_keys",
        postgresql_where=sa.text("retired_at IS NULL"),
    )
    op.drop_index(op.f("ix_organization_signing_keys_organization_id"), table_name="organization_signing_keys")
    op.drop_table("organization_signing_keys")
    op.drop_index("ix_organization_previous_slugs_organization_id", table_name="organization_previous_slugs")
    op.drop_table("organization_previous_slugs")
    op.drop_index("ix_notification_integrations_organization_id", table_name="notification_integrations")
    op.drop_table("notification_integrations")
    op.drop_index("ix_export_destinations_organization_id", table_name="export_destinations")
    op.drop_table("export_destinations")
    op.drop_index("ix_device_types_organization_id", table_name="device_types")
    op.drop_table("device_types")
    op.drop_table("device_type_catalog_offers")
    op.drop_index("ix_device_groups_organization_id", table_name="device_groups")
    op.drop_table("device_groups")
    op.drop_index("ix_audit_events_resource", table_name="audit_events")
    op.drop_index("ix_audit_events_organization_id_created_at", table_name="audit_events")
    op.drop_index("ix_audit_events_actor_user_id", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index(
        "uq_artifacts_registry_image", table_name="artifacts", postgresql_where=sa.text("source = 'registry_image'")
    )
    op.drop_index("ix_artifacts_storage_key", table_name="artifacts")
    op.drop_index("ix_artifacts_organization_id", table_name="artifacts")
    op.drop_index("ix_artifacts_org_kind_name_version", table_name="artifacts")
    op.drop_index("ix_artifacts_org_kind", table_name="artifacts")
    op.drop_table("artifacts")
    op.drop_index("ix_applications_organization_id", table_name="applications")
    op.drop_table("applications")
    op.drop_index("ix_organizations_slug", table_name="organizations")
    op.drop_table("organizations")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
    op.drop_table("registry_signing_keys")
    op.drop_index("ix_platform_event_outbox_created_at", table_name="platform_event_outbox")
    op.drop_table("platform_event_outbox")
    op.drop_table("permissions")
    op.drop_table("device_public_ids")
    op.drop_table("app_certificates")
