"""Report writers: Markdown, self-contained HTML (inline SVG) and JSON."""

from __future__ import annotations

import json
from html import escape
from typing import Optional


def fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "n/a"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%dh %02dm %02ds" % (hours, minutes, secs)
    if minutes:
        return "%dm %02ds" % (minutes, secs)
    return "%ds" % secs


def fmt_ts(iso: Optional[str]) -> str:
    return "n/a" if not iso else iso[:19].replace("T", " ")


def _pct(value: float) -> str:
    return "%.1f%%" % value


def _md_cell(text) -> str:
    return str(text).replace("|", "/").replace("\n", " ").strip()


def _md_table(headers, rows) -> list:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return lines


def _params_line(meta: dict) -> str:
    p = meta["parameters"]
    return "burst window %ss, chatter = %d or more activations within %ss" % (
        p["burst_window_s"], p["chatter_count"], p["chatter_window_s"])


def to_json(report: dict) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

def to_markdown(report: dict, top_pareto: int = 10, top_cascades: int = 8) -> str:
    meta = report["metadata"]
    s = report["summary"]
    lines = ["# PLC Alarm Triage Report", ""]
    lines.append("**Source:** %s  " % _md_cell(meta["source_file"] or "n/a"))
    lines.append("**Period:** %s to %s (%d days)  " % (
        fmt_ts(s["first_event"]), fmt_ts(s["last_event"]), s["days_covered"]))
    lines.append("**Settings:** %s" % _params_line(meta))
    lines.append("")

    lines.append("## Key Numbers")
    lines.append("")
    top_fo = s["top_first_out_trigger"]
    top_dd = s["top_downtime_driver"]
    kpis = [
        ("Alarm activations", "%d across %d distinct alarms" % (s["alarm_activations"], s["distinct_alarms"])),
        ("Fault episodes", "%d (%d cascades, %d isolated)" % (
            s["episodes"], s["cascade_episodes"], s["isolated_episodes"])),
        ("Total alarm-active time", fmt_duration(s["total_alarm_active_s"])),
        ("Episode downtime (overlaps merged)", fmt_duration(s["total_episode_downtime_s"])),
        ("Peak alarm rate", "%d alarms in 10 minutes" % s["peak_alarms_per_10min"]),
        ("Chattering alarms", "%d (%d chatter episodes)" % (
            s["chattering_alarm_count"], s["chatter_episode_count"])),
        ("Unclosed alarms (no clear in log)", str(s["orphan_alarm_count"])),
        ("Top first-out trigger", "%s - %s (%d episodes, %s)" % (
            top_fo["alarm_id"], top_fo["message"], top_fo["first_out_count"],
            _pct(top_fo["pct_of_episodes"])) if top_fo else "n/a"),
        ("Top downtime driver", "%s - %s (%s, %s)" % (
            top_dd["alarm_id"], top_dd["message"], fmt_duration(top_dd["total_downtime_s"]),
            _pct(top_dd["pct_of_downtime"])) if top_dd else "n/a"),
        ("Alarms making up 80% of downtime", str(s["pareto_80pct_alarm_count"])),
    ]
    lines += _md_table(["KPI", "Value"], kpis)
    lines.append("")

    lines.append("## Top Pareto Downtime Drivers")
    lines.append("")
    pareto = report["pareto_downtime"][:top_pareto]
    if pareto and s["total_alarm_active_s"] > 0:
        rows = [
            (r["rank"], r["alarm_id"], r["station"], r["message"], r["activations"],
             fmt_duration(r["total_downtime_s"]), _pct(r["pct_of_downtime"]), _pct(r["cumulative_pct"]))
            for r in pareto
        ]
        lines += _md_table(["#", "Alarm", "Station", "Description", "Count", "Downtime", "% of total", "Cumulative"], rows)
    else:
        lines.append("_No closed alarm episodes, so no downtime could be computed._")
    lines.append("")

    lines.append("## Top Recurring Cascades")
    lines.append("")
    cascades = report["cascade_signatures"][:top_cascades]
    if cascades:
        rows = [
            (r["rank"], "%s (%s)" % (r["root_alarm"], r["root_station"]),
             ", ".join(r["downstream_alarms"]), r["occurrences"],
             fmt_duration(r["total_downtime_s"]), fmt_duration(r["avg_downtime_s"]))
            for r in cascades
        ]
        lines += _md_table(["#", "First-out (root)", "Downstream alarms", "Times", "Total downtime", "Avg per event"], rows)
    else:
        lines.append("_No multi-alarm cascades found with these settings._")
    lines.append("")

    lines.append("## Top First-Out Triggers")
    lines.append("")
    first_out = report["first_out_triggers"][:5]
    if first_out:
        rows = [
            (r["rank"], r["alarm_id"], r["station"], r["message"], r["first_out_count"],
             _pct(r["pct_of_episodes"]), r["cascade_count"], r["avg_downstream_alarms"],
             fmt_duration(r["total_episode_downtime_s"]))
            for r in first_out
        ]
        lines += _md_table(["#", "Alarm", "Station", "Description", "Episodes", "% of episodes",
                            "Cascades", "Avg downstream", "Episode downtime"], rows)
    else:
        lines.append("_No episodes found._")
    lines.append("")

    lines.append("## Chattering / Bad-Actor Alerts")
    lines.append("")
    chat = report["chattering_alarms"]
    if chat:
        rows = [
            (r["alarm_id"], r["station"], r["chatter_episode_count"], r["chatter_activations"],
             _pct(r["pct_of_total_alarm_volume"]), r["peak_in_window"],
             "%s (%d ramping days)" % (r["trend"], r["ramping_days"]) if r["ramping_days"] else r["trend"])
            for r in chat[:10]
        ]
        lines += _md_table(["Alarm", "Station", "Chatter episodes", "Chatter activations", "% of all alarms",
                            "Peak in window", "Trend"], rows)
        for r in chat[:3]:
            daily = ", ".join("%s: %d" % (d[5:], n) for d, n in r["daily_chatter_activations"].items())
            lines.append("")
            lines.append("- **%s** chatter activations by day: %s" % (r["alarm_id"], daily))
    else:
        lines.append("_No alarm met the chattering threshold._")
    lines.append("")
    actors = report["bad_actors"][:5]
    if actors:
        lines.append("Top alarms by volume:")
        lines.append("")
        rows = [
            (r["rank"], r["alarm_id"], r["message"], r["activations"],
             _pct(r["pct_of_total_alarm_volume"]), _pct(r["cumulative_pct"]),
             "yes" if r["chattering"] else "")
            for r in actors
        ]
        lines += _md_table(["#", "Alarm", "Description", "Count", "% of volume", "Cumulative", "Chattering"], rows)
        lines.append("")

    lines.append("## Shift Breakdown")
    lines.append("")
    rows = [
        (r["shift"], r["hours"], r["activations"], r["episodes"],
         fmt_duration(r["downtime_s"]), _pct(r["pct_of_downtime"]))
        for r in report["shift_distribution"]
    ]
    lines += _md_table(["Shift", "Hours", "Alarms", "Episodes", "Alarm-active time", "% of time"], rows)
    lines.append("")

    lines.append("## Station Downtime")
    lines.append("")
    rows = [
        (r["rank"], r["station"], r["activations"], fmt_duration(r["downtime_s"]), _pct(r["pct_of_downtime"]))
        for r in report["station_downtime"]
    ]
    lines += _md_table(["#", "Station", "Alarms", "Downtime (merged)", "% of total"], rows)
    lines.append("")

    ing = meta["ingest"]
    pairing = meta["pairing"]
    lines.append("## Data Quality Notes")
    lines.append("")
    lines.append("- Rows read: %d, parsed: %d, skipped: %d" % (
        ing.get("rows_read", 0), ing.get("rows_parsed", 0), ing.get("rows_skipped", 0)))
    if ing.get("skip_reasons"):
        lines.append("- Skip reasons: " + ", ".join("%s=%d" % kv for kv in ing["skip_reasons"].items()))
    lines.append("- Unclosed alarms: %d, clears without an active: %d, duplicate actives ignored: %d" % (
        s["orphan_alarm_count"], pairing["unmatched_cleared"], pairing["duplicate_active_ignored"]))
    for o in report["orphan_alarms"][:5]:
        lines.append("  - %s (%s) active since %s - %s" % (
            o["alarm_id"], o["station"], fmt_ts(o["active_at"]), o["reason"].replace("_", " ")))
    lines.append("- Alarm-active time is used as the downtime measure; unclosed alarms are excluded from it.")
    lines.append("")
    lines.append("_Generated by plc-alarm-triage %s. Read-only analysis of an exported log; nothing was sent to any controller._"
                 % meta["tool_version"])
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# HTML with inline SVG (no scripts, no external resources)
# --------------------------------------------------------------------------

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; margin: 0;
       background: #f3f5f7; color: #1c2430; line-height: 1.45; }
