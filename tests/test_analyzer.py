from datetime import datetime

import pytest

from conftest import BASE, ev, pulse
from plc_alarm_triage.analyzer import (
    analyze,
    chatter_ranges,
    group_bursts,
    pair_activations,
    shift_for_hour,
)


def run(events, **kw):
    return analyze(events, **kw)


# ---- pairing / downtime / orphans -------------------------------------------------

def test_pairing_durations():
    events = pulse(0, "A", 30) + pulse(100, "A", 5)
    acts, stats = pair_activations(sorted(events, key=lambda e: e.ts))
    assert [a.duration_s for a in acts] == [30.0, 5.0]
    assert not any(a.orphan for a in acts)
    assert stats["unmatched_cleared"] == 0


def test_unclosed_alarm_is_orphan_not_crash():
    report = run(pulse(0, "A", 10) + [ev(50, "B", "ACTIVE")])
    assert report["summary"]["orphan_alarm_count"] == 1
    orphan = report["orphan_alarms"][0]
    assert orphan["alarm_id"] == "B" and orphan["reason"] == "no_clear_before_end_of_log"
    b_row = next(r for r in report["pareto_downtime"] if r["alarm_id"] == "B")
    assert b_row["total_downtime_s"] == 0 and b_row["orphan_activations"] == 1
    assert report["summary"]["total_alarm_active_s"] == 10.0


def test_reactivation_without_clear_marks_previous_orphan():
    events = [ev(0, "A"), ev(100, "A"), ev(130, "A", "CLEARED")]
    acts, stats = pair_activations(events)
    assert acts[0].orphan and acts[0].orphan_reason == "reactivated_without_clear"
    assert acts[1].duration_s == 30.0
    assert stats["reactivated_without_clear"] == 1


def test_exact_duplicate_active_rows_ignored():
    events = [ev(0, "A"), ev(0, "A"), ev(10, "A", "CLEARED")]
    acts, stats = pair_activations(events)
    assert len(acts) == 1 and stats["duplicate_active_ignored"] == 1


def test_clear_without_active_and_unmatched_ack_counted():
    events = [ev(0, "A", "CLEARED"), ev(5, "B", "ACKED")]
    acts, stats = pair_activations(events)
    assert acts == [] and stats["unmatched_cleared"] == 1 and stats["unmatched_ack"] == 1


def test_ack_recorded_on_open_activation():
    events = [ev(0, "A"), ev(4, "A", "ACKED"), ev(9, "A", "CLEARED")]
    acts, _ = pair_activations(events)
    assert (acts[0].ack_ts - acts[0].active_ts).total_seconds() == 4


def test_report_with_no_activations_does_not_crash():
    report = run([ev(0, "A", "CLEARED")])
    s = report["summary"]
    assert s["alarm_activations"] == 0 and s["episodes"] == 0
    assert s["top_downtime_driver"] is None and s["top_first_out_trigger"] is None
    assert report["pareto_downtime"] == [] and report["episodes"] == []


def test_state_column_absent_does_not_flag_orphans():
    report = run([ev(0, "A"), ev(100, "B")], ingest_meta={"state_column_present": False})
    assert report["summary"]["orphan_alarm_count"] == 0


# ---- burst grouping / first-out ------------------------------------------------------

def test_burst_window_boundary_inclusive():
    same = group_bursts(pair_activations([ev(0, "A"), ev(10, "B")])[0], 10)
    split = group_bursts(pair_activations([ev(0, "A"), ev(10.001, "B")])[0], 10)
    assert len(same) == 1 and len(split) == 2


def test_burst_chain_linking():
    acts = pair_activations([ev(0, "A"), ev(8, "B"), ev(16, "C"), ev(40, "D")])[0]
    groups = group_bursts(acts, 10)
    assert [[a.alarm_id for a in g] for g in groups] == [["A", "B", "C"], ["D"]]


def test_custom_burst_window_changes_episode_count():
    events = [ev(0, "A"), ev(20, "B")]
    assert run(events, burst_window=10)["summary"]["episodes"] == 2
    assert run(events, burst_window=30)["summary"]["episodes"] == 1


