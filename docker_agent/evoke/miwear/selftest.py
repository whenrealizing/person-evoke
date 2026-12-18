from __future__ import annotations

import json
import struct
import zlib

from evoke.miwear.codecs import (
    decode_band_event,
    decode_clock_info_pb,
    decode_reminder_info_pb,
    decode_sedentary_pb,
    encode_calendar_sync_pb,
    encode_clock_data_pb,
    encode_music_info_pb,
    encode_notification_pb,
    encode_reminder_details_pb,
    encode_sedentary_pb,
    encode_weather_current_pb,
    encode_weather_forecast_pb,
)
from evoke.miwear.constants import CHANNEL_PB, KIND_DATA, OPCODE_PLAIN
from evoke.miwear.crypto import aes_ccm_encrypt, aes_ctr, derive_session_keys, drain_frames, encode_frame
from evoke.miwear.health_parser import decode_activity_file_id, parse_manual_samples_bin
from evoke.miwear.protobuf import PBWriter, build_wear_packet, parse_pb, pb_all_bytes, pb_first_bytes, pb_first_int


def run_crypto_self_test() -> None:
    body = bytes([CHANNEL_PB, OPCODE_PLAIN]) + b"\x08\x01\x10\x1a"
    frame = encode_frame(KIND_DATA, 5, body)
    buf = bytearray(b"\x00\xA5\x99" + frame + b"\xA5\xA5\x03\x01\x05\x00")
    parsed = drain_frames(buf)
    assert len(parsed) == 1 and parsed[0]["seq"] == 5 and parsed[0]["payload"] == body
    assert len(buf) == 6

    keys = derive_session_keys(bytes(range(16)), bytes(16), bytes(range(16, 32)))
    assert len(keys["dec_key"]) == 16 and len(keys["enc_key"]) == 16
    assert len(keys["dec_nonce"]) == 4 and len(keys["enc_nonce"]) == 4

    ct = aes_ccm_encrypt(keys["enc_key"], keys["enc_nonce"] + b"\x00" * 8, b"hello-band")
    assert len(ct) == len(b"hello-band") + 4

    msg = b"test-wear-packet-ctr"
    enc = aes_ctr(keys["enc_key"], msg)
    assert aes_ctr(keys["enc_key"], enc) == msg

    info_w = PBWriter()
    info_w.varint(1, 7)
    info_w.message(2, encode_clock_data_pb(7, 30, "起床", "workday", 0, True))
    decoded_alarm = decode_clock_info_pb(info_w.data)
    assert decoded_alarm == {
        "id": 7,
        "hour": 7,
        "minute": 30,
        "time": "07:30",
        "mode": "workday",
        "week_days": 0,
        "enabled": True,
        "label": "起床",
    }

    sed_w = encode_sedentary_pb(True, 9, 15, 18, 45, True, 12, 0, 13, 30, 1)
    decoded_sed = decode_sedentary_pb(sed_w.data)
    assert decoded_sed == {
        "on": True,
        "start_time": "09:15",
        "end_time": "18:45",
        "no_disturb_lunch": True,
        "lunch_start": "12:00",
        "lunch_end": "13:30",
        "stretch_guide": 1,
    }

    rem_w = PBWriter()
    rem_w.varint(1, 12)
    rem_w.message(2, encode_reminder_details_pb("2026-12-17", "15:30", "复习英语", "once"))
    decoded_rem = decode_reminder_info_pb(rem_w.data)
    assert decoded_rem == {
        "id": 12,
        "date": "2026-12-17",
        "time": "15:30",
        "datetime": "2026-12-17 15:30",
        "mode": "once",
        "repeat_flags": 64,
        "title": "复习英语",
    }

    uid, notif_w = encode_notification_pb("学习提醒", "喝水站立一下", uid=12345, now_str="20261217T143000")
    assert uid == 12345
    cmd_pkt = parse_pb(build_wear_packet(7, 0, 9, notif_w))
    n1 = parse_pb(pb_first_bytes(cmd_pkt, 9) or b"")
    n2 = parse_pb(pb_first_bytes(n1, 3) or b"")
    n3 = parse_pb(pb_first_bytes(n2, 1) or b"")
    assert (pb_first_bytes(n3, 3) or b"").decode() == "学习提醒"
    assert (pb_first_bytes(n3, 5) or b"").decode() == "喝水站立一下"
    assert pb_first_int(n3, 7) == 12345

    cal_w = encode_calendar_sync_pb(
        [{"title": "算法复习", "description": "DP专题", "location": "书房", "start": 1797489000, "end": 1797492600, "all_day": False, "notify_minutes_before": 10}]
    )
    cal_pb = parse_pb(cal_w.data)
    cal_list_pb = parse_pb(pb_first_bytes(cal_pb, 2) or b"")
    ev_pb = parse_pb(pb_all_bytes(cal_list_pb, 1)[0])
    assert (pb_first_bytes(ev_pb, 1) or b"").decode() == "算法复习"
    assert pb_first_int(ev_pb, 7) == 10

    mus_w = encode_music_info_pb(1, "高数刷题 · 22:00", "已专注 23 分", volume=80)
    mus_pb = parse_pb(mus_w.data)
    minfo_pb = parse_pb(pb_first_bytes(mus_pb, 1) or b"")
    assert pb_first_int(minfo_pb, 1) == 1
    assert (pb_first_bytes(minfo_pb, 4) or b"").decode() == "高数刷题 · 22:00"

    mk_w = PBWriter()
    mk_w.varint(1, 0)
    mk_w.varint(2, 50)
    m_wrap = PBWriter()
    m_wrap.message(2, mk_w)
    mk_pkt = parse_pb(build_wear_packet(18, 2, 20, m_wrap))
    assert decode_band_event(18, 2, mk_pkt) == {"type": "media_key", "key": "play", "raw_key": 0, "volume": 50}

    nid_w = PBWriter()
    nid_w.varint(1, 999)
    nid_w.string(2, "com.xiaomi.evoke")
    n_wrap = PBWriter()
    n_wrap.message(2, nid_w)
    open_pkt = parse_pb(build_wear_packet(7, 8, 9, n_wrap))
    assert decode_band_event(7, 8, open_pkt) == {"type": "notif_open_on_phone", "id": 999, "package": "com.xiaomi.evoke"}

    zz_w = PBWriter()
    zz_w.sint32(1, -5)
    zz_w.sint32(2, 20)
    zz_pb = parse_pb(zz_w.data)
    assert pb_first_int(zz_pb, 1) == 9
    assert pb_first_int(zz_pb, 2) == 40
    assert pb_first_int(minfo_pb, 7) == 1800

    wc_w = encode_weather_current_pb("Beijing", -3, 1, humidity=40, wind_level=3, pressure_hpa=1020.0)
    wc_pb = parse_pb(pb_first_bytes(parse_pb(wc_w.data), 1) or b"")
    assert pb_first_int(wc_pb, 2) == 1
    wt_pb = parse_pb(pb_first_bytes(wc_pb, 3) or b"")
    assert (pb_first_bytes(wt_pb, 1) or b"").decode() == "℃"
    assert pb_first_int(wt_pb, 2) == 5

    wf_w = encode_weather_forecast_pb(
        "Beijing",
        [{"condition_code": 0, "max_temp": 5, "min_temp": -4, "sunrise": "2026-12-17T07:25:00+08:00", "sunset": "2026-12-17T16:52:00+08:00"}],
    )
    wf_pb = parse_pb(pb_first_bytes(parse_pb(wf_w.data), 2) or b"")
    assert len(pb_all_bytes(parse_pb(pb_first_bytes(wf_pb, 2) or b""), 1)) == 1

    r_app = PBWriter()
    r_app.string(1, "com.personevoke.band")
    r_app.bytes(2, b"\x01\x02\x03\x04")
    r_msg = PBWriter()
    r_msg.message(1, r_app)
    r_msg.bytes(2, b'{"action":"checkin"}')
    r_wrap = PBWriter()
    r_wrap.message(9, r_msg)
    r_pkt = parse_pb(build_wear_packet(20, 9, 22, r_wrap))
    decoded_rpk = decode_band_event(20, 9, r_pkt)
    assert decoded_rpk == {
        "type": "rpk_message",
        "pid": 9,
        "app_id": "com.personevoke.band",
        "text": '{"action":"checkin"}',
        "data": {"action": "checkin"},
    }

    r_msg2 = PBWriter()
    r_msg2.message(1, r_app)
    r_msg2.bytes(2, json.dumps('{"action":"sync"}').encode("utf-8"))
    r_wrap2 = PBWriter()
    r_wrap2.message(9, r_msg2)
    r_pkt2 = parse_pb(build_wear_packet(20, 8, 22, r_wrap2))
    decoded_rpk2 = decode_band_event(20, 8, r_pkt2)
    assert decoded_rpk2 is not None and decoded_rpk2["data"] == {"action": "sync"}

    req_wrap = PBWriter()
    req_wrap.message(5, r_app)
    req_pkt = parse_pb(build_wear_packet(20, 6, 22, req_wrap))
    assert decode_band_event(20, 6, req_pkt) == {
        "type": "rpk_status_request",
        "pid": 6,
        "app_id": "com.personevoke.band",
        "sha_hex": "01020304",
    }

    hs_launch = PBWriter()
    hs_launch.message(1, r_app)
    hs_launch.string(2, "com.personevoke.band")
    hs_wrap = PBWriter()
    hs_wrap.message(6, hs_launch)
    hs_pkt = parse_pb(build_wear_packet(20, 4, 22, hs_wrap))
    assert decode_band_event(20, 4, hs_pkt) == {
        "type": "rpk_handshake",
        "pid": 4,
        "app_id": "com.personevoke.band",
        "sha_hex": "01020304",
    }

    raw_fid = struct.pack("<IbBB", 1797500000, 32, 2, (0 << 7) | (0x06 << 2) | 0)
    fid = decode_activity_file_id(raw_fid)
    assert fid["ftype"] == 0 and fid["subtype"] == 0x06 and fid["version"] == 2 and fid["tz_quarters"] == 32
    man_body = raw_fid + b"\x00" + struct.pack("<IBB", 1797500010, 0x12, 98) + struct.pack("<IBB", 1797500020, 0x13, 35)
    man_crc = struct.pack("<I", zlib.crc32(man_body) & 0xFFFFFFFF)
    man_parsed = parse_manual_samples_bin(fid, man_body + man_crc)
    assert man_parsed == [
        {"ts": 1797500010, "metric": "spo2", "value": 98},
        {"ts": 1797500020, "metric": "stress", "value": 35},
    ]


if __name__ == "__main__":
    run_crypto_self_test()
    print("miwear_v2 self-test OK")
