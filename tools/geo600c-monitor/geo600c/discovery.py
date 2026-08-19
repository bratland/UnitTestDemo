"""Turn a gateway rawscan into a path -> canonical metric mapping.

Bosch resource paths are not stable across device generations, so the mapping is
*proposed* here and then reviewed by a human. Nothing in this module guesses
silently: every suggestion carries the pattern that produced it and a confidence,
and ambiguous matches are reported rather than resolved.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .metrics import METRICS, PUMP_METRICS, is_plausible


@dataclass(frozen=True)
class Resource:
    """One addressable value on the gateway."""

    path: str
    value: Any
    unit: str = ""
    type: str = ""
    writeable: bool = False
    allowed_values: tuple[str, ...] = ()

    @property
    def numeric(self) -> float | None:
        if isinstance(self.value, bool):
            return float(self.value)
        if isinstance(self.value, (int, float)):
            return float(self.value)
        return None


@dataclass(frozen=True)
class Suggestion:
    """A proposed path for one canonical metric."""

    metric: str
    path: str
    pattern: str
    value: Any
    unit: str
    plausible: bool

    @property
    def confidence(self) -> str:
        return "high" if self.plausible else "low"


@dataclass
class DiscoveryResult:
    chosen: dict[str, str] = field(default_factory=dict)
    """metric -> path, the mapping to write out."""
    alternatives: dict[str, list[Suggestion]] = field(default_factory=dict)
    """metric -> every candidate, best first. Review these when a rule misfires."""
    unmatched: list[str] = field(default_factory=list)
    """Canonical pump metrics no path matched."""


#: Ordered candidate patterns per metric, most specific first. Matched
#: case-insensitively against the full resource path.
PATTERNS: Mapping[str, Sequence[str]] = {
    "outdoor_temp": (r"/system/sensors/temperatures/outdoor_t1$", r"outdoor"),
    "flow_temp": (
        r"/heatingCircuits/hc\d+/actualSupplyTemperature$",
        r"/system/sensors/temperatures/supply_t1$",
        r"supply.*temperature",
    ),
    "return_temp": (r"/system/sensors/temperatures/return$", r"return.*temperature"),
    "room_temp": (
        r"/heatingCircuits/hc\d+/roomtemperature$",
        r"/system/sensors/temperatures/room",
        r"roomtemperature$",
    ),
    "dhw_temp": (r"/dhwCircuits/dhw\d+/actualTemp$", r"hotWater.*actual"),
    "brine_in_temp": (r"temperatures/(brine|source).*(in|inlet)", r"_t6$"),
    "brine_out_temp": (r"temperatures/(brine|source).*(out|outlet)", r"_t7$"),
    "heating_pressure": (r"/system/(appliance/)?systemPressure$", r"pressure"),
    "compressor_running": (r"/compressor(/|$).*status", r"compressor.*(running|status)"),
    "compressor_starts_per_day": (r"compressor.*starts", r"numberOfStarts"),
    "dhw_setpoint": (
        r"/dhwCircuits/dhw\d+/temperatureLevels/(high|comfort)$",
        r"/dhwCircuits/dhw\d+/.*[sS]etpoint$",
    ),
    "min_outdoor_temp": (r"minOutdoorTemp", r"designTemp"),
    "heat_curve_endpoint": (r"heatCurve.*(end|max)", r"temperatureRoomSetpoint.*max"),
    "room_influence": (r"roomInfluence", r"roomTempInfluence"),
    "backup_heater_max_power_kw": (r"(electrical|backup).*(power|capacity)", r"heatSource.*power"),
}

#: Paths that hold credentials or personal data and must never be persisted.
REDACTED_PATTERNS = (r"/gateway/(user)?password", r"accessKey", r"/gateway/uuid", r"/gateway/DateTime")


def _is_redacted(path: str) -> bool:
    return any(re.search(p, path, re.IGNORECASE) for p in REDACTED_PATTERNS)


def flatten(rawscan: Any) -> list[Resource]:
    """Collect every leaf resource from a `gateway.rawscan()` payload.

    The payload is an arbitrarily nested list of dicts; leaves are the dicts that
    carry both an `id` and a `value`.
    """
    resources: dict[str, Resource] = {}

    def walk(node: Any) -> Iterator[Mapping[str, Any]]:
        if isinstance(node, Mapping):
            if "id" in node and "value" in node:
                yield node
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                yield from walk(item)

    for node in walk(rawscan):
        path = str(node.get("id", ""))
        if not path or _is_redacted(path):
            continue
        allowed = node.get("allowedValues") or ()
        resources[path] = Resource(
            path=path,
            value=node.get("value"),
            unit=str(node.get("unitOfMeasure", "") or ""),
            type=str(node.get("type", "") or ""),
            writeable=bool(node.get("writeable", 0)),
            allowed_values=tuple(str(a) for a in allowed),
        )
    # Sorted so the same scan always yields the same mapping.
    return [resources[p] for p in sorted(resources)]


def suggest(resources: Iterable[Resource]) -> DiscoveryResult:
    """Propose a metric -> path mapping from discovered resources."""
    resources = list(resources)
    result = DiscoveryResult()

    for metric in PUMP_METRICS:
        patterns = PATTERNS.get(metric, ())
        candidates: list[Suggestion] = []
        for rank, pattern in enumerate(patterns):
            for resource in resources:
                if not re.search(pattern, resource.path, re.IGNORECASE):
                    continue
                numeric = resource.numeric
                plausible = numeric is None or is_plausible(metric, numeric)
                candidates.append(
                    Suggestion(
                        metric=metric,
                        path=resource.path,
                        pattern=pattern,
                        value=resource.value,
                        unit=resource.unit,
                        plausible=plausible,
                    )
                )
            if candidates and rank == 0:
                break  # A hit on the most specific pattern wins outright.

        if not candidates:
            result.unmatched.append(metric)
            continue

        # Prefer plausible readings, then the most specific pattern, then the
        # shortest path — deeper paths tend to be sub-properties.
        candidates.sort(key=lambda c: (not c.plausible, patterns.index(c.pattern), len(c.path)))
        result.alternatives[metric] = candidates
        result.chosen[metric] = candidates[0].path

    return result


def save_mapping(result: DiscoveryResult, path: Path) -> None:
    """Write the mapping plus its alternatives, so a reviewer can re-pick."""
    payload = {
        "_comment": (
            "Granska 'mapping' innan du litar på valideringen. "
            "'alternatives' visar övriga träffar per metrik."
        ),
        "mapping": result.chosen,
        "unmatched": result.unmatched,
        "alternatives": {
            metric: [
                {
                    "path": s.path,
                    "value": s.value,
                    "unit": s.unit,
                    "matched_pattern": s.pattern,
                    "confidence": s.confidence,
                }
                for s in suggestions
            ]
            for metric, suggestions in result.alternatives.items()
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def load_mapping(path: Path) -> dict[str, str]:
    """Read a reviewed mapping file. Unknown metric keys are rejected loudly."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    mapping = payload.get("mapping", payload)
    unknown = sorted(set(mapping) - set(METRICS))
    if unknown:
        raise ValueError(f"Okända metriker i {path}: {', '.join(unknown)}")
    return dict(mapping)