def test_first_out_is_earliest_and_downstream_ordered():
    events = [ev(3, "C"), ev(0, "A"), ev(1.5, "B")]
    ep = run(events)["episodes"][0]
    assert ep["first_out"]["alarm_id"] == "A"
    assert [d["alarm_id"] for d in ep["downstream"]] == ["B", "C"]
    assert [d["offset_s"] for d in ep["downstream"]] == [1.5, 3.0]
    assert ep["is_cascade"] and ep["distinct_alarms"] == 3
    assert ep["signature"] == "A > B > C"


def test_first_out_tie_prefers_higher_severity_then_alarm_id():
    events = [ev(0, "Z-LOW", severity="LOW"), ev(0, "M-CRIT", severity="CRITICAL"),
              ev(0, "A-CRIT", severity="CRITICAL"), ev(2, "TAIL")]
    ep = run(events)["episodes"][0]
    assert ep["first_out"]["alarm_id"] == "A-CRIT"
    assert ep["first_out_tie_with"] == ["M-CRIT", "Z-LOW"]
    assert run(events)["first_out_triggers"][0]["tie_wins"] == 1


def test_first_out_tie_is_independent_of_input_order():
    events = [ev(0, "B", severity="HIGH"), ev(0, "A", severity="HIGH"), ev(1, "C")]
    forward = run(events)["episodes"]
    backward = run(list(reversed(events)))["episodes"]
    assert forward[0]["first_out"]["alarm_id"] == backward[0]["first_out"]["alarm_id"] == "A"
    assert forward == backward


def test_repeats_of_root_not_counted_as_downstream():
    events = [ev(0, "R"), ev(2, "R"), ev(4, "X")]
    ep = run(events)["episodes"][0]
    assert ep["root_repeat_activations"] == 1
    assert [d["alarm_id"] for d in ep["downstream"]] == ["X"]
    assert ep["alarm_activations"] == 3


def test_single_alarm_episode_is_not_a_cascade():
    report = run([ev(0, "A"), ev(100, "B")])
    assert report["summary"]["episodes"] == 2 and report["summary"]["cascade_episodes"] == 0
    assert report["cascade_signatures"] == []


def test_episode_downtime_merges_overlaps():
    events = pulse(0, "A", 100) + pulse(2, "B", 50)
    ep = run(events)["episodes"][0]
    assert ep["downtime_s"] == 100.0
    assert run(events)["summary"]["total_alarm_active_s"] == 150.0


# ---- cascade signatures / first-out triggers -------------------------------------------

def _cascade_events(start, root="R", downs=("D1", "D2"), dur=60):
    out = pulse(start, root, dur)
    for i, d in enumerate(downs, 1):
        out += pulse(start + i * 2, d, dur - 5)
    return out


def test_cascade_signature_aggregation():
    events = _cascade_events(0) + _cascade_events(1000) + _cascade_events(2000, downs=("D1",))
    report = run(events)
    sigs = report["cascade_signatures"]
    assert len(sigs) == 2
    top = sigs[0]
    assert top["root_alarm"] == "R" and top["downstream_alarms"] == ["D1", "D2"]
    assert top["occurrences"] == 2 and top["total_downtime_s"] == 120.0
    assert top["avg_downtime_s"] == 60.0 and top["rank"] == 1
    assert sigs[1]["occurrences"] == 1


def test_signature_ignores_downstream_order_jitter():
    a = pulse(0, "R", 30) + pulse(1, "X", 20) + pulse(2, "Y", 20)
    b = pulse(1000, "R", 30) + pulse(1001, "Y", 20) + pulse(1002, "X", 20)
    sigs = run(a + b)["cascade_signatures"]
    assert len(sigs) == 1 and sigs[0]["occurrences"] == 2


def test_first_out_trigger_ranking():
    events = _cascade_events(0) + _cascade_events(1000) + pulse(5000, "Q", 10)
    triggers = run(events)["first_out_triggers"]
    assert [t["alarm_id"] for t in triggers] == ["R", "Q"]
    assert triggers[0]["first_out_count"] == 2 and triggers[0]["cascade_count"] == 2
    assert triggers[0]["avg_downstream_alarms"] == 2.0
    assert triggers[0]["pct_of_episodes"] == pytest.approx(66.67)


