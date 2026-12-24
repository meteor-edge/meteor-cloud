# Build context: src/device-plane/hub-images/tb-gateway
# The ThingsBoard IoT gateway as a MeteorHub app (catalog app thingsboard-gateway):
# the official image, unmodified, plus the Modbus libraries it would otherwise pip
# install at runtime, and a start script that copies the platform's read-only config.
# Everything is prepared on the build machine and copied: the libraries are pure Python, so
# building for ARM needs no QEMU.
FROM --platform=$BUILDPLATFORM thingsboard/tb-gateway:3.8.6@sha256:c65e4df3024f70218b258e1474748bee753365b1e3741ef162df988f0fe7f753 AS build
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps --target /libraries -r /tmp/requirements.txt \
    && PYTHONPATH=/libraries python -c "import pymodbus, serial, serial_asyncio" \
    && useradd --uid 10001 --gid 0 --groups dialout --no-create-home meteor \
    && mkdir -p /folders/logs \
    && cd /thingsboard_gateway && cp -a config extensions storage /folders/ \
    && mkdir /links && ln -s /thingsboard_gateway/logs /links/logs

FROM thingsboard/tb-gateway:3.8.6@sha256:c65e4df3024f70218b258e1474748bee753365b1e3741ef162df988f0fe7f753
COPY --from=build /libraries /opt/meteor/libraries
# "." is upstream's own value.
ENV PYTHONPATH=.:/opt/meteor/libraries
COPY --from=build /etc/passwd /etc/group /etc/shadow /etc/
COPY --from=build --chown=10001:0 /folders/ /thingsboard_gateway/
COPY --from=build /links/ /
COPY meteor-start.sh /meteor-start.sh
# Not root: the gateway only writes its config, extensions, logs and storage folders.
# It logs to ./logs from /, so /logs points at the logs volume.
# dialout opens serial ports (Modbus RTU) that the device passes in.
USER 10001
ENTRYPOINT ["/meteor-start.sh"]
CMD []
