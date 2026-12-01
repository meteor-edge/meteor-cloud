# MeteorCloud A/B image on Kairos (optional engine; Mender is the default).
# docs/fleet/os-updates.md, "Kairos". Built by scripts/os-image/build-kairos.sh:
#
#   docker build --build-arg KAIROS_BASE=... --build-arg ARTIFACT_NAME=meteor-os-2.0 \
#     -f packaging/os-image/kairos/Dockerfile -t <registry>/<namespace>/meteor-os:2.0 .
#
# Push the image to the organization's MeteorCloud registry and add an os_update
# version of the pushed artifact with engine kairos. Kairos supports Raspberry Pi 3 and 4
# (not 5) and x86_64. KAIROS_BASE is required: a Kairos "core" image (no k3s)
# for the board, pinned to an exact tag and digest, e.g.
# quay.io/kairos/debian:<release>-core-arm64-rpi4-<kairos version>@sha256:...
# (see https://kairos.io/docs/reference/image_matrix/).
ARG KAIROS_BASE
FROM ${KAIROS_BASE}

ARG ARTIFACT_NAME
ARG VERSION=""
ARG BOARD=raspberrypi4_64
# The static meteorcli for the image's architecture (make agent-go-build).
ARG METEORCLI_BIN=bin/meteorcli-linux-arm64
# Values go into os-image.json as they are: only characters JSON keeps, on
# one line (grep matches line by line, so a newline is refused first).
RUN [ "$(printf '%s%s%s' "${ARTIFACT_NAME}" "${VERSION}" "${BOARD}" | wc -l)" -eq 0 ] \
 && echo "${ARTIFACT_NAME}" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$' \
 && { [ -z "${VERSION}" ] || echo "${VERSION}" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$'; } \
 && echo "${BOARD}" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'

# Docker for app workloads (Kairos core images have no container engine for apps).
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker.io \
 && rm -rf /var/lib/apt/lists/*

# meteorcli: the seed copy (the persistent /usr/local/bin/meteorcli is made from
# it on first boot), its units, users and directories.
COPY ${METEORCLI_BIN} /usr/lib/meteorcli/meteorcli
COPY packaging/meteorcli.service packaging/meteorcli-helper.service packaging/meteorcli-helper.socket \
     packaging/meteorcli-os-guard.service /etc/systemd/system/
COPY packaging/sysusers.d/meteorcli.conf /usr/lib/sysusers.d/meteorcli.conf
COPY packaging/tmpfiles.d/meteorcli.conf /usr/lib/tmpfiles.d/meteorcli.conf
COPY packaging/os-image/kairos/oem/90_meteor.yaml /system/oem/90_meteor.yaml
RUN chmod 0755 /usr/lib/meteorcli/meteorcli \
 && systemd-sysusers /usr/lib/sysusers.d/meteorcli.conf \
 && systemctl enable meteorcli-helper.socket meteorcli.service meteorcli-os-guard.service docker.service

# The image describes itself: its presence makes the agent take OS updates.
RUN printf '{"engine":"kairos","artifact_name":"%s","version":"%s","board":"%s"}\n' \
      "${ARTIFACT_NAME}" "${VERSION}" "${BOARD}" > /usr/lib/meteorcli/os-image.json

# An OS image, not a service container: there is nothing to health-check here
# (the agent's verification gate checks the booted OS), and it runs as root
# because it is the root filesystem whose systemd starts as PID 1; meteorcli
# runs as its own user (User= in meteorcli.service).
HEALTHCHECK NONE
# trivy:ignore:DS-0002
USER root
