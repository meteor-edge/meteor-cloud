# Build context: src/device-plane/hub-images/tb-gateway
# The ThingsBoard IoT gateway as a MeteorHub app (catalog app thingsboard-gateway):
# the official image, unmodified, plus the Modbus libraries it would otherwise pip
# install at runtime, and a start script that copies the platform's read-only config.
FROM thingsboard/tb-gateway:3.8.6@sha256:c65e4df3024f70218b258e1474748bee753365b1e3741ef162df988f0fe7f753
COPY requirements.txt /tmp/meteor-requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/meteor-requirements.txt \
    && rm /tmp/meteor-requirements.txt \
    && python -c "import pymodbus, serial, serial_asyncio" \
    && useradd --uid 10001 --gid 0 --groups dialout --no-create-home meteor \
    && mkdir -p /thingsboard_gateway/config /thingsboard_gateway/extensions /thingsboard_gateway/logs \
    && chown -R 10001:0 /thingsboard_gateway/config /thingsboard_gateway/extensions \
        /thingsboard_gateway/logs /thingsboard_gateway/storage \
    && ln -s /thingsboard_gateway/logs /logs
COPY meteor-start.sh /meteor-start.sh
# Not root: the gateway only writes its config, extensions, logs and storage folders.
# It logs to ./logs from /, so /logs points at the logs volume.
# dialout opens serial ports (Modbus RTU) that the device passes in.
USER 10001
ENTRYPOINT ["/meteor-start.sh"]
CMD []
