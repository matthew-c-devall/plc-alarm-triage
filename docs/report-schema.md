# report.json schema (version 1.0)

All durations are in seconds (floats, rounded to milliseconds). All timestamps are ISO-8601 local plant time with millisecond precision (for example `2026-03-02T01:22:03.105`). Percentages are 0-100, rounded to 2 decimals. The file is deterministic: no generation time is stored, only the source file name (never a path).

## Top level

| Key | Type | Description |
|---|---|---|
| `schema_version` | string | `"1.0"` |
| `metadata` | object | Tool version, parameters, ingest and pairing counters, definitions |
| `summary` | object | Headline numbers |
| `episodes` | array | Every fault episode, chronological |
| `first_out_triggers` | array | Root alarms ranked by how many episodes they started |
| `cascade_signatures` | array | Recurring root-to-downstream patterns, ranked by total downtime |
| `chattering_alarms` | array | Alarms meeting the chatter rule, ranked by share of alarm volume |
| `bad_actors` | array | Top 10 alarms by volume (chattering or not) |
| `pareto_downtime` | array | All alarms ranked by total alarm-active time |
| `station_downtime` | array | Stations ranked by merged alarm-active time |
| `shift_distribution` | array | Shift 1 (06:00-14:00), Shift 2 (14:00-22:00), Shift 3 (22:00-06:00) |
| `hourly_distribution` | array | 24 entries, hour 0 to 23 |
| `orphan_alarms` | array | Activations never cleared, or re-activated without a clear |

## metadata

`tool`, `tool_version`, `source_file` (file name only), `parameters` (`burst_window_s`, `chatter_count`, `chatter_window_s`, `flood_window_s`), `ingest` (`rows_read`, `rows_parsed`, `rows_skipped`, `blank_rows`, `skip_reasons`, `skipped_samples`, `state_counts`, `encoding`, `delimiter`, `preset`, `column_map_file`, `columns_used`, `missing_optional_columns`, `state_column_present`), `pairing` (`duplicate_active_ignored`, `reactivated_without_clear`, `unmatched_cleared`, `unmatched_ack`, `unclosed_at_end_of_log`), `shift_definitions`, `definitions` (plain-language meaning of activation, episode, first_out, cascade, chattering, downtime and the two total fields).

## summary

`first_event`, `last_event`, `days_covered`, `events_analyzed`, `alarm_activations`, `distinct_alarms`, `episodes`, `cascade_episodes`, `isolated_episodes`, `chattering_alarm_count`, `chatter_episode_count`, `orphan_alarm_count`, `total_alarm_active_s` (sum of closed activations), `total_episode_downtime_s` (per-episode merged intervals), `peak_alarms_per_10min`, `pareto_80pct_alarm_count`, `top_first_out_trigger`, `top_downtime_driver`, `top_downtime_station` (each is an object or `null` when there is no data).

## episodes[]

| Field | Description |
|---|---|
| `episode_id` | `EP-0001`, `EP-0002`, ... |
| `start`, `end` | First activation; last clear (or last activation if nothing cleared) |
| `burst_span_s` | First to last activation |
| `duration_s` | `start` to `end` |
| `downtime_s` | Merged alarm-active time of the episode's alarms |
| `alarm_activations`, `distinct_alarms` | Counts |
| `is_cascade` | True when there is at least one downstream alarm id |
| `first_out` | `alarm_id`, `message`, `station`, `severity`, `timestamp` |
| `first_out_tie_with` | Alarm ids that shared the first-out timestamp (empty when no tie) |
| `root_repeat_activations` | Times the first-out alarm re-activated inside the episode |
| `downstream[]` | `alarm_id`, `message`, `station`, `severity`, `offset_s` (from first-out), `activations` |
| `orphan_alarm_count` | Unclosed alarms in the episode |
| `signature` | `"ROOT > DOWN1 > DOWN2"` in order of first appearance |

## first_out_triggers[]

`rank`, `alarm_id`, `message`, `station`, `severity`, `first_out_count`, `pct_of_episodes`, `cascade_count`, `avg_downstream_alarms`, `tie_wins`, `total_episode_downtime_s`.

## cascade_signatures[]

`rank`, `signature`, `root_alarm`, `root_message`, `root_station`, `downstream_alarms`, `occurrences`, `total_downtime_s`, `avg_downtime_s`, `avg_burst_span_s`, `first_seen`, `last_seen`, `example_episode`. Signatures group on the root plus the **set** of downstream alarms, so small ordering jitter does not split a pattern.

## chattering_alarms[]

`rank`, `alarm_id`, `message`, `station`, `severity`, `total_activations`, `pct_of_total_alarm_volume`, `chatter_episode_count`, `chatter_activations`, `peak_in_window`, `peak_rate_per_min`, `first_chatter`, `last_chatter`, `active_days`, `daily_chatter_activations` and `daily_chatter_episodes` (date to count), `ramping_days` (longest run of consecutive days with strictly rising chatter), `trend_slope_per_day`, `trend` (`ramping_up`, `recurring`, `decreasing`, `isolated`), `episodes[]` (`start`, `end`, `duration_s`, `activations`, `peak_in_window`, `peak_rate_per_min`).

## bad_actors[]

`rank`, `alarm_id`, `message`, `station`, `severity`, `activations`, `pct_of_total_alarm_volume`, `cumulative_pct`, `chattering`.

## pareto_downtime[]

`rank`, `alarm_id`, `message`, `station`, `severity`, `activations`, `closed_activations`, `orphan_activations`, `total_downtime_s`, `avg_downtime_s`, `max_downtime_s`, `pct_of_downtime`, `cumulative_pct`.

## station_downtime[]

`rank`, `station`, `activations`, `downtime_s` (merged), `sum_alarm_active_s` (not merged), `pct_of_downtime`, `cumulative_pct`.

## shift_distribution[] and hourly_distribution[]

Shifts: `shift`, `hours`, `activations`, `pct_of_activations`, `episodes` (by episode start), `downtime_s`, `pct_of_downtime`. Activations and downtime are bucketed by the activation start time.

Hours: `hour`, `label`, `shift`, `activations`, `downtime_s`.

## orphan_alarms[]

`alarm_id`, `station`, `message`, `active_at`, `reason` (`no_clear_before_end_of_log` or `reactivated_without_clear`).
