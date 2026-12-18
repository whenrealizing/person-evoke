"""Opt-in comparisons of seven calendar days on either side of enrollment."""
import datetime as dt
from statistics import median

from evoke.services.focus_patterns import analyze_day
from evoke.services.focus_stats import activity_spans, sleep_windows
from evoke.utils import now_dt

DAY = dt.timedelta(days=1)


def change_experiment(conn, metric, action):
    today = now_dt().date()
    cutoff = str(today - 7 * DAY)
    if action == "stop":
        conn.execute("""UPDATE focus_experiments SET stopped=?
                        WHERE metric=? AND stopped IS NULL AND enrolled>=?""",
                     (str(today), metric, cutoff))
    else:
        conn.execute("""INSERT INTO focus_experiments(metric,enrolled)
            SELECT ?,? WHERE NOT EXISTS (
              SELECT 1 FROM focus_experiments WHERE metric=? AND stopped IS NULL AND enrolled>=?
            ) ON CONFLICT(metric,enrolled) DO UPDATE SET stopped=NULL""",
                     (metric, str(today), metric, cutoff))
    return {"ok": True}


def sample(conn, day, metric, cfg):
    if metric == "longest":
        start = dt.datetime.combine(day, dt.time())
        spans, _, _ = activity_spans(conn, start, start + DAY, cfg)
        if sum((b-a).total_seconds() for a,b,_,_ in spans) < 1800:
            return None
        return analyze_day(spans)["longest_seconds"]
    sleep = conn.execute("""SELECT bed_at,wakeup_at FROM sleep_sessions
        WHERE wakeup_at>=? AND wakeup_at<? ORDER BY total_minutes DESC,wakeup_ts DESC LIMIT 1""",
        (str(day), str(day + DAY))).fetchone()
    before = sleep_windows(conn, sleep, cfg).get("before") if sleep else None
    if not before or not before["activities"]:
        return None
    return sum(a["seconds"] for a in before["activities"] if a["label"].startswith("社交浏览 · "))


def experiment_report(conn, cfg):
    today = now_dt().date()
    result = {}
    for metric in ("bed_social", "longest"):
        row = conn.execute("""SELECT * FROM focus_experiments
            WHERE metric=? ORDER BY enrolled DESC LIMIT 1""", (metric,)).fetchone()
        if not row:
            continue
        enrolled = dt.date.fromisoformat(row["enrolled"])
        end = enrolled + 7 * DAY
        stop = dt.date.fromisoformat(row["stopped"]) if row["stopped"] else None
        limit = min(today, stop or today, end + DAY)
        def period(offsets):
            values = []
            for n in offsets:
                day = enrolled + n * DAY
                if day < limit:
                    value = sample(conn, day, metric, cfg)
                    if value is not None:
                        values.append(value)
            return {"days": len(values), "median": median(values) if values else None}
        before, after = period(range(-7, 0)), period(range(1, 8))
        result[metric] = {
            "start": str(enrolled + DAY), "end": str(end),
            "status": "stopped" if stop else "complete" if today > end else "active",
            "before": before, "after": after,
            "delta": after["median"] - before["median"] if min(before["days"], after["days"]) >= 3 else None,
        }
    return result
