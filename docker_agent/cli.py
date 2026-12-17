import argparse
import asyncio
import json
import os
import sys
from typing import Any, Dict

from bridge_client import BridgeClient
from miwear_v2 import MiBandV2Session

XIAOMI_CHAR_NOTES = {
    "00000051-": "Xiaomi V1 RX / Notify",
    "00000052-": "Xiaomi V1 TX / Write",
    "00000053-": "Xiaomi V1 Control",
    "0000005e-": "Xiaomi V2 RX / Notify",
    "0000005f-": "Xiaomi V2 TX / Write",
}


def _char_note(uuid: str) -> str:
    low = uuid.lower()
    for prefix, note in XIAOMI_CHAR_NOTES.items():
        if low.startswith(prefix):
            return f"  <-- [{note}]"
    return ""


def _parse_hhmm(val: str) -> tuple[int, int]:
    parts = val.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time: {val}")
    return int(parts[0]), int(parts[1])


async def cmd_ping() -> int:
    async with BridgeClient() as client:
        resp = await client.ping()
        print(f"Bridge OK: {resp}")
    return 0


async def cmd_scan(timeout: float, show_all: bool) -> int:
    async with BridgeClient() as client:
        devices = await client.scan(timeout=timeout)
    xiaomi_devs = [d for d in devices if d.get("is_xiaomi")]
    print(f"Total BLE devices discovered: {len(devices)} (Xiaomi candidates: {len(xiaomi_devs)})")
    to_show = devices if show_all else (xiaomi_devs if xiaomi_devs else devices[:15])
    if not to_show:
        print("No BLE devices discovered.")
        return 0
    print(f"\n{'XIAOMI':<7} {'RSSI':<6} {'NAME':<28} {'UUID (macOS CoreBluetooth)':<38} {'SERVICES'}")
    print("-" * 110)
    for d in to_show:
        tag = "YES" if d.get("is_xiaomi") else "-"
        name = (d.get("name") or "<unnamed>")[:27]
        svcs = ",".join(s[:8] for s in d.get("service_uuids", []))
        print(f"{tag:<7} {d.get('rssi', -127):<6} {name:<28} {d.get('address', ''):<38} {svcs}")
    return 0


async def cmd_inspect(address: str, timeout: float) -> int:
    async with BridgeClient() as client:
        info: Dict[str, Any] = await client.connect_device(address, timeout=timeout)
        print(f"Connected: {info.get('connected')} | Address: {info.get('address')} | MTU: {info.get('mtu_size')}")
        for svc in info.get("services", []):
            suuid = svc["uuid"]
            flag = "  <-- [Xiaomi MiService fe95]" if "fe95" in suuid.lower() else ""
            print(f"\nService: {suuid} ({svc.get('description', '')}){flag}")
            for ch in svc.get("characteristics", []):
                cuuid = ch["uuid"]
                props = ",".join(ch.get("properties", []))
                print(f"  Char: {cuuid} [{props}]{_char_note(cuuid)}")
        await client.disconnect_device()
        print("\nDisconnected cleanly.")
    return 0


def _resolve_band_creds(args: argparse.Namespace) -> tuple[str, str]:
    uuid = getattr(args, "uuid", None) or os.environ.get("BAND_UUID", "")
    key = getattr(args, "auth_key", None) or os.environ.get("BAND_AUTH_KEY", "")
    if not uuid or not key:
        raise RuntimeError("BAND_UUID and BAND_AUTH_KEY must be set (via env or --uuid/--auth-key)")
    return uuid, key


