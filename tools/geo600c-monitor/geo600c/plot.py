"""Charts of logged readings.

Design constraints, applied deliberately:

* One unit per axis. Panels never carry two y-scales; a group whose metrics
  disagree on unit is rejected rather than squeezed onto a twin axis.
* Colour follows the metric, not its rank in the current selection, so filtering
  a series out never repaints the survivors.
* Every series is direct-labelled at its last point, which is also the relief
  required for the palette steps that sit below 3:1 on the light surface.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Sequence

from .metrics import label, unit
from .storage import Point, Store


class PlotError(RuntimeError):
    """Raised when a chart cannot be drawn as specified."""


# Validated categorical palette (light / dark steps of the same eight hues).
# Slots are assigned per metric below and never cycled.
PALETTE_LIGHT = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948")
PALETTE_DARK = ("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767")

THEME_LIGHT = {
    "surface": "#fcfcfb",
    "primary": "#0b0b0b",
    "secondary": "#52514e",
    "muted": "#898781",
    "grid": "#e1e0d9",
    "axis": "#c3c2b7",
}
THEME_DARK = {
    "surface": "#1a1a19",
    "primary": "#ffffff",
    "secondary": "#c3c2b7",
    "muted": "#898781",
    "grid": "#2c2c2a",
    "axis": "#383835",
}

#: Fixed slot per metric. Stable across runs and across which metrics are present.
SERIES_SLOT: Mapping[str, int] = {
    "outdoor_temp": 0,
    "flow_temp": 1,
    "return_temp": 2,
    "room_temp": 3,
    "dhw_temp": 1,
    "brine_in_temp": 0,
    "brine_out_temp": 2,
    "heating_pressure": 0,
    "compressor_starts_per_day": 1,
}


@dataclass(frozen=True)
class Panel:
    """One subplot: a title and the metrics drawn in it. All must share a unit."""

    title: str
    metrics: tuple[str, ...]
    min_span: float = 0.0
    """Smallest y-range the panel is allowed to show. Without it a reading that
    is genuinely steady — system pressure wandering 0.03 bar — gets stretched
    across the full panel height and reads as dramatic movement."""


DEFAULT_PANELS: tuple[Panel, ...] = (
    Panel("Systemtemperaturer", ("outdoor_temp", "flow_temp", "return_temp", "room_temp"), min_span=10.0),
    Panel("Köldbärare", ("brine_in_temp", "brine_out_temp"), min_span=5.0),
    Panel("Varmvatten", ("dhw_temp",), min_span=10.0),
    Panel("Systemtryck", ("heating_pressure",), min_span=1.0),
)


def _apply_min_span(ax, min_span: float) -> None:
    """Widen the y-limits symmetrically until they cover at least `min_span`."""
    if min_span <= 0:
        return
    low, high = ax.get_ylim()
    span = high - low
    if span >= min_span:
        return
    pad = (min_span - span) / 2.0
    ax.set_ylim(low - pad, high + pad)


def _check_single_unit(panel: Panel) -> str:
    units = {unit(m) for m in panel.metrics}
    if len(units) > 1:
        raise PlotError(
            f"Panelen {panel.title!r} blandar enheter ({', '.join(sorted(units))}). "
            "Dela upp den i en panel per enhet i stället för att införa en andra y-axel."
        )
    return units.pop() if units else ""


def plot(
    store: Store,
    out_path: Path,
    since: datetime | None = None,
    until: datetime | None = None,
    panels: Sequence[Panel] = DEFAULT_PANELS,
    dark: bool = False,
    dpi: int = 144,
) -> Path:
    """Render the panels that have data into a single stacked figure."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
    except ImportError as err:  # pragma: no cover - depends on environment
        raise PlotError("matplotlib saknas. Installera med: pip install -r requirements.txt") from err

    theme = THEME_DARK if dark else THEME_LIGHT
    palette = PALETTE_DARK if dark else PALETTE_LIGHT

    if since is None:
        since = datetime.now(timezone.utc) - timedelta(days=7)

    loaded: list[tuple[Panel, str, dict[str, list[Point]]]] = []
    for panel in panels:
        panel_unit = _check_single_unit(panel)
        series = {m: store.series(m, since, until) for m in panel.metrics}
        series = {m: pts for m, pts in series.items() if pts}
        if series:
            loaded.append((panel, panel_unit, series))

    if not loaded:
        raise PlotError(
            "Ingen data i det valda intervallet. Kör 'geo600c poll' en stund först, "
            "eller vidga intervallet med --days."
        )

    fig, axes = plt.subplots(
        len(loaded), 1, figsize=(11, 2.6 * len(loaded) + 1.0), sharex=True, squeeze=False
    )
    fig.patch.set_facecolor(theme["surface"])

    for ax, (panel, panel_unit, series) in zip((a[0] for a in axes), loaded):
        ax.set_facecolor(theme["surface"])
        ax.grid(True, color=theme["grid"], linewidth=0.8, alpha=1.0)
        ax.set_axisbelow(True)
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        for spine in ("left", "bottom"):
            ax.spines[spine].set_color(theme["axis"])
            ax.spines[spine].set_linewidth(1.0)

        for metric, points in series.items():
            colour = palette[SERIES_SLOT.get(metric, 0) % len(palette)]
            xs = [p.ts for p in points]
            ys = [p.value for p in points]
            ax.plot(xs, ys, color=colour, linewidth=2.0, label=label(metric), solid_capstyle="round")
            # Direct label at the last point — identity without relying on colour.
            ax.annotate(
                label(metric),
                xy=(xs[-1], ys[-1]),
                xytext=(6, 0),
                textcoords="offset points",
                color=theme["secondary"],
                fontsize=8,
                va="center",
                clip_on=False,
            )

        _apply_min_span(ax, panel.min_span)

        ax.set_title(panel.title, color=theme["primary"], fontsize=11, loc="left", pad=10)
        ax.set_ylabel(panel_unit, color=theme["muted"], fontsize=9)
        ax.tick_params(colors=theme["muted"], labelsize=9)
        if len(series) >= 2:
            # Anchored above the axes: a legend inside the plot area collides with
            # whichever series happens to run through the corner.
            legend = ax.legend(
                loc="lower right",
                bbox_to_anchor=(1.0, 1.0),
                frameon=False,
                fontsize=8,
                ncols=len(series),
                handlelength=1.6,
                columnspacing=1.4,
            )
            for text in legend.get_texts():
                text.set_color(theme["secondary"])

    bottom = axes[-1][0]
    bottom.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    fig.autofmt_xdate()

    # Room on the right for the direct labels.
    fig.tight_layout(rect=(0, 0, 0.88, 1))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=dpi, facecolor=theme["surface"])
    plt.close(fig)
    return out_path
