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


def known_unit(text: str | None) -> str:
    """The unit someone typed, if it is one of ours: ``pct`` is %, ``kW (AC)`` is none."""
    if not text or text in _UNITS.values():
        return text or ""
    return _UNITS.get(text.lower(), "")


# Units whose values add up across devices to something people ask for.
_TOTAL_BY_DEFAULT = {"W", "kW", "kWh"}
# Units of a level or a rate of one machine: the sum of 40 °C and 50 °C says nothing.
_NO_TOTAL = {"%", "°C", "°F", "Hz", "V", "dBm", "ppm", "bar", "hPa", "lx", "ms", "s"}


def adds_up(unit: str) -> bool:
    """Whether the sum over devices says something."""
    return unit not in _NO_TOTAL


def aggregate_for(unit: str, asked: str | None) -> str:
    """How several devices become one value: as asked, where that means something."""
    if asked is None:
        return "total" if unit in _TOTAL_BY_DEFAULT else "average"
    return "average" if asked == "total" and not adds_up(unit) else asked
