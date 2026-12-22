# Build context: src/control-plane, with the repository's docs/ and contracts/ as named contexts:
#   docker build --build-context docs=docs --build-context contracts=contracts src/control-plane
FROM python:3.15-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev openssh-client \
    && rm -rf /var/lib/apt/lists/*

# Passwd entry for the Helm chart's runAsUser 10001: ssh (browser SSH) needs one.
RUN groupadd -g 10001 meteorcloud && useradd -u 10001 -g 10001 -m -s /usr/sbin/nologin meteorcloud

COPY pyproject.toml README.md ./
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./

RUN pip install --no-cache-dir .

# What the AI assistant searches (app/assistant/docs_index.py).
COPY --from=docs . /docs
COPY --from=contracts . /contracts

EXPOSE 8000

# WEB_CONCURRENCY=1 keeps a single process. A higher value starts that many workers.
# See docs/capacity.md. `make dev` overrides this command and stays on --reload.
CMD ["sh", "-c", "workers=\"${WEB_CONCURRENCY:-1}\"; case \"$workers\" in ''|*[!0-9]*) workers=1;; esac; if [ \"$workers\" -le 1 ]; then exec uvicorn app.main:app --host 0.0.0.0 --port 8000; else exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers \"$workers\"; fi"]
