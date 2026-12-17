"""The overview's CPU sparklines: 24 hours per host as one small SVG path.

One query for every host on the page (5-minute averages), plus one for the raw samples the
scheduler hasn't averaged yet, so the line is current to the minute. Each host's samples are
averaged into SPARK_BUCKETS equal slices; a slice with no sample leaves a gap in the line
(a new "M"), never a straight line across an outage.

The path is built from floats only: no agent text ever goes into it, and the result matches
^[ML0-9., ]*$ (tests/test_console_overview.py), so the page and overview.js can use it as an
attribute value as is. `host_ids` must already be the owner's hosts (overview_context()).
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from metrics.models import HostSample, Resolution

SPARK_HOURS = 24
SPARK_BUCKETS = 48  # 30 minutes each
SPARK_W = 120
SPARK_H = 24
_PAD = 1.0  # keeps a 0% or 100% line off the edge of the box


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def spark_path(values: Sequence[float | None], w: int = SPARK_W, h: int = SPARK_H) -> str:
    """An SVG path for percentages (0..100), one value per slice, None for a gap."""
    if not values or all(v is None for v in values):
        return ""
    step = w / max(1, len(values) - 1)
    parts: list[str] = []
    drawing = False
    for index, value in enumerate(values):
        if value is None:
            drawing = False
            continue
        x = _clamp(index * step, 0, w)
        y = _clamp(h - _PAD - (_clamp(value, 0, 100) / 100) * (h - 2 * _PAD), 0, h)
        parts.append(f"{'L' if drawing else 'M'}{x:.1f},{y:.1f}")
        drawing = True
    return " ".join(parts)


def cpu_sparks(host_ids: Iterable[int], now: datetime) -> dict[int, str]:
    """{host id: path} for these hosts; "" for a host without samples in the last 24 h."""
    ids = list(host_ids)
    if not ids:
        return {}
    start = now - timedelta(hours=SPARK_HOURS)
    rows = HostSample.objects.filter(
        host_id__in=ids, at__gte=start, at__lte=now, cpu_pct__isnull=False
    )
    averaged = list(rows.filter(res=Resolution.FIVE_MIN).values_list("host_id", "at", "cpu_pct"))
    newest: dict[int, datetime] = {}
    for host_id, at, _ in averaged:
        if host_id not in newest or at > newest[host_id]:
            newest[host_id] = at
    # Raw samples only where no 5-minute average covers them yet: the last few minutes of a
    # host with averages, the whole window of a host without any (new, or no CPU yet). Two
    # windows, so one new host never makes every poll read 24 h of everyone's raw rows.
    raw_rows = rows.filter(res=Resolution.RAW)
    with_avg = [h for h in ids if h in newest]
    without = [h for h in ids if h not in newest]
    raw: list[tuple[int, datetime, float]] = []
    if with_avg:
        raw += raw_rows.filter(host_id__in=with_avg, at__gt=min(newest.values())).values_list(
            "host_id", "at", "cpu_pct"
        )
    if without:
        raw += raw_rows.filter(host_id__in=without).values_list("host_id", "at", "cpu_pct")
    buckets: dict[int, list[list[float]]] = defaultdict(lambda: [[] for _ in range(SPARK_BUCKETS)])
    size = SPARK_HOURS * 3600 / SPARK_BUCKETS

    def add(host_id: int, at: datetime, value: float) -> None:
        index = int((at - start).total_seconds() // size)
        buckets[host_id][min(SPARK_BUCKETS - 1, max(0, index))].append(value)

    for host_id, at, value in averaged:
        add(host_id, at, value)
    for host_id, at, value in raw:
        covered = newest.get(host_id)
        if covered is None or at >= covered + timedelta(minutes=5):
            add(host_id, at, value)
    return {
        host_id: spark_path([sum(b) / len(b) if b else None for b in buckets[host_id]])
        if host_id in buckets
        else ""
        for host_id in ids
    }
