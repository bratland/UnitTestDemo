"""Human-readable rendering of validation findings."""

from __future__ import annotations

import json
from typing import Iterable, Sequence

from .rules import Finding, Status

SYMBOLS = {
    Status.PASS: "OK  ",
    Status.WARN: "VARN",
    Status.FAIL: "FEL ",
    Status.UNKNOWN: "?   ",
}

# ANSI colours, applied only when stdout is a terminal.
COLOURS = {
    Status.PASS: "\033[32m",
    Status.WARN: "\033[33m",
    Status.FAIL: "\033[31m",
    Status.UNKNOWN: "\033[90m",
}
RESET = "\033[0m"


def summarise(findings: Sequence[Finding]) -> dict[str, int]:
    counts = {status.value: 0 for status in Status}
    for finding in findings:
        counts[finding.status.value] += 1
    return counts


def render_text(findings: Sequence[Finding], colour: bool = False, verbose: bool = False) -> str:
    """One line per finding, worst first, with detail indented beneath."""
    lines: list[str] = []
    for finding in findings:
        symbol = SYMBOLS[finding.status]
        if colour:
            symbol = f"{COLOURS[finding.status]}{symbol}{RESET}"
        lines.append(f"{symbol} {finding.rule_id}  {finding.title}")
        lines.append(f"       {finding.message}")
        if verbose or finding.status in (Status.WARN, Status.FAIL):
            lines.append(f"       Förväntat: {finding.expected}")
            lines.append(f"       Källa:     {finding.reference}")
        lines.append("")

    counts = summarise(findings)
    lines.append(
        f"Summering: {counts['fail']} fel, {counts['warn']} varningar, "
        f"{counts['pass']} godkända, {counts['unknown']} kunde inte avgöras."
    )
    if counts["unknown"]:
        lines.append("Poster märkta '?' saknar indata — komplettera mapping.json eller site.json.")
    return "\n".join(lines)


def render_json(findings: Iterable[Finding]) -> str:
    payload = [
        {
            "rule_id": f.rule_id,
            "title": f.title,
            "status": f.status.value,
            "message": f.message,
            "observed": f.observed,
            "expected": f.expected,
            "reference": f.reference,
        }
        for f in findings
    ]
    return json.dumps(payload, indent=2, ensure_ascii=False)


def exit_code(findings: Sequence[Finding], strict: bool = False) -> int:
    """0 clean, 1 warnings, 2 failures — usable from cron or CI.

    With `strict`, a rule that could not be evaluated counts as a failure. Use it
    once the mapping is complete, so a metric that silently stops arriving is
    caught instead of quietly dropping out of the report.
    """
    counts = summarise(findings)
    if counts["fail"] or (strict and counts["unknown"]):
        return 2
    if counts["warn"]:
        return 1
    return 0
