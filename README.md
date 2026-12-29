# plc-alarm-triage

Offline, read-only triage of PLC / HMI alarm-log CSV exports. Point it at an alarm and event export and it tells you what tripped **first**, which alarms are just **downstream symptoms**, which alarms are **chattering**, and where the **downtime** actually went.

- Python 3.10+, standard library only. No runtime dependencies, no network, no API keys.
- Reads one CSV, writes three report files. Never talks to a PLC, HMI, or safety I/O.
- Same input and settings always give byte-identical output.

> All sample logs and station names in this repository are 100% synthetically generated for demonstration and testing.

## The shop-floor problem

On a packaging or palletizing line, one real fault - a jammed infeed, an opened safety gate, a VFD overcurrent trip - sets off 10 to 30 alarms inside a few seconds as everything downstream starves or stops. The HMI alarm export is a wall of timestamps. Finding the **first-out** alarm means scrolling and squinting, and the nuisance alarms (a photoeye that keeps flickering because of a loose connector or a bad reflector alignment) bury the real faults.

This tool does the scrolling for you:

| Question on the floor | Where the answer is |
|---|---|
| What actually tripped first? | First-out trigger per fault episode |
| Is this the same fault that keeps coming back? | Recurring cascade signatures (root alarm and its downstream alarms) |
| Which alarm is getting worse? | Chattering detector with per-day trend |
| What cost us the most run time? | Downtime Pareto by alarm and by station |
| Which shift is hurting? | Shift 1 / 2 / 3 breakdown and hourly histogram |

## Quickstart

```bash
pip install .
plc-alarm-triage analyze examples/sample_line_alarms.csv --out-dir triage-output
python -m plc_alarm_triage init-map
```

Open `triage-output/summary.md` for the shop-floor report or `triage-output/report.html` in any browser (it is one self-contained file and works offline). The third command prints a sample column-mapping file for your own exports (see below).

Don't want to install anything? Run it straight from a checkout:

```bash
# macOS / Linux
PYTHONPATH=src python3 -m plc_alarm_triage analyze examples/sample_line_alarms.csv --out-dir triage-output

# Windows PowerShell
$env:PYTHONPATH = "src"
python -m plc_alarm_triage analyze examples/sample_line_alarms.csv --out-dir triage-output
```

## Sample output

This is real output from the command above (trimmed; the full file is [examples/sample_output/summary.md](examples/sample_output/summary.md)):

## Key Numbers

| KPI | Value |
|---|---|
| Alarm activations | 338 across 19 distinct alarms |
| Fault episodes | 90 (50 cascades, 40 isolated) |
| Total alarm-active time | 11h 29m 44s |
| Episode downtime (overlaps merged) | 4h 20m 46s |
| Peak alarm rate | 15 alarms in 10 minutes |
| Chattering alarms | 1 (11 chatter episodes) |
| Unclosed alarms (no clear in log) | 1 |
| Top first-out trigger | INF-010 - Infeed conveyor jam detected (30 episodes, 33.3%) |
| Top downtime driver | RBT-020 - Robot cell waiting for product (1h 34m 39s, 13.7%) |
| Alarms making up 80% of downtime | 12 |

## Top Pareto Downtime Drivers

| # | Alarm | Station | Description | Count | Downtime | % of total | Cumulative |
|---|---|---|---|---|---|---|---|
| 1 | RBT-020 | Robot_Cell_1 | Robot cell waiting for product | 35 | 1h 34m 39s | 13.7% | 13.7% |
| 2 | CPK-030 | Case_Packer | Case packer starved - no product | 35 | 1h 32m 08s | 13.4% | 27.1% |
| 3 | INF-010 | Infeed_Conveyor | Infeed conveyor jam detected | 30 | 1h 04m 00s | 9.3% | 36.4% |
| 4 | ADV-403 | Robot_Cell_1 | Robot cell air pressure low (advisory) | 9 | 54m 57s | 8.0% | 44.3% |

## Top Recurring Cascades

