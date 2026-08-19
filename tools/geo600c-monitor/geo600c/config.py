"""Configuration and site facts.

Credentials come from the environment (or a local .env that is never committed);
site facts come from a small JSON file the installer fills in, because the heat
pump cannot report them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .metrics import METRICS, SITE_METRICS

DEFAULT_ENV_FILE = Path(".env")


class ConfigError(RuntimeError):
    """Raised when configuration is missing or contradictory."""


def load_env_file(path: Path = DEFAULT_ENV_FILE) -> dict[str, str]:
    """Parse a trivial KEY=value file. Real environment variables win."""
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Paths:
    """Where the local files live. Needs no credentials, so the offline
    commands (settings, validate, plot) can run without them."""

    db_path: Path = Path("data/geo600c.sqlite")
    mapping_path: Path = Path("data/mapping.json")
    site_path: Path = Path("data/site.json")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, env_file: Path = DEFAULT_ENV_FILE) -> "Paths":
        merged: dict[str, str] = {**load_env_file(env_file), **(dict(env) if env is not None else dict(os.environ))}
        return cls(
            db_path=Path(merged.get("GEO600C_DB", "data/geo600c.sqlite")),
            mapping_path=Path(merged.get("GEO600C_MAPPING", "data/mapping.json")),
            site_path=Path(merged.get("GEO600C_SITE", "data/site.json")),
        )


@dataclass(frozen=True)
class Config:
    """Connection settings. Never log this object directly — use `redacted()`."""

    host: str
    access_token: str
    password: str
    device_type: str = "IVT"
    protocol: str = "HTTP"
    timeout: float = 10.0
    paths: Paths = Paths()

    def redacted(self) -> dict[str, str]:
        return {
            "host": self.host,
            "device_type": self.device_type,
            "protocol": self.protocol,
            "access_token": "***",
            "password": "***",
        }

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Config({self.redacted()})"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, env_file: Path = DEFAULT_ENV_FILE) -> "Config":
        merged: dict[str, str] = {**load_env_file(env_file), **(dict(env) if env is not None else dict(os.environ))}
        missing = [k for k in ("BOSCH_HOST", "BOSCH_ACCESS_TOKEN", "BOSCH_PASSWORD") if not merged.get(k)]
        if missing:
            raise ConfigError(
                "Saknar konfiguration: "
                + ", ".join(missing)
                + ". Sätt dem som miljövariabler eller i .env (se README)."
            )
        return cls(
            host=merged["BOSCH_HOST"],
            access_token=merged["BOSCH_ACCESS_TOKEN"].replace("-", ""),
            password=merged["BOSCH_PASSWORD"],
            device_type=merged.get("BOSCH_DEVICE", "IVT"),
            protocol=merged.get("BOSCH_PROTOCOL", "HTTP"),
            timeout=float(merged.get("BOSCH_TIMEOUT", "10")),
            paths=Paths.from_env(env=env, env_file=env_file),
        )


#: Written by `geo600c init-site`; the installer edits it by hand afterwards.
SITE_TEMPLATE: dict[str, Any] = {
    "_comment": "Fakta som värmepumpen inte känner till. Fyll i efter besiktning av anläggningen.",
    "main_fuse_a": 20,
    "supply_voltage_v": 400,
    "compressor_max_current_a": 8,
    "buffer_tank_configured": False,
    "bypass_configured": False,
    "all_circuits_shunted": False,
    "thermostatic_mixing_valve": True,
    "floor_heating_present": True,
    "floor_heating_max_flow_temp": 45,
}


def load_site(path: Path) -> dict[str, Any]:
    """Read site facts, rejecting keys the rule set does not know about."""
    if not path.exists():
        raise ConfigError(f"Hittar ingen anläggningsfil på {path}. Kör 'geo600c init-site' först.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    facts = {k: v for k, v in payload.items() if not k.startswith("_")}
    unknown = sorted(set(facts) - set(METRICS))
    if unknown:
        raise ConfigError(f"Okända nycklar i {path}: {', '.join(unknown)}")
    return facts


def write_site_template(path: Path) -> None:
    if path.exists():
        raise ConfigError(f"{path} finns redan — tar inte bort befintliga uppgifter.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(SITE_TEMPLATE, indent=2, ensure_ascii=False), encoding="utf-8")


def missing_site_facts(facts: Mapping[str, Any]) -> list[str]:
    """Site metrics the rule set may need but the file does not provide."""
    return [k for k in SITE_METRICS if k not in facts]
