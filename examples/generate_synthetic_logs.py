#!/usr/bin/env python3
"""Deterministic generator for a 100% synthetic packaging / palletizing cell alarm log.

Every station name, alarm id and message below is invented for demonstration
and testing. Standard library only.

Usage:
    python examples/generate_synthetic_logs.py --seed 42 --out examples/sample_line_alarms.csv

What the 7-day log contains:
  * recurring infeed-jam cascades (infeed jam -> robot waits -> case packer starved -> ...)
  * a ramping chattering photoeye (PE-104) whose bursts escalate across days 4-7
  * VFD-201 overcurrent trips with downstream thermal / drive-fault cascades
  * safety gate trips (SAF-001) that cascade into zone E-stop alarms, some with
    exact-timestamp ties between the first two alarms
  * normal operator pauses and low-severity advisories
  * one advisory that is still active at the end of the log (unclosed alarm)
"""

import argparse
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

FIELDS = ["timestamp", "alarm_id", "message", "severity", "station", "state"]
STATIONS = (
    "Infeed_Conveyor",
    "Robot_Cell_1",
    "Case_Packer",
    "Safety_Zone_A",
    "Palletizer_Outfeed",
)
DEFAULT_START = "2026-03-02"
DAYS = 7
DAY_MS = 86_400_000

# alarm id -> (message, severity, station)
ALARMS = {
    "INF-010": ("Infeed conveyor jam detected", "HIGH", "Infeed_Conveyor"),
    "INF-012": ("Infeed conveyor stopped by safety circuit", "MEDIUM", "Infeed_Conveyor"),
    "RBT-020": ("Robot cell waiting for product", "MEDIUM", "Robot_Cell_1"),
    "RBT-021": ("Robot cell safe-stop active", "HIGH", "Robot_Cell_1"),
    "CPK-030": ("Case packer starved - no product", "MEDIUM", "Case_Packer"),
    "CPK-031": ("Case packer stopped by safety circuit", "MEDIUM", "Case_Packer"),
    "PAL-040": ("Palletizer outfeed starved - no cases", "LOW", "Palletizer_Outfeed"),
    "PAL-041": ("Palletizer outfeed stopped by safety circuit", "MEDIUM", "Palletizer_Outfeed"),
    "VFD-201": ("VFD-201 overcurrent trip", "CRITICAL", "Infeed_Conveyor"),
    "DRV-210": ("Infeed drive thermal warning", "HIGH", "Infeed_Conveyor"),
    "DRV-211": ("Infeed drive fault - run feedback lost", "HIGH", "Infeed_Conveyor"),
    "SAF-001": ("Safety gate A opened while running", "CRITICAL", "Safety_Zone_A"),
    "SAF-002": ("Zone A E-stop circuit tripped", "CRITICAL", "Safety_Zone_A"),
    "PE-104": ("Photoeye PE-104 blocked", "MEDIUM", "Infeed_Conveyor"),
    "OPR-301": ("Operator pause requested", "INFO", "Case_Packer"),
    "OPR-302": ("Pallet full - waiting for removal", "INFO", "Palletizer_Outfeed"),
    "ADV-401": ("Case erector glue level low", "LOW", "Case_Packer"),
    "ADV-402": ("Stretch wrapper film low", "LOW", "Palletizer_Outfeed"),
    "ADV-403": ("Robot cell air pressure low (advisory)", "LOW", "Robot_Cell_1"),
}

# name -> (root alarm, (min, max) root seconds active, [(alarm, offset_lo, offset_hi, probability)])
CASCADES = {
    "infeed_jam": ("INF-010", (30, 240), [
        ("RBT-020", 1.5, 4.0, 1.0),
        ("CPK-030", 4.0, 9.0, 1.0),
        ("PAL-040", 8.0, 13.0, 0.7),
    ]),
    "vfd_trip": ("VFD-201", (90, 600), [
        ("DRV-210", 1.0, 3.0, 1.0),
        ("DRV-211", 3.0, 6.0, 1.0),
        ("RBT-020", 6.0, 10.0, 1.0),
        ("CPK-030", 8.0, 12.0, 1.0),
    ]),
    "safety_gate": ("SAF-001", (20, 180), [
        ("SAF-002", 0.0, 1.0, 1.0),  # offset 0.0 about 40% of the time (exact tie)
        ("RBT-021", 1.0, 2.5, 1.0),
        ("INF-012", 2.0, 4.0, 1.0),
        ("CPK-031", 2.0, 4.0, 1.0),
        ("PAL-041", 3.0, 6.0, 1.0),
    ]),
}

JAMS_PER_DAY = (3, 5)
VFD_TRIPS_BY_DAY = (0, 1, 0, 1, 1, 2, 0)
GATE_TRIPS_PER_DAY = (1, 3)
SINGLES_PER_DAY = (2, 5)
SINGLE_ALARMS = ("OPR-301", "OPR-302", "ADV-401", "ADV-402", "ADV-403")
# PE-104 chatter bursts on day indexes 3..6 (days 4-7): (bursts, activations per burst)
PE_BURSTS_BY_DAY = {3: (1, 4), 4: (2, 5), 5: (3, 7), 6: (5, 9)}
PE_SINGLES_DAYS = (0, 1, 2)  # one isolated, non-chattering blockage per day before the ramp


