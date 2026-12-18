from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import hmac as hmac_mod
import inspect
import os
import secrets
import struct
import time
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

from evoke.bridge_client import BridgeClient
from evoke.config import get_settings
from evoke.miwear.codecs import (
    _iso_ts_with_colon,
    _summarize_pkt,
    _weather_location_key,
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
    parse_rpk_metadata,
)
from evoke.miwear.constants import (
    CHANNEL_ACTIVITY,
    CHANNEL_DATA,
    CHANNEL_PB,
    CHAR_V2_RX,
    CHAR_V2_TX,
    CLOCK_ERROR_NAMES,
    KIND_ACK,
    KIND_DATA,
    KIND_NACK,
    KIND_SESSION_CONFIG,
    OPCODE_ENCRYPTED,
    OPCODE_PLAIN,
    START_SESSION_PAYLOAD,
    STOP_SESSION_PAYLOAD,
    TYPE_RPK,
)
from evoke.miwear.crypto import aes_ccm_encrypt, aes_ctr, derive_session_keys, drain_frames, encode_frame
from evoke.miwear.health_parser import (
    decode_activity_file_id,
    parse_daily_details_bin,
    parse_manual_samples_bin,
    parse_sleep_details_bin,
    parse_sleep_stages_bin,
)
from evoke.miwear.protobuf import (
    PBWriter,
    build_wear_packet,
    parse_pb,
    pb_all_bytes,
    pb_first_bytes,
    pb_first_int,
)


