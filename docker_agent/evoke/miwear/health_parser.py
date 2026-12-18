from __future__ import annotations

import struct
from typing import Any, Dict, List, Optional, Tuple


class _ComplexBitParser:
    """Port of Gadgetbridge XiaomiComplexActivityParser for daily minute-level files."""

    def __init__(self, header: bytes, data: bytes, pos: int, limit: int) -> None:
        self.header = header
        self.data = data
        self.pos = pos
        self.limit = limit
        self.group = -1
        self.group_bits = 0
        self.val = 0

    def reset(self) -> None:
        self.group = -1
        self.group_bits = 0
        self.val = 0

    def _nibble(self) -> int:
        hb = self.group // 2
        if hb >= len(self.header):
            return 0
        if self.group % 2 == 0:
            return (self.header[hb] & 0xF0) >> 4
        return self.header[hb] & 0x0F

    def _consume(self, n_bits: int) -> int:
        n_bytes = n_bits // 8
        if self.pos + n_bytes > self.limit:
            raise EOFError("End of daily details buffer")
        if n_bits == 8:
            v = self.data[self.pos]
        elif n_bits == 16:
            v = struct.unpack_from("<H", self.data, self.pos)[0]
        elif n_bits == 32:
            v = struct.unpack_from("<I", self.data, self.pos)[0]
        else:
            raise ValueError(f"Unsupported n_bits={n_bits}")
        self.pos += n_bytes
        return v

    def next_group(self, n_bits: int) -> bool:
        self.group += 1
        if self.group >= len(self.header) * 2:
            self._consume(n_bits)
            return False
        if (self._nibble() & 8) == 0:
            return False
        self.group_bits = n_bits
        self.val = self._consume(n_bits)
        return True

    def is_valid(self, idx: int) -> bool:
        return (self._nibble() & (1 << (2 - idx))) != 0

    def get(self, idx: int, n_bits: int) -> int:
        shift = self.group_bits - idx - n_bits
        return (self.val >> shift) & ((1 << n_bits) - 1)


def decode_activity_file_id(raw7: bytes) -> Dict[str, Any]:
    if len(raw7) < 7:
        raise ValueError("Activity file ID must be 7 bytes")
    ts, tz, version, flags = struct.unpack_from("<IbBB", raw7, 0)
    ftype = (flags >> 7) & 1
    subtype = (flags & 0x7F) >> 2
    detail_type = flags & 3
    return {
        "raw": bytes(raw7[:7]),
        "id_hex": bytes(raw7[:7]).hex(),
        "ts": int(ts),
        "tz_quarters": int(tz),
        "version": int(version),
        "ftype": int(ftype),
        "subtype": int(subtype),
        "detail_type": int(detail_type),
    }


def parse_daily_details_bin(file_id: Dict[str, Any], data: bytes) -> List[Dict[str, Any]]:
    version = int(file_id["version"])
    header_sizes = {1: 4, 2: 4, 3: 5, 4: 6}
    if version not in header_sizes:
        raise ValueError(f"Unsupported daily details version {version}")
    hsize = header_sizes[version]
    limit = len(data) - 4
    if 8 + hsize > limit:
        return []
    header = data[8 : 8 + hsize]
    parser = _ComplexBitParser(header, data, 8 + hsize, limit)
    ts = int(file_id["ts"])
    out: List[Dict[str, Any]] = []

    while parser.pos < limit:
        parser.reset()
        steps = 0
        calories = 0
        distance_m = 0
        hr: Optional[int] = None
        spo2: Optional[int] = None
        stress: Optional[int] = None
        include_extra = 0
        try:
            if parser.next_group(16):
                if parser.is_valid(1):
                    include_extra = parser.get(1, 1)
                if parser.is_valid(2):
                    steps = parser.get(2, 14)
            if parser.next_group(8):
                if parser.is_valid(1):
                    calories = parser.get(2, 6)
            parser.next_group(8)
            if parser.next_group(16):
                if parser.is_valid(0):
                    distance_m = parser.get(0, 16)
            if parser.next_group(8):
                if parser.is_valid(0):
                    v = parser.get(0, 8)
                    if 25 <= v <= 240:
                        hr = v
            if parser.next_group(8):
                pass
            parser.next_group(16)
            if version >= 3:
                if parser.next_group(8):
                    if parser.is_valid(0):
                        v = parser.get(0, 8)
                        if 50 <= v <= 100:
                            spo2 = v
                if parser.next_group(8):
                    if parser.is_valid(0):
                        v = parser.get(0, 8)
                        if 1 <= v <= 100:
                            stress = v
            if include_extra == 1:
                if parser.pos >= limit:
                    break
                parser.pos += 1
            if version >= 4:
                parser.next_group(16)
                parser.next_group(16)
        except EOFError:
            break

        if hr is not None or spo2 is not None or stress is not None or steps > 0:
            out.append({
                "ts": ts,
                "steps": steps,
                "calories": calories,
                "distance_m": distance_m,
                "heart_rate": hr,
                "spo2": spo2,
                "stress": stress,
            })
        ts += 60
    return out


