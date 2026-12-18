"""Mac-only totals shared by context, briefing, web and the band companion."""
import sqlite3
from dataclasses import dataclass

from evoke.services.activity_storage import day_bounds


@dataclass(frozen=True)
class MacTotals:
    focus: float
    distraction: float
    neutral: float

    @property
    def tracked(self) -> float:
        return self.focus + self.distraction

    @property
    def foreground_share(self) -> int | None:
        total = self.tracked + self.neutral
        return round(100 * self.focus / total) if total else None

    @property
    def ratio(self) -> int | None:
        return round(self.focus / self.tracked * 100) if self.tracked else None


def mac_totals(conn: sqlite3.Connection, day: str) -> MacTotals:
    rows = conn.execute(
        """SELECT category, SUM(duration_sec) AS secs FROM mac_activity_history
           WHERE created_at >= ? AND created_at < ? GROUP BY category""",
        day_bounds(day),
    )
    minutes = {row["category"]: round(int(row["secs"] or 0) / 60, 1) for row in rows}
    return MacTotals(minutes.get("focus", 0.0), minutes.get("distraction", 0.0), minutes.get("neutral", 0.0))