# ---- chatter -----------------------------------------------------------------------------

def times(*offsets):
    return [BASE.replace(second=0) + __import__("datetime").timedelta(seconds=o) for o in offsets]


def test_chatter_threshold():
    assert chatter_ranges(times(0, 10), 3, 60) == []
    assert chatter_ranges(times(0, 10, 20), 3, 60) == [(0, 2, 3)]


def test_chatter_window_boundary_inclusive():
    assert chatter_ranges(times(0, 30, 60), 3, 60) == [(0, 2, 3)]
    assert chatter_ranges(times(0, 30, 60.5), 3, 60) == []


def test_chatter_ranges_merge_into_one_episode():
    ranges = chatter_ranges(times(0, 10, 20, 30, 40, 50, 60, 70), 3, 25)
    assert len(ranges) == 1 and ranges[0][0] == 0 and ranges[0][1] == 7


def test_chatter_separate_episodes():
    ranges = chatter_ranges(times(0, 5, 10, 1000, 1005, 1010), 3, 60)
    assert len(ranges) == 2


def _chatter_events(start, n, gap=5, alarm="PE-1"):
    out = []
    for i in range(n):
        out += pulse(start + i * gap, alarm, 1)
    return out


def test_chatter_detection_in_report_and_params():
    events = _chatter_events(0, 4) + pulse(500, "OTHER", 5)
    report = run(events)
    chat = report["chattering_alarms"]
    assert [c["alarm_id"] for c in chat] == ["PE-1"]
    assert chat[0]["chatter_activations"] == 4 and chat[0]["peak_in_window"] == 4
    assert chat[0]["peak_rate_per_min"] == 4.0
    assert chat[0]["pct_of_total_alarm_volume"] == 80.0
    assert report["summary"]["chattering_alarm_count"] == 1
    assert run(events, chatter_count=5)["chattering_alarms"] == []
    assert run(events, chatter_count=4, chatter_window=10)["chattering_alarms"] == []
    assert len(run(events, chatter_count=4, chatter_window=15)["chattering_alarms"]) == 1


def test_chatter_ramping_trend_across_days():
    events = []
    for day, n in enumerate([0, 0, 0, 3, 5, 8]):
        events += _chatter_events(day * 86400 + 3600, n) if n else []
    events += pulse(0, "ANCHOR", 5)
    chat = run(events)["chattering_alarms"][0]
    assert chat["trend"] == "ramping_up" and chat["ramping_days"] == 3
    assert chat["trend_slope_per_day"] > 0
    assert list(chat["daily_chatter_activations"].values()) == [3, 5, 8]


def test_chatter_isolated_and_decreasing_trends():
    events = _chatter_events(3600, 4) + pulse(86400 * 2, "ANCHOR", 5)
    assert run(events)["chattering_alarms"][0]["trend"] == "isolated"
    decreasing = []
    for day, n in enumerate([8, 5, 3]):
        decreasing += _chatter_events(day * 86400 + 3600, n)
    chat = run(decreasing)["chattering_alarms"][0]
    assert chat["trend"] == "decreasing" and chat["ramping_days"] == 0


def test_bad_actor_ranking_and_cumulative():
    events = pulse(0, "A", 1) + pulse(1000, "A", 1) + pulse(2000, "A", 1) + pulse(3000, "B", 1) + pulse(4000, "B", 1)
    actors = run(events)["bad_actors"]
    assert [a["alarm_id"] for a in actors] == ["A", "B"]
    assert actors[0]["pct_of_total_alarm_volume"] == 60.0
    assert actors[-1]["cumulative_pct"] == 100.0


def test_peak_alarm_rate():
    events = [ev(i * 10, "A%d" % i) for i in range(12)] + [ev(5000, "LATE")]
    assert run(events)["summary"]["peak_alarms_per_10min"] == 12


# ---- Pareto / stations / shifts -------------------------------------------------------------

