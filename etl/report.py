"""Load summary: row counts, issues per rule, and how empty each parameter is.

Owner: Member 1 (data/DB)
"""
import statistics
from collections import Counter

from etl.cpcb import CPCB_SOURCE
from etl.rules import PARAMS


def coverage_report(samples):
    """Filled share and min/median/max of each parameter, per source."""
    lines = []
    for source in sorted({s["source"] for s in samples}):
        rows = [s for s in samples if s["source"] == source]
        lines.append(f"\n{source}: {len(rows)} rows")
        lines.append(f"  {'column':15} {'filled':>13} {'share':>6}  {'status':12} min / median / max")
        for column in PARAMS:
            values = [s[column] for s in rows if s[column] is not None]
            share = len(values) / len(rows)
            status = "MISSING" if not values else "MOSTLY EMPTY" if share < 0.5 else "ok"
            spread = (f"{min(values):g} / {statistics.median(values):g} / {max(values):g}"
                      if values else "-")
            lines.append(f"  {column:15} {f'{len(values)}/{len(rows)}':>13} {share:6.0%}  "
                         f"{status:12} {spread}")
        if source == CPCB_SOURCE:
            lines.append("  filled share by year:")
            for year in sorted({s["year"] for s in rows}):
                part = [s for s in rows if s["year"] == year]
                shares = " ".join(
                    f"{c}={sum(s[c] is not None for s in part) / len(part):.0%}" for c in PARAMS)
                lines.append(f"    {year} (n={len(part)}): {shares}")
    return "\n".join(lines)


def summary(stations, samples, rain, log):
    lines = [f"stations: {len(stations)}", f"sample rows: {len(samples)}"]
    for (source, stat), n in sorted(Counter((s["source"], s["stat"]) for s in samples).items()):
        lines.append(f"  {source} [{stat}]: {n}")
    lines.append(f"sample_context rows: {len(rain)}")
    lines.append("\nissues (file, rule, action): count")
    for (file, rule, action), n in sorted(log.counts().items()):
        lines.append(f"  {file:20} {rule:34} {action:13} {n}")
    return "\n".join(lines) + "\n" + coverage_report(samples)
