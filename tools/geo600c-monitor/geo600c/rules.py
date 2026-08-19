"""Validation rules for an IVT Geo 600C installation.

Each rule is a pure function over a mapping of canonical metric -> value, so the
whole rule set is testable without a heat pump. A rule whose inputs are missing
reports UNKNOWN; it never silently passes.

References marked "Geo 600C §x" point at the Swedish installation manual
(6721840691, 2022/10). Rules marked "Erfarenhetsvärde" are heuristics, not
manufacturer requirements — treat their findings as prompts to look closer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping, Sequence

from .metrics import METRICS, label


class Status(Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    UNKNOWN = "unknown"

    @property
    def rank(self) -> int:
        return {"fail": 0, "warn": 1, "unknown": 2, "pass": 3}[self.value]


@dataclass(frozen=True)
class Outcome:
    status: Status
    message: str
    observed: Any = None


@dataclass(frozen=True)
class Finding:
    rule_id: str
    title: str
    status: Status
    message: str
    expected: str
    reference: str
    observed: Any = None


CheckFn = Callable[[Mapping[str, Any]], Outcome]


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    requires: tuple[str, ...]
    expected: str
    reference: str
    check: CheckFn


def _missing(values: Mapping[str, Any], keys: Sequence[str]) -> list[str]:
    out = []
    for key in keys:
        value = values.get(key)
        if value is None or (isinstance(value, float) and math.isnan(value)):
            out.append(key)
    return out


def evaluate(values: Mapping[str, Any], rules: Sequence[Rule] | None = None) -> list[Finding]:
    """Run every rule whose inputs are present; report the rest as UNKNOWN."""
    findings: list[Finding] = []
    for rule in rules if rules is not None else RULES:
        missing = _missing(values, rule.requires)
        if missing:
            names = ", ".join(label(k) for k in missing)
            findings.append(
                Finding(
                    rule_id=rule.id,
                    title=rule.title,
                    status=Status.UNKNOWN,
                    message=f"Kan inte avgöras — saknar värde för: {names}.",
                    expected=rule.expected,
                    reference=rule.reference,
                )
            )
            continue
        outcome = rule.check(values)
        findings.append(
            Finding(
                rule_id=rule.id,
                title=rule.title,
                status=outcome.status,
                message=outcome.message,
                expected=rule.expected,
                reference=rule.reference,
                observed=outcome.observed,
            )
        )
    findings.sort(key=lambda f: (f.status.rank, f.rule_id))
    return findings


# --------------------------------------------------------------------------
# Rule implementations
# --------------------------------------------------------------------------


def _check_heating_pressure(values: Mapping[str, Any]) -> Outcome:
    p = float(values["heating_pressure"])
    if p < 1.0:
        return Outcome(Status.FAIL, f"Systemtrycket {p:g} bar är för lågt — fyll på värmesystemet.", p)
    if p > 2.9:
        return Outcome(Status.FAIL, f"Systemtrycket {p:g} bar ligger vid säkerhetsventilens öppningstryck (3 bar).", p)
    if p < 1.2:
        return Outcome(Status.WARN, f"Systemtrycket {p:g} bar är under minimipåfyllningstrycket 1,2 bar.", p)
    if p > 2.5:
        return Outcome(Status.WARN, f"Systemtrycket {p:g} bar är högt; manualen anger 2 bar som påfyllningsnivå.", p)
    return Outcome(Status.PASS, f"Systemtrycket {p:g} bar ligger inom 1,2–2,5 bar.", p)


def _check_dhw_setpoint(values: Mapping[str, Any]) -> Outcome:
    t = float(values["dhw_setpoint"])
    mixing = bool(values["thermostatic_mixing_valve"])
    if t < 50:
        return Outcome(Status.FAIL, f"Varmvatten börvärde {t:g} °C är lågt nog att gynna legionellatillväxt.", t)
    if t < 55:
        return Outcome(Status.WARN, f"Varmvatten börvärde {t:g} °C — under 55 °C rekommenderas periodisk värmechock.", t)
    if t > 60 and not mixing:
        return Outcome(
            Status.FAIL,
            f"Varmvatten börvärde {t:g} °C utan termostatisk blandningsventil — skållningsrisk.",
            t,
        )
    return Outcome(Status.PASS, f"Varmvatten börvärde {t:g} °C.", t)


def _check_min_outdoor_temp(values: Mapping[str, Any]) -> Outcome:
    t = float(values["min_outdoor_temp"])
    if not -35 <= t <= -10:
        return Outcome(
            Status.WARN,
            f"Min. utetemperatur {t:g} °C ligger utanför det spann som är rimligt i Sverige (-35 till -10 °C).",
            t,
        )
    return Outcome(Status.PASS, f"Min. utetemperatur {t:g} °C. Kontrollera mot ortens DVUT.", t)


def _check_buffer_tank(values: Mapping[str, Any]) -> Outcome:
    shunted = bool(values["all_circuits_shunted"])
    buffer_tank = bool(values["buffer_tank_configured"])
    if shunted and not buffer_tank:
        return Outcome(
            Status.WARN,
            "Alla värmekretsar är shuntade men ingen bufferttank är vald. "
            "Manualen kräver bufferttank i det fallet — pumpen kan annars sakna fri cirkulation.",
            False,
        )
    if not shunted and buffer_tank:
        return Outcome(
            Status.WARN,
            "Bufferttank är vald trots att alla kretsar inte är shuntade. "
            "Manualen anger att bästa funktion och effektivitet uppnås utan bufferttank.",
            True,
        )
    return Outcome(Status.PASS, "Bufferttankvalet stämmer med kretsarnas utförande.", buffer_tank)


def _check_bypass(values: Mapping[str, Any]) -> Outcome:
    bypass = bool(values["bypass_configured"])
    if bypass:
        return Outcome(
            Status.WARN,
            "Bypass är vald. Standardinstallationen för Geo 600C är utan bypass och utan bufferttank, "
            "och beskrivs som den mest energieffektiva. Kontrollera att en bypass verkligen är monterad.",
            True,
        )
    return Outcome(Status.PASS, "Ingen bypass vald — motsvarar standardinstallationen.", False)


def _check_room_sensor(values: Mapping[str, Any]) -> Outcome:
    t = float(values["room_temp"])
    if not 5 <= t <= 35:
        return Outcome(
            Status.FAIL,
            f"Rumsgivaren rapporterar {t:g} °C, vilket inte är en rimlig inomhustemperatur. "
            "Kontrollera batterier och radiolänk till RF-modulen.",
            t,
        )
    if not 17 <= t <= 25:
        return Outcome(Status.WARN, f"Rumstemperatur {t:g} °C ligger utanför normalt komfortspann.", t)
    return Outcome(Status.PASS, f"Rumsgivaren rapporterar {t:g} °C.", t)


def _check_backup_power_vs_fuse(values: Mapping[str, Any]) -> Outcome:
    power_kw = float(values["backup_heater_max_power_kw"])
    fuse_a = float(values["main_fuse_a"])
    voltage = float(values["supply_voltage_v"])
    compressor_a = float(values["compressor_max_current_a"])

    backup_a = (power_kw * 1000.0) / (math.sqrt(3.0) * voltage)
    total_a = backup_a + compressor_a
    observed = round(total_a, 1)

    if total_a > fuse_a:
        return Outcome(
            Status.FAIL,
            f"Eltillskott {power_kw:g} kW ({backup_a:.1f} A) plus kompressor ({compressor_a:g} A) "
            f"ger ca {total_a:.1f} A mot huvudsäkring {fuse_a:g} A. Säkringen kan lösa ut vid samtidig drift.",
            observed,
        )
    if total_a > 0.9 * fuse_a:
        return Outcome(
            Status.WARN,
            f"Beräknad samtidig ström ca {total_a:.1f} A ligger över 90 % av huvudsäkringen {fuse_a:g} A. "
            "Liten marginal för övrig hushållslast.",
            observed,
        )
    return Outcome(
        Status.PASS,
        f"Beräknad samtidig ström ca {total_a:.1f} A mot huvudsäkring {fuse_a:g} A.",
        observed,
    )


def _check_flow_vs_floor_heating(values: Mapping[str, Any]) -> Outcome:
    if not bool(values["floor_heating_present"]):
        return Outcome(Status.PASS, "Ingen golvvärme angiven — regeln gäller inte.", None)
    flow = float(values["flow_temp"])
    limit = float(values["floor_heating_max_flow_temp"])
    if flow > limit:
        return Outcome(
            Status.WARN,
            f"Framledningen {flow:g} °C överstiger golvvärmens angivna maxtemperatur {limit:g} °C. "
            "Kontrollera att shuntgruppens termostat begränsar kretsen.",
            flow,
        )
    return Outcome(Status.PASS, f"Framledning {flow:g} °C under golvvärmens gräns {limit:g} °C.", flow)


def _check_delta_t(values: Mapping[str, Any]) -> Outcome:
    if not bool(values["compressor_running"]):
        return Outcome(Status.PASS, "Kompressorn står stilla — delta-T inte meningsfullt att bedöma.", None)
    flow = float(values["flow_temp"])
    ret = float(values["return_temp"])
    delta = flow - ret
    if delta < 2:
        return Outcome(
            Status.WARN,
            f"Delta-T {delta:.1f} K är lågt — tyder på för högt flöde eller en förbikoppling.",
            round(delta, 1),
        )
    if delta > 12:
        return Outcome(
            Status.WARN,
            f"Delta-T {delta:.1f} K är högt — tyder på för lågt flöde, igensatt filter eller strypta kretsar.",
            round(delta, 1),
        )
    return Outcome(Status.PASS, f"Delta-T {delta:.1f} K över värmebäraren.", round(delta, 1))


def _check_brine_delta_t(values: Mapping[str, Any]) -> Outcome:
    if not bool(values["compressor_running"]):
        return Outcome(Status.PASS, "Kompressorn står stilla — köldbärarens delta-T bedöms inte.", None)
    delta = float(values["brine_in_temp"]) - float(values["brine_out_temp"])
    if delta > 5:
        return Outcome(
            Status.WARN,
            f"Köldbärarens delta-T {delta:.1f} K är högt — kan tyda på lågt flöde eller luft i kollektorn.",
            round(delta, 1),
        )
    if delta < 1.5:
        return Outcome(
            Status.WARN,
            f"Köldbärarens delta-T {delta:.1f} K är lågt — kontrollera givarplacering och flöde.",
            round(delta, 1),
        )
    return Outcome(Status.PASS, f"Köldbärarens delta-T {delta:.1f} K.", round(delta, 1))


def _check_cycling(values: Mapping[str, Any]) -> Outcome:
    starts = float(values["compressor_starts_per_day"])
    if starts > 24:
        return Outcome(
            Status.FAIL,
            f"{starts:g} kompressorstarter per dygn är mycket — pendeldrift sliter på kompressorn.",
            starts,
        )
    if starts > 12:
        return Outcome(Status.WARN, f"{starts:g} kompressorstarter per dygn — se över värmekurva och flöde.", starts)
    return Outcome(Status.PASS, f"{starts:g} kompressorstarter per dygn.", starts)


def _check_sensor_plausibility(values: Mapping[str, Any]) -> Outcome:
    t = float(values["outdoor_temp"])
    if not -45 <= t <= 45:
        return Outcome(Status.FAIL, f"Utegivaren rapporterar {t:g} °C — trolig givar- eller kabelfel.", t)
    return Outcome(Status.PASS, f"Utegivaren rapporterar {t:g} °C.", t)


RULES: tuple[Rule, ...] = (
    Rule(
        id="R01",
        title="Systemtryck värmebärare",
        requires=("heating_pressure",),
        expected="1,2–2,5 bar, påfyllning till 2 bar",
        reference="Geo 600C §6.3 Ställa in värmesystemets driftstryck",
        check=_check_heating_pressure,
    ),
    Rule(
        id="R02",
        title="Varmvattentemperatur",
        requires=("dhw_setpoint", "thermostatic_mixing_valve"),
        expected="55–60 °C, över 60 °C endast med blandningsventil",
        reference="Geo 600C §12.3.2 VARNING Skållningsrisk",
        check=_check_dhw_setpoint,
    ),
    Rule(
        id="R03",
        title="Min. utetemperatur (DVUT)",
        requires=("min_outdoor_temp",),
        expected="Ortens dimensionerande utetemperatur, -35 till -10 °C",
        reference="Idrifttagningsguiden; DVUT enligt SMHI/Boverket",
        check=_check_min_outdoor_temp,
    ),
    Rule(
        id="R04",
        title="Bufferttank mot kretsarnas utförande",
        requires=("all_circuits_shunted", "buffer_tank_configured"),
        expected="Bufferttank endast när alla värmekretsar är shuntade",
        reference="Geo 600C §12.3.3 Bufferttank parallell",
        check=_check_buffer_tank,
    ),
    Rule(
        id="R05",
        title="Bypass mot standardinstallation",
        requires=("bypass_configured",),
        expected="Ingen bypass i standardutförande",
        reference="Geo 600C §12.3.2 Standard",
        check=_check_bypass,
    ),
    Rule(
        id="R06",
        title="Rumsgivarens rimlighet",
        requires=("room_temp",),
        expected="17–25 °C från TR120 RF",
        reference="Geo 600C §7.1.2 Styrsätt för värme",
        check=_check_room_sensor,
    ),
    Rule(
        id="R07",
        title="Eltillskott mot huvudsäkring",
        requires=(
            "backup_heater_max_power_kw",
            "main_fuse_a",
            "supply_voltage_v",
            "compressor_max_current_a",
        ),
        expected="Samtidig ström under huvudsäkringens värde",
        reference="Geo 600C §12.5 Drifttagningsprotokoll, inställningar för tillskott",
        check=_check_backup_power_vs_fuse,
    ),
    Rule(
        id="R08",
        title="Framledning mot golvvärmens gräns",
        requires=("floor_heating_present", "flow_temp", "floor_heating_max_flow_temp"),
        expected="Framledning under golvvärmens maxtemperatur",
        reference="Geo 600C §12.3.2, temperaturkänsliga system",
        check=_check_flow_vs_floor_heating,
    ),
    Rule(
        id="R09",
        title="Delta-T värmebärare",
        requires=("compressor_running", "flow_temp", "return_temp"),
        expected="Ca 3–10 K under drift",
        reference="Erfarenhetsvärde, ej manualkrav",
        check=_check_delta_t,
    ),
    Rule(
        id="R10",
        title="Delta-T köldbärare",
        requires=("compressor_running", "brine_in_temp", "brine_out_temp"),
        expected="Ca 2–5 K under drift",
        reference="Erfarenhetsvärde, ej manualkrav",
        check=_check_brine_delta_t,
    ),
    Rule(
        id="R11",
        title="Kompressorns starter per dygn",
        requires=("compressor_starts_per_day",),
        expected="Högst ca 12 starter per dygn",
        reference="Erfarenhetsvärde, ej manualkrav",
        check=_check_cycling,
    ),
    Rule(
        id="R12",
        title="Utegivarens rimlighet",
        requires=("outdoor_temp",),
        expected="-45 till 45 °C",
        reference="Geo 600C §12.5, kontroll av temperaturvärden",
        check=_check_sensor_plausibility,
    ),
)

#: Guard against a rule referencing a metric that does not exist.
for _rule in RULES:
    _unknown = set(_rule.requires) - set(METRICS)
    if _unknown:
        raise AssertionError(f"{_rule.id} kräver okända metriker: {sorted(_unknown)}")