| # | First-out (root) | Downstream alarms | Times | Total downtime | Avg per event |
|---|---|---|---|---|---|
| 1 | INF-010 (Infeed_Conveyor) | RBT-020, CPK-030, PAL-040 | 24 | 50m 07s | 2m 05s |
| 2 | SAF-001 (Safety_Zone_A) | SAF-002, RBT-021, INF-012, CPK-031, PAL-041 | 15 | 31m 05s | 2m 04s |
| 3 | VFD-201 (Infeed_Conveyor) | DRV-210, DRV-211, RBT-020, CPK-030 | 5 | 28m 55s | 5m 47s |
| 4 | INF-010 (Infeed_Conveyor) | RBT-020, CPK-030 | 6 | 18m 43s | 3m 07s |

## Chattering / Bad-Actor Alerts

| Alarm | Station | Chatter episodes | Chatter activations | % of all alarms | Peak in window | Trend |
|---|---|---|---|---|---|---|
| PE-104 | Infeed_Conveyor | 11 | 80 | 24.6% | 9 | ramping_up (4 ramping days) |

- **PE-104** chatter activations by day: 03-05: 4, 03-06: 10, 03-07: 21, 03-08: 45

PE-104 is the one to chase: it went from nothing to 45 flickers a day in four days. That is a sensor, connector, or alignment problem getting worse, not a software one. INF-010 starts the most fault episodes, and the same jam drags the robot cell and case packer down with it every time.

Rendered `report.html` (Pareto, shift and hourly charts are inline SVG, no external files):

![Rendered report.html preview](docs/report-preview.png)

## What it measures

- **Activation** - one ACTIVE transition of one alarm id.
- **Fault episode** - alarms that fire close together. A new episode starts when the gap between consecutive activations is longer than `--burst-window` (default 10 s). Gaps chain, so a slow-rolling cascade stays in one episode.
- **First-out** - the earliest alarm in the episode. If two alarms share the exact same timestamp, the higher severity wins, then the alarm id (A-Z), so the answer never depends on file order. Ties are flagged in the report.
- **Cascade** - an episode with at least one other alarm id besides the first-out. Cascades with the same root and the same set of downstream alarms are rolled into one **signature** with a count and total downtime.
- **Chattering** (ISA-18.2 style) - an alarm with `--chatter-count` or more ACTIVE transitions inside a rolling `--chatter-window` (defaults: 3 in 60 s). Reports episodes, peak rate, share of total alarm volume, and a daily trend (`ramping_up`, `recurring`, `decreasing`, `isolated`).
- **Downtime** - alarm-active time, ACTIVE to CLEARED. Totals per alarm add each activation; station and episode totals merge overlapping intervals so simultaneous alarms are not counted twice.
- **Unclosed alarms** - an ACTIVE with no CLEARED before the end of the log (or re-activated without a clear). They are listed, excluded from downtime, and never crash the run.

## Command reference

```text
plc-alarm-triage analyze <csv_path> [--out-dir DIR]
                         [--burst-window SECONDS]   default 10
                         [--chatter-count N]        default 3
                         [--chatter-window SECONDS] default 60
                         [--column-map MAP.JSON]
                         [--preset hmi_standard]
                         [--no-html]
plc-alarm-triage init-map
```