def parse_manual_samples_bin(file_id: Dict[str, Any], data: bytes) -> List[Dict[str, Any]]:
    version = int(file_id["version"])
    limit = len(data) - 4
    out: List[Dict[str, Any]] = []
    if version == 1:
        if limit < 9 or data[8] not in (0xFF, 0xE0):
            return out
        pos = 9
        tmap = {1: "heart_rate", 2: "spo2", 3: "stress"}
        while pos + 6 <= limit:
            ts, t_v1, val = struct.unpack_from("<IBB", data, pos)
            pos += 6
            metric = tmap.get(t_v1)
            if not metric:
                continue
            if metric == "heart_rate" and not (25 <= val <= 240):
                continue
            if metric == "spo2" and not (50 <= val <= 100):
                continue
            if metric == "stress" and not (1 <= val <= 100):
                continue
            out.append({"ts": int(ts), "metric": metric, "value": int(val)})
        return out

    if version != 2:
        raise ValueError(f"Unsupported manual samples version {version}")

    pos = 8
    tmap = {1: "heart_rate", 2: "spo2", 3: "stress", 4: "temperature"}
    while pos + 5 <= limit:
        ts, tal = struct.unpack_from("<IB", data, pos)
        pos += 5
        length = tal >> 4
        meas = tal & 0x0F
        if pos + length > limit:
            break
        metric = tmap.get(meas)
        if metric in ("heart_rate", "spo2", "stress"):
            if length == 1:
                val = data[pos]
            elif length == 2:
                val = struct.unpack_from("<H", data, pos)[0]
            else:
                pos += length
                continue
            pos += length
            if val == 0:
                continue
            if metric == "heart_rate" and not (25 <= val <= 240):
                continue
            if metric == "spo2" and not (50 <= val <= 100):
                continue
            if metric == "stress" and not (1 <= val <= 100):
                continue
            out.append({"ts": int(ts), "metric": metric, "value": int(val)})
        elif metric == "temperature" and length == 4:
            val = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            if val > 0:
                out.append({"ts": int(ts), "metric": "temperature", "value": round(val / 100.0, 2)})
        else:
            pos += length
    return out


