"""Command line interface: analyze and init-map."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analyzer import analyze
from .ingest import DEFAULT_PRESET, PRESETS, IngestError, ingest_csv, resolve_config, sample_column_map
from .reporters import fmt_duration, to_html, to_json, to_markdown


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number" % text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return value


def _chatter_count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a whole number" % text)
    if value < 2:
        raise argparse.ArgumentTypeError("must be 2 or more")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plc-alarm-triage",
        description="Offline, read-only triage of PLC / HMI alarm-log CSV exports.",
    )
    parser.add_argument("--version", action="version", version="plc-alarm-triage " + __version__)
    sub = parser.add_subparsers(dest="command")

    an = sub.add_parser("analyze", help="analyze an alarm CSV and write summary.md, report.json, report.html")
    an.add_argument("csv_path", help="alarm / event CSV export")
    an.add_argument("--out-dir", default="triage-output", help="output directory (default: triage-output)")
    an.add_argument("--burst-window", type=_positive_float, default=10.0, metavar="SECONDS",
                    help="max gap between alarms in one fault episode (default: 10)")
    an.add_argument("--chatter-count", type=_chatter_count, default=3, metavar="N",
                    help="activations inside the chatter window that flag chattering (default: 3)")
    an.add_argument("--chatter-window", type=_positive_float, default=60.0, metavar="SECONDS",
                    help="rolling chatter window (default: 60)")
    an.add_argument("--column-map", metavar="MAP.JSON", help="JSON file mapping your CSV headers (see init-map)")
    an.add_argument("--preset", choices=sorted(PRESETS), default=DEFAULT_PRESET,
                    help="built-in column preset (default: %s)" % DEFAULT_PRESET)
    an.add_argument("--no-html", action="store_true", help="skip report.html")
    an.set_defaults(func=_cmd_analyze)

    im = sub.add_parser("init-map", help="print a sample column-mapping JSON to edit")
    im.set_defaults(func=_cmd_init_map)
    return parser


def _cmd_init_map(args) -> int:
    print(json.dumps(sample_column_map(), indent=2))
    return 0


def _write(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _cmd_analyze(args) -> int:
    config = resolve_config(args.preset, args.column_map)
    result = ingest_csv(args.csv_path, config)
    report = analyze(
        result.events,
        burst_window=args.burst_window,
        chatter_count=args.chatter_count,
        chatter_window=args.chatter_window,
        source_name=Path(args.csv_path).name,
        ingest_meta=result.meta,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write(out_dir / "summary.md", to_markdown(report))
    _write(out_dir / "report.json", to_json(report))
    written = ["summary.md", "report.json"]
    if not args.no_html:
        _write(out_dir / "report.html", to_html(report))
        written.append("report.html")

    s = report["summary"]
    top = s["top_downtime_driver"]
    print("Analyzed %d rows (%d skipped): %d alarm activations, %d episodes (%d cascades)." % (
        result.meta["rows_parsed"], result.meta["rows_skipped"], s["alarm_activations"],
        s["episodes"], s["cascade_episodes"]))
    print("Chattering alarms: %d | Unclosed alarms: %d" % (s["chattering_alarm_count"], s["orphan_alarm_count"]))
    if top:
        print("Top downtime driver: %s (%s)" % (top["alarm_id"], fmt_duration(top["total_downtime_s"])))
    print("Wrote %s to %s" % (", ".join(written), out_dir))
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except (IngestError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