Exit code 0 on success, 2 on bad input (missing file, headers that can't be mapped, no usable rows) or bad arguments.

## Using your own export

The default preset `hmi_standard` expects these headers (case-insensitive): `timestamp`, `alarm_id`, `message`, `severity`, `station`, `state`. Only `timestamp` and `alarm_id` are required. If your HMI uses different headers, write a column map (`plc-alarm-triage init-map` prints a starting point):

```json
{
  "columns": {
    "timestamp": "Event Time", "alarm_id": "Tag", "message": "Description",
    "severity": "Priority", "station": "Area", "state": "Event Type"
  },
  "state_map": { "RAISED": "ACTIVE", "RTN": "CLEARED" },
  "timestamp_formats": ["%d.%m.%Y %H:%M:%S"]
}
```

```bash
plc-alarm-triage analyze examples/alt_headers_example.csv --column-map examples/column_map_example.json --out-dir triage-output
```

- **Timestamps:** ISO-8601 (`2026-03-02T08:15:30Z`), `YYYY-MM-DD HH:MM:SS(.fff)`, and `MM/DD/YYYY HH:MM:SS` (24 h or AM/PM) work out of the box; add others with `timestamp_formats`. Times are treated as plant wall-clock time; a UTC offset or `Z` is ignored, not converted, so shift buckets follow the local clock.
- **States:** `ACTIVE / IN / ON / 1` become ACTIVE, `CLEARED / OUT / OFF / 0` become CLEARED, `ACK / ACKED` become ACKED. Add your own words with `state_map`.
- **Bad rows:** rows with an unreadable timestamp, no alarm id, or an unknown state are skipped and counted in the report (reasons and the first few row numbers included). The input file is never modified.
- Comma, semicolon, tab and pipe delimiters are detected; UTF-8 and Latin-1 files load.

## Output files

| File | For | Notes |
|---|---|---|
| `summary.md` | Techs and supervisors | KPI header, Pareto, cascades, first-out triggers, chattering alerts, shift breakdown, data-quality notes |
| `report.html` | Anyone with a browser | Same content with inline SVG charts. Zero scripts, zero external requests. Skip with `--no-html` |
| `report.json` | Scripts and, later, an offline troubleshooting agent | Documented, versioned schema |

`report.json` top-level keys: `schema_version`, `metadata`, `summary`, `episodes`, `first_out_triggers`, `cascade_signatures`, `chattering_alarms`, `pareto_downtime`, `station_downtime`, `shift_distribution`, `hourly_distribution`, plus `bad_actors` (top alarms by volume) and `orphan_alarms` (unclosed alarms). `metadata` carries the parameters used, ingest and pairing counters, and plain-language definitions of every term, so a downstream tool does not have to guess. Full field list: [docs/report-schema.md](docs/report-schema.md).

## Synthetic sample data

`examples/generate_synthetic_logs.py` builds the 7-day packaging/palletizing cell log with a seeded random generator (stdlib only):

```bash
python examples/generate_synthetic_logs.py --seed 42 --out examples/sample_line_alarms.csv
```

It uses generic stations (`Infeed_Conveyor`, `Robot_Cell_1`, `Case_Packer`, `Safety_Zone_A`, `Palletizer_Outfeed`) and includes:

- infeed-jam cascades: infeed jam, then robot cell waiting, case packer starved, palletizer starved
- a ramping chattering photoeye (`PE-104`) that gets steadily worse on days 4 to 7
- `VFD-201` overcurrent trips with thermal and drive-fault alarms behind them
- `SAF-001` safety gate trips that take out the zone E-stop circuit and everything it stops, some with identical first-two timestamps to exercise first-out tie-breaking
- operator pauses and low-severity advisories, plus one alarm still active when the log ends

## Design principles

- **Offline and local.** One file in, three files out. No cloud, no telemetry, no API keys - fine for an air-gapped plant laptop.
- **Read-only.** It analyzes an exported CSV. It never opens a connection to a PLC, HMI, historian, or safety I/O, and it never writes to the input.
- **Zero runtime dependencies.** Python 3.10+ standard library. `pytest` is only needed to run the tests (`pip install -e ".[dev]"`).
- **Deterministic core.** No clocks, randomness, or network in the analysis. The same file and settings reproduce the same bytes, which makes results easy to diff and review.
- **Machine-readable by design.** `report.json` is structured so a local troubleshooting assistant can consume it later without scraping Markdown.

## Know the limits

- "Downtime" here means alarm-active time. It is a triage signal, not a measured production stop; it does not know your line's actual run state.
- The per-alarm Pareto counts downstream symptoms too (a starved case packer is active as long as the jam is). Use the **Top First-Out Triggers** table and the cascade signatures to see root causes.
- Episode grouping is time-based. Unrelated alarms that happen to fire inside the burst window land in the same episode; tune `--burst-window` to your line.
- The chatter detector counts ACTIVE transitions only; it does not judge whether an alarm should exist.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

The suite covers ingestion and column mapping, burst grouping, first-out ties, cascade signatures, chatter detection, downtime math and unclosed alarms, shift/hourly distribution, generator determinism, the report writers, and CLI end-to-end runs. One test regenerates `examples/sample_output/summary.md` and fails if the committed copy is stale.

## Roadmap

- **v1 (this release):** deterministic triage with JSON, Markdown, and self-contained HTML output.
- **v2 (planned):** a local, offline retrieval-based troubleshooting copilot that reads `report.json` alongside manuals and past work orders, plus drift and predictive-maintenance alerting (rising chatter rate, lengthening clear times) before a nuisance alarm becomes a hard fault.

## License

MIT - see [LICENSE](LICENSE). Copyright (c) 2026 Discussions LLC.
