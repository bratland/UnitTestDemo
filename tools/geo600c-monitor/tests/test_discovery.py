"""Tests for rawscan flattening and mapping suggestions."""

from __future__ import annotations

import json

import pytest

from geo600c.discovery import flatten, load_mapping, save_mapping, suggest

RAWSCAN = [
    [
        {"id": "/system/sensors/temperatures", "references": [{"id": "/system/sensors/temperatures/outdoor_t1"}]},
        {"id": "/system/sensors/temperatures/outdoor_t1", "type": "floatValue", "value": -3.5, "unitOfMeasure": "C"},
        {"id": "/system/sensors/temperatures/return", "type": "floatValue", "value": 29.4, "unitOfMeasure": "C"},
        {"id": "/system/systemPressure", "type": "floatValue", "value": 1.9, "unitOfMeasure": "bar"},
    ],
    [
        {
            "id": "/heatingCircuits/hc1/actualSupplyTemperature",
            "type": "floatValue",
            "value": 34.2,
            "unitOfMeasure": "C",
        },
        {"id": "/heatingCircuits/hc1/roomtemperature", "type": "floatValue", "value": 21.3, "unitOfMeasure": "C"},
        {
            "id": "/dhwCircuits/dhw1/temperatureLevels/high",
            "type": "floatValue",
            "value": 58.0,
            "unitOfMeasure": "C",
            "writeable": 1,
        },
        {"id": "/gateway/uuid", "type": "stringValue", "value": "SECRET-UUID"},
    ],
]


def test_flatten_collects_only_leaves_with_values():
    resources = {r.path for r in flatten(RAWSCAN)}
    assert "/system/sensors/temperatures/outdoor_t1" in resources
    # A pure reference node carries no value and is not a leaf.
    assert "/system/sensors/temperatures" not in resources


def test_flatten_redacts_identifying_paths():
    assert all("/gateway/uuid" != r.path for r in flatten(RAWSCAN))


def test_flatten_is_deterministic():
    assert [r.path for r in flatten(RAWSCAN)] == [r.path for r in flatten(RAWSCAN)]


def test_flatten_preserves_units_and_writeability():
    by_path = {r.path: r for r in flatten(RAWSCAN)}
    dhw = by_path["/dhwCircuits/dhw1/temperatureLevels/high"]
    assert dhw.unit == "C"
    assert dhw.writeable is True


def test_suggest_picks_the_specific_path():
    result = suggest(flatten(RAWSCAN))
    assert result.chosen["outdoor_temp"] == "/system/sensors/temperatures/outdoor_t1"
    assert result.chosen["flow_temp"] == "/heatingCircuits/hc1/actualSupplyTemperature"
    assert result.chosen["dhw_setpoint"] == "/dhwCircuits/dhw1/temperatureLevels/high"


def test_suggest_reports_metrics_it_could_not_find():
    result = suggest(flatten(RAWSCAN))
    assert "brine_in_temp" in result.unmatched
    assert "outdoor_temp" not in result.unmatched


def test_suggest_flags_implausible_values_as_low_confidence():
    scan = [[{"id": "/system/sensors/temperatures/outdoor_t1", "value": 900.0, "unitOfMeasure": "C"}]]
    result = suggest(flatten(scan))
    assert result.alternatives["outdoor_temp"][0].confidence == "low"


def test_roundtrip_mapping(tmp_path):
    result = suggest(flatten(RAWSCAN))
    path = tmp_path / "mapping.json"
    save_mapping(result, path)
    assert load_mapping(path) == result.chosen


def test_saved_mapping_keeps_alternatives_for_review(tmp_path):
    path = tmp_path / "mapping.json"
    save_mapping(suggest(flatten(RAWSCAN)), path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["alternatives"]["outdoor_temp"][0]["matched_pattern"]


def test_load_mapping_rejects_unknown_metrics(tmp_path):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps({"mapping": {"nonsense_metric": "/x"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="Okända metriker"):
        load_mapping(path)