main { max-width: 1040px; margin: 0 auto; padding: 24px 20px 48px; }
h1 { font-size: 26px; margin: 0 0 4px; }
h2 { font-size: 18px; margin: 32px 0 10px; padding-bottom: 6px; border-bottom: 2px solid #d5dbe2; }
.sub { color: #55606e; font-size: 13px; margin-bottom: 18px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }
.card { background: #fff; border: 1px solid #d5dbe2; border-radius: 6px; padding: 10px 12px; }
.card .v { font-size: 22px; font-weight: 600; }
.card .l { font-size: 12px; color: #55606e; text-transform: uppercase; letter-spacing: .04em; }
.card .n { font-size: 12px; color: #55606e; }
table { border-collapse: collapse; width: 100%; background: #fff; font-size: 13px; }
th, td { border: 1px solid #d5dbe2; padding: 5px 8px; text-align: left; vertical-align: top; }
th { background: #e8edf2; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.panel { background: #fff; border: 1px solid #d5dbe2; border-radius: 6px; padding: 10px; }
svg { width: 100%; height: auto; display: block; }
svg text { font-family: inherit; font-size: 12px; fill: #1c2430; }
svg .muted { fill: #55606e; }
.tag { display: inline-block; padding: 0 6px; border-radius: 3px; background: #fde8e4; color: #8a2a1a;
       font-size: 12px; }
.note { font-size: 12px; color: #55606e; }
@media print { body { background: #fff; } }
"""


def _table_html(headers, rows, num_cols=()) -> str:
    out = ["<table><thead><tr>"]
    for i, h in enumerate(headers):
        out.append('<th class="num">%s</th>' % escape(h) if i in num_cols else "<th>%s</th>" % escape(h))
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>")
        for i, cell in enumerate(row):
            cls = ' class="num"' if i in num_cols else ""
            out.append("<td%s>%s</td>" % (cls, escape(str(cell))))
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _svg_hbars(items, title: str, color: str = "#2b6cb0") -> str:
    """items: list of (label, value, value_text)."""
    if not items:
        return "<p class='note'>No data.</p>"
    width, label_w, value_w, bar_h, gap = 920, 270, 190, 20, 8
    plot_w = width - label_w - value_w
    height = len(items) * (bar_h + gap) + gap
    peak = max(v for _, v, _ in items) or 1.0
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="%s">' % (width, height, escape(title, quote=True))]
    for i, (label, value, text) in enumerate(items):
        y = gap + i * (bar_h + gap)
        w = max(1.0, plot_w * value / peak) if value > 0 else 0
        parts.append('<text x="%d" y="%d" text-anchor="end">%s</text>' % (label_w - 8, y + 14, escape(label)))
        parts.append('<rect x="%d" y="%d" width="%.1f" height="%d" fill="%s" rx="2"><title>%s</title></rect>'
                     % (label_w, y, w, bar_h, color, escape("%s: %s" % (label, text))))
        parts.append('<text x="%.1f" y="%d" class="muted">%s</text>' % (label_w + w + 6, y + 14, escape(text)))
    parts.append("</svg>")
    return "".join(parts)


def _svg_vbars(items, title: str, color: str = "#2f855a", label_every: int = 1) -> str:
    """items: list of (label, value, value_text)."""
    if not items:
        return "<p class='note'>No data.</p>"
    width, height, pad_l, pad_b, pad_t = 920, 190, 10, 28, 22
    n = len(items)
    slot = (width - pad_l * 2) / n
    bar_w = slot * 0.7
    plot_h = height - pad_b - pad_t
    peak = max(item[1] for item in items) or 1.0
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="%s">' % (width, height, escape(title, quote=True))]
    for i, item in enumerate(items):
        label, value, text = item[0], item[1], item[2]
        tip = item[3] if len(item) > 3 else text
        h = plot_h * value / peak if value > 0 else 0
        x = pad_l + i * slot + (slot - bar_w) / 2
        y = pad_t + plot_h - h
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" rx="2"><title>%s</title></rect>'
                     % (x, y, bar_w, h, color, escape("%s: %s" % (label, tip))))
        if n <= 8:
            parts.append('<text x="%.1f" y="%.1f" text-anchor="middle">%s</text>' % (x + bar_w / 2, y - 5, escape(text)))
        if i % label_every == 0:
            parts.append('<text x="%.1f" y="%d" text-anchor="middle" class="muted">%s</text>'
                         % (x + bar_w / 2, height - 10, escape(label)))
    parts.append("</svg>")
    return "".join(parts)


def to_html(report: dict) -> str:
    meta = report["metadata"]
    s = report["summary"]
    top_fo = s["top_first_out_trigger"]
    top_dd = s["top_downtime_driver"]

    cards = [
        ("Alarm activations", str(s["alarm_activations"]), "%d distinct alarms" % s["distinct_alarms"]),
        ("Fault episodes", str(s["episodes"]), "%d cascades, %d isolated" % (s["cascade_episodes"], s["isolated_episodes"])),
        ("Alarm-active time", fmt_duration(s["total_alarm_active_s"]), "sum of closed alarms"),
        ("Episode downtime", fmt_duration(s["total_episode_downtime_s"]), "overlaps merged"),
        ("Peak alarm rate", str(s["peak_alarms_per_10min"]), "alarms in 10 minutes"),
        ("Chattering alarms", str(s["chattering_alarm_count"]), "%d chatter episodes" % s["chatter_episode_count"]),
        ("Top first-out", top_fo["alarm_id"] if top_fo else "n/a",
         "%d episodes (%s)" % (top_fo["first_out_count"], _pct(top_fo["pct_of_episodes"])) if top_fo else ""),
        ("Top downtime driver", top_dd["alarm_id"] if top_dd else "n/a",
         "%s (%s)" % (fmt_duration(top_dd["total_downtime_s"]), _pct(top_dd["pct_of_downtime"])) if top_dd else ""),
    ]
    card_html = "".join(
        '<div class="card"><div class="l">%s</div><div class="v">%s</div><div class="n">%s</div></div>'
        % (escape(a), escape(b), escape(c)) for a, b, c in cards)

    pareto = report["pareto_downtime"][:10]
    pareto_items = [
        ("%s - %s" % (r["alarm_id"], r["station"]), r["total_downtime_s"],
         "%s (%s, cum. %s)" % (fmt_duration(r["total_downtime_s"]), _pct(r["pct_of_downtime"]), _pct(r["cumulative_pct"])))
        for r in pareto if r["total_downtime_s"] > 0
    ]
    pareto_svg = _svg_hbars(pareto_items, "Pareto of downtime by alarm")
    pareto_rows = [
        (r["rank"], r["alarm_id"], r["station"], r["message"], r["activations"],
         fmt_duration(r["total_downtime_s"]), _pct(r["pct_of_downtime"]), _pct(r["cumulative_pct"]))
        for r in pareto
    ]

    shift_items = [
        ("%s (%s)" % (r["shift"], r["hours"]), r["downtime_s"],
         fmt_duration(r["downtime_s"]), "%s, %d alarms" % (fmt_duration(r["downtime_s"]), r["activations"]))
        for r in report["shift_distribution"]
    ]
    shift_svg = _svg_vbars(shift_items, "Alarm-active time by shift", color="#2f855a")
    hour_items = [(h["label"][:2], h["activations"], str(h["activations"]), "%d alarms at %s" % (h["activations"], h["label"]))
                  for h in report["hourly_distribution"]]
    hour_svg = _svg_vbars(hour_items, "Alarm activations by hour of day", color="#718096", label_every=1)

    cascade_rows = [
        (r["rank"], "%s (%s)" % (r["root_alarm"], r["root_station"]), ", ".join(r["downstream_alarms"]),
         r["occurrences"], fmt_duration(r["total_downtime_s"]), fmt_duration(r["avg_downtime_s"]))
        for r in report["cascade_signatures"][:8]
    ]
    chat_rows = [
        (r["alarm_id"], r["station"], r["chatter_episode_count"], r["chatter_activations"],
         _pct(r["pct_of_total_alarm_volume"]), r["peak_in_window"], r["trend"], r["ramping_days"])
        for r in report["chattering_alarms"][:10]
    ]
    chat_daily = ""
    if report["chattering_alarms"]:
        top = report["chattering_alarms"][0]
        daily_items = [(d[5:], n, str(n), "%d activations on %s" % (n, d)) for d, n in top["daily_chatter_activations"].items()]
        chat_daily = ("<p class='note'>%s chatter activations per day:</p>" % escape(top["alarm_id"])
                      + _svg_vbars(daily_items, "Chatter activations per day for " + top["alarm_id"], color="#c05621"))
    station_rows = [
        (r["rank"], r["station"], r["activations"], fmt_duration(r["downtime_s"]), _pct(r["pct_of_downtime"]))
        for r in report["station_downtime"]
    ]
    shift_rows = [
        (r["shift"], r["hours"], r["activations"], r["episodes"], fmt_duration(r["downtime_s"]), _pct(r["pct_of_downtime"]))
        for r in report["shift_distribution"]
    ]
    ing = meta["ingest"]
    orphan_items = "".join(
        "<li>%s (%s) active since %s - %s</li>" % (
            escape(o["alarm_id"]), escape(o["station"]), escape(fmt_ts(o["active_at"])),
            escape(o["reason"].replace("_", " ")))
        for o in report["orphan_alarms"][:5])

    body = []
    body.append("<h1>PLC Alarm Triage Report</h1>")
    body.append('<div class="sub">Source: %s | %s to %s (%d days) | %s</div>' % (
        escape(meta["source_file"] or "n/a"), escape(fmt_ts(s["first_event"])), escape(fmt_ts(s["last_event"])),
        s["days_covered"], escape(_params_line(meta))))
    body.append('<div class="cards">%s</div>' % card_html)
    body.append("<h2>Top Pareto Downtime Drivers</h2>")
    body.append('<div class="panel">%s</div>' % pareto_svg)
    body.append(_table_html(["#", "Alarm", "Station", "Description", "Count", "Downtime", "% of total", "Cumulative"],
                            pareto_rows, num_cols=(0, 4, 5, 6, 7)) if pareto_rows else "")
    body.append("<h2>Top Recurring Cascades</h2>")
    body.append(_table_html(["#", "First-out (root)", "Downstream alarms", "Times", "Total downtime", "Avg per event"],
                            cascade_rows, num_cols=(0, 3, 4, 5)) if cascade_rows else "<p class='note'>No cascades found.</p>")
    fo_rows = [
        (r["rank"], r["alarm_id"], r["station"], r["message"], r["first_out_count"], _pct(r["pct_of_episodes"]),
         r["cascade_count"], r["avg_downstream_alarms"], fmt_duration(r["total_episode_downtime_s"]))
        for r in report["first_out_triggers"][:5]
    ]
    body.append("<h2>Top First-Out Triggers</h2>")
    body.append(_table_html(["#", "Alarm", "Station", "Description", "Episodes", "% of episodes", "Cascades",
                             "Avg downstream", "Episode downtime"], fo_rows, num_cols=(0, 4, 5, 6, 7, 8))
                if fo_rows else "<p class='note'>No episodes found.</p>")
    body.append("<h2>Chattering / Bad-Actor Alerts</h2>")
    body.append(_table_html(["Alarm", "Station", "Chatter episodes", "Chatter activations", "% of all alarms",
                             "Peak in window", "Trend", "Ramping days"], chat_rows, num_cols=(2, 3, 4, 5, 7))
                if chat_rows else "<p class='note'>No alarm met the chattering threshold.</p>")
    body.append('<div class="panel">%s</div>' % chat_daily if chat_daily else "")
    body.append("<h2>Shift Breakdown</h2>")
    body.append('<div class="panel">%s</div>' % shift_svg)
    body.append(_table_html(["Shift", "Hours", "Alarms", "Episodes", "Alarm-active time", "% of time"],
                            shift_rows, num_cols=(2, 3, 4, 5)))
    body.append("<h2>Alarms by Hour of Day</h2>")
    body.append('<div class="panel">%s</div>' % hour_svg)
    body.append("<h2>Station Downtime</h2>")
    body.append(_table_html(["#", "Station", "Alarms", "Downtime (merged)", "% of total"], station_rows, num_cols=(0, 2, 3, 4)))
    body.append("<h2>Data Quality Notes</h2>")
    body.append("<ul><li>Rows read: %d, parsed: %d, skipped: %d</li><li>Unclosed alarms: %d</li>%s</ul>" % (
        ing.get("rows_read", 0), ing.get("rows_parsed", 0), ing.get("rows_skipped", 0), s["orphan_alarm_count"],
        orphan_items))
    body.append('<p class="note">Generated by plc-alarm-triage %s. Read-only analysis of an exported log; '
                "nothing was sent to any controller.</p>" % escape(meta["tool_version"]))

    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>PLC Alarm Triage Report</title>\n<style>%s</style>\n</head>\n<body>\n<main>\n%s\n</main>\n</body>\n</html>\n"
        % (_CSS, "\n".join(body))
    )
