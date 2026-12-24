import json
from datetime import datetime

import pytest

from plc_alarm_triage.ingest import (
    IngestError,
    ingest_csv,
    load_column_map,
    normalize_state,
    parse_timestamp,
    resolve_config,
    sample_column_map,
)

HEADER = "timestamp,alarm_id,message,severity,station,state\n"


@pytest.mark.parametrize("raw,expected", [
    ("2026-03-02T08:15:30", datetime(2026, 3, 2, 8, 15, 30)),
    ("2026-03-02T08:15:30.250", datetime(2026, 3, 2, 8, 15, 30, 250000)),
    ("2026-03-02T08:15:30Z", datetime(2026, 3, 2, 8, 15, 30)),
    ("2026-03-02T08:15:30+05:30", datetime(2026, 3, 2, 8, 15, 30)),
    ("2026-03-02 08:15:30", datetime(2026, 3, 2, 8, 15, 30)),
    ("2026-03-02 08:15:30.123", datetime(2026, 3, 2, 8, 15, 30, 123000)),
    ("2026-03-02 08:15:30.123456789", datetime(2026, 3, 2, 8, 15, 30, 123456)),
    ("2026-03-02 08:15", datetime(2026, 3, 2, 8, 15, 0)),
    ("03/02/2026 08:15:30", datetime(2026, 3, 2, 8, 15, 30)),
    ("03/02/2026 8:15:30 PM", datetime(2026, 3, 2, 20, 15, 30)),
    ("3/2/2026 08:15:30.5", datetime(2026, 3, 2, 8, 15, 30, 500000)),
    ("  2026-03-02   08:15:30  ", datetime(2026, 3, 2, 8, 15, 30)),
])
def test_parse_timestamp_formats(raw, expected):
    assert parse_timestamp(raw) == expected


@pytest.mark.parametrize("raw", ["", "not a time", "2026-13-40 08:00:00", "31/12/2026 08:00:00x"])
def test_parse_timestamp_rejects_garbage(raw):
    with pytest.raises(ValueError):
        parse_timestamp(raw)


def test_parse_timestamp_custom_format():
    assert parse_timestamp("02.03.2026 08:15:30", ("%d.%m.%Y %H:%M:%S",)) == datetime(2026, 3, 2, 8, 15, 30)


@pytest.mark.parametrize("raw,expected", [
    ("ACTIVE", "ACTIVE"), ("active", "ACTIVE"), ("IN", "ACTIVE"), ("On", "ACTIVE"), ("1", "ACTIVE"),
    ("CLEARED", "CLEARED"), ("out", "CLEARED"), ("OFF", "CLEARED"), ("0", "CLEARED"),
    ("ACK", "ACKED"), ("acked", "ACKED"), ("Acknowledged", "ACKED"),
    ("  active  ", "ACTIVE"), ("bogus", None), ("", None), (None, None),
])
def test_normalize_state(raw, expected):
    assert normalize_state(raw) == expected


def test_normalize_state_extra_map():
    assert normalize_state("op ack", {"OP_ACK": "ACKED"}) == "ACKED"


def test_default_preset_ingest_sorts_chronologically(write_csv):
    path = write_csv(
        HEADER
        + "2026-03-02 08:00:05,B-2,Second,LOW,Cell_B,ACTIVE\n"
        + "2026-03-02 08:00:01,A-1,First,high,Cell_A,IN\n"
        + "2026-03-02 08:00:09,A-1,First,HIGH,Cell_A,CLEARED\n"
    )
    result = ingest_csv(path)
    assert [e.alarm_id for e in result.events] == ["A-1", "B-2", "A-1"]
    assert [e.state for e in result.events] == ["ACTIVE", "ACTIVE", "CLEARED"]
    assert result.events[0].severity == "HIGH"
    assert result.meta["rows_parsed"] == 3
    assert result.meta["rows_skipped"] == 0
    assert result.meta["preset"] == "hmi_standard"


def test_equal_timestamps_keep_file_order(write_csv):
    path = write_csv(
        HEADER
        + "2026-03-02 08:00:00,Z-9,z,LOW,S,ACTIVE\n"
        + "2026-03-02 08:00:00,A-1,a,LOW,S,ACTIVE\n"
    )
    assert [e.alarm_id for e in ingest_csv(path).events] == ["Z-9", "A-1"]


def test_malformed_rows_are_skipped_and_counted(write_csv):
    path = write_csv(
        HEADER
        + "2026-03-02 08:00:00,A-1,ok,LOW,S,ACTIVE\n"
        + "garbage,A-2,bad time,LOW,S,ACTIVE\n"
        + "2026-03-02 08:00:02,,no id,LOW,S,ACTIVE\n"
        + "2026-03-02 08:00:03,A-3,bad state,LOW,S,MAYBE\n"
        + ",,,,,\n"
        + "2026-03-02 08:00:05,A-4\n"
        + "2026-03-02 08:00:06,A-5,ok,LOW,S,CLEARED\n"
    )
    meta = ingest_csv(path).meta
    assert meta["rows_parsed"] == 2
    assert meta["rows_skipped"] == 4
    assert meta["blank_rows"] == 1
    assert meta["skip_reasons"] == {
        "bad_timestamp": 1, "missing_alarm_id": 1, "unknown_state": 2,
    }
    assert meta["skipped_samples"][0]["row"] == 3


