"""Read a compact, dated coaching snapshot from the local Person Evoke service."""
import json
import os
from urllib.request import ProxyHandler, build_opener

client = build_opener(ProxyHandler({}))
base = "http://127.0.0.1:%d/api/" % int(os.getenv("WEB_PORT", "18765"))


def read(path):
    with client.open(base + path, timeout=20) as response:
        return json.load(response)


def snapshot():
    errors = {}

    def get(path):
        try:
            return read(path)
        except (OSError, ValueError) as error:
            errors[path] = str(error)
            return {}

    bundle = get("review/bundle?days=7")
    result = {key: bundle.get(key) for key in (
        "date", "generated_at", "energy", "sleep_focus_series", "goals_and_output",
        "recent_reviews", "recent_notes", "screen_activities", "focus_and_tasks", "screen_and_learning",
    )}
    overview = get("insights/overview?days=30")
    if overview.get("date") == bundle.get("date") and overview.get("date"):
        result["behavior"] = {k: overview.get(k) for k in (
            "generated_at", "patterns", "windows", "best_hours", "experiments", "series"
        )}
        result["behavior"]["activities"] = overview.get("screen", {}).get("activities", [])
        result["behavior"]["hours"] = [
            {"hour": h["hour"], "activities": h["activities"][:4]}
            for h in overview.get("hours", []) if h.get("activities")
        ]
    elif overview:
        errors["overview"] = "日期不一致，请重新读取"
    result["latest_metrics"] = bundle.get("health", {}).get("latest")
    result["workouts"] = bundle.get("workouts", {}).get("workouts")
    result["tasks"] = get("study/tasks").get("tasks")
    result["schedule"] = get("schedule").get("items")
    result["project_logs"] = {
        goal["id"]: get("goals/%d/logs?limit=8" % goal["id"]).get("logs")
        for goal in bundle.get("goals_and_output", {}).get("goals", [])
        if goal.get("status") == "active"
    }
    result["read_errors"] = errors
    return result


if __name__ == "__main__":
    print(json.dumps(snapshot(), ensure_ascii=False))