def test_pareto_ranking_and_cumulative_pct():
    events = pulse(0, "A", 60) + pulse(1000, "B", 30) + pulse(2000, "C", 10)
    pareto = run(events)["pareto_downtime"]
    assert [p["alarm_id"] for p in pareto] == ["A", "B", "C"]
    assert [p["pct_of_downtime"] for p in pareto] == [60.0, 30.0, 10.0]
    assert [p["cumulative_pct"] for p in pareto] == [60.0, 90.0, 100.0]
    assert pareto[0]["total_downtime_s"] == 60.0 and pareto[0]["avg_downtime_s"] == 60.0
    assert run(events)["summary"]["pareto_80pct_alarm_count"] == 2
    assert run(events)["summary"]["top_downtime_driver"]["alarm_id"] == "A"


def test_pareto_aggregates_multiple_activations():
    events = pulse(0, "A", 10) + pulse(1000, "A", 30)
    row = run(events)["pareto_downtime"][0]
    assert row["activations"] == 2 and row["total_downtime_s"] == 40.0
    assert row["avg_downtime_s"] == 20.0 and row["max_downtime_s"] == 30.0


def test_station_downtime_merges_overlapping_alarms():
    events = (pulse(0, "A", 100, station="S1") + pulse(10, "B", 50, station="S1")
              + pulse(2000, "C", 40, station="S2"))
    stations = run(events)["station_downtime"]
    assert stations[0]["station"] == "S1" and stations[0]["downtime_s"] == 100.0
    assert stations[0]["sum_alarm_active_s"] == 150.0
    assert stations[1]["station"] == "S2" and stations[1]["downtime_s"] == 40.0
    assert stations[-1]["cumulative_pct"] == 100.0


@pytest.mark.parametrize("hour,shift", [
    (5, "Shift 3"), (6, "Shift 1"), (13, "Shift 1"), (14, "Shift 2"), (21, "Shift 2"),
    (22, "Shift 3"), (0, "Shift 3"), (23, "Shift 3"),
])
def test_shift_boundaries(hour, shift):
    assert shift_for_hour(hour) == shift


def test_shift_distribution_and_hourly_histogram():
    def at(h, m, alarm, dur):
        offset = (datetime(2026, 3, 2, h, m) - BASE).total_seconds()
        return pulse(offset, alarm, dur)
    events = at(5, 59, "N", 10) + at(6, 0, "M", 20) + at(14, 0, "E", 30) + at(22, 0, "N2", 40)
    report = run(events)
    shifts = {s["shift"]: s for s in report["shift_distribution"]}
    assert shifts["Shift 1"]["activations"] == 1 and shifts["Shift 1"]["downtime_s"] == 20.0
    assert shifts["Shift 2"]["activations"] == 1 and shifts["Shift 2"]["downtime_s"] == 30.0
    assert shifts["Shift 3"]["activations"] == 2 and shifts["Shift 3"]["downtime_s"] == 50.0
    assert shifts["Shift 3"]["pct_of_downtime"] == 50.0
    assert sum(s["episodes"] for s in shifts.values()) == 4
    hourly = report["hourly_distribution"]
    assert len(hourly) == 24
    assert hourly[5]["activations"] == 1 and hourly[6]["downtime_s"] == 20.0
    assert sum(h["activations"] for h in hourly) == 4


# ---- misc -----------------------------------------------------------------------------------

@pytest.mark.parametrize("kw", [{"burst_window": 0}, {"chatter_count": 1}, {"chatter_window": -5}])
def test_invalid_parameters_rejected(kw):
    with pytest.raises(ValueError):
        run([ev(0, "A")], **kw)


def test_report_has_required_schema_keys_and_is_json_safe():
    import json
    report = run(_cascade_events(0) + _chatter_events(500, 4), source_name="x.csv")
    for key in ("schema_version", "metadata", "summary", "episodes", "first_out_triggers", "cascade_signatures",
                "chattering_alarms", "pareto_downtime", "station_downtime", "shift_distribution",
                "hourly_distribution"):
        assert key in report
    assert report["metadata"]["source_file"] == "x.csv"
    assert report["metadata"]["parameters"] == {
        "burst_window_s": 10, "chatter_count": 3, "chatter_window_s": 60, "flood_window_s": 600}
    json.dumps(report)


def test_analysis_is_deterministic():
    events = _cascade_events(0) + _cascade_events(900) + _chatter_events(5000, 5)
    assert run(events) == run(list(reversed(events)))
