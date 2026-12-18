# Build from sdk/python so the SDK of this checkout is installed:
#   docker build -f examples/heating-sim/Dockerfile -t heating-sim:dev .   (in sdk/python)
# or `docker compose up --build` in this folder.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 TOKENS_DIR=/tokens
WORKDIR /app
COPY pyproject.toml README.md /sdk/
COPY src /sdk/src
RUN pip install --no-cache-dir /sdk && rm -rf /sdk
COPY examples/heating-sim/sim.py .
# No token in the image: mount the folder setup.sh wrote, read-only, at /tokens.
USER 1000
ENTRYPOINT ["python", "sim.py"]
