"""Tests for the validation rules.

Every rule is exercised at its boundaries, because a rule that silently passes is
worse than no rule: it tells the installer the plant is fine when nobody looked.
"""

from __future__ import annotations

import pytest

from geo600c.metrics import METRICS
from geo600c.rules import RULES, Status, evaluate


def _finding(values, rule_id):
    findings = {f.rule_id: f for f in evaluate(values)}
    return findings[rule_id]


# --- engine behaviour -------------------------------------------------------


def test_missing_input_reports_unknown_not_pass():
    finding = _finding({}, "R01")
    assert finding.status is Status.UNKNOWN
    assert "Systemtryck" in finding.message


def test_unknown_names_the_missing_metric_in_swedish():
    finding = _finding({"dhw_setpoint": 58.0}, "R02")
    assert finding.status is Status.UNKNOWN
    assert METRICS["thermostatic_mixing_valve"].label in finding.message


def test_findings_are_sorted_worst_first():
    values = {
        "heating_pressure": 0.5,      # FAIL
        "bypass_configured": True,     # WARN
        "outdoor_temp": 4.0,           # PASS
    }
    statuses = [f.status for f in evaluate(values) if f.status is not Status.UNKNOWN]
    assert statuses == sorted(statuses, key=lambda s: s.rank)


def test_every_rule_declares_known_metrics():
    for rule in RULES:
        assert set(rule.requires) <= set(METRICS), rule.id


def test_rule_ids_are_unique():
    ids = [r.id for r in RULES]
    assert len(ids) == len(set(ids))


# --- R01 system pressure ----------------------------------------------------


@pytest.mark.parametrize(
    "pressure,expected",
    [
        (0.4, Status.FAIL),
        (0.99, Status.FAIL),
        (1.0, Status.WARN),
        (1.19, Status.WARN),
        (1.2, Status.PASS),
        (2.0, Status.PASS),
        (2.5, Status.PASS),
        (2.51, Status.WARN),
        (2.9, Status.WARN),
        (2.91, Status.FAIL),
    ],
)
def test_heating_pressure_boundaries(pressure, expected):
    assert _finding({"heating_pressure": pressure}, "R01").status is expected


# --- R02 hot water ----------------------------------------------------------


@pytest.mark.parametrize(
    "setpoint,mixing,expected",
    [
        (45.0, True, Status.FAIL),    # legionella
        (52.0, True, Status.WARN),
        (55.0, True, Status.PASS),
        (60.0, False, Status.PASS),   # at the limit, still safe without a valve
        (65.0, False, Status.FAIL),   # scald risk
        (65.0, True, Status.PASS),    # mixing valve present
    ],
)
def test_dhw_setpoint(setpoint, mixing, expected):
    values = {"dhw_setpoint": setpoint, "thermostatic_mixing_valve": mixing}
    assert _finding(values, "R02").status is expected


# --- R04 buffer tank vs shunted circuits ------------------------------------


@pytest.mark.parametrize(
    "shunted,buffer_tank,expected",
    [
        (True, False, Status.WARN),   # manual requires a buffer tank here
        (True, True, Status.PASS),
        (False, False, Status.PASS),  # the standard installation
        (False, True, Status.WARN),   # buffer tank costs efficiency for nothing
    ],
)
def test_buffer_tank_matches_circuits(shunted, buffer_tank, expected):
    values = {"all_circuits_shunted": shunted, "buffer_tank_configured": buffer_tank}
    assert _finding(values, "R04").status is expected


# --- R06 room sensor --------------------------------------------------------


@pytest.mark.parametrize(
    "room_temp,expected",
    [
        (-5.0, Status.FAIL),   # sensor lost or unpaired
        (4.9, Status.FAIL),
        (5.0, Status.WARN),
        (16.9, Status.WARN),
        (21.0, Status.PASS),
        (25.0, Status.PASS),
        (25.1, Status.WARN),
        (40.0, Status.FAIL),
    ],
)
def test_room_sensor_plausibility(room_temp, expected):
    assert _finding({"room_temp": room_temp}, "R06").status is expected