async def cmd_band_action(args: argparse.Namespace) -> int:
    uuid, key = _resolve_band_creds(args)
    async with MiBandV2Session(uuid, key) as band:
        if args.command == "battery":
            res = await band.get_battery()
        elif args.command == "info":
            res = await band.get_device_info()
        elif args.command == "vibrate":
            res = await band.vibrate_pulse(args.duration)
        elif args.command == "notify":
            res = await band.send_notification(args.title, args.message, args.app_name)
        elif args.command == "stats":
            res = await band.get_realtime_stats(args.wait)
        elif args.command == "alarms":
            res = await band.get_alarms()
        elif args.command == "reminders":
            res = await band.get_reminders()
        elif args.command == "sync-all":
            res = await band.sync_all_state(stats_wait_sec=args.wait)
        elif args.command == "add-alarm":
            h, m = _parse_hhmm(args.time)
            res = await band.add_alarm(h, m, args.label, args.mode, args.week_days, not args.disabled)
        elif args.command == "del-alarm":
            res = await band.remove_alarm(args.id)
        elif args.command == "sedentary":
            if args.set_on is None:
                res = await band.get_sedentary()
            else:
                sh, sm = _parse_hhmm(args.start)
                eh, em = _parse_hhmm(args.end)
                lsh, lsm = _parse_hhmm(args.lunch_start)
                leh, lem = _parse_hhmm(args.lunch_end)
                res = await band.set_sedentary(
                    on=(args.set_on == "on"),
                    start_hour=sh,
                    start_minute=sm,
                    end_hour=eh,
                    end_minute=em,
                    no_disturb_lunch=not args.no_lunch_disturb,
                    lunch_start_hour=lsh,
                    lunch_start_minute=lsm,
                    lunch_end_hour=leh,
                    lunch_end_minute=lem,
                )
        else:
            raise ValueError(f"Unknown command: {args.command}")
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Dockerized Xiaomi Band 9 Pro BLE client")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ping", help="Verify bridge connectivity and auth")

    p_scan = sub.add_parser("scan", help="Scan nearby BLE devices via host bridge")
    p_scan.add_argument("--timeout", type=float, default=8.0)
    p_scan.add_argument("--all", action="store_true", help="Show all BLE devices")

    p_inspect = sub.add_parser("inspect", help="Connect to device UUID and dump GATT services")
    p_inspect.add_argument("address")
    p_inspect.add_argument("--timeout", type=float, default=15.0)

    def _add_creds(p: argparse.ArgumentParser) -> None:
        p.add_argument("--uuid", default=None)
        p.add_argument("--auth-key", default=None)

    _add_creds(sub.add_parser("battery", help="Read encrypted battery level"))
    _add_creds(sub.add_parser("info", help="Read encrypted device info"))

    p_vib = sub.add_parser("vibrate", help="Trigger find-band vibration pulse")
    _add_creds(p_vib)
    p_vib.add_argument("--duration", type=float, default=2.0)

    p_not = sub.add_parser("notify", help="Push a custom notification to the band")
    _add_creds(p_not)
    p_not.add_argument("--title", required=True)
    p_not.add_argument("--message", required=True)
    p_not.add_argument("--app-name", default="Person Evoke")

    p_stats = sub.add_parser("stats", help="Read live steps/calories/heart rate")
    _add_creds(p_stats)
    p_stats.add_argument("--wait", type=float, default=4.0)

    _add_creds(sub.add_parser("alarms", help="List native alarms on the band"))
    _add_creds(sub.add_parser("reminders", help="List native schedule reminders on the band"))

    p_sync_all = sub.add_parser("sync-all", help="Sync all live state from the band")
    _add_creds(p_sync_all)
    p_sync_all.add_argument("--wait", type=float, default=2.5)

    p_add_al = sub.add_parser("add-alarm", help="Add a native alarm to the band")
    _add_creds(p_add_al)
    p_add_al.add_argument("--time", required=True, help="HH:MM")
    p_add_al.add_argument("--label", default="闹钟")
    p_add_al.add_argument("--mode", default="everyday", choices=["once", "everyday", "workday", "holiday", "mon_to_fri", "custom"])
    p_add_al.add_argument("--week-days", type=int, default=0)
    p_add_al.add_argument("--disabled", action="store_true")

    p_del_al = sub.add_parser("del-alarm", help="Remove a native alarm by ID")
    _add_creds(p_del_al)
    p_del_al.add_argument("--id", type=int, required=True)

    p_sed = sub.add_parser("sedentary", help="Get or set native sedentary reminder")
    _add_creds(p_sed)
    p_sed.add_argument("--set", dest="set_on", choices=["on", "off"], default=None)
    p_sed.add_argument("--start", default="09:00")
    p_sed.add_argument("--end", default="18:30")
    p_sed.add_argument("--lunch-start", default="12:00")
    p_sed.add_argument("--lunch-end", default="14:00")
    p_sed.add_argument("--no-lunch-disturb", action="store_true")

    args = parser.parse_args()
    try:
        if args.command == "ping":
            return asyncio.run(cmd_ping())
        if args.command == "scan":
            return asyncio.run(cmd_scan(args.timeout, args.all))
        if args.command == "inspect":
            return asyncio.run(cmd_inspect(args.address, args.timeout))
        return asyncio.run(cmd_band_action(args))
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
