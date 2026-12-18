from __future__ import annotations

import asyncio
import json
import sys
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx
import typer

from evoke.bridge_client import BridgeClient
from evoke.config import get_settings, require_band_creds
from evoke.miwear import MiBandV2Session
from evoke.utils import parse_hhmm

app = typer.Typer(help="Dockerized Xiaomi Band 9 Pro BLE client", add_completion=False, no_args_is_help=True)

XIAOMI_CHAR_NOTES = {
    "00000051-": "Xiaomi V1 RX / Notify",
    "00000052-": "Xiaomi V1 TX / Write",
    "00000053-": "Xiaomi V1 Control",
    "0000005e-": "Xiaomi V2 RX / Notify",
    "0000005f-": "Xiaomi V2 TX / Write",
}


class AlarmMode(str, Enum):
    once = "once"
    everyday = "everyday"
    workday = "workday"
    holiday = "holiday"
    mon_to_fri = "mon_to_fri"
    custom = "custom"


class SedentaryToggle(str, Enum):
    on = "on"
    off = "off"


def _char_note(uuid: str) -> str:
    low = uuid.lower()
    for prefix, note in XIAOMI_CHAR_NOTES.items():
        if low.startswith(prefix):
            return f"  <-- [{note}]"
    return ""


def _run_band(
    uuid: Optional[str],
    auth_key: Optional[str],
    fn: Callable[[MiBandV2Session], Awaitable[Any]],
) -> None:
    try:
        resolved_uuid, resolved_key = require_band_creds(uuid, auth_key)

        async def _exec() -> Any:
            async with MiBandV2Session(resolved_uuid, resolved_key) as band:
                return await fn(band)

        res = asyncio.run(_exec())
        typer.echo(json.dumps(res, ensure_ascii=False, indent=2))
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("ping")
def cmd_ping() -> None:
    """Verify bridge connectivity and auth."""
    try:
        async def _exec() -> Dict[str, Any]:
            async with BridgeClient() as client:
                return await client.ping()

        resp = asyncio.run(_exec())
        typer.echo(f"Bridge OK: {resp}")
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("scan")
def cmd_scan(
    timeout: float = typer.Option(8.0, "--timeout"),
    show_all: bool = typer.Option(False, "--all", help="Show all BLE devices"),
) -> None:
    """Scan nearby BLE devices via host bridge."""
    try:
        async def _exec() -> list[Dict[str, Any]]:
            async with BridgeClient() as client:
                return await client.scan(timeout=timeout)

        devices = asyncio.run(_exec())
        xiaomi_devs = [d for d in devices if d.get("is_xiaomi")]
        typer.echo(f"Total BLE devices discovered: {len(devices)} (Xiaomi candidates: {len(xiaomi_devs)})")
        to_show = devices if show_all else (xiaomi_devs if xiaomi_devs else devices[:15])
        if not to_show:
            typer.echo("No BLE devices discovered.")
            return
        typer.echo(f"\n{'XIAOMI':<7} {'RSSI':<6} {'NAME':<28} {'UUID (macOS CoreBluetooth)':<38} {'SERVICES'}")
        typer.echo("-" * 110)
        for d in to_show:
            tag = "YES" if d.get("is_xiaomi") else "-"
            name = (d.get("name") or "<unnamed>")[:27]
            svcs = ",".join(s[:8] for s in d.get("service_uuids", []))
            typer.echo(f"{tag:<7} {d.get('rssi', -127):<6} {name:<28} {d.get('address', ''):<38} {svcs}")
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("inspect")
def cmd_inspect(
    address: str = typer.Argument(...),
    timeout: float = typer.Option(15.0, "--timeout"),
) -> None:
    """Connect to device UUID and dump GATT services."""
    try:
        async def _exec() -> None:
            async with BridgeClient() as client:
                info: Dict[str, Any] = await client.connect_device(address, timeout=timeout)
                typer.echo(f"Connected: {info.get('connected')} | Address: {info.get('address')} | MTU: {info.get('mtu_size')}")
                for svc in info.get("services", []):
                    suuid = svc["uuid"]
                    flag = "  <-- [Xiaomi MiService fe95]" if "fe95" in suuid.lower() else ""
                    typer.echo(f"\nService: {suuid} ({svc.get('description', '')}){flag}")
                    for ch in svc.get("characteristics", []):
                        cuuid = ch["uuid"]
                        props = ",".join(ch.get("properties", []))
                        typer.echo(f"  Char: {cuuid} [{props}]{_char_note(cuuid)}")
                await client.disconnect_device()
                typer.echo("\nDisconnected cleanly.")

        asyncio.run(_exec())
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("battery")
def cmd_battery(
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Read encrypted battery level."""
    _run_band(uuid, auth_key, lambda b: b.get_battery())


@app.command("info")
def cmd_info(
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Read encrypted device info."""
    _run_band(uuid, auth_key, lambda b: b.get_device_info())


@app.command("vibrate")
def cmd_vibrate(
    duration: float = typer.Option(2.0, "--duration"),
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Trigger find-band vibration pulse."""
    _run_band(uuid, auth_key, lambda b: b.vibrate_pulse(duration))


@app.command("notify")
def cmd_notify(
    title: str = typer.Option(..., "--title"),
    message: str = typer.Option(..., "--message"),
    app_name: str = typer.Option("Person Evoke", "--app-name"),
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Push a custom notification to the band."""
    _run_band(uuid, auth_key, lambda b: b.send_notification(title, message, app_name))


def _collect(kind: str, wait: float) -> None:
    url = get_settings().evoke_web_url.rstrip("/") + "/api/ingest"
    try:
        response = httpx.post(url, json={"kind": kind, "wait": wait}, timeout=wait + 35)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(response.json()["data"], ensure_ascii=False))


@app.command("stats")
def cmd_stats(wait: float = typer.Option(4.0, "--wait", min=0, max=60)) -> None:
    """Collect and persist a live snapshot through the platform."""
    _collect("snapshot", wait)


@app.command("alarms")
def cmd_alarms(
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """List native alarms on the band."""
    _run_band(uuid, auth_key, lambda b: b.get_alarms())


@app.command("reminders")
def cmd_reminders(
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """List native schedule reminders on the band."""
    _run_band(uuid, auth_key, lambda b: b.get_reminders())


@app.command("sync-all")
def cmd_sync_all(wait: float = typer.Option(2.5, "--wait", min=0, max=60)) -> None:
    """Collect full band state through the platform."""
    _collect("band_state", wait)


@app.command("add-alarm")
def cmd_add_alarm(
    time: str = typer.Option(..., "--time", help="HH:MM"),
    label: str = typer.Option("闹钟", "--label"),
    mode: AlarmMode = typer.Option(AlarmMode.everyday, "--mode"),
    week_days: int = typer.Option(0, "--week-days"),
    disabled: bool = typer.Option(False, "--disabled"),
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Add a native alarm to the band."""
    h, m, _ = parse_hhmm(time)
    _run_band(uuid, auth_key, lambda b: b.add_alarm(h, m, label, mode.value, week_days, not disabled))


@app.command("del-alarm")
def cmd_del_alarm(
    alarm_id: int = typer.Option(..., "--id"),
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Remove a native alarm by ID."""
    _run_band(uuid, auth_key, lambda b: b.remove_alarm(alarm_id))


@app.command("sedentary")
def cmd_sedentary(
    set_on: Optional[SedentaryToggle] = typer.Option(None, "--set"),
    start: str = typer.Option("09:00", "--start"),
    end: str = typer.Option("18:30", "--end"),
    lunch_start: str = typer.Option("12:00", "--lunch-start"),
    lunch_end: str = typer.Option("14:00", "--lunch-end"),
    no_lunch_disturb: bool = typer.Option(False, "--no-lunch-disturb"),
    uuid: Optional[str] = typer.Option(None, "--uuid"),
    auth_key: Optional[str] = typer.Option(None, "--auth-key"),
) -> None:
    """Get or set native sedentary reminder."""
    if set_on is None:
        _run_band(uuid, auth_key, lambda b: b.get_sedentary())
        return
    sh, sm, _ = parse_hhmm(start)
    eh, em, _ = parse_hhmm(end)
    lsh, lsm, _ = parse_hhmm(lunch_start)
    leh, lem, _ = parse_hhmm(lunch_end)
    _run_band(
        uuid,
        auth_key,
        lambda b: b.set_sedentary(
            on=(set_on == SedentaryToggle.on),
            start_hour=sh,
            start_minute=sm,
            end_hour=eh,
            end_minute=em,
            no_disturb_lunch=not no_lunch_disturb,
            lunch_start_hour=lsh,
            lunch_start_minute=lsm,
            lunch_end_hour=leh,
            lunch_end_minute=lem,
        ),
    )


def main() -> int:
    app()
    return 0


if __name__ == "__main__":
    sys.exit(main())
