# Control plane (Python, package `app`)

- One folder per domain under `app/`. Keep routers thin, put the logic beside them, and register routers in `app/main.py`.
- Vendor systems (MQTT broker, Redis, S3, Mender, …) sit behind a port in `app/ports/`, with the adapter in `app/adapters/` chosen by config. Domain services never import vendor clients. PostgreSQL/SQLAlchemy is used directly: no generic `DatabaseProvider`. Don't add ports or adapters for products that aren't used yet.
- Migrations: Alembic in `alembic/versions/`. The chain starts at `0001_initial`. A schema change adds the next revision `NNNN_<what>.py` with `down_revision` set to the current head. If an old local database won't start after a branch switch, see `docs/development.md` ("Local database from before the migration squash").
- Tests: `make backend-test` (start PostgreSQL first with `make dev`). Tests use a sibling `*_test` database (`TEST_DATABASE_URL` must end in `_test`), never the app DB. For one file, run `python -m pytest -q tests/<file>.py` here.
- CI runs `ruff check .`, not `ruff format`. Don't reformat files you didn't change. Run `make check-plane-imports` when imports between planes change.
