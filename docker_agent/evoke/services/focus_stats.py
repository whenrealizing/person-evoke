"""Exclusive wall-clock attribution for review, rhythm and sleep boundaries."""
import datetime as dt
from collections import Counter, defaultdict
from typing import Any, Dict, List

from evoke.services.activity_labels import describe_activity, identify_activity, page_matches
from evoke.services.context_service import load_device_map, parse_ts_safe
from evoke.services import screen_activity


def _parse_kw_list(raw: Any) -> List[str]:
    return [x.strip().lower() for x in str(raw or "").split(",") if x.strip()]


def classify_activity_bucket(
    app_name: str,
    detail: str,
    category: str,
    cfg: Dict[str, Any],
) -> str:
    """Classify an activity record into build_output / study_input / distraction / neutral."""
    activity = identify_activity(app_name, detail=detail)
    if activity == "english":
        return "study_input"
    if activity in ("development", "writing"):
        return "build_output"
    cat = (category or "neutral").lower()
    if cat == "distraction":
        return "distraction"

    # App rules should not match words in a page title (e.g. "Code" in LeetCode).
    app, _, host = (app_name or "").lower().partition(" · ")
    page = f"{app_name} {detail}".lower()

    def matches(group):
        return (any(k in app for k in _parse_kw_list(cfg.get(f"{group}_app_keywords")))
                or any(page_matches(k, host, page) for k in _parse_kw_list(cfg.get(f"{group}_url_keywords"))))

    if matches("build"):
        return "build_output"
    if matches("study"):
        return "study_input"

    if cat == "focus":
        return "build_output"
    return "neutral"


def activity_spans(conn, start, stop, cfg):
    """Clip at local boundaries, then sweep concurrent apps once per elapsed second."""
    stop = min(stop, screen_activity.now_dt())
    if stop <= start:
        return [], {}, "telemetry_events"
    rows = conn.execute(
        """SELECT device_id, app_name, bundle_id, detail, category, started_at, ended_at, duration_sec
           FROM telemetry_events WHERE started_at < ? AND ended_at > ? AND event_type='app_usage'""",
        (str(stop), str(start)),
    ).fetchall()
    source = "telemetry_events"
    if not rows:
        source = "app_activity"
        rows = conn.execute(
            """SELECT 'mac-local' AS device_id, app_name, bundle_id, '' AS detail, category,
                      created_at AS ended_at, NULL AS started_at, duration_sec
               FROM app_activity WHERE created_at > ? AND created_at <= ?""",
            (str(start), str(stop)),
        )
    hidden = {k for k, v in load_device_map(conn).items() if v.get("hidden")}
    events = defaultdict(list)
    for r in rows:
        device = r["device_id"] or "mac-local"
        if device in hidden or r["category"] in ("idle", "idle_or_away"):
            continue
        end = parse_ts_safe(r["ended_at"])
        if not end:
            continue
        estimated = end - dt.timedelta(seconds=max(0, r["duration_sec"] or 0))
        begin = parse_ts_safe(r["started_at"]) or estimated
        if r["duration_sec"] and r["duration_sec"] > 0:
            begin = max(begin, estimated)
        begin, end = max(begin, start), min(end, stop)
        if end <= begin:
            continue
        name = r["app_name"] or "未知"
        kind = identify_activity(name, r["bundle_id"], r["detail"])
        if kind == "english":
            name = "每日英语听力"
        bucket = "neutral" if kind == "markets" else classify_activity_bucket(name, r["detail"], r["category"], cfg)
        if kind == "writing":
            name = "撰写 X 帖子"
        key = (device, bucket, name)
        events[begin].append((key, 1))
        events[end].append((key, -1))

    active, device_seconds = Counter(), Counter()
    spans = []
    prev = start
    for when in sorted(events):
        if active and when > prev:
            seconds = (when - prev).total_seconds()
            for device in {k[0] for k in active}:
                device_seconds[device] += seconds
            buckets = {k[1] for k in active}
            names = {k[2] for k in active}
            bucket = next(iter(buckets)) if len(buckets) == 1 else "mixed"
            name = " + ".join(sorted(names))
            spans.append((prev, when, bucket, name))
        for key, delta in events[when]:
            active[key] += delta
            if not active[key]:
                del active[key]
        prev = when
    return spans, {d: round(v / 60, 1) for d, v in device_seconds.items()}, source


def activity_details(spans):
    totals = Counter()
    for start, end, bucket, name in spans:
        totals[describe_activity(name), bucket] += (end - start).total_seconds()
    return [{"label": label, "bucket": bucket, "seconds": round(seconds)}
            for (label, bucket), seconds in totals.most_common()]


def summarize(spans):
    totals = Counter()
    apps = defaultdict(Counter)
    for begin, end, bucket, name in spans:
        seconds = (end - begin).total_seconds()
        totals[bucket] += seconds
        apps[bucket][name] += seconds

    def top(bucket):
        return [{"app_name": name, "minutes": round(sec / 60, 1)}
                for name, sec in apps[bucket].most_common(5) if sec >= 30]

    focus = totals["build_output"] + totals["study_input"]
    tracked = focus + totals["distraction"]
    screen = sum(totals.values())
    return {
        "screen_minutes": round(screen / 60, 1),
        "foreground_share_percent": round(100 * focus / screen) if screen else None,
        "classified_percent": round(100 * tracked / screen) if screen else None,
        "focus_minutes": round(focus / 60, 1),
        "build_minutes": round(totals["build_output"] / 60, 1),
        "study_minutes": round(totals["study_input"] / 60, 1),
        "distraction_minutes": round(totals["distraction"] / 60, 1),
        "mixed_minutes": round(totals["mixed"] / 60, 1),
        "neutral_minutes": round(totals["neutral"] / 60, 1),
        "focus_ratio_percent": round(100 * focus / tracked) if tracked else None,
        "top_build": top("build_output"), "top_study": top("study_input"),
        "top_distraction": top("distraction"),
    }


def sleep_windows(conn, energy, cfg):
    bed, wake = (parse_ts_safe(energy[k]) for k in ("bed_at", "wakeup_at"))
    if not bed or not wake or wake <= bed:
        return {}
    hour = dt.timedelta(hours=1)
    spans, _, _ = activity_spans(conn, bed - hour, wake + hour, cfg)

    def window(start, end):
        parts = [(max(a, start), min(b, end), kind, app)
                 for a, b, kind, app in spans if a < end and b > start]
        return {**summarize(parts), "activities": activity_details(parts)}

    return {"before": window(bed - hour, bed), "after": window(wake, wake + hour),
            "overlap_minutes": window(bed, wake)["screen_minutes"],
            "after_complete": screen_activity.now_dt() >= wake + hour}
