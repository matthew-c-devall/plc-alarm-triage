"""Small data containers shared by the ingest and analysis stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

ACTIVE = "ACTIVE"
CLEARED = "CLEARED"
ACKED = "ACKED"
STATES = (ACTIVE, CLEARED, ACKED)


@dataclass(frozen=True)
class AlarmEvent:
    """One normalised row of an alarm / event export."""

    ts: datetime
    alarm_id: str
    message: str
    severity: str
    station: str
    state: str
    row: int  # row number in the source file (header is row 1)


@dataclass
class IngestResult:
    """Chronologically sorted events plus data-quality metadata."""

    events: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)


@dataclass
class Activation:
    """One ACTIVE transition of an alarm, optionally paired with its clear."""

    seq: int
    alarm_id: str
    message: str
    severity: str
    station: str
    active_ts: datetime
    cleared_ts: Optional[datetime] = None
    ack_ts: Optional[datetime] = None
    orphan: bool = False
    orphan_reason: Optional[str] = None

    @property
    def duration_s(self) -> Optional[float]:
        if self.cleared_ts is None:
            return None
        return max(0.0, (self.cleared_ts - self.active_ts).total_seconds())
