from __future__ import annotations

from typing import Dict

CHAR_V2_RX = "0000005e-0000-1000-8000-00805f9b34fb"
CHAR_V2_TX = "0000005f-0000-1000-8000-00805f9b34fb"

MAGIC = b"\xA5\xA5"
KIND_NACK = 0
KIND_ACK = 1
KIND_SESSION_CONFIG = 2
KIND_DATA = 3

CHANNEL_PB = 1
CHANNEL_DATA = 2
CHANNEL_ACTIVITY = 5
OPCODE_PLAIN = 1
OPCODE_ENCRYPTED = 2
TYPE_RPK = 64

START_SESSION_PAYLOAD = bytes([
    0x01,
    0x01, 0x03, 0x00, 0x01, 0x00, 0x00,
    0x02, 0x02, 0x00, 0x00, 0xFC,
    0x03, 0x02, 0x00, 0x20, 0x00,
    0x04, 0x02, 0x00, 0x10, 0x27,
])
STOP_SESSION_PAYLOAD = bytes([0x03])

CLOCK_MODE_TO_INT: Dict[str, int] = {
    "once": 0,
    "everyday": 1,
    "workday": 2,
    "holiday": 3,
    "mon_to_fri": 4,
    "custom": 5,
}
INT_TO_CLOCK_MODE: Dict[int, str] = {v: k for k, v in CLOCK_MODE_TO_INT.items()}
CLOCK_ERROR_NAMES: Dict[int, str] = {
    1: "EXCEED_LIMIT (闹钟数量超出上限)",
    2: "INVALID_ID (无效闹钟 ID)",
    3: "INVALID_DATA (闹钟参数无效)",
    4: "NOT_SUPPORT_HOLIDAY (手环不支持节假日模式)",
}

REMINDER_MODE_TO_INT: Dict[str, int] = {
    "once": 0,
    "everyday": 1,
    "weekly": 5,
    "monthly": 7,
    "yearly": 8,
}
INT_TO_REMINDER_MODE: Dict[int, str] = {v: k for k, v in REMINDER_MODE_TO_INT.items()}

MEDIA_KEY_NAMES: Dict[int, str] = {
    0: "play",
    1: "pause",
    3: "prev",
    4: "next",
    5: "volume",
}

WMO_TO_XIAOMI_WEATHER: Dict[int, int] = {
    0: 0,
    1: 1,
    2: 1,
    3: 2,
    45: 18,
    48: 18,
    51: 7,
    53: 7,
    55: 7,
    56: 19,
    57: 19,
    61: 7,
    63: 8,
    65: 9,
    66: 19,
    67: 19,
    71: 14,
    73: 15,
    75: 16,
    77: 14,
    80: 7,
    81: 8,
    82: 9,
    85: 14,
    86: 16,
    95: 4,
    96: 4,
    99: 4,
}
