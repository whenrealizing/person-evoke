from __future__ import annotations

import asyncio
import collections
import datetime
import json
import time
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from evoke.utils import now_dt


class EventBus:
    """In-memory pub/sub for SSE clients."""

    def __init__(self) -> None:
        self._clients: Set[asyncio.Queue[Tuple[str, str]]] = set()

    def subscribe(self) -> asyncio.Queue[Tuple[str, str]]:
        q: asyncio.Queue[Tuple[str, str]] = asyncio.Queue(maxsize=64)
        self._clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Tuple[str, str]]) -> None:
        self._clients.discard(q)

    def broadcast(self, event_type: str, data: Dict[str, Any]) -> None:
        if not self._clients:
            return
        payload = json.dumps(data, ensure_ascii=False)
        for q in list(self._clients):
            try:
                q.put_nowait((event_type, payload))
            except asyncio.QueueFull:
                pass


@dataclass
class AppState:
    """Consolidated runtime state replacing scattered module globals."""

    ble_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rpk_sync_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    startup_dt: datetime.datetime = field(default_factory=now_dt)
    last_rule_alert_at: Dict[str, datetime.datetime] = field(default_factory=dict)
    last_poll_attempt_at: Optional[datetime.datetime] = None
    last_sse_app_push: Optional[datetime.datetime] = None
    last_health_file_sync_at: Optional[datetime.datetime] = None
    recent_band_events: Deque[Dict[str, Any]] = field(default_factory=lambda: collections.deque(maxlen=30))
    cached_sync_state: Optional[Dict[str, Any]] = None
    current_mac_app: Dict[str, Any] = field(
        default_factory=lambda: {
            "app_name": "",
            "bundle_id": "",
            "tab_title": "",
            "tab_url": "",
            "category": "neutral",
            "status": "active",
            "idle_sec": 0.0,
            "screen_locked": False,
            "location_label": "",
            "updated_at": "",
        }
    )
    current_host_context: Dict[str, Any] = field(
        default_factory=lambda: {
            "idle_sec": 0.0,
            "screen_locked": False,
            "power": {"power_source": "unknown", "battery_percent": None, "charging": None},
            "network": {"interface": "", "interface_type": "", "router_ip": "", "router_mac": ""},
            "hostname": "",
            "model": "",
            "updated_at": "",
        }
    )
    cached_apple_shared: Dict[str, Any] = field(
        default_factory=lambda: {
            "ok": True,
            "fda_granted": False,
            "readable": {"knowledge_db": False, "dnd_db": False, "biome": False},
            "focus_mode": None,
            "screen_time_today": [],
        }
    )
    last_apple_shared_sync_at: Optional[datetime.datetime] = None
    distraction_streak_sec: int = 0
    last_hud_sync_at: Optional[datetime.datetime] = None
    cached_weather: Optional[Dict[str, Any]] = None
    last_weather_sync_at: Optional[datetime.datetime] = None
    cached_band_alarms: Optional[List[Dict[str, Any]]] = None
    cached_band_reminders: Optional[List[Dict[str, Any]]] = None
    temp_whitelist: Dict[str, datetime.datetime] = field(default_factory=dict)
    rest_until: Optional[datetime.datetime] = None
    last_supervision_at: Optional[datetime.datetime] = None
    active_desk_streak_sec: int = 0
    continuous_work_sec: int = 0
    window_switch_ts: Deque[float] = field(default_factory=lambda: collections.deque(maxlen=240))
    pending_distraction_prompt: Optional[Dict[str, Any]] = None
    last_micro_nudge_date: str = ""
    last_bedtime_nudge_date: str = ""
    manual_day_mode: Dict[str, str] = field(default_factory=dict)

    def add_temp_whitelist(self, key: str, ttl_min: int = 120) -> None:
        k = (key or "").strip().lower()
        if not k:
            return
        self.temp_whitelist[k] = now_dt() + datetime.timedelta(minutes=max(5, int(ttl_min)))

    def is_temp_whitelisted(self, label: str) -> bool:
        now = now_dt()
        expired = [k for k, exp in self.temp_whitelist.items() if exp <= now]
        for k in expired:
            self.temp_whitelist.pop(k, None)
        if not self.temp_whitelist:
            return False
        target = label.rsplit(" · ", 1)[-1].strip().lower()
        return target in self.temp_whitelist

    def list_temp_whitelist(self) -> List[Dict[str, Any]]:
        now = now_dt()
        out: List[Dict[str, Any]] = []
        for k, exp in list(self.temp_whitelist.items()):
            if exp <= now:
                self.temp_whitelist.pop(k, None)
            else:
                out.append({"pattern": k, "expires_at": exp.strftime("%Y-%m-%d %H:%M:%S")})
        return out

    def record_window_switch(self) -> None:
        self.window_switch_ts.append(time.monotonic())

    def window_switches_last_10m(self) -> int:
        now_m = time.monotonic()
        cutoff = now_m - 600.0
        while self.window_switch_ts and self.window_switch_ts[0] < cutoff:
            self.window_switch_ts.popleft()
        return len(self.window_switch_ts)

    def get_cached_band_schedules(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        alarms = self.cached_band_alarms
        if alarms is None and isinstance(self.cached_sync_state, dict):
            alarms = (self.cached_sync_state.get("alarms") or {}).get("alarms")
        reminders = self.cached_band_reminders
        if reminders is None and isinstance(self.cached_sync_state, dict):
            reminders = (self.cached_sync_state.get("reminders") or {}).get("reminders")
        return list(alarms or []), list(reminders or [])

    def can_fire_rule(self, rule_key: str, cooldown_min: int) -> bool:
        now = now_dt()
        prev = self.last_rule_alert_at.get(rule_key)
        if prev is not None and (now - prev).total_seconds() < max(1, cooldown_min) * 60:
            return False
        self.last_rule_alert_at[rule_key] = now
        return True


event_bus = EventBus()
app_state = AppState()