# --- R07 backup heater vs main fuse -----------------------------------------


def _fuse_values(power_kw, fuse_a, compressor_a=8.0, voltage=400.0):
    return {
        "backup_heater_max_power_kw": power_kw,
        "main_fuse_a": fuse_a,
        "supply_voltage_v": voltage,
        "compressor_max_current_a": compressor_a,
    }


def test_backup_heater_within_fuse_passes():
    # 6 kW at 400 V three-phase is ~8.7 A; plus 8 A compressor = ~16.7 A of 25 A.
    assert _finding(_fuse_values(6.0, 25.0), "R07").status is Status.PASS


def test_backup_heater_near_fuse_warns():
    # 9 kW is ~13.0 A; plus 8 A = ~21.0 A, over 90 % of a 20 A fuse but under it.
    assert _finding(_fuse_values(9.0, 22.0), "R07").status is Status.WARN


def test_backup_heater_over_fuse_fails():
    # 9 kW plus compressor exceeds a 16 A main fuse outright.
    assert _finding(_fuse_values(9.0, 16.0), "R07").status is Status.FAIL


def test_backup_heater_current_scales_with_voltage():
    at_400 = _finding(_fuse_values(9.0, 25.0, voltage=400.0), "R07").observed
    at_230 = _finding(_fuse_values(9.0, 25.0, voltage=230.0), "R07").observed
    assert at_230 > at_400


# --- R08/R09/R10 operating rules --------------------------------------------


def test_floor_heating_rule_is_inert_without_floor_heating():
    values = {"floor_heating_present": False, "flow_temp": 60.0, "floor_heating_max_flow_temp": 45.0}
    assert _finding(values, "R08").status is Status.PASS


def test_flow_above_floor_heating_limit_warns():
    values = {"floor_heating_present": True, "flow_temp": 48.0, "floor_heating_max_flow_temp": 45.0}
    assert _finding(values, "R08").status is Status.WARN


def test_delta_t_not_judged_while_compressor_is_off():
    values = {"compressor_running": False, "flow_temp": 35.0, "return_temp": 34.9}
    assert _finding(values, "R09").status is Status.PASS


@pytest.mark.parametrize(
    "flow,ret,expected",
    [(35.0, 34.0, Status.WARN), (35.0, 30.0, Status.PASS), (48.0, 30.0, Status.WARN)],
)
def test_delta_t_while_running(flow, ret, expected):
    values = {"compressor_running": True, "flow_temp": flow, "return_temp": ret}
    assert _finding(values, "R09").status is expected


@pytest.mark.parametrize("starts,expected", [(6, Status.PASS), (18, Status.WARN), (40, Status.FAIL)])
def test_compressor_cycling(starts, expected):
    assert _finding({"compressor_starts_per_day": starts}, "R11").status is expected


# --- reporting contract -----------------------------------------------------


def test_every_finding_carries_a_reference():
    values = {"heating_pressure": 2.0}
    for finding in evaluate(values):
        assert finding.reference
        assert finding.expected


# --- exit codes -------------------------------------------------------------


def test_exit_code_clean_is_zero():
    from geo600c.report import exit_code

    assert exit_code(evaluate({"heating_pressure": 2.0})[:1]) == 0


def test_exit_code_warning_is_one():
    from geo600c.report import exit_code

    assert exit_code(evaluate({"heating_pressure": 1.1})[:1]) == 1


def test_exit_code_failure_is_two():
    from geo600c.report import exit_code

    assert exit_code(evaluate({"heating_pressure": 0.4})[:1]) == 2


def test_strict_mode_treats_unknown_as_failure():
    from geo600c.report import exit_code

    findings = evaluate({})
    assert exit_code(findings) == 0
    assert exit_code(findings, strict=True) == 2
