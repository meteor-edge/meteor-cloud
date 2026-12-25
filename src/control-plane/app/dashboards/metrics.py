"""Readable names and units for metrics nobody described.

Device metrics the platform knows have a label already (app.rules.metrics). An app's
field is only a key such as ``motor_temp_c``; its last part often says the unit.
"""

from __future__ import annotations

import re

from app.rules.metrics import spec_for

# Last part of a field name -> unit. Only endings that are hard to mistake.
_UNITS = {
    "percent": "%",
    "pct": "%",
    "c": "°C",
    "celsius": "°C",
    "f": "°F",
    "bytes": "B",
    "bps": "B/s",
    "ms": "ms",
    "seconds": "s",
    "sec": "s",
    "hz": "Hz",
    "kw": "kW",
    "kwh": "kWh",
    "watts": "W",
    "volts": "V",
    "amps": "A",
    "dbm": "dBm",
    "ppm": "ppm",
    "bar": "bar",
    "hpa": "hPa",
    "lux": "lx",
}


def describe(source: str, name: str) -> tuple[str, str]:
    """Label and unit of a metric: ``motor_temp_c`` -> ("Motor temp", "°C")."""
    if source == "device":
        spec = spec_for(name)
        if spec.label != name:
            return spec.label, spec.unit
    words = [w for w in re.split(r"[_.\s-]+", name) if w]
    unit = _UNITS.get(words[-1].lower(), "") if len(words) > 1 else ""
    if unit:
        words = words[:-1]
    label = " ".join(words) or name
    return label[0].upper() + label[1:], unit
