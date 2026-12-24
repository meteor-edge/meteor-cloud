"""Migrations build the schema the models describe (what ``alembic check`` verifies).

Tests create tables with ``Base.metadata.create_all``, so without this a model change
that has no migration, or a migration that disagrees with its model, goes unnoticed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.authorization.catalog import PERMISSIONS, SYSTEM_ROLES
from app.core.config import get_settings
from app.core.models import Base
from tests.db_guard import assert_safe_test_database_url, ensure_database_exists

CONTROL_PLANE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def migrations_url() -> str:
    test_url = make_url(get_settings().database_url)
    name = test_url.database.removesuffix("_test") + "_migrations_test"
    url = test_url.set(database=name).render_as_string(hide_password=False)
    assert_safe_test_database_url(url)
    ensure_database_exists(url)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return url


def _alembic(url: str, *args: str) -> None:
    # A subprocess, so alembic's logging.fileConfig does not disable this session's loggers.
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=CONTROL_PLANE,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-4000:]


def test_migrations_match_models(migrations_url: str) -> None:
    _alembic(migrations_url, "upgrade", "head")
    engine = create_engine(migrations_url)
    try:
        with engine.connect() as connection:
            diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    finally:
        engine.dispose()
    assert diff == [], "Models and migrations disagree; add a migration or fix the model:\n" + "\n".join(map(str, diff))


def test_migration_downgrades_and_upgrades(migrations_url: str) -> None:
    _alembic(migrations_url, "upgrade", "head")
    _alembic(migrations_url, "downgrade", "0003_assistant_connected")
    _alembic(migrations_url, "upgrade", "head")


def test_seeded_catalog_matches_the_application(migrations_url: str) -> None:
    """The migration freezes the catalog; a catalog change in code needs a new migration."""
    _alembic(migrations_url, "upgrade", "head")
    engine = create_engine(migrations_url)
    try:
        with engine.connect() as connection:
            permissions = set(connection.execute(text("SELECT resource, action, label, description FROM permissions")))
            roles = set(
                connection.execute(
                    text("SELECT key, name, description FROM roles WHERE is_system AND organization_id IS NULL")
                )
            )
            links = set(
                connection.execute(
                    text(
                        "SELECT r.key, p.resource || '.' || p.action FROM role_permissions rp "
                        "JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id"
                    )
                )
            )
    finally:
        engine.dispose()
    assert permissions == {(p.resource, p.action, p.label, p.description) for p in PERMISSIONS}
    assert roles == {(role.key, role.name, role.description) for role in SYSTEM_ROLES}
    assert links == {(role.key, name) for role in SYSTEM_ROLES for name in role.permissions}


def test_auto_created_applications_get_publish_any(migrations_url: str) -> None:
    """0004 opens publishing and commands only for applications still exactly as a Deploy created them."""
    _alembic(migrations_url, "upgrade", "head")
    _alembic(migrations_url, "downgrade", "0003_assistant_connected")
    auto = (
        '{"publish": ["%s.**"], "subscribe": ["%s.**"], "read": ["%s.**"], '
        '"receive_commands": false, "send_commands": []}'
    )
    note = "Created automatically when this app was deployed."
    engine = create_engine(migrations_url)
    try:
        with engine.begin() as connection:
            user = connection.execute(
                text(
                    "INSERT INTO users (id, email, full_name, password_hash) "
                    "VALUES (gen_random_uuid(), 'm0004@example.com', 'm', 'x') RETURNING id"
                )
            ).scalar_one()
            org = connection.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, created_by_user_id) "
                    "VALUES (gen_random_uuid(), 'm', 'm-0004', :user) RETURNING id"
                ),
                {"user": user},
            ).scalar_one()
            for slug, description, permissions in [
                ("auto", note, auto % ("auto", "auto", "auto")),
                ("edited", note, auto.replace('"read": ["%s.**"]', '"read": []') % ("edited", "edited")),
                ("manual", None, auto % ("manual", "manual", "manual")),
            ]:
                connection.execute(
                    text(
                        "INSERT INTO applications (id, organization_id, slug, name, description, permissions) "
                        "VALUES (gen_random_uuid(), :org, :slug, :slug, :description, CAST(:permissions AS jsonb))"
                    ),
                    {"org": org, "slug": slug, "description": description, "permissions": permissions},
                )
        _alembic(migrations_url, "upgrade", "head")
        with engine.connect() as connection:
            opened = {
                slug: (any_, receives)
                for slug, any_, receives in connection.execute(
                    text(
                        "SELECT slug, coalesce((permissions->>'publish_any')::boolean, false), "
                        "(permissions->>'receive_commands')::boolean "
                        "FROM applications WHERE organization_id = :org"
                    ),
                    {"org": org},
                ).all()
            }
    finally:
        engine.dispose()
    assert opened == {"auto": (True, True), "edited": (False, False), "manual": (False, False)}

    # Downgrading drops the key the previous schema would refuse.
    _alembic(migrations_url, "downgrade", "0003_assistant_connected")
    engine = create_engine(migrations_url)
    try:
        with engine.connect() as connection:
            query = text("SELECT count(*) FROM applications WHERE permissions ? 'publish_any'")
            left = connection.execute(query).scalar()
    finally:
        engine.dispose()
    assert left == 0
    _alembic(migrations_url, "upgrade", "head")
