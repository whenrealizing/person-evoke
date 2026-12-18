from __future__ import annotations

import pytest

from evoke.services.schedule_service import parse_batch_text, parse_ics_events
from evoke.utils import normalize_mac, parse_hhmm


def test_parse_hhmm_valid_and_invalid() -> None:
    assert parse_hhmm("7:05") == (7, 5, "07:05")
    assert parse_hhmm("23:59") == (23, 59, "23:59")
    with pytest.raises(ValueError):
        parse_hhmm("25:00")
    with pytest.raises(ValueError):
        parse_hhmm("invalid")


def test_normalize_mac() -> None:
    assert normalize_mac("AA:b:CC:0d:EE:f") == "aa:0b:cc:0d:ee:0f"
    assert normalize_mac("AA:BB:CC:DD:EE:FF") == "aa:bb:cc:dd:ee:ff"
    assert normalize_mac("not-a-mac") == "not-a-mac"


def test_parse_batch_text_formats() -> None:
    json_items = parse_batch_text('[{"time": "08:15", "label": "早会", "mode": "workday"}]')
    assert len(json_items) == 1
    assert json_items[0]["time"] == "08:15"
    assert json_items[0]["label"] == "早会"
    assert json_items[0]["mode"] == "workday"

    csv_items = parse_batch_text("time,label,mode,enabled\n14:30,喝水,everyday,true\n21:00,复盘,weekend,false\n")
    assert len(csv_items) == 2
    assert csv_items[0]["hour"] == 14
    assert csv_items[0]["enabled"] is True
    assert csv_items[1]["enabled"] is False


def test_parse_ics_events_with_icalendar() -> None:
    ics_payload = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//PersonEvoke//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "SUMMARY:系统架构评审\\, 第一阶段\r\n"
        "DESCRIPTION:Line 1\\nLine 2\r\n"
        "LOCATION:线上会议室\r\n"
        "DTSTART:20260501T093000\r\n"
        "DTEND:20260501T103000\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-2\r\n"
        "SUMMARY:全天实验\r\n"
        "DTSTART;VALUE=DATE:20260502\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    events = parse_ics_events(ics_payload)
    assert len(events) == 2
    assert events[0]["title"] == "系统架构评审, 第一阶段"
    assert "Line 1" in events[0]["description"]
    assert events[0]["location"] == "线上会议室"
    assert events[0]["start_time"] == "2026-05-01 09:30"
    assert events[0]["end_time"] == "2026-05-01 10:30"
    assert events[0]["all_day"] is False

    assert events[1]["title"] == "全天实验"
    assert events[1]["all_day"] is True
    assert events[1]["start_time"] == "2026-05-02 00:00"
    assert events[1]["end_time"] == "2026-05-03 00:00"
