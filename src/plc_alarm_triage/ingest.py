"""CSV ingestion: column mapping, timestamp parsing, state normalisation.

Everything here is read-only: the tool opens the CSV, never writes to it.
Timestamps are treated as plant wall-clock time; any UTC offset or "Z"
suffix is ignored (not converted) so shift buckets follow the local clock.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .models import ACKED, ACTIVE, CLEARED, AlarmEvent, IngestResult


class IngestError(ValueError):
    """Raised when a file cannot be used at all (bad map, no usable rows)."""


CANONICAL_FIELDS = ("timestamp", "alarm_id", "message", "severity", "station", "state")
REQUIRED_FIELDS = ("timestamp", "alarm_id")
DEFAULT_PRESET = "hmi_standard"

# Built-in column presets: canonical field -> header name in the CSV.
PRESETS = {
    "hmi_standard": {name: name for name in CANONICAL_FIELDS},
}

_STATE_SYNONYMS = {
    ACTIVE: {"ACTIVE", "ACT", "ACTIVATED", "IN", "ON", "1", "TRUE", "ALARM", "RAISED"},
    CLEARED: {
        "CLEARED", "CLEAR", "CLR", "OUT", "OFF", "0", "FALSE", "RTN", "RETURN",
        "RETURNED", "NORMAL",
    },
    ACKED: {"ACKED", "ACK", "ACKNOWLEDGED", "ACKNOWLEDGE"},
}
_STATE_LOOKUP = {word: state for state, words in _STATE_SYNONYMS.items() for word in words}

_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
    r"\s*(?:Z|[+-]\d{2}(?::?\d{2})?)?$",
    re.IGNORECASE,
)

_FALLBACK_FORMATS = (
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S.%f",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M:%S.%f %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%y %H:%M:%S",
    "%m/%d/%y %I:%M:%S %p",
)

_DELIMITERS = (",", ";", "\t", "|")


def normalize_state(raw: Optional[str], extra: Optional[dict] = None) -> Optional[str]:
    """Map a raw state cell to ACTIVE / CLEARED / ACKED, or None if unknown."""
    if raw is None:
        return None
    key = re.sub(r"[\s\-]+", "_", raw.strip().upper())
    if not key:
        return None
    if extra and key in extra:
        return extra[key]
    return _STATE_LOOKUP.get(key)


def parse_timestamp(raw: str, extra_formats: tuple = ()) -> datetime:
    """Parse ISO-8601, 'YYYY-MM-DD HH:MM:SS(.fff)' or 'MM/DD/YYYY HH:MM:SS'.

    Raises ValueError when no known format matches.
    """
    text = " ".join((raw or "").split())
    if not text:
        raise ValueError("empty timestamp")
    for fmt in extra_formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    match = _ISO_RE.match(text)
    if match:
        year, month, day, hour, minute, second, frac = match.groups()
        micro = int((frac or "0")[:6].ljust(6, "0"))
        return datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second or 0), micro
        )
    for fmt in _FALLBACK_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError("unrecognised timestamp: %r" % text)


class MappingConfig:
    """Resolved column mapping + optional state / timestamp overrides."""

    def __init__(self, columns, state_map=None, timestamp_formats=(), preset=DEFAULT_PRESET,
                 map_file=None):
        self.columns = dict(columns)
        self.state_map = dict(state_map or {})
        self.timestamp_formats = tuple(timestamp_formats)
        self.preset = preset
        self.map_file = map_file


def sample_column_map() -> dict:
    """Example mapping used by the init-map command."""
    return {
        "columns": {
            "timestamp": "Event Time",
            "alarm_id": "Tag",
            "message": "Description",
            "severity": "Priority",
            "station": "Area",
            "state": "Event Type",
        },
        "state_map": {"RAISED": "ACTIVE", "RTN": "CLEARED", "OPERATOR_ACK": "ACKED"},
        "timestamp_formats": ["%d.%m.%Y %H:%M:%S"],
    }


def load_column_map(path) -> dict:
    """Read and validate a column-map JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise IngestError("column map %s is not valid JSON: %s" % (Path(path).name, exc))
    if not isinstance(data, dict):
        raise IngestError("column map must be a JSON object")
    allowed = {"columns", "state_map", "timestamp_formats"}
    if "columns" not in data:
        # Flat form: {"timestamp": "Event Time", ...}
        flat = {k: v for k, v in data.items() if k in CANONICAL_FIELDS}
        rest = {k: v for k, v in data.items() if k not in CANONICAL_FIELDS}
        data = dict(rest)
        data["columns"] = flat
    unknown = set(data) - allowed
    if unknown:
        raise IngestError("unknown keys in column map: %s" % ", ".join(sorted(unknown)))
    cols = data["columns"]
    if not isinstance(cols, dict):
        raise IngestError("'columns' must be an object")
    for key, value in cols.items():
        if key not in CANONICAL_FIELDS:
            raise IngestError(
                "unknown field %r in column map (expected one of: %s)"
                % (key, ", ".join(CANONICAL_FIELDS))
            )
        if not isinstance(value, str) or not value.strip():
            raise IngestError("column map value for %r must be a non-empty string" % key)
    state_map = data.get("state_map", {})
    if not isinstance(state_map, dict):
        raise IngestError("'state_map' must be an object")
    for key, value in state_map.items():
        if str(value).upper() not in (ACTIVE, CLEARED, ACKED):
            raise IngestError("state_map value for %r must be ACTIVE, CLEARED or ACKED" % key)
    formats = data.get("timestamp_formats", [])
    if not isinstance(formats, list) or not all(isinstance(f, str) for f in formats):
        raise IngestError("'timestamp_formats' must be a list of strptime format strings")
    return data


