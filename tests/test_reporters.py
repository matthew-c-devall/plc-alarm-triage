import json
import re

import pytest

from conftest import ev, pulse
from plc_alarm_triage.analyzer import analyze
from plc_alarm_triage.ingest import ingest_csv
from plc_alarm_triage.reporters import fmt_duration, to_html, to_json, to_markdown


@pytest.fixture(scope="module")
def sample_report():
    from pathlib import Path
    csv_path = Path(__file__).resolve().parents[1] / "examples" / "sample_line_alarms.csv"
    result = ingest_csv(csv_path)
    return analyze(result.events, source_name=csv_path.name, ingest_meta=result.meta)


@pytest.mark.parametrize("seconds,text", [
    (None, "n/a"), (0, "0s"), (59.4, "59s"), (60, "1m 00s"), (3599, "59m 59s"), (3600, "1h 00m 00s"),
    (45296, "12h 34m 56s"),
])
def test_fmt_duration(seconds, text):
    assert fmt_duration(seconds) == text


def test_markdown_has_required_sections(sample_report):
    md = to_markdown(sample_report)
    for heading in ("# PLC Alarm Triage Report", "## Key Numbers", "## Top Pareto Downtime Drivers",
                    "## Top Recurring Cascades", "## Chattering / Bad-Actor Alerts", "## Shift Breakdown"):
        assert heading in md
    assert "PE-104" in md and "Shift 2" in md
    assert "| # | Alarm | Station | Description | Count | Downtime | % of total | Cumulative |" in md
    assert "sample_line_alarms.csv" in md


def test_markdown_is_deterministic_and_has_no_absolute_paths(sample_report):
    md = to_markdown(sample_report)
    assert md == to_markdown(sample_report)
    assert "/work" + "space" not in md and "/ho" + "me" not in md and "C:\\" not in md


def test_markdown_escapes_pipes_in_messages():
    events = pulse(0, "A", 30, message="Pump | motor fault")
    md = to_markdown(analyze(events, source_name="x.csv"))
    assert "Pump / motor fault" in md


def test_markdown_handles_empty_activation_report():
    md = to_markdown(analyze([ev(0, "A", "CLEARED")]))
    assert "No closed alarm episodes" in md and "No multi-alarm cascades" in md
    assert "No alarm met the chattering threshold" in md


def test_html_is_self_contained(sample_report):
    html = to_html(sample_report)
    assert html.startswith("<!DOCTYPE html>")
    assert "<svg" in html and html.count("<svg") >= 4
    assert "<style>" in html
    lowered = html.lower()
    assert "http://" not in lowered and "https://" not in lowered
    assert "<script" not in lowered and "<link" not in lowered and "<img" not in lowered
    assert "src=" not in lowered and "@import" not in lowered and "url(" not in lowered


def test_html_escapes_user_text():
    close = "<" + "/script>"
    events = pulse(0, "<b>X</b>", 30, message="<script>alert(1)" + close, station="S&T")
    html = to_html(analyze(events, source_name="<x>.csv"))
    assert "<script" not in html.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "S&amp;T" in html


def test_html_handles_empty_activation_report():
    html = to_html(analyze([ev(0, "A", "CLEARED")]))
    assert "No alarm met the chattering threshold" in html


def test_html_has_pareto_and_shift_charts(sample_report):
    html = to_html(sample_report)
    assert 'aria-label="Pareto of downtime by alarm"' in html
    assert 'aria-label="Alarm-active time by shift"' in html
    assert re.search(r"<rect[^>]+fill=", html)


def test_json_schema_top_level_and_roundtrip(sample_report):
    data = json.loads(to_json(sample_report))
    expected = ["schema_version", "metadata", "summary", "episodes", "first_out_triggers", "cascade_signatures",
                "chattering_alarms", "pareto_downtime", "station_downtime", "shift_distribution",
                "hourly_distribution"]
    for key in expected:
        assert key in data
    assert data["schema_version"] == "1.0"
    assert len(data["hourly_distribution"]) == 24
    assert len(data["shift_distribution"]) == 3
    ep = data["episodes"][0]
    for key in ("episode_id", "start", "end", "first_out", "downstream", "downtime_s", "signature", "is_cascade"):
        assert key in ep
    assert data["metadata"]["source_file"] == "sample_line_alarms.csv"


def test_json_numbers_consistent(sample_report):
    s = sample_report["summary"]
    assert s["episodes"] == len(sample_report["episodes"])
    assert s["alarm_activations"] == sum(r["activations"] for r in sample_report["pareto_downtime"])
    assert sample_report["pareto_downtime"][-1]["cumulative_pct"] == 100.0
    assert sum(sh["activations"] for sh in sample_report["shift_distribution"]) == s["alarm_activations"]
    assert sum(h["activations"] for h in sample_report["hourly_distribution"]) == s["alarm_activations"]
