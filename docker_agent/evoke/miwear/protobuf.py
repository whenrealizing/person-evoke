from __future__ import annotations

import struct
from typing import Any, Dict, List, Optional


class PBWriter:
    def __init__(self) -> None:
        self.buf = bytearray()

    @staticmethod
    def _varint_bytes(v: int) -> bytes:
        out = bytearray()
        v &= 0xFFFFFFFFFFFFFFFF
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    def varint(self, field: int, value: int) -> None:
        self.buf += self._varint_bytes((field << 3) | 0)
        self.buf += self._varint_bytes(value)

    def sint32(self, field: int, value: int) -> None:
        v = int(value)
        zz = ((v << 1) ^ (v >> 31)) & 0xFFFFFFFF
        self.varint(field, zz)

    def bool(self, field: int, value: bool) -> None:
        self.varint(field, 1 if value else 0)

    def float32(self, field: int, value: float) -> None:
        self.buf += self._varint_bytes((field << 3) | 5)
        self.buf += struct.pack("<f", float(value))

    def bytes(self, field: int, value: bytes) -> None:
        self.buf += self._varint_bytes((field << 3) | 2)
        self.buf += self._varint_bytes(len(value))
        self.buf += value

    def string(self, field: int, value: str) -> None:
        self.bytes(field, value.encode("utf-8"))

    def message(self, field: int, sub: "PBWriter") -> None:
        self.bytes(field, bytes(sub.buf))

    @property
    def data(self) -> bytes:
        return bytes(self.buf)


def parse_pb(data: bytes) -> Dict[int, List[Any]]:
    out: Dict[int, List[Any]] = {}
    i = 0
    n = len(data)
    while i < n:
        key = 0
        shift = 0
        while True:
            b = data[i]
            i += 1
            key |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        field, wire = key >> 3, key & 7
        if wire == 0:
            v = 0
            shift = 0
            while True:
                b = data[i]
                i += 1
                v |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            out.setdefault(field, []).append(v)
        elif wire == 1:
            out.setdefault(field, []).append(bytes(data[i : i + 8]))
            i += 8
        elif wire == 2:
            ln = 0
            shift = 0
            while True:
                b = data[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            out.setdefault(field, []).append(bytes(data[i : i + ln]))
            i += ln
        elif wire == 5:
            out.setdefault(field, []).append(bytes(data[i : i + 4]))
            i += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire}")
    return out


def pb_first_int(msg: Dict[int, List[Any]], field: int) -> Optional[int]:
    vals = msg.get(field)
    if vals and isinstance(vals[0], int):
        return vals[0]
    return None


def pb_first_bytes(msg: Dict[int, List[Any]], field: int) -> Optional[bytes]:
    vals = msg.get(field)
    if vals and isinstance(vals[0], bytes):
        return vals[0]
    return None


def pb_all_bytes(msg: Dict[int, List[Any]], field: int) -> List[bytes]:
    return [v for v in msg.get(field, []) if isinstance(v, bytes)]


def build_wear_packet(
    pkt_type: int, pkt_id: int, field_num: Optional[int] = None, payload: Optional[PBWriter] = None
) -> bytes:
    w = PBWriter()
    w.varint(1, pkt_type)
    w.varint(2, pkt_id)
    if field_num is not None and payload is not None:
        w.message(field_num, payload)
    return w.data
