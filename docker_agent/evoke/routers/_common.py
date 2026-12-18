from __future__ import annotations

from typing import Awaitable, Callable, Optional, TypeVar

from fastapi import HTTPException

from evoke.config import BandConfigError
from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.services.band_manager import band_manager

T = TypeVar("T")


async def run_band_op(
    action: str,
    fn: Callable[[MiBandV2Session], Awaitable[T]],
    source: Optional[str] = "web",
) -> T:
    """Execute a BLE band operation via BandManager and map failures cleanly to HTTPException."""
    try:
        return await band_manager.run(fn)
    except BandConfigError as exc:
        if source:
            db.log_action(source, action, "error", str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        if source:
            db.log_action(source, action, "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc
