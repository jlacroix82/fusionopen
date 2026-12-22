"""Historical queue sensitivity. Never issue admissions, read a device or change a policy."""
from __future__ import annotations

import bisect
import heapq
import math
import statistics


def samples(source, origin):
    """Ignore unsupported telemetry as a unit. Accept only the numeric Swarm sample schema."""
    raw = source.get("h")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 10000:
        return []
    ticks = []
    for v in raw:
        if not isinstance(v, list) or len(v) != 7:
            return []
        if any(type(x) not in (int, float) or not 0 <= x <= 10**15 for x in v):
            return []
        if v[0] > 86400 * 31 or v[6] > 100 or any(type(v[i]) is not int for i in (1, 2, 3)):
            return []
        at = round(1000 * v[0]) - origin
        if ticks and at < ticks[-1][0]:
            return []
        ticks.append((at, v[2], v[3], round(v[4]), round(v[6], 2)))
    return ticks


def _feed(row, slots):
    """Replay an identical sequence of opportunities. After congestion, reopen in steps.

    The historical engine counters include batch work. Do not subtract that work twice.
    Use engine headroom only as a cap on new starts per tick. Track virtual occupancy
    separately. An unobserved tick grants no starts.
    """
    offsets, ticks = row["offsets"], row["telemetry"]
    active = [[], []]
    index = [0, 0]
    last, rate, step = None, 0, 1
    finish = [0, 0]
    peak = [0, 0]
    for at, running, waiting, throughput, cache in ticks:
        if at < 0 or at == last:
            continue
        if last is not None and at - last > 2500:
            step = 1
        last = at
        if waiting or cache >= 92 or running >= slots:
            step = 1
            continue
        if cache >= 85 or (rate and throughput * 4 < rate * 3):
            step = 1
        rate = throughput
        for k, busy in enumerate(active):
            while busy and busy[0] <= at:
                heapq.heappop(busy)
            room = min(slots - running, slots - len(busy), step if k else slots)
            count = 0
            while count < room and index[k] < len(offsets) and offsets[index[k]] <= at:
                stop = at + row["jobs"][index[k]][0]
                heapq.heappush(busy, stop)
                finish[k] = max(finish[k], stop)
                count += 1
                index[k] += 1
            peak[k] = max(peak[k], count)
        step = min(slots, step * 2)
    return (finish, peak) if min(index) == len(offsets) else None


def simulate(rows, slots):
    """Pair only complete simulations. Always display coverage, including unfinished cases."""
    covered, waiting, paired = 0, 0, []
    spans = []
    for r in rows:
        ticks = r["telemetry"]
        releases = r["offsets"]
        if not ticks or len(releases) < 2:
            continue
        gap, end = max((t - s, i) for i, (s, t) in enumerate(zip(releases, releases[1:]), 1))
        spans.append(gap)
        if gap:
            i = bisect.bisect_left(ticks, (releases[end-1],))
            j = bisect.bisect_left(ticks, (releases[end],))
            covered += int(i < j)
            waiting += int(any(t[2] for t in ticks[i:j]))
        if pair := _feed(r, slots):
            paired.append(pair)
    if not spans:
        return None
    result = dict(sampled=len(spans), gap_ms=statistics.median(spans), observed_gaps=covered,
                  queued_gaps=waiting, paired=len(paired), incomplete=len(spans)-len(paired))
    if paired:
        times = [sum(row[0][k] for row in paired) for k in range(2)]
        peaks = [sorted(row[1][k] for row in paired)[math.ceil(len(paired)*.95)-1] for k in range(2)]
        result.update(reference_peak=peaks[0], adaptive_peak=peaks[1],
                      throughput_pct=round(100*(times[0]-times[1])/times[1], 3) if times[1] else None)
    return result