def parse_sleep_stages_bin(file_id: Dict[str, Any], data: bytes) -> Optional[Dict[str, Any]]:
    version = int(file_id["version"])
    if version != 2:
        raise ValueError(f"Unsupported sleep stages version {version}")
    limit = len(data) - 4
    pos = 8
    if pos + 29 > limit:
        return None
    pos += 7  # unk1
    total_min, bed_ts, wakeup_ts = struct.unpack_from("<HII", data, pos)
    pos += 10
    pos += 3  # unk2
    deep_min, light_min, rem_min, awake_min = struct.unpack_from("<HHHH", data, pos)
    pos += 8
    pos += 1  # unk3
    if bed_ts == 0 or wakeup_ts == 0 or total_min == 0:
        return None
    stage_map = {0: "not_sleep", 1: "unknown", 2: "deep", 3: "light", 4: "rem", 5: "awake"}
    stages: List[Dict[str, Any]] = []
    while pos + 5 <= limit:
        t, ph = struct.unpack_from("<IB", data, pos)
        pos += 5
        stages.append({"ts": int(t), "stage": stage_map.get(ph, "unknown"), "raw_stage": int(ph)})
    return {
        "bed_ts": int(bed_ts),
        "wakeup_ts": int(wakeup_ts),
        "total_minutes": int(total_min),
        "deep_minutes": int(deep_min),
        "light_minutes": int(light_min),
        "rem_minutes": int(rem_min),
        "awake_minutes": int(awake_min),
        "sleep_quality": None,
        "hr_samples": [],
        "spo2_samples": [],
        "respiratory_samples": [],
        "avg_hr": None,
        "avg_spo2": None,
        "min_spo2": None,
        "avg_respiratory_rate": None,
        "stages": stages,
    }


