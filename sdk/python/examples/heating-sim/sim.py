"""Heating energy simulator: one heat pump per device, published with the MeteorCloud SDK.

Each token file in ./tokens (made by setup.sh) is a device-scoped credential of the
"heating-sim" application, so every message is attributed to that device. One thread per
device runs a small thermal model of a house and publishes "heating.metrics" every
PUBLISH_INTERVAL_SECONDS, plus "heating.events" when the compressor starts or stops.

    python sim.py                  # all devices, until Ctrl+C
    python sim.py --devices 2      # the first two
    python sim.py --backfill 24    # first publish the last 24 hours, then run live
    FAULT=1 python sim.py          # device 5 overheats all the time

Uses only the SDK and the standard library.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import logging
import math
import os
import random
import signal
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from meteorcloud import Config, Message, MeteorClient, MeteorCloudError

log = logging.getLogger("heating-sim")

METRICS = "heating.metrics"
EVENTS = "heating.events"
HERE = Path(__file__).resolve().parent
# Message ids are derived from device and time, so publishing the same history twice stores it once.
ID_NAMESPACE = uuid.UUID("6f1c2d6e-3b0a-4c55-9a43-0e4d1f7c8a21")
FAULT_DEVICE = 4  # the fifth device
HYSTERESIS_C = 0.4
COP = 3.0  # heat out per kW of electricity
BACKFILL_BATCH = 500  # one publish request carries at most 500 messages


@dataclasses.dataclass
class House:
    """What makes each device different. Derived from its id, so a device keeps its character."""

    setpoint_c: float  # the compressor starts below setpoint - hysteresis, stops above + hysteresis
    rated_kw: float  # electrical power of the heat pump at full load
    flow_target_c: float  # supply temperature the heat pump heats towards
    loss_kw_per_k: float  # heat loss of the house per kelvin indoor-outdoor difference
    capacity_kwh_per_k: float  # thermal mass
    outdoor_mean_c: float
    outdoor_swing_c: float
    phase_split: tuple[float, float, float]
    faulty: bool

    @classmethod
    def for_device(cls, device_id: str, index: int) -> House:
        rnd = random.Random(int(hashlib.sha256(device_id.encode()).hexdigest(), 16))
        split = [rnd.uniform(0.8, 1.2) for _ in range(3)]
        return cls(
            setpoint_c=round(19 + 3 * index / 4 + rnd.uniform(-0.2, 0.2), 1),  # 19 to 22 across the five
            rated_kw=round(rnd.uniform(2.0, 6.0), 1),
            flow_target_c=round(rnd.uniform(35, 55), 1),
            loss_kw_per_k=rnd.uniform(0.12, 0.25),
            capacity_kwh_per_k=rnd.uniform(2.5, 4.5),
            outdoor_mean_c=rnd.uniform(-1, 6),
            outdoor_swing_c=rnd.uniform(3, 7),
            phase_split=tuple(s / sum(split) for s in split),  # type: ignore[arg-type]
            faulty=index == FAULT_DEVICE,
        )


class HeatPump:
    """State of one device's heating, advanced in steps of simulated time."""

    def __init__(self, device_id: str, index: int, start: datetime, force_fault: bool) -> None:
        self.device_id = device_id
        self.house = House.for_device(device_id, index)
        self.rnd = random.Random(f"{device_id}-{start.isoformat()}")
        self.force_fault = force_fault and self.house.faulty
        self.time = start
        self.room_c = self.house.setpoint_c + self.rnd.uniform(-0.6, 0.6)
        self.flow_c = self.room_c + 3
        self.heating = self.room_c < self.house.setpoint_c
        self.fault = self.force_fault
        self.energy_kwh = round(self.rnd.uniform(800, 6000), 3)
        self.power_w = 50

    def outdoor_c(self, at: datetime) -> float:
        """A slow daily wave: coldest around 05:00 UTC, warmest around 17:00."""
        hours = at.hour + at.minute / 60 + at.second / 3600
        wave = math.sin(2 * math.pi * (hours - 11) / 24)
        return self.house.outdoor_mean_c + self.house.outdoor_swing_c * wave

    def step(self, at: datetime) -> tuple[dict, str | None]:
        """Advance to ``at``; returns the reading and "compressor_start"/"compressor_stop" or None."""
        dt_s = max(1.0, (at - self.time).total_seconds())
        dt_h = dt_s / 3600
        self.time = at
        house = self.house
        outdoor = self.outdoor_c(at) + self.rnd.gauss(0, 0.15)

        if house.faulty and not self.force_fault:
            # A fault starts now and then and lasts a while: about 10 % of the time overall.
            if self.fault and self.rnd.random() < min(1.0, dt_s / 900):
                self.fault = False
            elif not self.fault and self.rnd.random() < min(1.0, dt_s / 8100):
                self.fault = True

        was_heating = self.heating
        if self.fault:
            self.heating = True  # a stuck control keeps the compressor running
        elif self.room_c < house.setpoint_c - HYSTERESIS_C:
            self.heating = True
        elif self.room_c > house.setpoint_c + HYSTERESIS_C:
            self.heating = False

        if self.heating:
            # Colder outside: the compressor runs harder.
            load = 0.6 + 0.4 * min(1.0, max(0.0, (15 - outdoor) / 20))
            power_kw = min(6.0, max(2.0, house.rated_kw * load * self.rnd.uniform(0.95, 1.05)))
            if self.fault:
                # Circulation pump failed: the water overheats and little heat reaches the rooms.
                self.flow_c += (78.0 - self.flow_c) * (1 - math.exp(-dt_s / 600))
                return_c = self.room_c + 3 * self.rnd.uniform(0.8, 1.2)
                heat_in_kw = power_kw * COP * 0.2
            else:
                self.flow_c += (house.flow_target_c - self.flow_c) * (1 - math.exp(-dt_s / 600))
                return_c = self.flow_c - (4 + 4 * load) * self.rnd.uniform(0.9, 1.1)
                heat_in_kw = power_kw * COP
        else:
            power_kw = 0.05 * self.rnd.uniform(0.8, 1.2)  # controller and circulation pump
            self.flow_c += (self.room_c + 2 - self.flow_c) * (1 - math.exp(-dt_s / 1800))
            return_c = self.flow_c - 1.5 * self.rnd.uniform(0.8, 1.2)
            heat_in_kw = 0.0
        loss_kw = house.loss_kw_per_k * (self.room_c - outdoor)
        self.room_c += (heat_in_kw - loss_kw) * dt_h / house.capacity_kwh_per_k

        self.power_w = round(power_kw * 1000)
        self.energy_kwh = round(self.energy_kwh + self.power_w / 1000 * dt_h, 3)
        l1 = round(self.power_w * house.phase_split[0])
        l2 = round(self.power_w * house.phase_split[1])
        reading = {
            "flow_temperature_c": round(self.flow_c, 2),
            "return_temperature_c": round(max(return_c, self.room_c), 2),
            "room_temperature_c": round(self.room_c, 2),
            "outdoor_temperature_c": round(outdoor, 2),
            "power_kw": self.power_w / 1000,
            "energy_kwh": self.energy_kwh,
            "heating": self.heating,
            # Whole watts that add up to power_kw exactly.
            "phases": {"l1": l1, "l2": l2, "l3": self.power_w - l1 - l2},
        }
        change = None if self.heating == was_heating else ("compressor_start" if self.heating else "compressor_stop")
        return reading, change


