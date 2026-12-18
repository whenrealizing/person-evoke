from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class PlaceRuleReq(BaseModel):
    router_mac: Optional[str] = None
    label: str
    note: str = ""


class DeviceUpdateReq(BaseModel):
    alias: Optional[str] = None
    custom_type: Optional[str] = None
    hidden: Optional[bool] = None


class IngestEventItem(BaseModel):
    event_id: Optional[str] = None
    device_id: str = "external-device"
    source: str = "external_ingest"
    event_type: str = "app_usage"
    app_name: str = ""
    bundle_id: str = ""
    detail: str = ""
    category: str = "neutral"
    location_label: str = ""
    started_at: str
    ended_at: Optional[str] = None
    duration_sec: int = 0
    payload: Optional[Dict[str, Any]] = None


class IngestBatchReq(BaseModel):
    device: Optional[Dict[str, Any]] = None
    events: List[IngestEventItem]
