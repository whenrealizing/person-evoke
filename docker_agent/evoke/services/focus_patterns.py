"""Screen-derived attention estimates. Durations exclude unobserved seconds."""
import datetime as dt
from collections import Counter, defaultdict
from statistics import median

from evoke.services.activity_labels import describe_activity


def analyze_day(spans):
    runs = []
    for a, b, bucket, name in spans:
        kind = "work" if bucket in ("study_input", "build_output") else bucket
        gap = (a - runs[-1]["end"]).total_seconds() if runs else 0
        if not runs or kind != runs[-1]["kind"] or gap > 15:
            runs.append(dict(start=a, end=b, kind=kind, seconds=0, apps=Counter(), parts=[], gap=gap))
        run = runs[-1]
        run["end"] = b
        seconds = int((b-a).total_seconds())
        run["seconds"] += seconds
        run["apps"][name] += seconds
        run["parts"].append((a,b))

    def main(run):
        return describe_activity(run["apps"].most_common(1)[0][0])

    blocks, interruptions = [], []
    by_hour = Counter()
    for i, run in enumerate(runs):
        if run["kind"] != "work" or run["seconds"] < 300:
            continue
        blocks.append({"start": str(run["start"]), "end": str(run["end"]),
                       "seconds": run["seconds"], "activity": main(run)})
        for a, b in run["parts"]:
            while a < b:
                edge = min(b, a.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1))
                by_hour[a.hour] += int((edge-a).total_seconds())
                a = edge
        if i + 1 >= len(runs):
            continue
        out = runs[i+1]
        if out["kind"] != "distraction" or out["gap"] > 15 or out["seconds"] < 30:
            continue
        recovery = None
        for j in range(i+2, len(runs)):
            nxt = runs[j]
            elapsed = (nxt["start"] - out["start"]).total_seconds()
            if nxt["gap"] > 60 or elapsed > 1800:
                break
            if nxt["kind"] == "work" and nxt["seconds"] >= 120:
                recovery = int(elapsed)
                break
        interruptions.append({"at": str(out["start"]), "from": main(run), "to": main(out),
                              "recovery_seconds": recovery})
    recovered = [r["recovery_seconds"] for r in interruptions if r["recovery_seconds"] is not None]
    return {"blocks": blocks, "interruptions": interruptions, "recovered": len(recovered),
            "median_seconds": median(recovered) if recovered else None,
            "longest_seconds": max((b["seconds"] for b in blocks), default=0) if spans else None,
            "by_hour": dict(by_hour)}


def best_hours(daily, now):
    # Zero on a recorded day counts toward frequency, a missing day never does.
    samples = defaultdict(list)
    for date, data in daily.items():
        if data["longest_seconds"] is None or date > str(now.date()):
            continue
        for h in range(now.hour if date == str(now.date()) else 24):
            samples[h].append(data["by_hour"].get(h, 0))
    ranked = [{"hour": h, "days": sum(x > 0 for x in values), "observed": len(values),
               "mean_seconds": round(sum(values) / len(values))}
              for h, values in samples.items() if any(values)]
    ranked.sort(key=lambda r: (-r["days"], -r["mean_seconds"], r["hour"]))
    return ranked[:3]