def test_all_rows_bad_raises(write_csv):
    path = write_csv(HEADER + "nope,A-1,m,LOW,S,ACTIVE\n")
    with pytest.raises(IngestError, match="no usable rows"):
        ingest_csv(path)


def test_empty_file_and_missing_file(write_csv, tmp_path):
    with pytest.raises(IngestError):
        ingest_csv(write_csv("", "empty.csv"))
    with pytest.raises(IngestError, match="not found"):
        ingest_csv(tmp_path / "missing.csv")


def test_bom_and_semicolon_delimiter(write_csv, tmp_path):
    path = tmp_path / "semi.csv"
    path.write_bytes(
        b"\xef\xbb\xbftimestamp;alarm_id;message;severity;station;state\n"
        b"2026-03-02 08:00:00;A-1;Msg;LOW;S;ACTIVE\n"
    )
    result = ingest_csv(path)
    assert result.meta["delimiter"] == ";"
    assert result.events[0].alarm_id == "A-1"


def test_latin1_file_still_loads(tmp_path):
    path = tmp_path / "latin.csv"
    path.write_bytes(
        "timestamp,alarm_id,message,severity,station,state\n"
        "2026-03-02 08:00:00,A-1,Temp \xb0C high,LOW,S,ACTIVE\n".encode("latin-1")
    )
    result = ingest_csv(path)
    assert result.meta["encoding"] == "latin-1"
    assert "°C" in result.events[0].message


def test_missing_required_column_gives_helpful_error(write_csv):
    path = write_csv("when,tag\n2026-03-02 08:00:00,A-1\n")
    with pytest.raises(IngestError) as info:
        ingest_csv(path)
    text = str(info.value)
    assert "timestamp" in text and "alarm_id" in text and "--column-map" in text


def test_optional_columns_missing_defaults(write_csv):
    path = write_csv("timestamp,alarm_id,state\n2026-03-02 08:00:00,A-1,ACTIVE\n")
    result = ingest_csv(path)
    event = result.events[0]
    assert (event.severity, event.station, event.message) == ("UNKNOWN", "UNKNOWN", "")
    assert set(result.meta["missing_optional_columns"]) == {"message", "severity", "station"}


def test_no_state_column_treats_rows_as_active(write_csv):
    path = write_csv("timestamp,alarm_id\n2026-03-02 08:00:00,A-1\n")
    result = ingest_csv(path)
    assert result.meta["state_column_present"] is False
    assert result.events[0].state == "ACTIVE"


def test_custom_column_map(write_csv, tmp_path):
    csv_path = write_csv(
        "Event Time,Tag,Description,Priority,Area,Event Type\n"
        "02.03.2026 08:00:00,PE-1,Eye blocked,High,Line 1,RAISED\n"
        "02.03.2026 08:00:04,PE-1,Eye blocked,High,Line 1,rtn\n"
    )
    map_path = tmp_path / "map.json"
    map_path.write_text(json.dumps(sample_column_map()))
    result = ingest_csv(csv_path, resolve_config("hmi_standard", map_path))
    assert [e.state for e in result.events] == ["ACTIVE", "CLEARED"]
    assert result.events[0].alarm_id == "PE-1"
    assert result.events[0].station == "Line 1"
    assert result.events[0].severity == "HIGH"
    assert result.meta["column_map_file"] == "map.json"
    assert result.meta["columns_used"]["timestamp"] == "Event Time"


def test_column_map_flat_form_and_header_case(write_csv, tmp_path):
    csv_path = write_csv("TIME,ID,STATE\n2026-03-02 08:00:00,X-1,ON\n")
    map_path = tmp_path / "flat.json"
    map_path.write_text(json.dumps({"timestamp": "time", "alarm_id": "id", "state": "state"}))
    result = ingest_csv(csv_path, resolve_config(None, map_path))
    assert result.events[0].alarm_id == "X-1"


@pytest.mark.parametrize("content,message", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "JSON object"),
    (json.dumps({"columns": {"bogus": "x"}}), "unknown field"),
    (json.dumps({"columns": {"timestamp": ""}}), "non-empty"),
    (json.dumps({"columns": {}, "extra": 1}), "unknown keys"),
    (json.dumps({"columns": {}, "state_map": {"A": "MAYBE"}}), "state_map"),
    (json.dumps({"columns": {}, "timestamp_formats": "x"}), "timestamp_formats"),
])
def test_invalid_column_maps(tmp_path, content, message):
    path = tmp_path / "bad.json"
    path.write_text(content)
    with pytest.raises(IngestError, match=message):
        load_column_map(path)


def test_unknown_preset():
    with pytest.raises(IngestError, match="unknown preset"):
        resolve_config("nope")


def test_sample_map_is_valid_json_roundtrip(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(sample_column_map()))
    assert load_column_map(path)["columns"]["alarm_id"] == "Tag"
