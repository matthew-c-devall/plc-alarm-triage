import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plc_alarm_triage import __version__
from plc_alarm_triage.cli import main

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample_line_alarms.csv"


def run_module(*args):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-m", "plc_alarm_triage", *args],
                          capture_output=True, text=True, env=env, cwd=str(ROOT))


def test_analyze_end_to_end_writes_all_outputs(tmp_path):
    out = tmp_path / "out"
    proc = run_module("analyze", str(SAMPLE), "--out-dir", str(out))
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in out.iterdir()) == ["report.html", "report.json", "summary.md"]
    data = json.loads((out / "report.json").read_text())
    assert data["summary"]["alarm_activations"] > 0
    assert (out / "summary.md").read_text().startswith("# PLC Alarm Triage Report")
    assert "<svg" in (out / "report.html").read_text()
    assert "Analyzed 733 rows" in proc.stdout


def test_no_html_flag(tmp_path):
    assert main(["analyze", str(SAMPLE), "--out-dir", str(tmp_path), "--no-html"]) == 0
    assert not (tmp_path / "report.html").exists()
    assert (tmp_path / "report.json").exists() and (tmp_path / "summary.md").exists()


def test_parameters_flow_into_metadata(tmp_path):
    code = main(["analyze", str(SAMPLE), "--out-dir", str(tmp_path), "--burst-window", "30",
                 "--chatter-count", "5", "--chatter-window", "90", "--no-html"])
    assert code == 0
    params = json.loads((tmp_path / "report.json").read_text())["metadata"]["parameters"]
    assert params["burst_window_s"] == 30 and params["chatter_count"] == 5 and params["chatter_window_s"] == 90


def test_output_is_byte_identical_across_runs(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert main(["analyze", str(SAMPLE), "--out-dir", str(a)]) == 0
    assert main(["analyze", str(SAMPLE), "--out-dir", str(b)]) == 0
    for name in ("summary.md", "report.json", "report.html"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_committed_sample_output_is_current(tmp_path):
    assert main(["analyze", str(SAMPLE), "--out-dir", str(tmp_path)]) == 0
    committed = (ROOT / "examples" / "sample_output" / "summary.md").read_text()
    assert (tmp_path / "summary.md").read_text() == committed


def test_column_map_and_alt_headers_example(tmp_path):
    out = tmp_path / "out"
    code = main(["analyze", str(ROOT / "examples" / "alt_headers_example.csv"),
                 "--column-map", str(ROOT / "examples" / "column_map_example.json"),
                 "--out-dir", str(out), "--no-html"])
    assert code == 0
    data = json.loads((out / "report.json").read_text())
    assert data["metadata"]["ingest"]["column_map_file"] == "column_map_example.json"
    assert data["summary"]["cascade_episodes"] == 1
    assert data["cascade_signatures"][0]["root_alarm"] == "PE-205"


def test_init_map_prints_valid_json():
    proc = run_module("init-map")
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert set(data["columns"]) == {"timestamp", "alarm_id", "message", "severity", "station", "state"}


def test_python_dash_m_help_and_version():
    assert run_module("--help").returncode == 0
    proc = run_module("--version")
    assert proc.returncode == 0 and __version__ in proc.stdout


def test_no_command_prints_help_and_fails(capsys):
    assert main([]) == 2
    assert "analyze" in capsys.readouterr().out


def test_missing_file_exit_code_and_message(tmp_path, capsys):
    assert main(["analyze", str(tmp_path / "nope.csv"), "--out-dir", str(tmp_path)]) == 2
    assert "error:" in capsys.readouterr().err


def test_bad_headers_exit_code(tmp_path, capsys):
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    assert main(["analyze", str(bad), "--out-dir", str(tmp_path / "o")]) == 2
    assert "--column-map" in capsys.readouterr().err


def test_malformed_rows_reported_but_run_succeeds(tmp_path):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text(
        "timestamp,alarm_id,message,severity,station,state\n"
        "2026-03-02 08:00:00,A-1,x,LOW,S,ACTIVE\n"
        "oops,A-2,x,LOW,S,ACTIVE\n"
        "2026-03-02 08:00:09,A-1,x,LOW,S,CLEARED\n")
    out = tmp_path / "o"
    assert main(["analyze", str(csv_path), "--out-dir", str(out), "--no-html"]) == 0
    data = json.loads((out / "report.json").read_text())
    assert data["metadata"]["ingest"]["rows_skipped"] == 1
    assert "skipped: 1" in (out / "summary.md").read_text()


@pytest.mark.parametrize("args", [
    ["--burst-window", "0"], ["--burst-window", "abc"], ["--chatter-count", "1"],
    ["--chatter-window", "-1"], ["--preset", "unknown"],
])
def test_invalid_arguments_exit_2(args, tmp_path):
    with pytest.raises(SystemExit) as info:
        main(["analyze", str(SAMPLE), "--out-dir", str(tmp_path), *args])
    assert info.value.code == 2


def test_cli_never_modifies_input(tmp_path):
    before = SAMPLE.read_bytes()
    assert main(["analyze", str(SAMPLE), "--out-dir", str(tmp_path)]) == 0
    assert SAMPLE.read_bytes() == before
