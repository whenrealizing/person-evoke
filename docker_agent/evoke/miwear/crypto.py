from __future__ import annotations

import hashlib
import hmac as hmac_mod
import struct
from typing import Any, Dict, List

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from evoke.miwear.constants import KIND_DATA, MAGIC


def crc16_arc(data: bytes) -> int:
    crc = 0x0000
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return crc & 0xFFFF


def encode_frame(kind: int, seq: int, payload: bytes) -> bytes:
    header = MAGIC + bytes([kind & 0x0F, seq & 0xFF]) + struct.pack("<HH", len(payload), crc16_arc(payload))
    return header + payload


def drain_frames(buf: bytearray) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    while len(buf) >= 2:
        if buf[0] != 0xA5 or buf[1] != 0xA5:
            pos = buf.find(MAGIC, 1)
            if pos < 0:
                if buf[-1] == 0xA5:
                    del buf[:-1]
                else:
                    buf.clear()
                break
            del buf[:pos]
            continue
        if len(buf) < 3:
            break
        kind = buf[2] & 0x0F
        if kind > KIND_DATA:
            del buf[:1]
            continue
        if len(buf) < 8:
            break
        length, crc_given = struct.unpack("<HH", buf[4:8])
        if len(buf) < 8 + length:
            break
        seq = buf[3]
        payload = bytes(buf[8 : 8 + length])
        del buf[: 8 + length]
        if crc16_arc(payload) == crc_given:
            frames.append({"kind": kind, "seq": seq, "payload": payload})
    return frames


def derive_session_keys(auth_key: bytes, phone_nonce: bytes, watch_nonce: bytes) -> Dict[str, bytes]:
    prk = hmac_mod.new(phone_nonce + watch_nonce, auth_key, hashlib.sha256).digest()
    okm = bytearray()
    prev = b""
    for counter in (1, 2, 3):
        prev = hmac_mod.new(prk, prev + b"miwear-auth" + bytes([counter]), hashlib.sha256).digest()
        okm += prev
    return {
        "dec_key": bytes(okm[0:16]),
        "enc_key": bytes(okm[16:32]),
        "dec_nonce": bytes(okm[32:36]),
        "enc_nonce": bytes(okm[36:40]),
    }


def aes_ccm_encrypt(key: bytes, nonce12: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    return AESCCM(key, tag_length=4).encrypt(nonce12, plaintext, aad)


def aes_ctr(key: bytes, data: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.CTR(key)).encryptor()
    return encryptor.update(data) + encryptor.finalize()
