"""Command line interface."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, Paths, load_site, missing_site_facts, write_site_template
from .discovery import load_mapping, save_mapping, suggest
from .metrics import METRICS, label
from .plot import PlotError, plot
from .report import exit_code, render_json, render_text
from .rules import evaluate
from .storage import Store


def _log_setup(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


def _paths(args: argparse.Namespace) -> Paths:
    """File locations only — used by the commands that never touch the gateway."""
    paths = Paths.from_env()
    if args.db:
        paths = Paths(db_path=Path(args.db), mapping_path=paths.mapping_path, site_path=paths.site_path)
    return paths


def _config(args: argparse.Namespace) -> Config:
    """Credentials plus file locations — used by discover and poll."""
    config = Config.from_env()
    return Config(**{**config.__dict__, "paths": _paths(args)})


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_init_site(args: argparse.Namespace) -> int:
    path = Path(args.path)
    try:
        write_site_template(path)
    except ConfigError as err:
        print(err, file=sys.stderr)
        return 2
    print(f"Skrev mall till {path}. Fyll i uppgifterna för anläggningen och kör sedan 'validate'.")
    return 0


async def _discover(config: Config, out: Path) -> int:
    from .client import Client, GatewayError

    try:
        async with Client(config) as client:
            resources = await client.snapshot()
    except GatewayError as err:
        print(err, file=sys.stderr)
        return 2

    result = suggest(resources)
    save_mapping(result, out)

    with Store(config.paths.db_path) as store:
        store.save_snapshot([r.__dict__ for r in resources])

    print(f"Läste {len(resources)} resurser från gatewayen.")
    print(f"Föreslagen mappning skriven till {out}.")
    if result.unmatched:
        print("\nInga träffar för följande metriker — leta upp dem manuellt i ögonblicksbilden:")
        for metric in result.unmatched:
            print(f"  - {metric}: {label(metric)}")
    low = [m for m, s in result.alternatives.items() if not s[0].plausible]
    if low:
        print("\nLåg tillförlitlighet (värdet ser orimligt ut) — granska extra noga:")
        for metric in low:
            print(f"  - {metric}: {result.chosen[metric]}")
    print("\nGranska mapping.json innan du litar på valideringen.")
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    config = _config(args)
    return asyncio.run(_discover(config, Path(args.out or config.paths.mapping_path)))


async def _poll_once(config: Config, mapping_path: Path, store: Store) -> int:
    from .client import Client, GatewayError

    mapping = load_mapping(mapping_path)
    try:
        async with Client(config) as client:
            readings = await client.read(mapping)
    except GatewayError as err:
        print(err, file=sys.stderr)
        return 0

    implausible = [r.metric for r in readings.values() if not r.plausible]
    store.record_readings(
        {m: r.value for m, r in readings.items()},
        {m: r.unit for m, r in readings.items()},
    )
    if implausible:
        logging.getLogger(__name__).warning(
            "Orimliga värden (kontrollera mappningen): %s", ", ".join(implausible)
        )
    return len(readings)


async def _poll(config: Config, args: argparse.Namespace) -> int:
    mapping_path = Path(args.mapping or config.paths.mapping_path)
    if not mapping_path.exists():
        print(f"Hittar ingen mappning på {mapping_path}. Kör 'geo600c discover' först.", file=sys.stderr)
        return 2

    with Store(config.paths.db_path) as store:
        if args.once:
            count = await _poll_once(config, mapping_path, store)
            print(f"Sparade {count} värden i {config.paths.db_path}.")
            return 0
        print(f"Loggar var {args.interval} s till {config.paths.db_path}. Avbryt med Ctrl-C.")
        while True:
            count = await _poll_once(config, mapping_path, store)
            logging.getLogger(__name__).info("Sparade %d värden", count)
            await asyncio.sleep(args.interval)


def cmd_poll(args: argparse.Namespace) -> int:
    config = _config(args)
    try:
        return asyncio.run(_poll(config, args))
    except KeyboardInterrupt:
        print("\nAvbruten.")
        return 0


def cmd_settings(args: argparse.Namespace) -> int:
    """Print the latest stored value for every mapped metric."""
    paths = _paths(args)
    with Store(paths.db_path) as store:
        latest = store.latest_readings()
    if not latest:
        print("Ingen data lagrad ännu. Kör 'geo600c poll --once' först.", file=sys.stderr)
        return 2

    width = max(len(label(m)) for m in latest)
    for kind in ("setting", "reading"):
        rows = [(m, v) for m, v in sorted(latest.items()) if METRICS.get(m) and METRICS[m].kind == kind]
        if not rows:
            continue
        print(f"\n{'Inställningar' if kind == 'setting' else 'Avläsningar'}")
        print("-" * (width + 20))
        for metric, value in rows:
            spec = METRICS[metric]
            print(f"{spec.label:<{width}}  {value:>8g} {spec.unit}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    paths = _paths(args)
    site_path = Path(args.site or paths.site_path)
    try:
        site = load_site(site_path)
    except ConfigError as err:
        print(err, file=sys.stderr)
        return 2

    with Store(paths.db_path) as store:
        latest = store.latest_readings()
        values = {**latest, **site}
        findings = evaluate(values)
        if args.save:
            store.save_validation(findings)

    missing = missing_site_facts(site)
    if args.json:
        print(render_json(findings))
    else:
        print(render_text(findings, colour=sys.stdout.isatty(), verbose=args.verbose))
        if missing:
            print("\nSaknade anläggningsuppgifter i " + str(site_path) + ": " + ", ".join(missing))
    return exit_code(findings, strict=args.strict)


def cmd_plot(args: argparse.Namespace) -> int:
    paths = _paths(args)
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    with Store(paths.db_path) as store:
        try:
            out = plot(store, Path(args.out), since=since, dark=args.dark)
        except PlotError as err:
            print(err, file=sys.stderr)
            return 2
    print(f"Skrev {out}")
    return 0


# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geo600c",
        description="Logga, läs ut och validera en IVT Geo 600C via den lokala gatewayen.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="Utförlig loggning")
    parser.add_argument("--db", help="Sökväg till SQLite-filen (annars GEO600C_DB)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-site", help="Skriv en mall för anläggningens uppgifter")
    p.add_argument("--path", default="data/site.json")
    p.set_defaults(func=cmd_init_site)

    p = sub.add_parser("discover", help="Skanna gatewayen och föreslå en mappning")
    p.add_argument("--out", help="Sökväg för mapping.json")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("poll", help="Logga värden till databasen")
    p.add_argument("--interval", type=float, default=300.0, help="Sekunder mellan avläsningar")
    p.add_argument("--once", action="store_true", help="Läs en gång och avsluta")
    p.add_argument("--mapping", help="Sökväg till mapping.json")
    p.set_defaults(func=cmd_poll)

    p = sub.add_parser("settings", help="Visa senast lästa inställningar och värden")
    p.set_defaults(func=cmd_settings)

    p = sub.add_parser("validate", help="Kör valideringsreglerna mot senaste data")
    p.add_argument("--site", help="Sökväg till site.json")
    p.add_argument("--json", action="store_true", help="Skriv ut som JSON")
    p.add_argument("--save", action="store_true", help="Spara resultatet i databasen")
    p.add_argument(
        "--strict",
        action="store_true",
        help="Behandla regler som inte kunde avgöras som fel (för cron/CI)",
    )
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("plot", help="Rita grafer över loggade värden")
    p.add_argument("--days", type=float, default=7.0, help="Antal dygn bakåt")
    p.add_argument("--out", default="data/geo600c.png")
    p.add_argument("--dark", action="store_true", help="Mörkt tema")
    p.set_defaults(func=cmd_plot)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _log_setup(args.verbose)
    try:
        return int(args.func(args))
    except ConfigError as err:
        print(err, file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