class MiBandV2Session:
    def __init__(
        self,
        address: str,
        auth_key_hex: str,
        device_name: str = "PersonEvoke",
        companion_type: Optional[int] = None,
        event_callback: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> None:
        clean_hex = auth_key_hex.strip().lower().removeprefix("0x")
        if len(clean_hex) != 32:
            raise ValueError("BAND_AUTH_KEY must be a 32-char hex string")
        self.address = address
        self.auth_key = bytes.fromhex(clean_hex)
        self.device_name = device_name
        self.companion_type = (
            get_settings().band_companion_type if companion_type is None else int(companion_type)
        )
        self._event_cb = event_callback
        self.bridge = BridgeClient()
        self._rx_buf = bytearray()
        self._frame_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        self._tx_seq = 0
        self._chunk_size = 20
        self._keys: Optional[Dict[str, bytes]] = None
        self._send_lock = asyncio.Lock()
        self._waiters: Dict[Tuple[int, int], List[asyncio.Future[Dict[int, List[Any]]]]] = {}
        self._ack_waiters: Dict[int, asyncio.Future[bool]] = {}
        self._stats_queue: Optional[asyncio.Queue[Dict[int, List[Any]]]] = None
        self._notif_queue: Optional[asyncio.Queue[Tuple[int, int]]] = None
        self._activity_chunk_queue: Optional[asyncio.Queue[bytes]] = None
        self._rx_task: Optional[asyncio.Task[None]] = None
        self._cached_device_info: Optional[Dict[str, Any]] = None
        self._rpk_sha_cache: Dict[str, bytes] = {}
        self._rpk_list_loaded: bool = False

    @property
    def is_open(self) -> bool:
        return (
            self._keys is not None
            and self.bridge.is_connected
            and (self._rx_task is None or not self._rx_task.done())
        )

    async def __aenter__(self) -> "MiBandV2Session":
        await self.open()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    def _on_notify(self, msg: Dict[str, Any]) -> None:
        if msg.get("char_uuid", "").lower() != CHAR_V2_RX:
            return
        self._rx_buf += bytes.fromhex(msg["data_hex"])
        for frame in drain_frames(self._rx_buf):
            self._frame_queue.put_nowait(frame)

    def _next_seq(self) -> int:
        s = self._tx_seq
        self._tx_seq = (self._tx_seq + 1) & 0xFF
        return s

    async def _write_frame_unlocked(self, frame: bytes) -> None:
        for offset in range(0, len(frame), self._chunk_size):
            chunk = frame[offset : offset + self._chunk_size]
            await self.bridge.write_char(CHAR_V2_TX, chunk, response=False)
            if offset + self._chunk_size < len(frame):
                await asyncio.sleep(0.005)

    async def _write_frame(self, frame: bytes) -> None:
        async with self._send_lock:
            await self._write_frame_unlocked(frame)

    async def _send_pb(self, pb_payload: bytes, opcode: int = OPCODE_ENCRYPTED) -> None:
        async with self._send_lock:
            if opcode == OPCODE_ENCRYPTED:
                assert self._keys is not None
                body = bytes([CHANNEL_PB, OPCODE_ENCRYPTED]) + aes_ctr(self._keys["enc_key"], pb_payload)
            else:
                body = bytes([CHANNEL_PB, OPCODE_PLAIN]) + pb_payload
            await self._write_frame_unlocked(encode_frame(KIND_DATA, self._next_seq(), body))

    async def _send_ack(self, seq: int) -> None:
        await self._write_frame(encode_frame(KIND_ACK, seq, b""))

    async def _recv_frame(self, timeout: float = 8.0) -> Dict[str, Any]:
        return await asyncio.wait_for(self._frame_queue.get(), timeout=timeout)

    def _fail_all_waiters(self, exc: Exception) -> None:
        for q in self._waiters.values():
            for fut in q:
                if not fut.done():
                    fut.set_exception(exc)
        self._waiters.clear()
        for fut in self._ack_waiters.values():
            if not fut.done():
                fut.set_exception(exc)
        self._ack_waiters.clear()

    async def _rx_loop(self) -> None:
        try:
            while True:
                try:
                    ptype, pid, pkt = await self._recv_wear_packet(timeout=60.0)
                except TimeoutError:
                    continue
                if self._notif_queue is not None and ptype == 7 and pid in (0, 16):
                    self._notif_queue.put_nowait((ptype, pid))
                if self._stats_queue is not None and ptype == 8 and pid == 47:
                    self._stats_queue.put_nowait(pkt)
                key = (ptype, pid)
                waiters = self._waiters.get(key)
                if waiters:
                    while waiters:
                        fut = waiters.pop(0)
                        if not fut.done():
                            err = pb_first_int(pkt, 100)
                            if err is not None and err != 0:
                                fut.set_exception(
                                    RuntimeError(f"Band returned error_code={err} for ({ptype}, {pid})")
                                )
                            else:
                                fut.set_result(pkt)
                            break
                    if not waiters:
                        self._waiters.pop(key, None)
                    continue
                evt = decode_band_event(ptype, pid, pkt)
                is_stats = ptype == 8 and pid == 47
                if not is_stats:
                    print(
                        f"[miwear_v2] RX unsolicited ptype={ptype} pid={pid} evt={evt} raw={_summarize_pkt(pkt)}",
                        flush=True,
                    )
                if ptype == 20 and pid in (4, 5, 6) and isinstance(evt, dict):
                    hs_app = str(evt.get("app_id") or "")
                    hs_sha_hex = str(evt.get("sha_hex") or "")
                    hs_sha = bytes.fromhex(hs_sha_hex) if hs_sha_hex else self._rpk_sha_cache.get(hs_app)
                    if hs_app:
                        asyncio.create_task(self.sync_rpk_phone_status(hs_app, status=1, sha_bytes=hs_sha))
                if evt is None and not is_stats:
                    evt = {"type": "raw_packet", "ptype": ptype, "pid": pid, "raw": _summarize_pkt(pkt)}
                if evt is not None and self._event_cb is not None:
                    try:
                        res = self._event_cb(evt)
                        if inspect.isawaitable(res):
                            asyncio.create_task(res)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[miwear_v2] _rx_loop exception: {type(exc).__name__}: {exc}", flush=True)
            self._fail_all_waiters(exc)

    async def _send_data_chunk(self, chunk: bytes, timeout: float = 6.0) -> bool:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        async with self._send_lock:
            seq = self._next_seq()
            self._ack_waiters[seq] = fut
            body = bytes([CHANNEL_DATA, OPCODE_PLAIN]) + chunk
            await self._write_frame_unlocked(encode_frame(KIND_DATA, seq, body))
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self._ack_waiters.pop(seq, None)
            raise TimeoutError(f"Timed out waiting for Data chunk ACK seq={seq}") from exc

    async def _recv_wear_packet(self, timeout: float = 8.0) -> Tuple[int, int, Dict[int, List[Any]]]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                raise TimeoutError("Timed out waiting for WearPacket")
            try:
                frame = await self._recv_frame(timeout=rem)
            except asyncio.TimeoutError as exc:
                raise TimeoutError("Timed out waiting for WearPacket") from exc
            if frame["kind"] == KIND_ACK:
                fut = self._ack_waiters.pop(frame["seq"], None)
                if fut is not None and not fut.done():
                    fut.set_result(True)
                continue
            if frame["kind"] == KIND_SESSION_CONFIG:
                continue
            if frame["kind"] == KIND_NACK:
                fut = self._ack_waiters.pop(frame["seq"], None)
                if fut is not None and not fut.done():
                    fut.set_result(False)
                    continue
                raise RuntimeError(f"Band sent NACK for seq={frame['seq']}")
            if frame["kind"] != KIND_DATA:
                continue
            await self._send_ack(frame["seq"])
            body = frame["payload"]
            if len(body) < 2:
                continue
            channel, opcode, raw = body[0] & 0x0F, body[1], body[2:]
            if channel == CHANNEL_ACTIVITY:
                if opcode == OPCODE_ENCRYPTED:
                    if self._keys is None:
                        continue
                    raw = aes_ctr(self._keys["dec_key"], raw)
                elif opcode != OPCODE_PLAIN:
                    continue
                if self._activity_chunk_queue is not None:
                    self._activity_chunk_queue.put_nowait(raw)
                continue
            if channel != CHANNEL_PB:
                continue
            if opcode == OPCODE_ENCRYPTED:
                if self._keys is None:
                    continue
                raw = aes_ctr(self._keys["dec_key"], raw)
            elif opcode != OPCODE_PLAIN:
                continue
            try:
                pkt = parse_pb(raw)
            except ValueError:
                continue
            ptype = pb_first_int(pkt, 1) or 0
            pid = pb_first_int(pkt, 2) or 0
            return ptype, pid, pkt

    async def open(self) -> None:
        await self.bridge.connect_bridge()
        self.bridge.set_notify_callback(self._on_notify)
        conn_info = await self.bridge.connect_device(self.address, timeout=15.0)
        mtu = int(conn_info.get("mtu_size", 23) or 23)
        self._chunk_size = max(20, min(mtu - 3, 240))
        await self.bridge.subscribe(CHAR_V2_RX)

        async def _start_session_once(wait_sec: float) -> bool:
            await self._write_frame(encode_frame(KIND_SESSION_CONFIG, 0, START_SESSION_PAYLOAD))
            deadline = asyncio.get_running_loop().time() + wait_sec
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    return False
                try:
                    frame = await self._recv_frame(timeout=rem)
                except asyncio.TimeoutError:
                    return False
                if frame["kind"] == KIND_SESSION_CONFIG:
                    return True

        if not await _start_session_once(3.0):
            print("[miwear_v2] START_SESSION timeout; sending STOP_SESSION reset and retrying...", flush=True)
            await self._write_frame(encode_frame(KIND_SESSION_CONFIG, 0, STOP_SESSION_PAYLOAD))
            await asyncio.sleep(0.3)
            self._rx_buf.clear()
            while not self._frame_queue.empty():
                try:
                    self._frame_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            if not await _start_session_once(5.0):
                raise TimeoutError("Timed out waiting for START_SESSION_RESPONSE")

        self._tx_seq = 0
        phone_nonce = secrets.token_bytes(16)
        verify = PBWriter()
        verify.bytes(1, phone_nonce)
        account = PBWriter()
        account.message(30, verify)
        step1_pb = build_wear_packet(1, 26, 3, account)
        await self._write_frame(
            encode_frame(KIND_DATA, self._next_seq(), bytes([CHANNEL_PB, OPCODE_PLAIN]) + step1_pb)
        )

        while True:
            ptype, pid, pkt = await self._recv_wear_packet(timeout=8.0)
            if ptype == 1 and pid == 26:
                break
        acc_bytes = pb_first_bytes(pkt, 3)
        if not acc_bytes:
            raise RuntimeError(f"Unexpected Auth Step 2 packet: {pkt}")
        acc = parse_pb(acc_bytes)
        dev_verify_bytes = pb_first_bytes(acc, 31)
        if not dev_verify_bytes:
            raise RuntimeError(f"Missing deviceVerify in Auth Step 2: {acc}")
        dev_verify = parse_pb(dev_verify_bytes)
        watch_nonce = pb_first_bytes(dev_verify, 1) or b""
        watch_hmac = pb_first_bytes(dev_verify, 2) or b""

        keys = derive_session_keys(self.auth_key, phone_nonce, watch_nonce)
        expected_hmac = hmac_mod.new(keys["dec_key"], watch_nonce + phone_nonce, hashlib.sha256).digest()
        if not hmac_mod.compare_digest(expected_hmac, watch_hmac):
            raise RuntimeError("Auth key verification failed (watch HMAC mismatch)")

        print(
            f"[miwear_v2] Auth Step 3 companion_type={self.companion_type} device_name={self.device_name}",
            flush=True,
        )
        companion = PBWriter()
        companion.varint(1, self.companion_type)  # 0=Android, 1=iOS, 2=Vela
        companion.string(3, self.device_name)
        companion.varint(4, 0xFFFFFFFF)
        ccm_nonce = keys["enc_nonce"] + (b"\x00" * 8)
        enc_companion = aes_ccm_encrypt(keys["enc_key"], ccm_nonce, companion.data)
        app_hmac = hmac_mod.new(keys["enc_key"], phone_nonce + watch_nonce, hashlib.sha256).digest()

        confirm = PBWriter()
        confirm.bytes(1, app_hmac)
        confirm.bytes(2, enc_companion)
        account3 = PBWriter()
        account3.message(32, confirm)
        step3_pb = build_wear_packet(1, 27, 3, account3)
        await self._write_frame(
            encode_frame(KIND_DATA, self._next_seq(), bytes([CHANNEL_PB, OPCODE_PLAIN]) + step3_pb)
        )

        while True:
            ptype, pid, pkt = await self._recv_wear_packet(timeout=8.0)
            if ptype == 1 and pid == 27:
                err = pb_first_int(pkt, 100)
                if err is not None and err != 0:
                    raise RuntimeError(
                        f"Auth Step 4 failed with error_code={err} (companion_type={self.companion_type})"
                    )
                break
        self._keys = keys
        print(
            f"[miwear_v2] Session authenticated OK (companion_type={self.companion_type})",
            flush=True,
        )
        self._rx_task = asyncio.create_task(self._rx_loop())
        try:
            await self.set_time()
        except Exception as exc:
            print(f"[miwear_v2] set_time skipped/failed: {exc}", flush=True)

    async def close(self) -> None:
        if self._rx_task is not None:
            self._rx_task.cancel()
            try:
                await self._rx_task
            except BaseException:
                pass
            self._rx_task = None
        self._fail_all_waiters(ConnectionError("Session closed"))
        if self._keys is not None and self.bridge.is_connected:
            try:
                await self._write_frame(encode_frame(KIND_SESSION_CONFIG, 0, STOP_SESSION_PAYLOAD))
                await asyncio.sleep(0.08)
            except Exception:
                pass
        self._keys = None
        try:
            await self.bridge.disconnect_device()
        except Exception:
            pass
        await self.bridge.close()

    async def send_encrypted_command(
        self,
        pb_payload: bytes,
        expect_type: Optional[int] = None,
        expect_id: Optional[int] = None,
        timeout: float = 8.0,
    ) -> Optional[Dict[int, List[Any]]]:
        assert self._keys is not None
        if expect_type is None or expect_id is None:
            await self._send_pb(pb_payload, OPCODE_ENCRYPTED)
            return None
        if self._rx_task is not None and not self._rx_task.done():
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Dict[int, List[Any]]] = loop.create_future()
            key = (expect_type, expect_id)
            self._waiters.setdefault(key, []).append(fut)
            try:
                await self._send_pb(pb_payload, OPCODE_ENCRYPTED)
                return await asyncio.wait_for(fut, timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise TimeoutError(f"Timed out waiting for WearPacket({expect_type}, {expect_id})") from exc
            finally:
                waiters = self._waiters.get(key)
                if waiters and fut in waiters:
                    waiters.remove(fut)
                    if not waiters:
                        self._waiters.pop(key, None)

        await self._send_pb(pb_payload, OPCODE_ENCRYPTED)
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                raise TimeoutError(f"Timed out waiting for WearPacket({expect_type}, {expect_id})")
            ptype, pid, pkt = await self._recv_wear_packet(timeout=rem)
            if ptype == expect_type and pid == expect_id:
                err = pb_first_int(pkt, 100)
                if err is not None and err != 0:
                    raise RuntimeError(f"Band returned error_code={err} for ({ptype}, {pid})")
                return pkt

    async def set_time(
        self,
        dt: Optional[datetime.datetime] = None,
        tz_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_dt = dt or datetime.datetime.now().astimezone()
        offset_sec = int((now_dt.utcoffset() or datetime.timedelta(0)).total_seconds())
        dst_sec = int((now_dt.dst() or datetime.timedelta(0)).total_seconds())
        zone_quarters = (offset_sec - dst_sec) // 900
        dst_quarters = dst_sec // 900
        resolved_tz = tz_name or getattr(now_dt.tzinfo, "key", None) or os.environ.get("TZ", "Asia/Shanghai")

        d_w = PBWriter()
        d_w.varint(1, now_dt.year)
        d_w.varint(2, now_dt.month)
        d_w.varint(3, now_dt.day)

        t_w = PBWriter()
        t_w.varint(1, now_dt.hour)
        t_w.varint(2, now_dt.minute)
        t_w.varint(3, now_dt.second)
        t_w.varint(4, now_dt.microsecond // 1000)

        tz_w = PBWriter()
        tz_w.sint32(1, zone_quarters)
        tz_w.sint32(2, dst_quarters)
        tz_w.string(3, str(resolved_tz))

        clk_w = PBWriter()
        clk_w.message(1, d_w)
        clk_w.message(2, t_w)
        clk_w.message(3, tz_w)
        clk_w.bool(4, False)

        sys_w = PBWriter()
        sys_w.message(4, clk_w)
        try:
            await self.send_encrypted_command(build_wear_packet(2, 3, 4, sys_w), expect_type=2, expect_id=3, timeout=2.0)
        except TimeoutError:
            pass
        return {"ok": True, "time": now_dt.strftime("%Y-%m-%d %H:%M:%S"), "tz": str(resolved_tz)}

    async def get_battery(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(2, 1), expect_type=2, expect_id=1)
        assert pkt is not None
        sys_pb = parse_pb(pb_first_bytes(pkt, 4) or b"")
        dev_status = parse_pb(pb_first_bytes(sys_pb, 2) or b"")
        bat = parse_pb(pb_first_bytes(dev_status, 1) or b"")
        level = pb_first_int(bat, 1)
        state = pb_first_int(bat, 2)
        return {
            "level_percent": level,
            "charging": (state == 1) if state is not None else None,
            "raw_state": state,
        }

    async def get_device_info(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(2, 2), expect_type=2, expect_id=2)
        assert pkt is not None
        sys_pb = parse_pb(pb_first_bytes(pkt, 4) or b"")
        info = parse_pb(pb_first_bytes(sys_pb, 3) or b"")
        return {
            "serial": (pb_first_bytes(info, 1) or b"").decode("utf-8", "replace"),
            "firmware": (pb_first_bytes(info, 2) or b"").decode("utf-8", "replace"),
            "model": (pb_first_bytes(info, 4) or b"").decode("utf-8", "replace"),
        }

    async def find_band(self, start: bool) -> Dict[str, Any]:
        sys_w = PBWriter()
        sys_w.varint(5, 0 if start else 1)
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(2, 18, 4, sys_w), expect_type=2, expect_id=18, timeout=2.5
            )
        except TimeoutError:
            pkt = None
        return {"ok": True, "action": "start" if start else "stop", "ack_received": pkt is not None}

    async def vibrate_pulse(self, duration_sec: float = 2.0) -> Dict[str, Any]:
        duration_sec = max(0.3, min(duration_sec, 10.0))
        await self.find_band(True)
        try:
            await asyncio.sleep(duration_sec)
        finally:
            await self.find_band(False)
        return {"ok": True, "vibrated_seconds": duration_sec}

    async def vibrate_motor(
        self, duration_ms: int = 350, repeats: int = 1, strength: int = 100
    ) -> Dict[str, Any]:
        duration_ms = max(50, min(int(duration_ms), 2000))
        repeats = max(1, min(int(repeats), 10))
        strength = max(1, min(int(strength), 100))
        vt = PBWriter()
        for idx in range(repeats):
            on_w = PBWriter()
            on_w.varint(1, 1)
            on_w.varint(2, duration_ms)
            on_w.varint(3, strength)
            vt.message(1, on_w)
            if idx + 1 < repeats:
                off_w = PBWriter()
                off_w.varint(1, 0)
                off_w.varint(2, 200)
                off_w.varint(3, 0)
                vt.message(1, off_w)
        sys_w = PBWriter()
        sys_w.message(41, vt)
        ack = False
        err_msg: Optional[str] = None
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(2, 59, 4, sys_w), expect_type=2, expect_id=59, timeout=2.0
            )
            ack = pkt is not None
        except (TimeoutError, RuntimeError) as exc:
            err_msg = str(exc)
        return {
            "ok": err_msg is None or "Timed out" in err_msg,
            "ack_received": ack,
            "duration_ms": duration_ms,
            "repeats": repeats,
            "error": err_msg,
        }

    async def get_misc_notification_settings(self) -> Dict[str, Any]:
        mg = PBWriter()
        mg.varint(1, 1)
        sys_w = PBWriter()
        sys_w.message(34, mg)
        pkt = await self.send_encrypted_command(
            build_wear_packet(2, 14, 4, sys_w), expect_type=2, expect_id=14, timeout=3.0
        )
        assert pkt is not None
        sys_pb = parse_pb(pb_first_bytes(pkt, 4) or b"")
        ms_pb = parse_pb(pb_first_bytes(sys_pb, 35) or b"")
        mns_pb = parse_pb(pb_first_bytes(ms_pb, 1) or b"")
        wake = pb_first_int(mns_pb, 1)
        locked = pb_first_int(mns_pb, 2)
        worn = pb_first_int(mns_pb, 3)
        return {
            "wake_screen": wake == 1,
            "only_when_phone_locked": locked == 1,
            "only_when_worn": worn == 1,
            "raw": {"wake_screen": wake, "only_when_phone_locked": locked, "only_when_worn": worn},
        }

    async def probe_readable_settings(self) -> Dict[str, Any]:
        """100% read-only probe of WearPacket(2, 1) and WearPacket(2, 14) fields."""
        def _decode_layer(raw_bytes: Optional[bytes]) -> Any:
            if not raw_bytes:
                return None
            try:
                return _summarize_pkt(parse_pb(raw_bytes))
            except Exception:
                return raw_bytes[:64].hex()

        dev_status_out: Dict[str, Any] = {}
        try:
            pkt = await self.send_encrypted_command(build_wear_packet(2, 1), expect_type=2, expect_id=1, timeout=2.0)
            if pkt:
                sys_raw = pb_first_bytes(pkt, 4)
                sys_pb = parse_pb(sys_raw or b"") if sys_raw else {}
                dev_raw = pb_first_bytes(sys_pb, 2)
                dev_status_out = {
                    "raw": _summarize_pkt(pkt),
                    "sys": _decode_layer(sys_raw),
                    "dev_status": _decode_layer(dev_raw),
                }
        except Exception as exc:
            dev_status_out = {"error": str(exc)}

        field_flags: Dict[str, Any] = {}
        for f in range(1, 21):
            mg = PBWriter()
            mg.varint(f, 1)
            sys_w = PBWriter()
            sys_w.message(34, mg)
            try:
                pkt = await self.send_encrypted_command(
                    build_wear_packet(2, 14, 4, sys_w), expect_type=2, expect_id=14, timeout=0.6
                )
                if pkt:
                    sys_raw = pb_first_bytes(pkt, 4)
                    sys_pb = parse_pb(sys_raw or b"") if sys_raw else {}
                    ms_raw = pb_first_bytes(sys_pb, 35)
                    ms_summary: Any = _decode_layer(ms_raw)
                    if ms_raw:
                        try:
                            ms_pb = parse_pb(ms_raw)
                            nested: Dict[str, Any] = {}
                            for mk in sorted(ms_pb.keys()):
                                first_b = pb_first_bytes(ms_pb, mk)
                                nested[str(mk)] = _decode_layer(first_b) if first_b is not None else ms_pb[mk]
                            ms_summary = nested
                        except Exception:
                            pass
                    field_flags[str(f)] = {"sys": _decode_layer(sys_raw), "ms": ms_summary}
            except Exception as exc:
                field_flags[str(f)] = {"err": str(exc)}

        baseline_sys = field_flags.get("1", {}).get("sys")
        enum_vals: Dict[str, Any] = {}
        for v in range(2, 16):
            mg = PBWriter()
            mg.varint(1, v)
            sys_w = PBWriter()
            sys_w.message(34, mg)
            try:
                pkt = await self.send_encrypted_command(
                    build_wear_packet(2, 14, 4, sys_w), expect_type=2, expect_id=14, timeout=0.6
                )
                if pkt:
                    sys_raw = pb_first_bytes(pkt, 4)
                    sys_summary = _decode_layer(sys_raw)
                    if sys_summary != baseline_sys:
                        sys_pb = parse_pb(sys_raw or b"") if sys_raw else {}
                        ms_raw = pb_first_bytes(sys_pb, 35)
                        enum_vals[str(v)] = {"sys": sys_summary, "ms": _decode_layer(ms_raw)}
            except Exception as exc:
                enum_vals[str(v)] = {"err": str(exc)}

        return {
            "ok": True,
            "device_status": dev_status_out,
            "field_flags": field_flags,
            "enum_vals": enum_vals,
        }

    async def set_misc_notification_settings(
        self,
        wake_screen: bool = True,
        only_when_worn: bool = False,
        only_when_phone_locked: bool = False,
    ) -> Dict[str, Any]:
        mns = PBWriter()
        mns.varint(1, 1 if wake_screen else 2)
        mns.varint(2, 1 if only_when_phone_locked else 2)
        mns.varint(3, 1 if only_when_worn else 2)
        ms = PBWriter()
        ms.message(1, mns)
        sys_w = PBWriter()
        sys_w.message(35, ms)
        pkt = await self.send_encrypted_command(
            build_wear_packet(2, 15, 4, sys_w), expect_type=2, expect_id=15, timeout=3.0
        )
        return {
            "ok": True,
            "wake_screen": wake_screen,
            "only_when_worn": only_when_worn,
            "only_when_phone_locked": only_when_phone_locked,
            "ack_received": pkt is not None,
        }

    async def send_notification(
        self, title: str, message: str, app_name: str = "Person Evoke", package: str = "com.xiaomi.evoke"
    ) -> Dict[str, Any]:
        uid, notif = encode_notification_pb(title=title, message=message, app_name=app_name, package=package)
        assert self._keys is not None
        ack_received = False
        rx_events: List[str] = []
        if self._rx_task is not None and not self._rx_task.done():
            nq: asyncio.Queue[Tuple[int, int]] = asyncio.Queue()
            self._notif_queue = nq
            try:
                await self._send_pb(build_wear_packet(7, 0, 9, notif), OPCODE_ENCRYPTED)
                deadline = asyncio.get_running_loop().time() + 0.35
                while True:
                    rem = deadline - asyncio.get_running_loop().time()
                    if rem <= 0:
                        break
                    try:
                        ptype, pid = await asyncio.wait_for(nq.get(), timeout=rem)
                        rx_events.append(f"({ptype},{pid})")
                        if ptype == 7 and pid == 0:
                            ack_received = True
                            break
                        if ptype == 7 and pid == 16:
                            break
                    except asyncio.TimeoutError:
                        break
            finally:
                self._notif_queue = None
        else:
            await self._send_pb(build_wear_packet(7, 0, 9, notif), OPCODE_ENCRYPTED)
            deadline = asyncio.get_running_loop().time() + 0.35
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    break
                try:
                    ptype, pid, _pkt = await self._recv_wear_packet(timeout=rem)
                    rx_events.append(f"({ptype},{pid})")
                    if ptype == 7 and pid == 0:
                        ack_received = True
                        break
                    if ptype == 7 and pid == 16:
                        break
                except TimeoutError:
                    break
        return {
            "ok": True,
            "uid": uid,
            "title": title,
            "message": message,
            "ack_received": ack_received,
            "rx_events": rx_events,
        }

    async def get_dnd(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(2, 22), expect_type=2, expect_id=22, timeout=3.0)
        assert pkt is not None
        sys_pb = parse_pb(pb_first_bytes(pkt, 4) or b"")
        dnd_pb = parse_pb(pb_first_bytes(sys_pb, 11) or b"")
        status = pb_first_int(dnd_pb, 1)
        return {"enabled": status == 0, "raw_status": status}

    async def set_dnd(self, enabled: bool) -> Dict[str, Any]:
        dnd_w = PBWriter()
        dnd_w.varint(1, 0 if enabled else 2)
        sys_w = PBWriter()
        sys_w.message(11, dnd_w)
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(2, 23, 4, sys_w), expect_type=2, expect_id=23, timeout=2.5
            )
        except TimeoutError:
            pkt = None
        return {"ok": True, "enabled": enabled, "ack_received": pkt is not None}

    async def get_sleep_mode(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(17, 8), expect_type=17, expect_id=8, timeout=3.0)
        assert pkt is not None
        sched_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        sm_pb = parse_pb(pb_first_bytes(sched_pb, 9) or b"")
        return {"enabled": bool(pb_first_int(sm_pb, 1))}

    async def set_music_info(
        self,
        state: int,
        track: str,
        artist: str = "",
        volume: int = 80,
        position: int = 0,
        duration: int = 0,
    ) -> Dict[str, Any]:
        music_w = encode_music_info_pb(
            state=state, track=track, artist=artist, volume=volume, position=position, duration=duration
        )
        pkt = None
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(18, 1, 20, music_w), expect_type=18, expect_id=1, timeout=0.45
            )
        except TimeoutError:
            pkt = None
        status = pb_first_int(pkt, 100) if pkt else None
        return {
            "ok": True,
            "state": state,
            "track": track,
            "artist": artist,
            "ack_received": pkt is not None,
            "status": status,
        }

    async def sync_weather(
        self,
        city: str,
        current: Dict[str, Any],
        daily: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        pub_ts = _iso_ts_with_colon()
        acks: Dict[str, Optional[int]] = {}

        prefs_inner = PBWriter()
        prefs_inner.varint(1, 1)
        prefs_inner.varint(2, 2)
        prefs_wrap = PBWriter()
        prefs_wrap.message(6, prefs_inner)
        try:
            p_pkt = await self.send_encrypted_command(
                build_wear_packet(10, 10, 12, prefs_wrap), expect_type=10, expect_id=10, timeout=0.6
            )
            acks["prefs"] = pb_first_int(p_pkt, 100) if p_pkt else 0
        except TimeoutError:
            acks["prefs"] = None

        loc_inner = PBWriter()
        loc_inner.string(1, _weather_location_key(city))
        loc_inner.string(2, city)
        loc_wrap = PBWriter()
        loc_wrap.message(5, loc_inner)
        try:
            l_pkt = await self.send_encrypted_command(
                build_wear_packet(10, 7, 12, loc_wrap), expect_type=10, expect_id=7, timeout=0.6
            )
            acks["location"] = pb_first_int(l_pkt, 100) if l_pkt else 0
        except TimeoutError:
            acks["location"] = None

        cond_code = max(0, min(33, int(current.get("condition_code", 1))))
        temp_c = int(round(float(current.get("temp_c", 20))))
        cur_w = encode_weather_current_pb(
            city=city,
            temp_c=temp_c,
            condition_code=cond_code,
            humidity=int(round(float(current.get("humidity", 50)))),
            wind_level=int(current.get("wind_level", 2)),
            wind_dir=str(current.get("wind_dir", "0")),
            pressure_hpa=float(current.get("pressure_hpa", 1013.0)),
            uv=int(current.get("uv", 0)),
            aqi=int(current.get("aqi", 35)),
            pub_ts=pub_ts,
        )
        try:
            c_pkt = await self.send_encrypted_command(
                build_wear_packet(10, 0, 12, cur_w), expect_type=10, expect_id=0, timeout=0.8
            )
            acks["current"] = pb_first_int(c_pkt, 100) if c_pkt else 0
        except TimeoutError:
            acks["current"] = None

        day_list = list(daily or [])
        if day_list:
            fc_w = encode_weather_forecast_pb(city, day_list, pub_ts=pub_ts)
            try:
                f_pkt = await self.send_encrypted_command(
                    build_wear_packet(10, 1, 12, fc_w), expect_type=10, expect_id=1, timeout=0.8
                )
                acks["forecast"] = pb_first_int(f_pkt, 100) if f_pkt else 0
            except TimeoutError:
                acks["forecast"] = None

        return {
            "ok": True,
            "city": city,
            "temp_c": temp_c,
            "condition_code": cond_code,
            "days": len(day_list),
            "acks": acks,
        }

    async def get_rpks(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(20, 0), expect_type=20, expect_id=0, timeout=5.0)
        assert pkt is not None
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        list_pb = parse_pb(pb_first_bytes(rpk_pb, 1) or b"")
        apps: List[Dict[str, Any]] = []
        new_cache: Dict[str, bytes] = {}
        for raw in pb_all_bytes(list_pb, 1):
            info = parse_pb(raw)
            app_id = (pb_first_bytes(info, 1) or b"").decode("utf-8", "replace")
            sha = pb_first_bytes(info, 2) or b""
            name = (pb_first_bytes(info, 5) or b"").decode("utf-8", "replace")
            if app_id:
                apps.append({"id": app_id, "name": name or app_id, "sha_hex": sha.hex()})
                if sha:
                    new_cache[app_id] = sha
        self._rpk_sha_cache = new_cache
        self._rpk_list_loaded = True
        return {"ok": True, "apps": apps}

    async def delete_rpk(self, app_id: str, sha_bytes: Optional[bytes] = None) -> Dict[str, Any]:
        if sha_bytes is None:
            cur = await self.get_rpks()
            for a in cur["apps"]:
                if a["id"] == app_id:
                    sha_bytes = bytes.fromhex(a["sha_hex"])
                    break
        ref = PBWriter()
        ref.string(1, app_id)
        if sha_bytes:
            ref.bytes(2, sha_bytes)
        rpk_w = PBWriter()
        rpk_w.message(5, ref)
        await self.send_encrypted_command(build_wear_packet(20, 3, 22, rpk_w))
        await asyncio.sleep(0.3)
        after = await self.get_rpks()
        return {"ok": True, "deleted_id": app_id, "apps": after["apps"]}

    async def install_rpk(
        self,
        rpk_bytes: bytes,
        progress_cb: Optional[Callable[[int, int, int], Any]] = None,
    ) -> Dict[str, Any]:
        meta = parse_rpk_metadata(rpk_bytes)
        info_w = PBWriter()
        info_w.string(1, meta["id"])
        info_w.varint(2, meta["version_code"])
        info_w.varint(3, meta["size"])
        rpk_w = PBWriter()
        rpk_w.message(2, info_w)

        pkt1 = await self.send_encrypted_command(build_wear_packet(20, 1, 22, rpk_w), expect_type=20, expect_id=1, timeout=6.0)
        assert pkt1 is not None
        r1_pb = parse_pb(pb_first_bytes(pkt1, 22) or b"")
        start_pb = parse_pb(pb_first_bytes(r1_pb, 3) or b"")
        install_status = pb_first_int(start_pb, 1)
        if install_status not in (None, 0):
            raise RuntimeError(f"Band rejected RPK install (status={install_status}) for {meta['id']}")

        req_w = PBWriter()
        req_w.varint(1, TYPE_RPK)
        req_w.bytes(2, meta["md5"])
        req_w.varint(3, meta["size"])
        du_w = PBWriter()
        du_w.message(1, req_w)

        pkt2 = await self.send_encrypted_command(build_wear_packet(22, 0, 24, du_w), expect_type=22, expect_id=0, timeout=6.0)
        assert pkt2 is not None
        du_resp = parse_pb(pb_first_bytes(pkt2, 24) or b"")
        ack_pb = parse_pb(pb_first_bytes(du_resp, 2) or b"")
        errno = pb_first_int(ack_pb, 2) or 0
        if errno != 0:
            raise RuntimeError(f"Band rejected DataUpload start (errno={errno})")
        resume_pos = pb_first_int(ack_pb, 4) or 0
        chunk_size = pb_first_int(ack_pb, 5) or 2048

        buf1 = b"\x00" + bytes([TYPE_RPK]) + meta["md5"] + struct.pack("<I", meta["size"]) + rpk_bytes[resume_pos:]
        payload = buf1 + struct.pack("<I", zlib.crc32(buf1) & 0xFFFFFFFF)
        part_size = max(64, chunk_size - 4)
        total_parts = max(1, (len(payload) + part_size - 1) // part_size)

        installed_fut: Optional[asyncio.Future[Dict[int, List[Any]]]] = None
        if self._rx_task is not None and not self._rx_task.done():
            installed_fut = asyncio.get_running_loop().create_future()
            self._waiters.setdefault((20, 2), []).append(installed_fut)

        for idx in range(total_parts):
            part_num = idx + 1
            start = idx * part_size
            end = min(len(payload), start + part_size)
            chunk = struct.pack("<HH", total_parts, part_num) + payload[start:end]
            ack_ok = await self._send_data_chunk(chunk, timeout=8.0)
            if not ack_ok:
                raise RuntimeError(f"Band sent NACK for data chunk {part_num}/{total_parts}")
            if progress_cb is not None:
                pct = min(100, round(part_num * 100 / total_parts))
                cb_res = progress_cb(part_num, total_parts, pct)
                if inspect.isawaitable(cb_res):
                    await cb_res

        installed_event = False
        if installed_fut is not None:
            try:
                await asyncio.wait_for(installed_fut, timeout=12.0)
                installed_event = True
            except asyncio.TimeoutError:
                q = self._waiters.get((20, 2), [])
                if installed_fut in q:
                    q.remove(installed_fut)
                if not q:
                    self._waiters.pop((20, 2), None)

        apps_res = await self.get_rpks()
        meta_out = {k: v for k, v in meta.items() if k != "md5"}
        return {
            "ok": True,
            "meta": meta_out,
            "total_parts": total_parts,
            "chunk_size": chunk_size,
            "installed_event": installed_event,
            "apps": apps_res["apps"],
        }

    async def sync_rpk_phone_status(
        self, app_id: str, status: int = 1, sha_bytes: Optional[bytes] = None
    ) -> None:
        with contextlib.suppress(Exception):
            if self._keys is None:
                return
            if sha_bytes is None:
                sha_bytes = self._rpk_sha_cache.get(app_id)
                if sha_bytes is None or not self._rpk_list_loaded:
                    await self.get_rpks()
                    sha_bytes = self._rpk_sha_cache.get(app_id)
            ref = PBWriter()
            ref.string(1, app_id)
            if sha_bytes:
                ref.bytes(2, sha_bytes)
            st_w = PBWriter()
            st_w.message(1, ref)
            st_w.varint(2, int(status))
            rpk_s = PBWriter()
            rpk_s.message(8, st_w)
            await self._send_pb(build_wear_packet(20, 7, 22, rpk_s), OPCODE_ENCRYPTED)
            print(f"[miwear_v2] TX RPK SYNC_PHONE_APP_STATUS app={app_id} status={status}", flush=True)

    async def send_rpk_message(
        self,
        app_id: str,
        payload: bytes,
        sha_bytes: Optional[bytes] = None,
        launch: bool = True,
        sync_connected: bool = True,
        close_after: bool = False,
    ) -> Dict[str, Any]:
        if sha_bytes is None:
            sha_bytes = self._rpk_sha_cache.get(app_id)
            if sha_bytes is None or not self._rpk_list_loaded:
                await self.get_rpks()
                sha_bytes = self._rpk_sha_cache.get(app_id)
            if sha_bytes is None:
                raise RuntimeError(f"RPK {app_id} is not installed on band")

        def _ref_writer() -> PBWriter:
            r = PBWriter()
            r.string(1, app_id)
            r.bytes(2, sha_bytes)
            return r

        if launch:
            launch_w = PBWriter()
            launch_w.message(1, _ref_writer())
            launch_w.string(2, "pages/index")
            rpk_l = PBWriter()
            rpk_l.message(6, launch_w)
            await self.send_encrypted_command(build_wear_packet(20, 4, 22, rpk_l))
            await asyncio.sleep(0.25)

        if sync_connected:
            await self.sync_rpk_phone_status(app_id, status=1, sha_bytes=sha_bytes)
            await asyncio.sleep(0.08)

        msg_w = PBWriter()
        msg_w.message(1, _ref_writer())
        msg_w.bytes(2, payload)
        rpk_m = PBWriter()
        rpk_m.message(9, msg_w)
        pb_bytes = build_wear_packet(20, 8, 22, rpk_m)
        await self.send_encrypted_command(pb_bytes)

        print(
            f"[miwear_v2] TX RPK app={app_id} launch={launch} sync_connected={sync_connected} bytes={len(payload)} pb_bytes={len(pb_bytes)}",
            flush=True,
        )
        return {
            "ok": True,
            "app_id": app_id,
            "bytes_sent": len(payload),
            "pb_bytes": len(pb_bytes),
            "launched": launch,
            "synced_connected": sync_connected,
        }

    async def get_screen_on_notifications(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(7, 6), expect_type=7, expect_id=6, timeout=3.0)
        assert pkt is not None
        notif_pb = parse_pb(pb_first_bytes(pkt, 9) or b"")
        return {"enabled": bool(pb_first_int(notif_pb, 7))}

    async def set_screen_on_notifications(self, enabled: bool) -> Dict[str, Any]:
        notif = PBWriter()
        notif.bool(7, enabled)
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(7, 7, 9, notif), expect_type=7, expect_id=7, timeout=2.5
            )
        except TimeoutError:
            pkt = None
        return {"ok": True, "enabled": enabled, "ack_received": pkt is not None}

    async def send_alert(
        self,
        title: str,
        message: str,
        level: str = "normal",
        app_name: str = "Person Evoke",
    ) -> Dict[str, Any]:
        res = await self.send_notification(title=title, message=message, app_name=app_name)
        lvl = (level or "normal").strip().lower()
        vib_res: Optional[Dict[str, Any]] = None
        if lvl in ("normal", "strict"):
            await asyncio.sleep(0.4)
            vib_res = await self.vibrate_motor(duration_ms=350, repeats=2, strength=100)
        elif lvl in ("urgent", "alarm", "high"):
            await asyncio.sleep(0.4)
            vib_res = await self.vibrate_motor(duration_ms=500, repeats=4, strength=100)
        res["level"] = lvl
        res["motor_vibrate"] = vib_res
        res["vibrated_seconds"] = (
            round((vib_res["duration_ms"] * vib_res["repeats"]) / 1000.0, 2) if vib_res else 0.0
        )
        return res

    async def get_realtime_stats(self, wait_sec: float = 18.0, fast: bool = False) -> Dict[str, Any]:
        wait_sec = max(0.5, min(wait_sec, 20.0))
        latest: Dict[str, Any] = {}
        if self._rx_task is not None and not self._rx_task.done():
            sq: asyncio.Queue[Dict[int, List[Any]]] = asyncio.Queue()
            self._stats_queue = sq
            try:
                await self.send_encrypted_command(build_wear_packet(8, 45))
                deadline = asyncio.get_running_loop().time() + wait_sec
                while True:
                    rem = deadline - asyncio.get_running_loop().time()
                    if rem <= 0:
                        break
                    try:
                        pkt = await asyncio.wait_for(sq.get(), timeout=rem)
                    except asyncio.TimeoutError:
                        break
                    fit = parse_pb(pb_first_bytes(pkt, 10) or b"")
                    stats = parse_pb(pb_first_bytes(fit, 39) or b"")
                    hr = pb_first_int(stats, 4) or 0
                    latest = {
                        "steps": pb_first_int(stats, 1) or 0,
                        "calories": pb_first_int(stats, 2) or 0,
                        "distance_m": pb_first_int(stats, 3) or 0,
                        "heart_rate_bpm": hr if hr > 10 else None,
                        "standing_hours": pb_first_int(stats, 6) or 0,
                    }
                    if fast or latest["heart_rate_bpm"] is not None:
                        break
            finally:
                self._stats_queue = None
                try:
                    await self.send_encrypted_command(build_wear_packet(8, 46))
                except Exception:
                    pass
            return latest or {"note": "No realtime stats event received within window"}

        await self.send_encrypted_command(build_wear_packet(8, 45))
        try:
            deadline = asyncio.get_running_loop().time() + wait_sec
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    break
                try:
                    ptype, pid, pkt = await self._recv_wear_packet(timeout=rem)
                except TimeoutError:
                    break
                if ptype == 8 and pid == 47:
                    fit = parse_pb(pb_first_bytes(pkt, 10) or b"")
                    stats = parse_pb(pb_first_bytes(fit, 39) or b"")
                    hr = pb_first_int(stats, 4) or 0
                    latest = {
                        "steps": pb_first_int(stats, 1) or 0,
                        "calories": pb_first_int(stats, 2) or 0,
                        "distance_m": pb_first_int(stats, 3) or 0,
                        "heart_rate_bpm": hr if hr > 10 else None,
                        "standing_hours": pb_first_int(stats, 6) or 0,
                    }
                    if fast or latest["heart_rate_bpm"] is not None:
                        break
        finally:
            try:
                await self.send_encrypted_command(build_wear_packet(8, 46))
            except Exception:
                pass
        return latest or {"note": "No realtime stats event received within window"}

    async def get_alarms(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(17, 0), expect_type=17, expect_id=0)
        assert pkt is not None
        clock_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        err = pb_first_int(clock_pb, 8)
        if err:
            raise RuntimeError(CLOCK_ERROR_NAMES.get(err, f"ClockError={err}"))
        list_pb = parse_pb(pb_first_bytes(clock_pb, 1) or b"")
        alarms = [decode_clock_info_pb(raw) for raw in pb_all_bytes(list_pb, 1)]
        max_clocks = pb_first_int(list_pb, 2)
        return {"alarms": alarms, "max_clocks": max_clocks}

    async def add_alarm(
        self,
        hour: int,
        minute: int,
        label: str = "闹钟",
        mode: str = "everyday",
        week_days: int = 0,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        clock_w = PBWriter()
        clock_w.message(2, encode_clock_data_pb(hour, minute, label, mode, week_days, enabled))
        pkt = await self.send_encrypted_command(
            build_wear_packet(17, 1, 19, clock_w), expect_type=17, expect_id=1, timeout=6.0
        )
        assert pkt is not None
        clock_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        err = pb_first_int(clock_pb, 8)
        if err:
            raise RuntimeError(CLOCK_ERROR_NAMES.get(err, f"ClockError={err}"))
        info_raw = pb_first_bytes(clock_pb, 3)
        return {
            "ok": True,
            "alarm": decode_clock_info_pb(info_raw)
            if info_raw
            else {"hour": hour, "minute": minute, "label": label, "mode": mode, "enabled": enabled},
        }

    async def update_alarm(
        self,
        alarm_id: int,
        hour: int,
        minute: int,
        label: str = "闹钟",
        mode: str = "everyday",
        week_days: int = 0,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        info_w = PBWriter()
        info_w.varint(1, alarm_id)
        info_w.message(2, encode_clock_data_pb(hour, minute, label, mode, week_days, enabled))
        clock_w = PBWriter()
        clock_w.message(3, info_w)
        pkt = await self.send_encrypted_command(
            build_wear_packet(17, 2, 19, clock_w), expect_type=17, expect_id=2, timeout=6.0
        )
        assert pkt is not None
        clock_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        err = pb_first_int(clock_pb, 8)
        if err:
            raise RuntimeError(CLOCK_ERROR_NAMES.get(err, f"ClockError={err}"))
        return {"ok": True, "id": alarm_id}

    async def remove_alarm(self, alarm_id: int) -> Dict[str, Any]:
        del_w = PBWriter()
        del_w.varint(1, alarm_id)
        clock_w = PBWriter()
        clock_w.message(5, del_w)
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(17, 4, 19, clock_w), expect_type=17, expect_id=4, timeout=3.5
            )
        except (TimeoutError, RuntimeError):
            fallback_w = PBWriter()
            fallback_w.varint(4, alarm_id)
            pkt = await self.send_encrypted_command(
                build_wear_packet(17, 3, 19, fallback_w), expect_type=17, expect_id=3, timeout=6.0
            )
        assert pkt is not None
        clock_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        err = pb_first_int(clock_pb, 8)
        if err:
            raise RuntimeError(CLOCK_ERROR_NAMES.get(err, f"ClockError={err}"))
        return {"ok": True, "removed_id": alarm_id}

    async def get_reminders(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(17, 14), expect_type=17, expect_id=14)
        assert pkt is not None
        sched_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        rems_pb = parse_pb(pb_first_bytes(sched_pb, 10) or b"")
        reminders = [decode_reminder_info_pb(raw) for raw in pb_all_bytes(rems_pb, 1)]
        max_reminders = pb_first_int(rems_pb, 2)
        return {"reminders": reminders, "max_reminders": max_reminders}

    async def add_reminder(
        self,
        date_str: str,
        time_str: str,
        title: str,
        repeat_mode: str = "once",
        repeat_flags: Optional[int] = None,
    ) -> Dict[str, Any]:
        det = encode_reminder_details_pb(date_str, time_str, title, repeat_mode, repeat_flags)
        sched_w = PBWriter()
        sched_w.message(14, det)
        pkt = await self.send_encrypted_command(
            build_wear_packet(17, 15, 19, sched_w), expect_type=17, expect_id=15, timeout=6.0
        )
        assert pkt is not None
        sched_pb = parse_pb(pb_first_bytes(pkt, 19) or b"")
        ack_id = pb_first_int(sched_pb, 4)
        return {
            "ok": True,
            "id": ack_id,
            "date": date_str,
            "time": time_str,
            "title": title,
            "mode": repeat_mode,
        }

    async def update_reminder(
        self,
        reminder_id: int,
        date_str: str,
        time_str: str,
        title: str,
        repeat_mode: str = "once",
        repeat_flags: Optional[int] = None,
    ) -> Dict[str, Any]:
        det = encode_reminder_details_pb(date_str, time_str, title, repeat_mode, repeat_flags)
        info_w = PBWriter()
        info_w.varint(1, reminder_id)
        info_w.message(2, det)
        sched_w = PBWriter()
        sched_w.message(15, info_w)
        pkt = await self.send_encrypted_command(
            build_wear_packet(17, 17, 19, sched_w), expect_type=17, expect_id=17, timeout=6.0
        )
        assert pkt is not None
        return {"ok": True, "id": reminder_id}

    async def remove_reminder(self, reminder_id: int) -> Dict[str, Any]:
        del_w = PBWriter()
        del_w.varint(1, reminder_id)
        sched_w = PBWriter()
        sched_w.message(17, del_w)
        pkt = await self.send_encrypted_command(
            build_wear_packet(17, 18, 19, sched_w), expect_type=17, expect_id=18, timeout=6.0
        )
        assert pkt is not None
        return {"ok": True, "removed_id": reminder_id}

    async def sync_calendar(self, events: List[Dict[str, Any]], disabled: bool = False) -> Dict[str, Any]:
        cal_w = encode_calendar_sync_pb(events, disabled=disabled)
        try:
            pkt = await self.send_encrypted_command(
                build_wear_packet(12, 1, 14, cal_w), expect_type=12, expect_id=1, timeout=4.0
            )
        except TimeoutError:
            pkt = None
        return {
            "ok": True,
            "synced_count": 0 if disabled else min(len(events), 50),
            "disabled": disabled,
            "ack_received": pkt is not None,
        }

    async def sync_all_state(self, stats_wait_sec: float = 18.0) -> Dict[str, Any]:
        t0 = time.perf_counter()
        out: Dict[str, Any] = {"errors": {}}

        async def _get_info_cached() -> Dict[str, Any]:
            if self._cached_device_info is None:
                self._cached_device_info = await self.get_device_info()
            return self._cached_device_info

        keys = (
            "battery",
            "info",
            "alarms",
            "reminders",
            "sedentary",
            "screen_on_notifications",
            "misc_notification_settings",
            "dnd",
            "sleep_mode",
        )
        coros = (
            self.get_battery(),
            _get_info_cached(),
            self.get_alarms(),
            self.get_reminders(),
            self.get_sedentary(),
            self.get_screen_on_notifications(),
            self.get_misc_notification_settings(),
            self.get_dnd(),
            self.get_sleep_mode(),
        )
        results = await asyncio.gather(*coros, return_exceptions=True)
        for k, res in zip(keys, results):
            if isinstance(res, BaseException):
                out[k] = None
                out["errors"][k] = str(res)
            else:
                out[k] = res
        try:
            out["health_config"] = await self.get_health_config()
        except Exception as exc:
            out["health_config"] = None
            out["errors"]["health_config"] = str(exc)
        try:
            out["stats"] = await self.get_realtime_stats(wait_sec=stats_wait_sec, fast=False)
        except Exception as exc:
            out["stats"] = None
            out["errors"]["stats"] = str(exc)
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out

    async def get_sedentary(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(8, 12), expect_type=8, expect_id=12)
        assert pkt is not None
        fit_pb = parse_pb(pb_first_bytes(pkt, 10) or b"")
        sed_raw = pb_first_bytes(fit_pb, 9)
        if not sed_raw:
            return {"on": False, "note": "Empty sedentary payload from band"}
        return decode_sedentary_pb(sed_raw)

    async def set_sedentary(
        self,
        on: bool,
        start_hour: int = 9,
        start_minute: int = 0,
        end_hour: int = 18,
        end_minute: int = 30,
        no_disturb_lunch: bool = True,
        lunch_start_hour: int = 12,
        lunch_start_minute: int = 0,
        lunch_end_hour: int = 14,
        lunch_end_minute: int = 0,
        stretch_guide: Optional[int] = None,
    ) -> Dict[str, Any]:
        fit_w = PBWriter()
        fit_w.message(
            9,
            encode_sedentary_pb(
                on=on,
                start_hour=start_hour,
                start_minute=start_minute,
                end_hour=end_hour,
                end_minute=end_minute,
                no_disturb_lunch=no_disturb_lunch,
                lunch_start_hour=lunch_start_hour,
                lunch_start_minute=lunch_start_minute,
                lunch_end_hour=lunch_end_hour,
                lunch_end_minute=lunch_end_minute,
                stretch_guide=stretch_guide,
            ),
        )
        await self.send_encrypted_command(build_wear_packet(8, 13, 10, fit_w), expect_type=8, expect_id=13)
        return {
            "ok": True,
            "on": on,
            "start_time": f"{start_hour:02d}:{start_minute:02d}",
            "end_time": f"{end_hour:02d}:{end_minute:02d}",
            "no_disturb_lunch": no_disturb_lunch,
            "lunch_start": f"{lunch_start_hour:02d}:{lunch_start_minute:02d}",
            "lunch_end": f"{lunch_end_hour:02d}:{lunch_end_minute:02d}",
            "stretch_guide": stretch_guide,
        }

    async def get_spo2_config(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(8, 8), expect_type=8, expect_id=8)
        assert pkt is not None
        fit_pb = parse_pb(pb_first_bytes(pkt, 10) or b"")
        sp = parse_pb(pb_first_bytes(fit_pb, 7) or b"")
        mode = int(pb_first_int(sp, 2) or 0)
        al = parse_pb(pb_first_bytes(sp, 4) or b"")
        return {
            "all_day_capable": bool(pb_first_int(sp, 1)),
            "mode": mode,
            "mode_name": {0: "off", 1: "sleep_only", 2: "all_day"}.get(mode, "off"),
            "interval": int(pb_first_int(sp, 3) or 0),
            "alarm_low_enabled": bool(pb_first_int(al, 1)),
            "alarm_low_threshold": int(pb_first_int(al, 2) or 0),
        }

    async def set_spo2_config(
        self,
        mode: int,
        alarm_low_enabled: Optional[bool] = None,
        alarm_low_threshold: Optional[int] = None,
    ) -> Dict[str, Any]:
        cur = await self.get_spo2_config()
        mode_i = max(0, min(2, int(mode)))
        if mode_i == 2 and not cur["all_day_capable"]:
            mode_i = 1
        al_en = cur["alarm_low_enabled"] if alarm_low_enabled is None else bool(alarm_low_enabled)
        al_th = cur["alarm_low_threshold"] if alarm_low_threshold is None else int(alarm_low_threshold)

        al_w = PBWriter()
        al_w.bool(1, al_en)
        if al_th > 0:
            al_w.varint(2, al_th)

        sp_w = PBWriter()
        sp_w.varint(1, 1 if cur["all_day_capable"] else 0)
        sp_w.varint(2, mode_i)
        if cur["interval"] > 0:
            sp_w.varint(3, cur["interval"])
        sp_w.message(4, al_w)

        fit_w = PBWriter()
        fit_w.message(7, sp_w)
        try:
            await self.send_encrypted_command(build_wear_packet(8, 9, 10, fit_w), expect_type=8, expect_id=9, timeout=3.0)
        except TimeoutError:
            pass
        return await self.get_spo2_config()

    async def get_stress_config(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(8, 14), expect_type=8, expect_id=14)
        assert pkt is not None
        fit_pb = parse_pb(pb_first_bytes(pkt, 10) or b"")
        st = parse_pb(pb_first_bytes(fit_pb, 10) or b"")
        rr = parse_pb(pb_first_bytes(st, 2) or b"")
        return {
            "all_day_tracking": bool(pb_first_int(st, 1)),
            "relax_reminder_enabled": bool(pb_first_int(rr, 1)),
            "relax_reminder_threshold": int(pb_first_int(rr, 2) or 80),
        }

    async def set_stress_config(
        self,
        all_day_tracking: bool,
        relax_reminder_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        cur = await self.get_stress_config()
        rr_en = cur["relax_reminder_enabled"] if relax_reminder_enabled is None else bool(relax_reminder_enabled)

        rr_w = PBWriter()
        rr_w.bool(1, rr_en)
        rr_w.varint(2, cur.get("relax_reminder_threshold", 80) or 80)

        st_w = PBWriter()
        st_w.bool(1, bool(all_day_tracking))
        st_w.message(2, rr_w)

        fit_w = PBWriter()
        fit_w.message(10, st_w)
        try:
            await self.send_encrypted_command(build_wear_packet(8, 15, 10, fit_w), expect_type=8, expect_id=15, timeout=3.0)
        except TimeoutError:
            pass
        return await self.get_stress_config()

    async def get_heart_rate_config(self) -> Dict[str, Any]:
        pkt = await self.send_encrypted_command(build_wear_packet(8, 10), expect_type=8, expect_id=10)
        assert pkt is not None
        fit_pb = parse_pb(pb_first_bytes(pkt, 10) or b"")
        hr = parse_pb(pb_first_bytes(fit_pb, 8) or b"")
        adv = parse_pb(pb_first_bytes(hr, 5) or b"")
        al = parse_pb(pb_first_bytes(hr, 8) or b"")
        return {
            "enabled": not bool(pb_first_int(hr, 1)),
            "interval": int(pb_first_int(hr, 2) or 0),
            "alarm_high_enabled": bool(pb_first_int(hr, 3)),
            "alarm_high_threshold": int(pb_first_int(hr, 4) or 100),
            "advanced_sleep_monitoring": bool(pb_first_int(adv, 1)),
            "alarm_low_enabled": bool(pb_first_int(al, 1)),
            "alarm_low_threshold": int(pb_first_int(al, 2) or 50),
            "breathing_score": int(pb_first_int(hr, 9) or 0),
            "irregular_rhythm_alert": int(pb_first_int(hr, 10) or 0),
            "sleep_respiratory_rate": int(pb_first_int(hr, 11) or 0),
        }

    async def set_heart_rate_config(
        self,
        enabled: Optional[bool] = None,
        interval: Optional[int] = None,
        advanced_sleep_monitoring: Optional[bool] = None,
        alarm_high_enabled: Optional[bool] = None,
        alarm_high_threshold: Optional[int] = None,
        alarm_low_enabled: Optional[bool] = None,
        alarm_low_threshold: Optional[int] = None,
    ) -> Dict[str, Any]:
        cur = await self.get_heart_rate_config()
        en = cur["enabled"] if enabled is None else bool(enabled)
        iv = cur["interval"] if interval is None else int(interval)
        adv_en = cur["advanced_sleep_monitoring"] if advanced_sleep_monitoring is None else bool(advanced_sleep_monitoring)
        hi_en = cur["alarm_high_enabled"] if alarm_high_enabled is None else bool(alarm_high_enabled)
        hi_th = cur["alarm_high_threshold"] if alarm_high_threshold is None else int(alarm_high_threshold)
        lo_en = cur["alarm_low_enabled"] if alarm_low_enabled is None else bool(alarm_low_enabled)
        lo_th = cur["alarm_low_threshold"] if alarm_low_threshold is None else int(alarm_low_threshold)

        adv_w = PBWriter()
        adv_w.bool(1, adv_en)

        lo_w = PBWriter()
        lo_w.bool(1, lo_en)
        lo_w.varint(2, lo_th)

        hr_w = PBWriter()
        hr_w.bool(1, not en)
        hr_w.varint(2, iv)
        hr_w.bool(3, hi_en)
        hr_w.varint(4, hi_th)
        hr_w.message(5, adv_w)
        if cur["breathing_score"]:
            hr_w.varint(7, 1)
            hr_w.message(8, lo_w)
            hr_w.varint(9, cur["breathing_score"])
        else:
            hr_w.varint(7, 1)
            hr_w.message(8, lo_w)
        if cur["irregular_rhythm_alert"]:
            hr_w.varint(10, cur["irregular_rhythm_alert"])
        if cur["sleep_respiratory_rate"]:
            hr_w.varint(11, cur["sleep_respiratory_rate"])

        fit_w = PBWriter()
        fit_w.message(8, hr_w)
        try:
            await self.send_encrypted_command(build_wear_packet(8, 11, 10, fit_w), expect_type=8, expect_id=11, timeout=3.0)
        except TimeoutError:
            pass
        return await self.get_heart_rate_config()

    async def get_health_config(self) -> Dict[str, Any]:
        spo2, stress, hr = await asyncio.gather(
            self.get_spo2_config(),
            self.get_stress_config(),
            self.get_heart_rate_config(),
        )
        return {"spo2": spo2, "stress": stress, "heart_rate": hr}

    async def sync_health_files(
        self,
        include_past: bool = True,
        max_files: int = 24,
        keep_on_device: bool = True,
    ) -> Dict[str, Any]:
        MIN_VALID_TS = 1577836800  # 2020-01-01 00:00:00 UTC
        q: asyncio.Queue[bytes] = asyncio.Queue()
        self._activity_chunk_queue = q
        daily_samples: List[Dict[str, Any]] = []
        manual_samples: List[Dict[str, Any]] = []
        sleep_sessions: List[Dict[str, Any]] = []
        parse_errors: List[Dict[str, Any]] = []
        parsed_ids: set[bytes] = set()
        fetched_count = 0
        skipped_bogus_ts = 0
        all_files: List[Dict[str, Any]] = []
        selected: List[Dict[str, Any]] = []

        async def _recv_file(first_timeout: float = 5.0) -> Optional[bytes]:
            buf = bytearray()
            cur_timeout = first_timeout
            while True:
                try:
                    chunk = await asyncio.wait_for(q.get(), timeout=cur_timeout)
                except asyncio.TimeoutError:
                    return bytes(buf) if len(buf) >= 12 else None
                cur_timeout = 3.0
                if len(chunk) < 4:
                    continue
                total, num = struct.unpack_from("<HH", chunk, 0)
                if num == 1:
                    buf.clear()
                buf.extend(chunk[4:])
                if total > 0 and num >= total:
                    return bytes(buf)

        async def _process_file_bytes(data: bytes) -> Optional[bytes]:
            nonlocal fetched_count
            if len(data) < 12:
                parse_errors.append({
                    "file": data[:7].hex(),
                    "error": f"too_short:{len(data)}",
                    "head_hex": data[:32].hex(),
                })
                return None

            crc_calc = zlib.crc32(data[:-4]) & 0xFFFFFFFF
            crc_exp = struct.unpack_from("<I", data, len(data) - 4)[0]
            if crc_calc != crc_exp:
                parse_errors.append({
                    "file": data[:7].hex(),
                    "error": f"crc_mismatch:{crc_calc:08x}!={crc_exp:08x}",
                    "head_hex": data[:32].hex(),
                })
                return None

            actual_fid = decode_activity_file_id(data[:7])
            raw_id = actual_fid["raw"]
            if raw_id in parsed_ids:
                return raw_id
            parsed_ids.add(raw_id)
            fetched_count += 1

            if not keep_on_device:
                ack_w = PBWriter()
                ack_w.bytes(3, raw_id)
                with contextlib.suppress(Exception):
                    await self.send_encrypted_command(build_wear_packet(8, 5, 10, ack_w))

            if len(data) == 12:
                return raw_id

            try:
                if actual_fid["ftype"] == 0:
                    sub, det = actual_fid["subtype"], actual_fid["detail_type"]
                    if sub == 0x00 and det == 0:
                        daily_samples.extend(parse_daily_details_bin(actual_fid, data))
                    elif sub == 0x06 and det == 0:
                        manual_samples.extend(parse_manual_samples_bin(actual_fid, data))
                    elif sub == 0x03 and det == 0:
                        s_res = parse_sleep_stages_bin(actual_fid, data)
                        if s_res:
                            sleep_sessions.append(s_res)
                    elif sub == 0x08:
                        s_res = parse_sleep_details_bin(actual_fid, data)
                        if s_res:
                            sleep_sessions.append(s_res)
            except Exception as exc:
                parse_errors.append({
                    "file": actual_fid["id_hex"],
                    "subtype": actual_fid["subtype"],
                    "version": actual_fid["version"],
                    "error": f"{type(exc).__name__}: {exc}",
                    "head_hex": data[:32].hex(),
                })
            return raw_id

        try:
            raw_ids: List[bytes] = []
            req_today = PBWriter()
            req_today.varint(1, 0)
            fit_today = PBWriter()
            fit_today.message(5, req_today)
            pkt_today = await self.send_encrypted_command(
                build_wear_packet(8, 1, 10, fit_today), expect_type=8, expect_id=1, timeout=6.0
            )
            assert pkt_today is not None
            raw_today = pb_first_bytes(parse_pb(pb_first_bytes(pkt_today, 10) or b""), 2) or b""
            for i in range(0, len(raw_today) - (len(raw_today) % 7), 7):
                raw_ids.append(raw_today[i : i + 7])

            if include_past:
                try:
                    pkt_past = await self.send_encrypted_command(
                        build_wear_packet(8, 2), expect_type=8, expect_id=2, timeout=6.0
                    )
                    if pkt_past is not None:
                        raw_past = pb_first_bytes(parse_pb(pb_first_bytes(pkt_past, 10) or b""), 2) or b""
                        for i in range(0, len(raw_past) - (len(raw_past) % 7), 7):
                            raw_ids.append(raw_past[i : i + 7])
                except TimeoutError:
                    pass

            dedup: Dict[bytes, Dict[str, Any]] = {}
            for r7 in raw_ids:
                if len(r7) != 7 or r7 in dedup:
                    continue
                fid = decode_activity_file_id(r7)
                if fid["ts"] == 0 and fid["version"] == 0:
                    continue
                dedup[r7] = fid

            all_files = sorted(dedup.values(), key=lambda x: x["ts"], reverse=True)
            for fid in all_files:
                if fid["ftype"] != 0:
                    continue
                sub, det = fid["subtype"], fid["detail_type"]
                if sub in (0x00, 0x03, 0x06) and det == 0:
                    selected.append(fid)
                elif sub == 0x08:
                    selected.append(fid)
                if len(selected) >= max(1, int(max_files)):
                    break

            for fid in selected:
                while not q.empty():
                    pre = await _recv_file(first_timeout=0.05)
                    if pre is None:
                        break
                    await _process_file_bytes(pre)

                if fid["raw"] in parsed_ids:
                    continue

                fit_req = PBWriter()
                fit_req.bytes(2, fid["raw"])
                await self.send_encrypted_command(build_wear_packet(8, 3, 10, fit_req))

                matched = False
                for _ in range(5):
                    file_data = await _recv_file(first_timeout=5.0)
                    if file_data is None:
                        break
                    got_id = await _process_file_bytes(file_data)
                    if got_id == fid["raw"]:
                        matched = True
                        break
                if not matched and fid["raw"] not in parsed_ids:
                    parse_errors.append({
                        "file": fid["id_hex"],
                        "subtype": fid["subtype"],
                        "version": fid["version"],
                        "error": "file_response_timeout",
                        "head_hex": "",
                    })
        finally:
            self._activity_chunk_queue = None

        latest: Dict[str, Any] = {
            "heart_rate_bpm": None,
            "heart_rate_ts": None,
            "spo2_percent": None,
            "spo2_ts": None,
            "stress_score": None,
            "stress_ts": None,
            "sleep_total_min": None,
            "sleep_deep_min": None,
            "sleep_light_min": None,
            "sleep_rem_min": None,
            "sleep_awake_min": None,
            "respiratory_rate_brpm": None,
        }

        hr_pts: List[Tuple[int, int]] = []
        spo2_pts: List[Tuple[int, int]] = []
        stress_pts: List[Tuple[int, int]] = []
        valid_sleeps: List[Dict[str, Any]] = []
        for s in daily_samples:
            if int(s["ts"]) < MIN_VALID_TS:
                skipped_bogus_ts += 1
                continue
            if s.get("heart_rate") is not None:
                hr_pts.append((s["ts"], int(s["heart_rate"])))
            if s.get("spo2") is not None:
                spo2_pts.append((s["ts"], int(s["spo2"])))
            if s.get("stress") is not None:
                stress_pts.append((s["ts"], int(s["stress"])))
        for s in manual_samples:
            if int(s["ts"]) < MIN_VALID_TS:
                skipped_bogus_ts += 1
                continue
            mtype = s["metric"]
            if mtype == "heart_rate":
                hr_pts.append((s["ts"], int(s["value"])))
            elif mtype == "spo2":
                spo2_pts.append((s["ts"], int(s["value"])))
            elif mtype == "stress":
                stress_pts.append((s["ts"], int(s["value"])))
        for sess in sleep_sessions:
            if int(sess.get("bed_ts") or 0) < MIN_VALID_TS:
                skipped_bogus_ts += 1
                continue
            valid_sleeps.append(sess)
            for ts_i, v_i in sess.get("hr_samples", []):
                if int(ts_i) >= MIN_VALID_TS:
                    hr_pts.append((ts_i, int(v_i)))
            for ts_i, v_i in sess.get("spo2_samples", []):
                if int(ts_i) >= MIN_VALID_TS:
                    spo2_pts.append((ts_i, int(v_i)))

        if hr_pts:
            ts_m, val_m = max(hr_pts, key=lambda x: x[0])
            latest["heart_rate_bpm"] = val_m
            latest["heart_rate_ts"] = ts_m
        if spo2_pts:
            ts_m, val_m = max(spo2_pts, key=lambda x: x[0])
            latest["spo2_percent"] = val_m
            latest["spo2_ts"] = ts_m
        if stress_pts:
            ts_m, val_m = max(stress_pts, key=lambda x: x[0])
            latest["stress_score"] = val_m
            latest["stress_ts"] = ts_m
        if valid_sleeps:
            top_sleep = max(valid_sleeps, key=lambda x: x.get("wakeup_ts", 0))
            latest["sleep_total_min"] = top_sleep.get("total_minutes")
            latest["sleep_deep_min"] = top_sleep.get("deep_minutes")
            latest["sleep_light_min"] = top_sleep.get("light_minutes")
            latest["sleep_rem_min"] = top_sleep.get("rem_minutes")
            latest["sleep_awake_min"] = top_sleep.get("awake_minutes")
            latest["respiratory_rate_brpm"] = top_sleep.get("avg_respiratory_rate")

        return {
            "ok": True,
            "files_discovered": len(all_files),
            "files_selected": len(selected),
            "files_fetched": fetched_count,
            "daily_samples": daily_samples,
            "manual_samples": manual_samples,
            "sleep_sessions": sleep_sessions,
            "skipped_bogus_ts": skipped_bogus_ts,
            "parse_errors": parse_errors,
            "latest": latest,
        }
