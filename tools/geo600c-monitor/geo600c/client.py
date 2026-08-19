"""Gateway access.

Wraps `bosch-thermostat-client` so the rest of the package deals in canonical
metrics rather than Bosch resource paths. The dependency is imported lazily so
the rule set and its tests run without it installed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from .config import Config
from .discovery import Resource, flatten
from .metrics import METRICS, is_plausible

_LOGGER = logging.getLogger(__name__)


class GatewayError(RuntimeError):
    """Raised when the gateway cannot be reached or answers unusably."""


@dataclass(frozen=True)
class Reading:
    metric: str
    value: float
    unit: str
    path: str
    plausible: bool


def _import_bosch():
    try:
        import aiohttp  # noqa: F401 - presence check; the session is built by the caller
        import bosch_thermostat_client as bosch
        from bosch_thermostat_client.const import HTTP, XMPP
        from bosch_thermostat_client.const.ivt import IVT
        from bosch_thermostat_client.const.easycontrol import EASYCONTROL
        from bosch_thermostat_client.const.nefit import NEFIT
    except ImportError as err:  # pragma: no cover - depends on environment
        raise GatewayError(
            "bosch-thermostat-client saknas. Installera med: pip install -r requirements.txt"
        ) from err
    return bosch, {"HTTP": HTTP, "XMPP": XMPP}, {"IVT": IVT, "EASYCONTROL": EASYCONTROL, "NEFIT": NEFIT}


class Client:
    """Async context manager over one gateway connection.

    Usage:
        async with Client(config) as client:
            resources = await client.snapshot()
    """

    def __init__(self, config: Config) -> None:
        self._config = config
        self._session: Any = None
        self._gateway: Any = None

    async def __aenter__(self) -> "Client":
        # Checked first so a missing dependency yields the friendly message.
        bosch, protocols, devices = _import_bosch()
        import aiohttp

        device = self._config.device_type.upper()
        protocol = self._config.protocol.upper()
        if device not in devices:
            raise GatewayError(f"Okänd enhetstyp {device!r}. Välj en av: {', '.join(devices)}.")
        if protocol not in protocols:
            raise GatewayError(f"Okänt protokoll {protocol!r}. Välj HTTP eller XMPP.")

        self._session = aiohttp.ClientSession()
        gateway_cls = bosch.gateway_chooser(device_type=devices[device])
        self._gateway = gateway_cls(
            session=self._session,
            session_type=protocols[protocol],
            host=self._config.host,
            access_token=self._config.access_token,
            password=self._config.password,
        )
        self._gateway.set_timeout(self._config.timeout)

        uuid = await self._gateway.check_connection()
        if not uuid:
            await self._close()
            raise GatewayError(
                f"Fick inget svar från {self._config.host}. Kontrollera IP, access token och lösenord."
            )
        _LOGGER.info("Ansluten till gateway %s", uuid)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._close()

    async def _close(self) -> None:
        if self._gateway is not None:
            await self._gateway.close(force=True)
            self._gateway = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def gateway(self) -> Any:
        if self._gateway is None:
            raise GatewayError("Klienten är inte ansluten — använd 'async with Client(...)'.")
        return self._gateway

    async def snapshot(self) -> list[Resource]:
        """Full rawscan, flattened to leaf resources."""
        raw = await self.gateway.rawscan()
        resources = flatten(raw)
        if not resources:
            raise GatewayError("Rawscan gav inga resurser — firmware eller behörighet kan sakna stöd.")
        return resources

    async def read(self, mapping: Mapping[str, str]) -> dict[str, Reading]:
        """Read one value per mapped metric.

        A path that errors or returns a non-numeric value is skipped with a log
        line rather than aborting the poll — a single bad path should not cost
        the whole sample.
        """
        readings: dict[str, Reading] = {}
        for metric, path in mapping.items():
            if metric not in METRICS:
                _LOGGER.warning("Hoppar över okänd metrik %s", metric)
                continue
            try:
                response = await self.gateway.raw_query(path)
            except Exception as err:  # noqa: BLE001 - one bad path must not kill the poll
                _LOGGER.warning("Kunde inte läsa %s (%s): %s", metric, path, err)
                continue
            if not isinstance(response, Mapping) or "value" not in response:
                _LOGGER.warning("Oväntat svar för %s (%s): %r", metric, path, response)
                continue
            value = response["value"]
            if isinstance(value, bool):
                value = float(value)
            if not isinstance(value, (int, float)):
                _LOGGER.debug("Icke-numeriskt värde för %s (%s): %r", metric, path, value)
                continue
            value = float(value)
            readings[metric] = Reading(
                metric=metric,
                value=value,
                unit=str(response.get("unitOfMeasure", "") or ""),
                path=path,
                plausible=is_plausible(metric, value),
            )
        return readings