class _Builder:
    def __init__(self, rng):
        self.rng = rng
        self.events = []  # (ms, seq, alarm_id, state)
        self.seq = 0
        self.booked = []  # (lo_ms, hi_ms)

    def emit(self, ms, alarm_id, state):
        self.seq += 1
        self.events.append((int(ms), self.seq, alarm_id, state))

    def book(self, lo, hi):
        self.booked.append((lo, hi))

    def place(self, day, span_s, last_day_margin_s=0):
        """Pick a free start time (ms) inside the given day for a block of span_s seconds."""
        rng = self.rng
        span_ms = int(span_s * 1000) + 30_000
        hours = list(range(24))
        weights = [3 if 6 <= h < 22 else 1 for h in hours]
        for _ in range(2000):
            hour = rng.choices(hours, weights)[0]
            start = day * DAY_MS + hour * 3_600_000 + rng.randrange(3_600_000)
            end = start + span_ms
            if end > (day + 1) * DAY_MS - last_day_margin_s * 1000:
                continue
            if all(end + 30_000 < lo or start - 30_000 > hi for lo, hi in self.booked):
                self.book(start, end)
                return start
        raise RuntimeError("could not place event; reduce event density")

    def alarm(self, alarm_id, start_ms, duration_s, ack=True):
        """Emit ACTIVE (+ optional ACKED) + CLEARED for one activation."""
        sev = ALARMS[alarm_id][1]
        self.emit(start_ms, alarm_id, "ACTIVE")
        dur_ms = int(duration_s * 1000)
        if ack and sev in ("HIGH", "CRITICAL") and dur_ms > 8000 and self.rng.random() < 0.6:
            self.emit(start_ms + self.rng.randrange(3000, min(25000, dur_ms - 2000)), alarm_id, "ACKED")
        self.emit(start_ms + dur_ms, alarm_id, "CLEARED")


def _cascade(b, day, name):
    rng = b.rng
    root, (dlo, dhi), downs = CASCADES[name]
    duration = round(rng.uniform(dlo, dhi), 3)
    start = b.place(day, duration + 20)
    b.alarm(root, start, duration)
    root_clear = start + int(duration * 1000)
    for alarm_id, lo, hi, prob in downs:
        if rng.random() > prob:
            continue
        if alarm_id == "SAF-002" and rng.random() < 0.4:
            offset = 0.0
        else:
            offset = round(rng.uniform(lo, hi), 3)
        onset = start + int(offset * 1000)
        clear = root_clear + int(rng.uniform(2.0, 12.0) * 1000)
        b.alarm(alarm_id, onset, (clear - onset) / 1000.0)


def _chatter_burst(b, day, count):
    rng = b.rng
    gaps = [rng.uniform(2.5, 9.0) for _ in range(count - 1)]
    span = sum(gaps) + 3
    start = b.place(day, span)
    t = start
    for i in range(count):
        b.alarm("PE-104", t, rng.uniform(0.4, 2.0))
        if i < count - 1:
            t += int(gaps[i] * 1000)


def generate(seed=42, start_date=DEFAULT_START):
    """Return a list of CSV row dicts for the synthetic 7-day log."""
    rng = random.Random(seed)
    b = _Builder(rng)
    base = datetime.strptime(start_date, "%Y-%m-%d")

    # Reserve the tail of the last day for the unclosed advisory.
    last = DAYS - 1
    orphan_ms = last * DAY_MS + (23 * 3600 + 52 * 60 + 10) * 1000
    b.book(orphan_ms - 60_000, (last + 1) * DAY_MS)
    b.emit(orphan_ms, "ADV-402", "ACTIVE")

    for day in range(DAYS):
        for _ in range(rng.randint(*JAMS_PER_DAY)):
            _cascade(b, day, "infeed_jam")
        for _ in range(VFD_TRIPS_BY_DAY[day]):
            _cascade(b, day, "vfd_trip")
        for _ in range(rng.randint(*GATE_TRIPS_PER_DAY)):
            _cascade(b, day, "safety_gate")
        for _ in range(rng.randint(*SINGLES_PER_DAY)):
            alarm_id = rng.choice(SINGLE_ALARMS)
            lo, hi = (20, 300) if alarm_id.startswith("OPR") else (60, 900)
            duration = round(rng.uniform(lo, hi), 3)
            start = b.place(day, duration)
            b.alarm(alarm_id, start, duration)
        if day in PE_SINGLES_DAYS:
            start = b.place(day, 5)
            b.alarm("PE-104", start, rng.uniform(0.6, 1.8))
        if day in PE_BURSTS_BY_DAY:
            bursts, per_burst = PE_BURSTS_BY_DAY[day]
            for _ in range(bursts):
                _chatter_burst(b, day, per_burst)

    rows = []
    for ms, _, alarm_id, state in sorted(b.events, key=lambda e: (e[0], e[1])):
        message, severity, station = ALARMS[alarm_id]
        stamp = base + timedelta(milliseconds=ms)
        rows.append({
            "timestamp": stamp.strftime("%Y-%m-%d %H:%M:%S.") + "%03d" % (stamp.microsecond // 1000),
            "alarm_id": alarm_id,
            "message": message,
            "severity": severity,
            "station": station,
            "state": state,
        })
    return rows


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Generate a synthetic 7-day alarm log CSV.")
    parser.add_argument("--seed", type=int, default=42, help="random seed (default: 42)")
    parser.add_argument("--start-date", default=DEFAULT_START, help="first day, YYYY-MM-DD")
    parser.add_argument("--out", default=str(here / "sample_line_alarms.csv"), help="output CSV path")
    args = parser.parse_args(argv)
    rows = generate(args.seed, args.start_date)
    write_csv(rows, args.out)
    print("Wrote %d rows to %s" % (len(rows), args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
