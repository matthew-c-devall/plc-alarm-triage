"""Shared helpers for the test suite."""

import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from plc_alarm_triage.models import AlarmEvent  # noqa: E402

BASE = datetime(2026, 3, 2, 8, 0, 0)

# Words that must never appear anywhere in this repository. They are assembled
# from fragments so this file does not itself trip a plain-text search.
FORBIDDEN_WORDS = (
    "pas" + "co", "versa" + "tech", "ana" + "met", "prai" + "rie", "mave" + "rick", "steve" + "ns",
    "cerb" + "erus", "discuss" + "ions", "trans" + "lator",
    "/work" + "space", "/ho" + "me/box",
)


def ev(offset_s, alarm_id, state="ACTIVE", severity="MEDIUM", station="Cell_A", message=None, row=None,
       base=BASE):
    """Build an AlarmEvent offset_s seconds after BASE."""
    ev.counter += 1
    return AlarmEvent(
        ts=base + timedelta(seconds=offset_s),
        alarm_id=alarm_id,
        message=message if message is not None else "%s message" % alarm_id,
        severity=severity,
        station=station,
        state=state,
        row=row if row is not None else ev.counter,
    )


ev.counter = 0


def pulse(start_s, alarm_id, duration_s, **kw):
    """ACTIVE at start_s and CLEARED duration_s later."""
    return [ev(start_s, alarm_id, "ACTIVE", **kw), ev(start_s + duration_s, alarm_id, "CLEARED", **kw)]


@pytest.fixture(scope="session")
def generator():
    path = ROOT / "examples" / "generate_synthetic_logs.py"
    spec = importlib.util.spec_from_file_location("generate_synthetic_logs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def sample_csv():
    return ROOT / "examples" / "sample_line_alarms.csv"


@pytest.fixture()
def write_csv(tmp_path):
    def _write(text, name="log.csv"):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path
    return _write
