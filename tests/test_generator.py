import csv
import re

from conftest import FORBIDDEN_WORDS as FORBIDDEN

from plc_alarm_triage.analyzer import analyze
from plc_alarm_triage.ingest import ingest_csv

def test_generator_is_deterministic(generator, tmp_path):
    a = generator.generate(42)
    b = generator.generate(42)
    assert a == b
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    generator.write_csv(a, first)
    generator.write_csv(b, second)
    assert first.read_bytes() == second.read_bytes()


def test_different_seed_changes_output(generator):
    assert generator.generate(1) != generator.generate(2)


def test_committed_sample_matches_seed_42(generator, sample_csv, tmp_path):
    fresh = tmp_path / "fresh.csv"
    generator.write_csv(generator.generate(42), fresh)
    assert fresh.read_bytes() == sample_csv.read_bytes()


def test_generator_cli_writes_file(generator, tmp_path):
    out = tmp_path / "x.csv"
    assert generator.main(["--seed", "7", "--out", str(out)]) == 0
    assert out.read_text().splitlines()[0] == "timestamp,alarm_id,message,severity,station,state"


def test_row_count_and_span(generator):
    rows = generator.generate(42)
    assert 500 <= len(rows) <= 900
    days = {r["timestamp"][:10] for r in rows}
    assert len(days) == 7


def test_only_generic_stations(generator):
    stations = {r["station"] for r in generator.generate(42)}
    assert stations == set(generator.STATIONS)
    assert stations == {"Infeed_Conveyor", "Robot_Cell_1", "Case_Packer", "Safety_Zone_A", "Palletizer_Outfeed"}


def test_expected_scenarios_present(generator):
    rows = generator.generate(42)
    ids = {r["alarm_id"] for r in rows}
    assert {"PE-104", "VFD-201", "SAF-001", "INF-010", "RBT-020", "CPK-030"} <= ids
    sev = {r["severity"] for r in rows}
    assert {"INFO", "LOW", "CRITICAL"} <= sev
    states = {r["state"] for r in rows}
    assert states == {"ACTIVE", "CLEARED", "ACKED"}


def test_pe104_chatter_ramps_over_days_4_to_7(sample_csv):
    result = ingest_csv(sample_csv)
    report = analyze(result.events, ingest_meta=result.meta)
    chat = {c["alarm_id"]: c for c in report["chattering_alarms"]}
    assert set(chat) == {"PE-104"}
    pe = chat["PE-104"]
    assert list(pe["daily_chatter_activations"].keys()) == [
        "2026-03-05", "2026-03-06", "2026-03-07", "2026-03-08"]
    counts = list(pe["daily_chatter_activations"].values())
    assert counts == sorted(counts) and len(set(counts)) == 4
    assert pe["trend"] == "ramping_up" and pe["ramping_days"] == 4


def test_vfd_and_safety_cascades_recognised(sample_csv):
    result = ingest_csv(sample_csv)
    report = analyze(result.events, ingest_meta=result.meta)
    roots = {s["root_alarm"]: s for s in report["cascade_signatures"]}
    assert {"INF-010", "VFD-201", "SAF-001"} <= set(roots)
    assert "DRV-210" in roots["VFD-201"]["downstream_alarms"]
    assert "SAF-002" in roots["SAF-001"]["downstream_alarms"]


def test_safety_ties_resolve_to_gate_as_first_out(sample_csv):
    result = ingest_csv(sample_csv)
    report = analyze(result.events, ingest_meta=result.meta)
    tied = [e for e in report["episodes"] if e["first_out_tie_with"]]
    assert tied, "sample should contain exact-timestamp ties"
    assert all(e["first_out"]["alarm_id"] == "SAF-001" for e in tied)


def test_sample_has_one_unclosed_alarm(sample_csv):
    result = ingest_csv(sample_csv)
    report = analyze(result.events, ingest_meta=result.meta)
    assert [o["alarm_id"] for o in report["orphan_alarms"]] == ["ADV-402"]


def test_generator_output_is_synthetic_and_clean(generator, sample_csv):
    text = sample_csv.read_text().lower()
    for word in FORBIDDEN:
        assert word not in text
    src = (sample_csv.parent / "generate_synthetic_logs.py").read_text().lower()
    for word in FORBIDDEN:
        assert word not in src
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}$", generator.generate(42)[0]["timestamp"])


def test_csv_rows_are_parseable_by_stdlib(sample_csv):
    with open(sample_csv, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert all(r["alarm_id"] and r["state"] for r in rows)
