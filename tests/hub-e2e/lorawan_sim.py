"""A simulated LoRaWAN gateway and sensor for the MeteorHub ChirpStack end to end test.

It signs in to ChirpStack's API (grpc-web, as its web page does), adds a gateway,
a device profile with a small JavaScript decoder, an application and an ABP
device, then sends the sensor's uplinks as the gateway would: Semtech UDP
PUSH_DATA to the gateway bridge. The frames are real LoRaWAN 1.0.3 frames
(encrypted payload, MIC), so ChirpStack handles them as from a real device.

Settings (environment): CHIRPSTACK_API (http://chirpstack:8080), CHIRPSTACK_PASSWORD,
GATEWAY_BRIDGE (gateway-bridge:1700), UPLINKS (5), INTERVAL (3 seconds).
Needs chirpstack-api, protobuf and googleapis-common-protos (requirements.txt).
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import time
import types
import urllib.request

# The API package imports its gRPC stubs; only the messages are used here (grpc-web over HTTP).
sys.modules.setdefault("grpc", types.ModuleType("grpc"))
sys.modules["grpc"].__version__ = "0"

from chirpstack_api.api import (  # noqa: E402
    application_pb2,
    device_pb2,
    device_profile_pb2,
    gateway_pb2,
    internal_pb2,
    tenant_pb2,
)
from chirpstack_api.common import common_pb2  # noqa: E402

API = os.environ.get("CHIRPSTACK_API", "http://chirpstack:8080")
PASSWORD = os.environ["CHIRPSTACK_PASSWORD"]
BRIDGE_HOST, BRIDGE_PORT = os.environ.get("GATEWAY_BRIDGE", "gateway-bridge:1700").split(":")
UPLINKS = int(os.environ.get("UPLINKS", "5"))
INTERVAL = float(os.environ.get("INTERVAL", "3"))

GATEWAY_ID = "0016c001ff10a001"
DEV_EUI = "70b3d57ed0000001"
DEV_ADDR = bytes.fromhex("26011f01")
NWK_S_KEY = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
APP_S_KEY = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
DECODER = """
function decodeUplink(input) {
  return { data: { temperature: ((input.bytes[0] << 8) | input.bytes[1]) / 10, humidity: input.bytes[2] } };
}
"""

# --- AES-128 (encryption only: LoRaWAN needs it for the payload cipher and the MIC) ---

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0b7fd9326363ff7cc34a5e5f171d8311504"
    "c723c31896059a071280e2eb27b27509832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cfd0ef"
    "aafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2cd0c13ec5f974417c4a77e3d645d197360814f"
    "dc222a908846eeb814de5e0bdbe0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08ba78252e"
    "1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9ee1f8981169d98e949b1e87e9ce5528df8ca1890dbf"
    "e6426841992d0fb054bb16"
)


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _expand(key: bytes) -> list[list[int]]:
    words = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        word = list(words[i - 1])
        if i % 4 == 0:
            word = [_SBOX[b] for b in word[1:] + word[:1]]
            word[0] ^= rcon
            rcon = _xtime(rcon)
        words.append([a ^ b for a, b in zip(words[i - 4], word, strict=True)])
    return [sum(words[r * 4 : r * 4 + 4], []) for r in range(11)]


def aes_encrypt(key: bytes, block: bytes) -> bytes:
    keys = _expand(key)
    state = [b ^ k for b, k in zip(block, keys[0], strict=True)]
    for rnd in range(1, 11):
        state = [_SBOX[b] for b in state]
        state = [state[(i + 4 * (i % 4)) % 16] for i in range(16)]  # ShiftRows (column-major)
        if rnd != 10:
            mixed = []
            for c in range(4):
                a = state[4 * c : 4 * c + 4]
                t = a[0] ^ a[1] ^ a[2] ^ a[3]
                mixed += [a[i] ^ t ^ _xtime(a[i] ^ a[(i + 1) % 4]) for i in range(4)]
            state = mixed
        state = [b ^ k for b, k in zip(state, keys[rnd], strict=True)]
    return bytes(state)


def aes_cmac(key: bytes, message: bytes) -> bytes:
    def double(block: bytes) -> bytes:
        value = int.from_bytes(block, "big") << 1
        if block[0] & 0x80:
            value ^= 0x87
        return (value & ((1 << 128) - 1)).to_bytes(16, "big")

    k1 = double(aes_encrypt(key, bytes(16)))
    k2 = double(k1)
    blocks = [message[i : i + 16] for i in range(0, len(message), 16)] or [b""]
    last = blocks[-1]
    if len(last) == 16:
        last = bytes(a ^ b for a, b in zip(last, k1, strict=True))
    else:
        padded = last + b"\x80" + bytes(15 - len(last))
        last = bytes(a ^ b for a, b in zip(padded, k2, strict=True))
    state = bytes(16)
    for block in blocks[:-1] + [last]:
        state = aes_encrypt(key, bytes(a ^ b for a, b in zip(state, block, strict=True)))
    return state


def uplink_frame(f_cnt: int, f_port: int, payload: bytes) -> bytes:
    """An unconfirmed LoRaWAN 1.0.x data uplink."""
    addr = DEV_ADDR[::-1]  # little endian on air
    stream = b""
    for i in range((len(payload) + 15) // 16):
        a = b"\x01" + bytes(4) + b"\x00" + addr + struct.pack("<I", f_cnt) + b"\x00" + bytes([i + 1])
        stream += aes_encrypt(APP_S_KEY, a)
    encrypted = bytes(p ^ s for p, s in zip(payload, stream, strict=False))  # the key stream is whole blocks
    message = b"\x40" + addr + b"\x00" + struct.pack("<H", f_cnt & 0xFFFF) + bytes([f_port]) + encrypted
    b0 = b"\x49" + bytes(4) + b"\x00" + addr + struct.pack("<I", f_cnt) + b"\x00" + bytes([len(message)])
    return message + aes_cmac(NWK_S_KEY, b0 + message)[:4]


# --- ChirpStack API over grpc-web ---


def call(method: str, request, reply_type, token: str | None = None):
    body = request.SerializeToString()
    headers = {"content-type": "application/grpc-web+proto", "x-grpc-web": "1"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{API}/{method}", data=b"\x00" + struct.pack(">I", len(body)) + body, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as response:
        data = response.read()
        status = response.headers.get("grpc-status")
    message, trailers, offset = b"", b"", 0
    while offset + 5 <= len(data):
        flag, size = data[offset], struct.unpack(">I", data[offset + 1 : offset + 5])[0]
        chunk = data[offset + 5 : offset + 5 + size]
        offset += 5 + size
        if flag & 0x80:
            trailers += chunk
        else:
            message = chunk
    if status is None:
        status = dict(
            line.split(":", 1) for line in trailers.decode().split("\r\n") if ":" in line
        ).get("grpc-status", "0").strip()
    if status != "0":
        raise RuntimeError(f"{method}: grpc-status {status} {trailers!r}")
    reply = reply_type()
    reply.ParseFromString(message)
    return reply


def wait_for_api() -> str:
    deadline = time.monotonic() + 240
    while True:
        try:
            login = call(
                "api.InternalService/Login",
                internal_pb2.LoginRequest(email="admin", password=PASSWORD),
                internal_pb2.LoginResponse,
            )
            return login.jwt
        except Exception as exc:  # not up yet, or the password not set yet
            if time.monotonic() > deadline:
                raise
            print(f"waiting for ChirpStack: {exc}", flush=True)
            time.sleep(3)


def provision(token: str) -> None:
    tenants = call(
        "api.TenantService/List", tenant_pb2.ListTenantsRequest(limit=10), tenant_pb2.ListTenantsResponse, token
    )
    tenant = tenants.result[0].id
    call(
        "api.GatewayService/Create",
        gateway_pb2.CreateGatewayRequest(
            gateway=gateway_pb2.Gateway(gateway_id=GATEWAY_ID, name="sim-gateway", tenant_id=tenant, stats_interval=30)
        ),
        _Empty,
        token,
    )
    profile = call(
        "api.DeviceProfileService/Create",
        device_profile_pb2.CreateDeviceProfileRequest(
            device_profile=device_profile_pb2.DeviceProfile(
                tenant_id=tenant,
                name="Simulated climate sensor",
                region=common_pb2.Region.EU868,
                mac_version=common_pb2.MacVersion.LORAWAN_1_0_3,
                reg_params_revision=common_pb2.RegParamsRevision.A,
                adr_algorithm_id="default",
                payload_codec_runtime=device_profile_pb2.CodecRuntime.JS,
                payload_codec_script=DECODER,
                uplink_interval=60,
                supports_otaa=False,
                abp_rx1_delay=1,
                abp_rx2_dr=0,
                abp_rx2_freq=869525000,
            )
        ),
        device_profile_pb2.CreateDeviceProfileResponse,
        token,
    )
    application = call(
        "api.ApplicationService/Create",
        application_pb2.CreateApplicationRequest(
            application=application_pb2.Application(name="climate", tenant_id=tenant)
        ),
        application_pb2.CreateApplicationResponse,
        token,
    )
    call(
        "api.DeviceService/Create",
        device_pb2.CreateDeviceRequest(
            device=device_pb2.Device(
                dev_eui=DEV_EUI,
                name="cold-room-1",
                application_id=application.id,
                device_profile_id=profile.id,
                skip_fcnt_check=True,
            )
        ),
        _Empty,
        token,
    )
    call(
        "api.DeviceService/Activate",
        device_pb2.ActivateDeviceRequest(
            device_activation=device_pb2.DeviceActivation(
                dev_eui=DEV_EUI,
                dev_addr=DEV_ADDR.hex(),
                app_s_key=APP_S_KEY.hex(),
                nwk_s_enc_key=NWK_S_KEY.hex(),
                s_nwk_s_int_key=NWK_S_KEY.hex(),
                f_nwk_s_int_key=NWK_S_KEY.hex(),
            )
        ),
        _Empty,
        token,
    )


class _Empty:
    """google.protobuf.Empty without importing it: nothing to parse."""

    def ParseFromString(self, data: bytes) -> None:  # noqa: N802 (protobuf's name)
        return None


def send_uplinks() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    address = (socket.gethostbyname(BRIDGE_HOST), int(BRIDGE_PORT))
    for f_cnt in range(1, UPLINKS + 1):
        temperature = 40 + f_cnt  # 4.1 °C, 4.2 °C, ...
        frame = uplink_frame(f_cnt, 1, struct.pack(">HB", temperature, 60 + f_cnt))
        rxpk = {
            "tmst": int(time.monotonic() * 1e6) & 0xFFFFFFFF,
            "chan": 0, "rfch": 0, "freq": 868.1, "stat": 1, "modu": "LORA", "datr": "SF7BW125", "codr": "4/5",
            "rssi": -57, "lsnr": 9.5, "size": len(frame), "data": base64.b64encode(frame).decode(),
        }
        packet = b"\x02" + os.urandom(2) + b"\x00" + bytes.fromhex(GATEWAY_ID) + json.dumps({"rxpk": [rxpk]}).encode()
        sock.sendto(packet, address)
        print(f"uplink {f_cnt} sent", flush=True)
        time.sleep(INTERVAL)


def main() -> None:
    # FIPS-197 C.1: the cipher is right before anything is sent.
    assert aes_encrypt(bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff")).hex() == (
        "69c4e0d86a7b0430d8cdb78070b4c55a"
    )
    # RFC 4493, example 1: the MIC.
    assert aes_cmac(bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"), b"").hex() == "bb1d6929e95937287fa37d129b756746"
    token = wait_for_api()
    provision(token)
    print("provisioned", flush=True)
    send_uplinks()
    print("done", flush=True)
    time.sleep(3600)  # stays up for the test's logs


if __name__ == "__main__":
    main()