def resolve_config(preset: Optional[str] = None, column_map_path=None) -> MappingConfig:
    """Combine a preset with an optional column-map file (map entries win)."""
    name = preset or DEFAULT_PRESET
    if name not in PRESETS:
        raise IngestError("unknown preset %r (available: %s)" % (name, ", ".join(sorted(PRESETS))))
    columns = dict(PRESETS[name])
    state_map: dict = {}
    formats: list = []
    map_file = None
    if column_map_path:
        data = load_column_map(column_map_path)
        columns.update(data["columns"])
        state_map = {
            re.sub(r"[\s\-]+", "_", str(k).strip().upper()): str(v).upper()
            for k, v in data.get("state_map", {}).items()
        }
        formats = list(data.get("timestamp_formats", []))
        map_file = Path(column_map_path).name
    return MappingConfig(columns, state_map, formats, name, map_file)


def _read_text(path) -> tuple:
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _sniff_delimiter(text: str) -> str:
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    counts = {d: first.count(d) for d in _DELIMITERS}
    best = max(_DELIMITERS, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def ingest_csv(path, config: Optional[MappingConfig] = None) -> IngestResult:
    """Load an alarm CSV into sorted AlarmEvent objects plus quality metadata."""
    config = config or resolve_config()
    p = Path(path)
    if not p.is_file():
        raise IngestError("input file not found: %s" % p.name)
    text, encoding = _read_text(p)
    delimiter = _sniff_delimiter(text)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise IngestError("input file is empty or has no header row")
    lookup = {h.strip().lower(): h for h in headers}

    resolved = {}
    for field_name in CANONICAL_FIELDS:
        wanted = config.columns.get(field_name)
        if wanted and wanted.strip().lower() in lookup:
            resolved[field_name] = lookup[wanted.strip().lower()]
    missing_required = [f for f in REQUIRED_FIELDS if f not in resolved]
    if missing_required:
        raise IngestError(
            "required column(s) not found for %s. Headers in file: %s. "
            "Use --column-map to map your headers (see: plc-alarm-triage init-map)."
            % (", ".join("%s (looking for %r)" % (f, config.columns.get(f)) for f in missing_required),
               ", ".join(headers))
        )
    missing_optional = [f for f in CANONICAL_FIELDS if f not in resolved and f not in REQUIRED_FIELDS]
    state_present = "state" in resolved

    events = []
    skip_reasons: dict = {}
    skipped_samples = []
    state_counts = {ACTIVE: 0, CLEARED: 0, ACKED: 0}
    rows_read = 0
    blank_rows = 0

    def skip(row_no: int, reason: str, value: str) -> None:
        skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
        if len(skipped_samples) < 10:
            skipped_samples.append({"row": row_no, "reason": reason, "value": value[:80]})

    for index, row in enumerate(reader):
        row_no = index + 2
        cells = {k: (v if v is not None else "") for k, v in row.items() if k is not None}
        if not any(str(v).strip() for v in cells.values()):
            blank_rows += 1
            continue
        rows_read += 1

        def cell(name: str) -> str:
            header = resolved.get(name)
            return str(cells.get(header, "")).strip() if header else ""

        alarm_id = cell("alarm_id")
        if not alarm_id:
            skip(row_no, "missing_alarm_id", "")
            continue
        try:
            ts = parse_timestamp(cell("timestamp"), config.timestamp_formats)
        except ValueError:
            skip(row_no, "bad_timestamp", cell("timestamp"))
            continue
        if state_present:
            state = normalize_state(cell("state"), config.state_map)
            if state is None:
                skip(row_no, "unknown_state", cell("state"))
                continue
        else:
            state = ACTIVE
        severity = cell("severity").upper() or "UNKNOWN"
        station = cell("station") or "UNKNOWN"
        events.append(
            AlarmEvent(ts, alarm_id, cell("message"), severity, station, state, row_no)
        )
        state_counts[state] += 1

    rows_skipped = sum(skip_reasons.values())
    meta = {
        "rows_read": rows_read,
        "rows_parsed": len(events),
        "rows_skipped": rows_skipped,
        "blank_rows": blank_rows,
        "skip_reasons": dict(sorted(skip_reasons.items())),
        "skipped_samples": skipped_samples,
        "state_counts": state_counts,
        "encoding": encoding,
        "delimiter": delimiter,
        "preset": config.preset,
        "column_map_file": config.map_file,
        "columns_used": {k: resolved[k] for k in CANONICAL_FIELDS if k in resolved},
        "missing_optional_columns": missing_optional,
        "state_column_present": state_present,
    }
    if not events:
        raise IngestError(
            "no usable rows found (%d rows read, %d skipped: %s)"
            % (rows_read, rows_skipped, json.dumps(meta["skip_reasons"]))
        )
    events.sort(key=lambda e: (e.ts, e.row))
    return IngestResult(events=events, meta=meta)