def message_id(device_id: str, stream: str, at: datetime) -> str:
    return str(uuid.uuid5(ID_NAMESPACE, f"{device_id}/{stream}/{at.isoformat(timespec='seconds')}"))


class Device(threading.Thread):
    def __init__(self, token_file: Path, index: int, args: argparse.Namespace, stop: threading.Event) -> None:
        super().__init__(name=token_file.stem[:8], daemon=True)
        self.device_id = token_file.stem
        self.index = index
        self.args = args
        self.stop = stop
        config = Config.from_env(endpoint=args.endpoint)
        # The token comes from this device's file, even when METEORCLOUD_TOKEN is set.
        self.client = MeteorClient(dataclasses.replace(config, token=None, token_file=str(token_file)))
        self.seq = 0

    def run(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        start = now - timedelta(hours=self.args.backfill) if self.args.backfill else now
        pump = HeatPump(self.device_id, self.index, start, force_fault=self.args.fault)
        log.info(
            "device %s: setpoint %.1f °C, heat pump %.1f kW, flow %.0f °C%s",
            self.device_id, pump.house.setpoint_c, pump.house.rated_kw, pump.house.flow_target_c,
            " (fault mode)" if pump.house.faulty else "",
        )
        if self.args.backfill:
            self.backfill(pump, now)
        while not self.stop.wait(self.args.interval):
            at = datetime.now(timezone.utc).replace(microsecond=0)
            reading, change = pump.step(at)
            try:
                self.client.telemetry.publish(
                    METRICS, reading, time=at, seq=self.seq, id=message_id(self.device_id, METRICS, at)
                )
                if change:
                    self.client.events.publish(
                        EVENTS, {"type": change}, type=change, time=at, id=message_id(self.device_id, EVENTS, at)
                    )
                    log.info("device %s: %s", self.device_id, change)
                self.seq += 1
            except MeteorCloudError as error:
                # publish() has already retried; log and keep simulating.
                log.warning("device %s: reading not stored: %s (%s)", self.device_id, error, error.code)
                continue
            log.info(
                "device %s: flow %.1f °C, room %.1f °C, %.2f kW%s",
                self.device_id, reading["flow_temperature_c"], reading["room_temperature_c"],
                reading["power_kw"], " FAULT" if pump.fault else "",
            )

    def backfill(self, pump: HeatPump, until: datetime) -> None:
        """Past readings with their own times, so charts have history at once."""
        step = timedelta(seconds=self.args.backfill_step)
        metrics: list[Message] = []
        events: list[Message] = []
        at = pump.time + step
        while at <= until and not self.stop.is_set():
            reading, change = pump.step(at)
            metrics.append(Message(reading, time=at, seq=self.seq, id=message_id(self.device_id, METRICS, at)))
            self.seq += 1
            if change:
                event_id = message_id(self.device_id, EVENTS, at)
                events.append(Message({"type": change}, type=change, time=at, id=event_id))
            if len(metrics) >= BACKFILL_BATCH:
                self.send(metrics, events)
                metrics, events = [], []
            at += step
        self.send(metrics, events)
        log.info("device %s: backfilled %s hours", self.device_id, self.args.backfill)

    def send(self, metrics: list[Message], events: list[Message]) -> None:
        for stream, items, kind in ((METRICS, metrics, self.client.telemetry), (EVENTS, events, self.client.events)):
            if not items:
                continue
            try:
                failed = [r for r in kind.publish_many(stream, items) if not r.ok]
            except MeteorCloudError as error:
                log.warning("device %s: backfill of %d %s not stored: %s", self.device_id, len(items), stream, error)
                continue
            if failed:
                log.warning("device %s: %d of %d %s rejected", self.device_id, len(failed), len(items), stream)

    def close(self) -> None:
        self.client.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--devices", type=int, default=None, help="run only the first N devices")
    parser.add_argument("--backfill", type=float, default=0, metavar="HOURS", help="publish this much history first")
    parser.add_argument("--backfill-step", type=int, default=60, metavar="SECONDS", help="spacing of past readings")
    parser.add_argument("--tokens", type=Path, default=Path(os.environ.get("TOKENS_DIR", HERE / "tokens")))
    args = parser.parse_args()
    args.endpoint = os.environ.get("METEORCLOUD_ENDPOINT", "http://localhost:8082")
    args.interval = float(os.environ.get("PUBLISH_INTERVAL_SECONDS", "10"))
    args.fault = os.environ.get("FAULT", "").lower() in ("1", "true", "yes")
    if not 0 <= args.backfill <= 24 * 29:
        parser.error("--backfill is 0 to 696 hours (the data API refuses readings older than 30 days)")
    return args


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = parse_args()
    token_files = sorted(args.tokens.glob("*.token"))[: args.devices]
    if not token_files:
        log.error("no token files in %s: run ./setup.sh first", args.tokens)
        return 1
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    devices = [Device(path, index, args, stop) for index, path in enumerate(token_files)]
    log.info("simulating %d device(s), publishing to %s every %s s", len(devices), args.endpoint, args.interval)
    for device in devices:
        device.start()
    try:
        while not stop.wait(0.5):
            if not any(device.is_alive() for device in devices):
                break
    finally:
        stop.set()
        log.info("stopping")
        for device in devices:
            device.join(timeout=args.interval + 5)
            device.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