def parse_sleep_details_bin(file_id: Dict[str, Any], data: bytes) -> Optional[Dict[str, Any]]:
    version = int(file_id["version"])
    if version not in (1, 2, 3, 4, 5):
        raise ValueError(f"Unsupported sleep details version {version}")
    hsize = 2 if version == 5 else 1
    limit = len(data) - 4
    if 8 + hsize + 9 > limit:
        return None
    header = data[8 : 8 + hsize]
    pos = 8 + hsize

    def _valid(idx: int) -> bool:
        b = idx // 8
        if b >= len(header):
            return False
        return (header[b] & (1 << (7 - (idx % 8)))) != 0

    is_awake = data[pos]
    pos += 1
    bed_ts, wakeup_ts = struct.unpack_from("<II", data, pos)
    pos += 8
    hidx = 3

    sleep_quality: Optional[int] = None
    if version >= 4:
        if _valid(hidx) and pos < limit:
            sleep_quality = int(data[pos])
            pos += 1
        hidx += 1

    if version >= 5:
        if pos + 17 > limit:
            return None
        pos += 9
        _bed2, _wake2 = struct.unpack_from("<II", data, pos)
        pos += 8
        hidx += 5

    hr_samples: List[Tuple[int, int]] = []
    if _valid(hidx) and pos + 4 <= limit:
        unit, count = struct.unpack_from("<HH", data, pos)
        pos += 4
        if count > 0:
            if version >= 2 and pos + 4 <= limit:
                first_ts = struct.unpack_from("<I", data, pos)[0]
                pos += 4
            else:
                first_ts = bed_ts
            n_read = min(count, max(0, limit - pos))
            for i in range(n_read):
                v = data[pos + i]
                if 25 <= v <= 240:
                    hr_samples.append((int(first_ts + unit * i), int(v)))
            pos += n_read
    hidx += 1

    spo2_samples: List[Tuple[int, int]] = []
    if _valid(hidx) and pos + 4 <= limit:
        unit, count = struct.unpack_from("<HH", data, pos)
        pos += 4
        if count > 0:
            if version >= 2 and pos + 4 <= limit:
                first_ts = struct.unpack_from("<I", data, pos)[0]
                pos += 4
            else:
                first_ts = bed_ts
            n_read = min(count, max(0, limit - pos))
            for i in range(n_read):
                v = data[pos + i]
                if 50 <= v <= 100:
                    spo2_samples.append((int(first_ts + unit * i), int(v)))
            pos += n_read
    hidx += 1

    if version >= 3:
        if _valid(hidx) and pos + 4 <= limit:
            _unit, count = struct.unpack_from("<HH", data, pos)
            pos += 4
            if count > 0:
                if version >= 2 and pos + 4 <= limit:
                    pos += 4
                pos = min(limit, pos + count * 4)
        hidx += 1

    if bed_ts == 0 or wakeup_ts == 0:
        return None

    stage_map = {0: "awake", 1: "light", 2: "deep", 3: "rem", 4: "not_sleep"}
    stages: List[Dict[str, Any]] = []
    respiratory_samples: List[Tuple[int, int]] = []
    summary_durs: Optional[Tuple[int, int, int, int, int]] = None
    magic = b"\xfb\xfa\xfc\xff"
    no_body_types = {0x02, 0x03, 0x09, 0x0C, 0x0D, 0x0E, 0x0F, 0x12}

    while pos + 17 <= limit:
        idx = data.find(magic, pos, limit)
        if idx < 0 or idx + 17 > limit:
            break
        pos = idx + 4
        _hlen = data[pos]
        ts_val = struct.unpack_from("<Q", data, pos + 1)[0]
        pkt_type = data[pos + 10]
        data_len = (data[pos + 11] << 8) | data[pos + 12]
        pos += 13
        if pkt_type in no_body_types:
            continue
        if pos + data_len > limit:
            break
        pkt_data = data[pos : pos + data_len]
        pos += data_len

        if pkt_type == 16 and len(pkt_data) >= 11:
            _, s_dur, w_dur, l_dur, r_dur, d_dur = struct.unpack_from(">BHHHHH", pkt_data, 0)
            summary_durs = (int(s_dur), int(d_dur), int(l_dur), int(r_dur), int(w_dur))
        elif pkt_type == 17:
            cur_ts = int(ts_val)
            for i in range(0, len(pkt_data) // 2):
                val = struct.unpack_from(">H", pkt_data, i * 2)[0]
                raw_st = val >> 12
                off_min = val & 0x0FFF
                stages.append({
                    "ts": cur_ts,
                    "stage": stage_map.get(raw_st, "unknown"),
                    "duration_min": int(off_min),
                })
                cur_ts += off_min * 60
        elif pkt_type == 0x0A:
            rec_cnt = len(pkt_data) // 4
            if rec_cnt > 0:
                pkt_end_sec = round(ts_val / 1_000_000_000)
                win_start = pkt_end_sec - 600
                for i in range(rec_cnt):
                    rate = pkt_data[i * 4 + 1]
                    if 1 <= rate <= 40:
                        rec_ts = int(win_start + ((i + 1) * 600) / (rec_cnt + 1))
                        respiratory_samples.append((rec_ts, int(rate)))

    if summary_durs is not None:
        total_min, deep_min, light_min, rem_min, awake_min = summary_durs
    else:
        deep_min = sum(s["duration_min"] for s in stages if s["stage"] == "deep")
        light_min = sum(s["duration_min"] for s in stages if s["stage"] == "light")
        rem_min = sum(s["duration_min"] for s in stages if s["stage"] == "rem")
        awake_min = sum(s["duration_min"] for s in stages if s["stage"] == "awake")
        total_min = (deep_min + light_min + rem_min) or max(0, int((wakeup_ts - bed_ts) // 60))

    avg_hr = round(sum(v for _, v in hr_samples) / len(hr_samples)) if hr_samples else None
    avg_spo2 = round(sum(v for _, v in spo2_samples) / len(spo2_samples)) if spo2_samples else None
    min_spo2 = min((v for _, v in spo2_samples), default=None)
    avg_rr = (
        round(sum(v for _, v in respiratory_samples) / len(respiratory_samples), 1)
        if respiratory_samples
        else None
    )

    return {
        "bed_ts": int(bed_ts),
        "wakeup_ts": int(wakeup_ts),
        "is_awake": bool(is_awake),
        "total_minutes": int(total_min),
        "deep_minutes": int(deep_min),
        "light_minutes": int(light_min),
        "rem_minutes": int(rem_min),
        "awake_minutes": int(awake_min),
        "sleep_quality": sleep_quality,
        "hr_samples": hr_samples,
        "spo2_samples": spo2_samples,
        "respiratory_samples": respiratory_samples,
        "avg_hr": avg_hr,
        "avg_spo2": avg_spo2,
        "min_spo2": min_spo2,
        "avg_respiratory_rate": avg_rr,
        "stages": stages,
    }
