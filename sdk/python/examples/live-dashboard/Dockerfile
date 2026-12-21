# Build from sdk/python so the SDK in this checkout is installed:
#   docker build -f examples/live-dashboard/Dockerfile -t live-dashboard:1.0.0 sdk/python
# Push it to your organization's registry and it becomes a Docker artifact (see README.md).
FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md /sdk/
COPY src /sdk/src
COPY examples/live-dashboard/requirements.txt .
RUN pip install --no-cache-dir /sdk -r requirements.txt && rm -rf /sdk
COPY examples/live-dashboard/app.py ./
COPY examples/live-dashboard/static ./static
# No token and no endpoint in the image: MeteorCloud provides both when it starts the container.
USER 1000
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"
CMD ["python", "app.py"]
