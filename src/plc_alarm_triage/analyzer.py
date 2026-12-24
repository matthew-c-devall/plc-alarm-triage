"""Alarm analysis: pairing, burst/cascade grouping, first-out, chatter, Pareto.

The core is deterministic: the same input rows and parameters always produce
the same report dict (no clocks, no randomness, no I/O).

Definitions used throughout (also echoed into report.json metadata):

* activation   - one ACTIVE transition of one alarm id.
* episode      - a run of activations in which no gap between consecutive
                 activations exceeds the burst window (chain linking).
* first-out    - the earliest activation in an episode. Exact timestamp ties
                 are broken by higher severity, then alarm id (A-Z).
* cascade      - an episode with at least one downstream alarm id.
* chattering   - >= chatter_count activations of one alarm inside a rolling
                 chatter_window (ISA-18.2 style nuisance alarm check).
* downtime     - alarm-active time (ACTIVE -> CLEARED). Per-alarm totals sum
                 each activation; episode and station totals merge overlapping
                 intervals so simultaneous alarms are not double counted.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Optional

from . import __version__
from .models import ACKED, ACTIVE, CLEARED, Activation, AlarmEvent

SCHEMA_VERSION = "1.0"

SEVERITY_RANK = {
    "CRITICAL": 4, "EMERGENCY": 4, "FATAL": 4,
    "HIGH": 3, "MAJOR": 3, "FAULT": 3, "ALARM": 3, "ERROR": 3,
    "MEDIUM": 2, "WARNING": 2, "MINOR": 2, "WARN": 2,
    "LOW": 1,
    "INFO": 0, "ADVISORY": 0, "INFORMATION": 0, "UNKNOWN": 0,
}

SHIFTS = (
    ("Shift 1", "06:00-14:00"),
    ("Shift 2", "14:00-22:00"),
    ("Shift 3", "22:00-06:00"),
)

FLOOD_WINDOW_S = 600.0  # ISA-18.2 style 10-minute alarm-rate window


def severity_rank(severity: str) -> int:
    return SEVERITY_RANK.get((severity or "").upper(), 0)


def shift_for_hour(hour: int) -> str:
    if 6 <= hour < 14:
        return "Shift 1"
    if 14 <= hour < 22:
        return "Shift 2"
    return "Shift 3"


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return None if dt is None else dt.isoformat(timespec="milliseconds")


def _secs(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds()


def _num(value: float):
    return int(value) if float(value).is_integer() else float(value)


def _mode(values) -> str:
    counts = Counter(values)
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 2) if whole else 0.0


def _union_seconds(intervals) -> float:
    total = 0.0
    cur_s = cur_e = None
    for start, end in sorted(intervals):
        if cur_e is None:
            cur_s, cur_e = start, end
        elif start <= cur_e:
            if end > cur_e:
                cur_e = end
        else:
            total += _secs(cur_s, cur_e)
            cur_s, cur_e = start, end
    if cur_e is not None:
        total += _secs(cur_s, cur_e)
    return total


# --------------------------------------------------------------------------
# Step 1: pair ACTIVE -> CLEARED
# --------------------------------------------------------------------------

def pair_activations(events, state_present: bool = True):
    """Return (activations, stats). Never raises on unbalanced logs."""
    stats = {
        "duplicate_active_ignored": 0,
        "reactivated_without_clear": 0,
        "unmatched_cleared": 0,
        "unmatched_ack": 0,
        "unclosed_at_end_of_log": 0,
    }
    activations = []
    open_by_id: dict = {}
    for ev in events:
        if ev.state == ACTIVE:
            cur = open_by_id.get(ev.alarm_id)
            if cur is not None:
                if cur.active_ts == ev.ts:
                    stats["duplicate_active_ignored"] += 1
                    continue
                cur.orphan = True
                cur.orphan_reason = "reactivated_without_clear"
                stats["reactivated_without_clear"] += 1
            act = Activation(ev.row, ev.alarm_id, ev.message, ev.severity, ev.station, ev.ts)
            activations.append(act)
            open_by_id[ev.alarm_id] = act
        elif ev.state == CLEARED:
            cur = open_by_id.pop(ev.alarm_id, None)
            if cur is None:
                stats["unmatched_cleared"] += 1
            else:
                cur.cleared_ts = ev.ts
        elif ev.state == ACKED:
            cur = open_by_id.get(ev.alarm_id)
            if cur is not None and cur.ack_ts is None:
                cur.ack_ts = ev.ts
            else:
                stats["unmatched_ack"] += 1
    if state_present:
        for cur in open_by_id.values():
            cur.orphan = True
            cur.orphan_reason = "no_clear_before_end_of_log"
            stats["unclosed_at_end_of_log"] += 1
    return activations, stats


# --------------------------------------------------------------------------
# Step 2: burst grouping, first-out, cascades
# --------------------------------------------------------------------------

def _sort_key(a: Activation):
    return (a.active_ts, -severity_rank(a.severity), a.alarm_id, a.seq)


def group_bursts(activations, burst_window: float):
    """Chain-link activations into episodes using the burst window (seconds)."""
    ordered = sorted(activations, key=_sort_key)
    groups = []
    current: list = []
    last_ts = None
    for act in ordered:
        if current and _secs(last_ts, act.active_ts) > burst_window:
            groups.append(current)
            current = []
        current.append(act)
        last_ts = act.active_ts
    if current:
        groups.append(current)
    return groups


def _build_episode(number: int, group) -> dict:
    first = group[0]
    ties = sorted(
        {a.alarm_id for a in group
         if a.active_ts == first.active_ts and a.alarm_id != first.alarm_id}
    )
    downstream: dict = {}
    root_repeats = 0
    for act in group[1:]:
        if act.alarm_id == first.alarm_id:
            root_repeats += 1
            continue
        entry = downstream.get(act.alarm_id)
        if entry is None:
            downstream[act.alarm_id] = {
                "alarm_id": act.alarm_id,
                "message": act.message,
                "station": act.station,
                "severity": act.severity,
                "offset_s": round(_secs(first.active_ts, act.active_ts), 3),
                "activations": 1,
            }
        else:
            entry["activations"] += 1
    closed = [(a.active_ts, a.cleared_ts) for a in group if a.cleared_ts is not None]
    end = max([group[-1].active_ts] + [c for _, c in closed])
    downstream_list = list(downstream.values())
    return {
        "episode_id": "EP-%04d" % number,
        "start": _iso(first.active_ts),
        "end": _iso(end),
        "burst_span_s": round(_secs(first.active_ts, group[-1].active_ts), 3),
        "duration_s": round(_secs(first.active_ts, end), 3),
        "downtime_s": round(_union_seconds(closed), 3),
        "alarm_activations": len(group),
        "distinct_alarms": 1 + len(downstream_list),
        "is_cascade": bool(downstream_list),
        "first_out": {
            "alarm_id": first.alarm_id,
            "message": first.message,
            "station": first.station,
            "severity": first.severity,
            "timestamp": _iso(first.active_ts),
        },
        "first_out_tie_with": ties,
        "root_repeat_activations": root_repeats,
        "downstream": downstream_list,
        "orphan_alarm_count": sum(1 for a in group if a.orphan),
        "signature": " > ".join([first.alarm_id] + [d["alarm_id"] for d in downstream_list]),
        "_root": first.alarm_id,
        "_down_ids": [d["alarm_id"] for d in downstream_list],
    }


def _first_out_triggers(episodes, desc):
    agg: dict = {}
    for ep in episodes:
        root = ep["_root"]
        row = agg.setdefault(root, {
            "alarm_id": root, "first_out_count": 0, "cascade_count": 0,
            "tie_wins": 0, "downstream_total": 0, "total_episode_downtime_s": 0.0,
        })
        row["first_out_count"] += 1
        row["total_episode_downtime_s"] += ep["downtime_s"]
        if ep["is_cascade"]:
            row["cascade_count"] += 1
            row["downstream_total"] += len(ep["_down_ids"])
        if ep["first_out_tie_with"]:
            row["tie_wins"] += 1
    total = len(episodes)
    rows = []
    for root, row in agg.items():
        d = desc[root]
        rows.append({
            "alarm_id": root,
            "message": d["message"],
            "station": d["station"],
            "severity": d["severity"],
            "first_out_count": row["first_out_count"],
            "pct_of_episodes": _pct(row["first_out_count"], total),
            "cascade_count": row["cascade_count"],
            "avg_downstream_alarms": round(
                row["downstream_total"] / row["cascade_count"], 2) if row["cascade_count"] else 0.0,
            "tie_wins": row["tie_wins"],
            "total_episode_downtime_s": round(row["total_episode_downtime_s"], 3),
        })
    rows.sort(key=lambda r: (-r["first_out_count"], -r["total_episode_downtime_s"], r["alarm_id"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows


def _cascade_signatures(episodes, desc):
    agg: dict = {}
    for ep in episodes:
        if not ep["is_cascade"]:
            continue
        key = (ep["_root"], tuple(sorted(set(ep["_down_ids"]))))
        row = agg.get(key)
        if row is None:
            row = agg[key] = {
                "root": ep["_root"], "order": list(ep["_down_ids"]), "count": 0,
                "downtime": 0.0, "span": 0.0, "first": ep["start"], "last": ep["start"],
                "example": ep["episode_id"],
            }
        row["count"] += 1
        row["downtime"] += ep["downtime_s"]
        row["span"] += ep["burst_span_s"]
        row["last"] = ep["start"]
    rows = []
    for (root, _), row in agg.items():
        d = desc[root]
        rows.append({
            "signature": " > ".join([root] + row["order"]),
            "root_alarm": root,
            "root_message": d["message"],
            "root_station": d["station"],
            "downstream_alarms": row["order"],
            "occurrences": row["count"],
            "total_downtime_s": round(row["downtime"], 3),
            "avg_downtime_s": round(row["downtime"] / row["count"], 3),
            "avg_burst_span_s": round(row["span"] / row["count"], 3),
            "first_seen": row["first"],
            "last_seen": row["last"],
            "example_episode": row["example"],
        })
    rows.sort(key=lambda r: (-r["total_downtime_s"], -r["occurrences"], r["signature"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows


# --------------------------------------------------------------------------
# Step 3: chatter / bad actors
# --------------------------------------------------------------------------

def chatter_ranges(times, count: int, window: float):
    """Return merged (first_idx, last_idx, peak_in_window) chatter episodes."""
    n = len(times)
    raw = []
    j = 0
    for i in range(n):
        if j < i:
            j = i
        while j + 1 < n and _secs(times[i], times[j + 1]) <= window:
            j += 1
        size = j - i + 1
        if size >= count:
            raw.append((i, j, size))
    merged: list = []
    for i, j, size in raw:
        if merged and i <= merged[-1][1]:
            m = merged[-1]
            merged[-1] = (m[0], max(m[1], j), max(m[2], size))
        else:
            merged.append((i, j, size))
    return merged


def _slope(values) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean_x = (n - 1) / 2.0
    mean_y = sum(values) / n
    num = sum((i - mean_x) * (v - mean_y) for i, v in enumerate(values))
    den = sum((i - mean_x) ** 2 for i in range(n))
    return num / den if den else 0.0


def _ramping_days(counts) -> int:
    best = run = 0
    prev = 0
    for c in counts:
        if c > 0 and prev > 0 and c > prev:
            run = run + 1 if run else 2
        elif c > 0:
            run = 1
        else:
            run = 0
        best = max(best, run)
        prev = c
    return best if best >= 2 else 0


def detect_chatter(activations, count: int, window: float, days, desc, total_activations: int):
    by_id: dict = defaultdict(list)
    for act in activations:
        by_id[act.alarm_id].append(act)
    out = []
    for alarm_id, items in by_id.items():
        items.sort(key=lambda a: (a.active_ts, a.seq))
        times = [a.active_ts for a in items]
        merged = chatter_ranges(times, count, window)
        if not merged:
            continue
        episodes = []
        daily_acts: dict = defaultdict(int)
        daily_eps: dict = defaultdict(int)
        peak = 0
        for i, j, size in merged:
            peak = max(peak, size)
            day = times[i].date().isoformat()
            daily_acts[day] += j - i + 1
            daily_eps[day] += 1
            episodes.append({
                "start": _iso(times[i]),
                "end": _iso(times[j]),
                "duration_s": round(_secs(times[i], times[j]), 3),
                "activations": j - i + 1,
                "peak_in_window": size,
                "peak_rate_per_min": round(size * 60.0 / window, 2),
            })
        series = [daily_acts.get(d, 0) for d in days]
        ramp = _ramping_days(series)
        slope = _slope(series)
        active_days = sum(1 for c in series if c > 0)
        nonzero = [c for c in series if c > 0]
        if active_days == 1:
            trend = "isolated"
        elif ramp >= 3:
            trend = "ramping_up"
        elif slope < 0 and nonzero and nonzero[-1] < nonzero[0]:
            trend = "decreasing"
        else:
            trend = "recurring"
        d = desc[alarm_id]
        out.append({
            "alarm_id": alarm_id,
            "message": d["message"],
            "station": d["station"],
            "severity": d["severity"],
            "total_activations": len(items),
            "pct_of_total_alarm_volume": _pct(len(items), total_activations),
            "chatter_episode_count": len(episodes),
            "chatter_activations": sum(e["activations"] for e in episodes),
            "peak_in_window": peak,
            "peak_rate_per_min": round(peak * 60.0 / window, 2),
            "first_chatter": episodes[0]["start"],
            "last_chatter": episodes[-1]["end"],
            "active_days": active_days,
            "daily_chatter_activations": dict(sorted(daily_acts.items())),
            "daily_chatter_episodes": dict(sorted(daily_eps.items())),
            "ramping_days": ramp,
            "trend_slope_per_day": round(slope, 3),
            "trend": trend,
            "episodes": episodes,
        })
    out.sort(key=lambda r: (-r["pct_of_total_alarm_volume"], r["alarm_id"]))
    for rank, row in enumerate(out, 1):
        row["rank"] = rank
    return out


def bad_actors(activations, desc, chattering_ids, top_n: int = 10):
    counts = Counter(a.alarm_id for a in activations)
    total = sum(counts.values())
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n]
    rows = []
    cumulative = 0
    for rank, (alarm_id, n) in enumerate(ranked, 1):
        cumulative += n
        d = desc[alarm_id]
        rows.append({
            "rank": rank,
            "alarm_id": alarm_id,
            "message": d["message"],
            "station": d["station"],
            "severity": d["severity"],
            "activations": n,
            "pct_of_total_alarm_volume": _pct(n, total),
            "cumulative_pct": _pct(cumulative, total),
            "chattering": alarm_id in chattering_ids,
        })
    return rows


def peak_rate(activations, window: float = FLOOD_WINDOW_S) -> int:
    times = sorted(a.active_ts for a in activations)
    best = 0
    lo = 0
    for hi in range(len(times)):
        while _secs(times[lo], times[hi]) > window:
            lo += 1
        best = max(best, hi - lo + 1)
    return best


# --------------------------------------------------------------------------
# Step 4: downtime, Pareto, stations, shifts
# --------------------------------------------------------------------------

def pareto_downtime(activations, desc):
    per: dict = defaultdict(lambda: {"n": 0, "closed": 0, "total": 0.0, "max": 0.0, "orphans": 0})
    for act in activations:
        row = per[act.alarm_id]
        row["n"] += 1
        if act.orphan:
            row["orphans"] += 1
        dur = act.duration_s
        if dur is not None:
            row["closed"] += 1
            row["total"] += dur
            row["max"] = max(row["max"], dur)
    grand = sum(r["total"] for r in per.values())
    ordered = sorted(per.items(), key=lambda kv: (-kv[1]["total"], -kv[1]["n"], kv[0]))
    rows = []
    cumulative = 0.0
    for rank, (alarm_id, r) in enumerate(ordered, 1):
        cumulative += r["total"]
        d = desc[alarm_id]
        rows.append({
            "rank": rank,
            "alarm_id": alarm_id,
            "message": d["message"],
            "station": d["station"],
            "severity": d["severity"],
            "activations": r["n"],
            "closed_activations": r["closed"],
            "orphan_activations": r["orphans"],
            "total_downtime_s": round(r["total"], 3),
            "avg_downtime_s": round(r["total"] / r["closed"], 3) if r["closed"] else 0.0,
            "max_downtime_s": round(r["max"], 3),
            "pct_of_downtime": _pct(r["total"], grand),
            "cumulative_pct": _pct(cumulative, grand),
        })
    return rows, grand


def station_downtime(activations):
    per: dict = defaultdict(lambda: {"n": 0, "iv": [], "sum": 0.0})
    for act in activations:
        row = per[act.station]
        row["n"] += 1
        if act.cleared_ts is not None:
            row["iv"].append((act.active_ts, act.cleared_ts))
            row["sum"] += act.duration_s
    merged = {st: _union_seconds(r["iv"]) for st, r in per.items()}
    grand = sum(merged.values())
    ordered = sorted(per, key=lambda s: (-merged[s], s))
    rows = []
    cumulative = 0.0
    for rank, st in enumerate(ordered, 1):
        cumulative += merged[st]
        rows.append({
            "rank": rank,
            "station": st,
            "activations": per[st]["n"],
            "downtime_s": round(merged[st], 3),
            "sum_alarm_active_s": round(per[st]["sum"], 3),
            "pct_of_downtime": _pct(merged[st], grand),
            "cumulative_pct": _pct(cumulative, grand),
        })
    return rows


def shift_distribution(activations, episodes_raw):
    acts = Counter()
    down = defaultdict(float)
    eps = Counter()
    for act in activations:
        shift = shift_for_hour(act.active_ts.hour)
        acts[shift] += 1
        if act.duration_s is not None:
            down[shift] += act.duration_s
    for start in episodes_raw:
        eps[shift_for_hour(start.hour)] += 1
    total_down = sum(down.values())
    total_acts = sum(acts.values())
    rows = []
    for name, window in SHIFTS:
        rows.append({
            "shift": name,
            "hours": window,
            "activations": acts[name],
            "pct_of_activations": _pct(acts[name], total_acts),
            "episodes": eps[name],
            "downtime_s": round(down[name], 3),
            "pct_of_downtime": _pct(down[name], total_down),
        })
    return rows


def hourly_distribution(activations):
    acts = [0] * 24
    down = [0.0] * 24
    for act in activations:
        h = act.active_ts.hour
        acts[h] += 1
        if act.duration_s is not None:
            down[h] += act.duration_s
    return [
        {"hour": h, "label": "%02d:00" % h, "shift": shift_for_hour(h),
         "activations": acts[h], "downtime_s": round(down[h], 3)}
        for h in range(24)
    ]


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def analyze(events, *, burst_window: float = 10.0, chatter_count: int = 3,
            chatter_window: float = 60.0, source_name: str = "", ingest_meta: Optional[dict] = None) -> dict:
    """Run the full analysis and return the report dict (the report.json body)."""
    if burst_window <= 0:
        raise ValueError("burst_window must be > 0")
    if chatter_count < 2:
        raise ValueError("chatter_count must be >= 2")
    if chatter_window <= 0:
        raise ValueError("chatter_window must be > 0")
    events = sorted(events, key=lambda e: (e.ts, e.row))
    meta_in = dict(ingest_meta or {})
    state_present = meta_in.get("state_column_present", True)

    activations, pair_stats = pair_activations(events, state_present)

    by_id: dict = defaultdict(list)
    for act in activations:
        by_id[act.alarm_id].append(act)
    desc = {}
    for alarm_id, items in by_id.items():
        top = max(items, key=lambda a: (severity_rank(a.severity), a.severity))
        desc[alarm_id] = {
            "message": _mode(a.message for a in items),
            "station": _mode(a.station for a in items),
            "severity": top.severity,
        }

    groups = group_bursts(activations, burst_window)
    episodes = [_build_episode(i + 1, g) for i, g in enumerate(groups)]
    episode_starts = [g[0].active_ts for g in groups]

    first_events = events[0].ts
    last_events = events[-1].ts
    days = []
    day = first_events.date()
    while day <= last_events.date():
        days.append(day.isoformat())
        day += timedelta(days=1)

    total_acts = len(activations)
    first_out = _first_out_triggers(episodes, desc)
    cascades = _cascade_signatures(episodes, desc)
    chattering = detect_chatter(activations, chatter_count, chatter_window, days, desc, total_acts)
    actors = bad_actors(activations, desc, {c["alarm_id"] for c in chattering})
    pareto, total_active_s = pareto_downtime(activations, desc)
    stations = station_downtime(activations)
    shifts = shift_distribution(activations, episode_starts)
    hours = hourly_distribution(activations)
    orphans = [
        {
            "alarm_id": a.alarm_id,
            "station": a.station,
            "message": a.message,
            "active_at": _iso(a.active_ts),
            "reason": a.orphan_reason,
        }
        for a in sorted(activations, key=_sort_key) if a.orphan
    ]
    pareto_80 = next((i + 1 for i, r in enumerate(pareto) if r["cumulative_pct"] >= 80.0), len(pareto)) \
        if total_active_s > 0 else 0

    cascade_eps = sum(1 for e in episodes if e["is_cascade"])
    summary = {
        "first_event": _iso(first_events),
        "last_event": _iso(last_events),
        "days_covered": len(days),
        "events_analyzed": len(events),
        "alarm_activations": total_acts,
        "distinct_alarms": len(by_id),
        "episodes": len(episodes),
        "cascade_episodes": cascade_eps,
        "isolated_episodes": len(episodes) - cascade_eps,
        "chattering_alarm_count": len(chattering),
        "chatter_episode_count": sum(c["chatter_episode_count"] for c in chattering),
        "orphan_alarm_count": len(orphans),
        "total_alarm_active_s": round(total_active_s, 3),
        "total_episode_downtime_s": round(sum(e["downtime_s"] for e in episodes), 3),
        "peak_alarms_per_10min": peak_rate(activations),
        "pareto_80pct_alarm_count": pareto_80,
        "top_first_out_trigger": (
            {"alarm_id": first_out[0]["alarm_id"], "message": first_out[0]["message"],
             "first_out_count": first_out[0]["first_out_count"],
             "pct_of_episodes": first_out[0]["pct_of_episodes"]} if first_out else None),
        "top_downtime_driver": (
            {"alarm_id": pareto[0]["alarm_id"], "message": pareto[0]["message"],
             "station": pareto[0]["station"], "total_downtime_s": pareto[0]["total_downtime_s"],
             "pct_of_downtime": pareto[0]["pct_of_downtime"]}
            if pareto and total_active_s > 0 else None),
        "top_downtime_station": (
            {"station": stations[0]["station"], "downtime_s": stations[0]["downtime_s"],
             "pct_of_downtime": stations[0]["pct_of_downtime"]}
            if stations and stations[0]["downtime_s"] > 0 else None),
    }

    metadata = {
        "tool": "plc-alarm-triage",
        "tool_version": __version__,
        "source_file": source_name,
        "parameters": {
            "burst_window_s": _num(burst_window),
            "chatter_count": int(chatter_count),
            "chatter_window_s": _num(chatter_window),
            "flood_window_s": _num(FLOOD_WINDOW_S),
        },
        "ingest": meta_in,
        "pairing": pair_stats,
        "shift_definitions": [{"shift": n, "hours": w} for n, w in SHIFTS],
        "definitions": {
            "activation": "One ACTIVE transition of one alarm id.",
            "episode": "Run of activations where no gap between consecutive activations exceeds burst_window_s.",
            "first_out": "Earliest activation in an episode; exact ties break on severity (higher first) then alarm id.",
            "cascade": "Episode containing at least one downstream alarm id besides the first-out alarm.",
            "chattering": "chatter_count or more activations of one alarm within a rolling chatter_window_s.",
            "downtime": "Alarm-active time (ACTIVE to CLEARED). Unclosed alarms are excluded and listed in orphan_alarms.",
            "total_alarm_active_s": "Sum of every closed activation duration (overlapping alarms add up).",
            "total_episode_downtime_s": "Sum of per-episode merged intervals (overlaps inside an episode are not double counted).",
        },
    }

    for ep in episodes:
        ep.pop("_root")
        ep.pop("_down_ids")

    return {
        "schema_version": SCHEMA_VERSION,
        "metadata": metadata,
        "summary": summary,
        "episodes": episodes,
        "first_out_triggers": first_out,
        "cascade_signatures": cascades,
        "chattering_alarms": chattering,
        "bad_actors": actors,
        "pareto_downtime": pareto,
        "station_downtime": stations,
        "shift_distribution": shifts,
        "hourly_distribution": hours,
        "orphan_alarms": orphans,
    }
