"""Canonical metric registry.

The Bosch/IVT gateway exposes hundreds of resource paths whose names differ
between firmware versions and device generations. Every other module in this
package works against the *canonical* keys defined here; `discovery` is the only
place that knows about real gateway paths, and it produces a mapping from those
paths to these keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping

Source = Literal["pump", "site"]
Kind = Literal["reading", "setting"]


@dataclass(frozen=True)
class MetricSpec:
    """Definition of one canonical metric."""

    key: str
    label: str
    unit: str
    kind: Kind
    source: Source
    plausible: tuple[float, float] | None = None
    """Physically sensible range. Values outside it indicate a broken sensor or a
    mis-mapped path, not a genuine reading."""


def _spec(*args, **kwargs) -> tuple[str, MetricSpec]:
    spec = MetricSpec(*args, **kwargs)
    return spec.key, spec


#: Everything the tool understands. Anything not listed here is ignored.
METRICS: Mapping[str, MetricSpec] = dict(
    [
        # --- Readings polled from the heat pump -------------------------------
        _spec("outdoor_temp", "Utetemperatur (T1)", "°C", "reading", "pump", (-45.0, 45.0)),
        _spec("flow_temp", "Framledning (T0/TC1)", "°C", "reading", "pump", (0.0, 80.0)),
        _spec("return_temp", "Retur", "°C", "reading", "pump", (0.0, 80.0)),
        _spec("room_temp", "Rumstemperatur (TR120 RF)", "°C", "reading", "pump", (0.0, 40.0)),
        _spec("dhw_temp", "Varmvatten (TW1)", "°C", "reading", "pump", (0.0, 90.0)),
        _spec("brine_in_temp", "Köldbärare in", "°C", "reading", "pump", (-15.0, 30.0)),
        _spec("brine_out_temp", "Köldbärare ut", "°C", "reading", "pump", (-20.0, 30.0)),
        _spec("heating_pressure", "Systemtryck värmebärare", "bar", "reading", "pump", (0.0, 6.0)),
        _spec("compressor_running", "Kompressor i drift", "", "reading", "pump", (0.0, 1.0)),
        _spec("compressor_starts_per_day", "Kompressorstarter per dygn", "st", "reading", "pump", (0.0, 200.0)),
        # --- Settings read from the heat pump ---------------------------------
        _spec("dhw_setpoint", "Varmvatten börvärde", "°C", "setting", "pump", (30.0, 75.0)),
        _spec("min_outdoor_temp", "Min. utetemperatur (DVUT)", "°C", "setting", "pump", (-45.0, 0.0)),
        _spec("heat_curve_endpoint", "Värmekurvans ändpunkt", "°C", "setting", "pump", (20.0, 75.0)),
        _spec("room_influence", "Rumsgivarens inflytande", "", "setting", "pump", (0.0, 10.0)),
        _spec("backup_heater_max_power_kw", "Eltillskott max effekt", "kW", "setting", "pump", (0.0, 20.0)),
        # --- Facts the pump does not know; supplied in site.json ---------------
        _spec("main_fuse_a", "Huvudsäkring", "A", "setting", "site", (10.0, 100.0)),
        _spec("supply_voltage_v", "Systemspänning (huvudledning)", "V", "setting", "site", (200.0, 500.0)),
        _spec("compressor_max_current_a", "Kompressorns maxström", "A", "setting", "site", (0.0, 40.0)),
        _spec("buffer_tank_configured", "Bufferttank vald i guiden", "", "setting", "site", None),
        _spec("bypass_configured", "Bypass vald i guiden", "", "setting", "site", None),
        _spec("all_circuits_shunted", "Alla värmekretsar shuntade", "", "setting", "site", None),
        _spec("thermostatic_mixing_valve", "Termostatisk blandningsventil på tappvarmvatten", "", "setting", "site", None),
        _spec("floor_heating_present", "Golvvärme finns", "", "setting", "site", None),
        _spec("floor_heating_max_flow_temp", "Golvvärmens max framledning", "°C", "setting", "site", (25.0, 60.0)),
    ]
)

#: Metrics that come from the gateway and therefore need a discovered path.
PUMP_METRICS = tuple(k for k, s in METRICS.items() if s.source == "pump")

#: Metrics the installer must state; the pump cannot report them.
SITE_METRICS = tuple(k for k, s in METRICS.items() if s.source == "site")

#: Metrics worth storing as a time series.
TIME_SERIES_METRICS = tuple(k for k, s in METRICS.items() if s.kind == "reading")


def is_plausible(key: str, value: float) -> bool:
    """Whether `value` sits inside the metric's physically sensible range."""
    spec = METRICS.get(key)
    if spec is None or spec.plausible is None:
        return True
    low, high = spec.plausible
    return low <= value <= high


def label(key: str) -> str:
    spec = METRICS.get(key)
    return spec.label if spec else key


def unit(key: str) -> str:
    spec = METRICS.get(key)
    return spec.unit if spec else ""
