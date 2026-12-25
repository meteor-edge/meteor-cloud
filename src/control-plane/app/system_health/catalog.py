"""The services of an installation, in words a non-technical reader understands.

``name``, ``description`` and ``impact`` are shown on the console's System health page.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Service:
    key: str  # also the probe's name (app/adapters/service_probes.py)
    technical_name: str
    name: str
    description: str
    impact: str
    # Compose profile that starts it, for services whose address is always set there. Silent and
    # not in COMPOSE_PROFILES: switched off, not broken.
    profile: str | None = None
    # Not in use means something else does its work: leave it out instead of calling it off.
    hide_unused: bool = False


SERVICES: tuple[Service, ...] = (
    Service(
        key="control-plane",
        technical_name="Control plane",
        name="Main server",
        description="The brain of MeteorCloud. It runs this website and keeps track of your devices and updates.",
        impact="Nobody can use this website, and devices cannot be managed.",
    ),
    Service(
        key="postgres",
        technical_name="PostgreSQL",
        name="Main database",
        description="Remembers your accounts, organizations, devices and settings.",
        impact="Nobody can sign in, and nothing can be opened or saved.",
    ),
    Service(
        key="redis",
        technical_name="Redis",
        name="Request limiter",
        description="Counts repeated requests, so nobody can guess passwords by trying many times.",
        impact="The website keeps working, but it is less protected against too many attempts.",
        hide_unused=True,
    ),
    Service(
        key="storage",
        technical_name="Object storage",
        name="File storage",
        description="Keeps the files you upload, such as software packages.",
        impact="Uploading files fails, and devices cannot download new software.",
    ),
    Service(
        key="registry",
        technical_name="Container registry",
        name="App image library",
        description="Stores the app images you push, so your devices can download them.",
        impact="New app images cannot be pushed, and devices cannot download them. Running apps keep running.",
    ),
    Service(
        key="mqtt-broker",
        technical_name="MQTT broker",
        name="Device message hub",
        description="The post office between your devices and MeteorCloud. Live messages go through it.",
        impact="Live messages, instant commands and new chart data from devices stop.",
    ),
    Service(
        key="mqtt-forwarder",
        technical_name="MQTT forwarder",
        name="Device message carrier",
        description="Carries messages between the device message hub and the main server.",
        impact="Instant commands and live device updates stop. Devices still check in every minute or so.",
    ),
    Service(
        key="data-api",
        technical_name="Data API",
        name="App data service",
        description="Receives the data your apps send, and hands stored data to the charts.",
        impact="Apps cannot send data, and all charts and history stay empty.",
        profile="data-api",
    ),
    Service(
        key="clickhouse",
        technical_name="ClickHouse",
        name="Chart database",
        description="Stores measurements over time, such as processor use, temperature and app readings.",
        impact="Charts and history stay empty.",
        profile="clickhouse",
    ),
    Service(
        key="nats",
        technical_name="NATS JetStream",
        name="Measurement queue",
        description="Holds device measurements in line for a moment, so none get lost when it is busy.",
        impact="New device measurements do not reach the charts, and alert rules stop.",
        profile="nats",
    ),
    Service(
        key="device-ingest",
        technical_name="Device ingest",
        name="Measurement collector",
        description="Picks up the measurements devices send and puts them in the measurement queue.",
        impact="Processor, memory, disk and other device charts get no new data, and alert rules stop.",
        profile="nats",
    ),
    Service(
        key="clickhouse-writer",
        technical_name="ClickHouse writer",
        name="Measurement recorder",
        description="Takes device measurements from the queue and saves them in the chart database.",
        impact="Processor, memory, disk and other device charts get no new data.",
        profile="nats",
    ),
    Service(
        key="rule-processor",
        technical_name="Rule processor",
        name="Alerts",
        description="Compares measurements with your rules and sends a notification when something is wrong.",
        impact="Rules are not checked, and no new alerts or notifications are sent.",
        profile="nats",
    ),
    Service(
        key="export-worker",
        technical_name="Export worker",
        name="Data export",
        description="Copies app data to your own cloud storage, if you set that up.",
        impact="Data is not copied to your storage. Charts here are not affected.",
        profile="export",
    ),
)
