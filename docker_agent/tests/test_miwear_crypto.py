from __future__ import annotations

from evoke.miwear import (
    PBWriter,
    decode_clock_info_pb,
    decode_sedentary_pb,
    encode_clock_data_pb,
    encode_sedentary_pb,
    parse_pb,
    run_crypto_self_test,
    wmo_to_xiaomi_condition,
)


def test_crypto_self_test_passes() -> None:
    run_crypto_self_test()


def test_protobuf_roundtrip() -> None:
    w = PBWriter()
    w.varint(1, 42)
    w.string(2, "evoke-band")
    w.bytes(3, b"\x01\x02\x03")
    parsed = parse_pb(w.data)
    assert parsed[1][0] == 42
    assert parsed[2][0] == b"evoke-band"
    assert parsed[3][0] == b"\x01\x02\x03"


def test_clock_and_sedentary_codecs() -> None:
    raw_clock = encode_clock_data_pb(hour=8, minute=30, label="晨读", mode="workday", week_days=0, enabled=True)
    wrapper = PBWriter()
    wrapper.varint(1, 7)
    wrapper.message(2, raw_clock)
    decoded = decode_clock_info_pb(wrapper.data)
    assert decoded["id"] == 7
    assert decoded["hour"] == 8
    assert decoded["minute"] == 30
    assert decoded["label"] == "晨读"
    assert decoded["enabled"] is True

    sed_raw = encode_sedentary_pb(
        on=True,
        start_hour=9,
        start_minute=0,
        end_hour=18,
        end_minute=30,
        no_disturb_lunch=True,
        lunch_start_hour=12,
        lunch_start_minute=30,
        lunch_end_hour=14,
        lunch_end_minute=0,
    )
    sed_decoded = decode_sedentary_pb(sed_raw.data)
    assert sed_decoded["on"] is True
    assert sed_decoded["start_time"] == "09:00"
    assert sed_decoded["end_time"] == "18:30"
    assert sed_decoded["no_disturb_lunch"] is True


def test_wmo_weather_mapping() -> None:
    code_clear = wmo_to_xiaomi_condition(0)
    code_rain = wmo_to_xiaomi_condition(63)
    assert isinstance(code_clear, int)
    assert isinstance(code_rain, int)
    assert code_clear != code_rain
