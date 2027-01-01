# Build context: src/device-plane/bridge
# MeteorCloud Bridge: the MeteorHub app that forwards the device's local broker to MeteorCloud.
# The builder runs on the build machine and cross-compiles, so arm images build fast.
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd ./cmd
COPY internal ./internal
ARG VERSION=dev
ARG TARGETOS TARGETARCH TARGETVARIANT
RUN GOOS=$TARGETOS GOARCH=$TARGETARCH GOARM=${TARGETVARIANT#v} CGO_ENABLED=0 go build -trimpath -ldflags="-s -w -X main.version=${VERSION}" -o /out/meteor-bridge ./cmd/meteor-bridge

# The user and its folder; made on the build machine, so no foreign binary runs (no QEMU needed).
FROM --platform=$BUILDPLATFORM alpine:3.25 AS root
RUN adduser -D -H -u 10001 bridge && mkdir -p /spool

FROM alpine:3.25
COPY --from=root /etc/passwd /etc/group /etc/shadow /etc/
COPY --from=root --chown=10001:10001 /spool /var/lib/meteor-bridge
COPY --from=build /out/meteor-bridge /usr/local/bin/meteor-bridge
USER 10001
# The spool: mount a named volume here so data survives restarts and updates.
VOLUME /var/lib/meteor-bridge
# 8080: /healthz and /status, for the container health check only (never published).
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --retries=4 CMD ["meteor-bridge", "healthcheck"]
ENTRYPOINT ["meteor-bridge"]
