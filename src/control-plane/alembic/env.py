"""Alembic migration environment."""

from __future__ import annotations

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.applications import models as application_models  # noqa: F401
from app.artifacts import models as artifact_models  # noqa: F401
from app.assistant import models as assistant_models  # noqa: F401
from app.audit import models as audit_models  # noqa: F401
from app.authorization import models as authorization_models  # noqa: F401

# Import models so metadata is populated for autogenerate and migrations.
from app.connectivity import models as connectivity_models  # noqa: F401
from app.core.config import get_settings
from app.core.models import Base
from app.dashboards import models as dashboard_models  # noqa: F401
from app.deployments import group_app_models, software_models  # noqa: F401
from app.deployments import models as deployment_models  # noqa: F401
from app.device_actions import models as device_action_models  # noqa: F401
from app.devices import models as fleet_models  # noqa: F401
from app.endpoints import models as endpoint_models  # noqa: F401
from app.exports import models as export_models  # noqa: F401
from app.history import models as history_models  # noqa: F401
from app.hub import models as hub_models  # noqa: F401
from app.identity import models as identity_models  # noqa: F401
from app.network import models as network_models  # noqa: F401
from app.registry import models as registry_models  # noqa: F401
from app.rules import models as rule_models  # noqa: F401
from app.shell import models as shell_models  # noqa: F401
from app.signing import models as signing_models  # noqa: F401
from app.system_health import models as system_health_models  # noqa: F401
from app.tenancy import models as organization_models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    return get_settings().database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = get_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
