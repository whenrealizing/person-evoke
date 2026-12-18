import httpx
from fastapi import APIRouter, HTTPException

from evoke.config import BandConfigError
from evoke.db import db
from evoke.schemas.ingestion import IngestCommand
from evoke.services import ingestion
from evoke.services.band_manager import BandOperationError

router = APIRouter()


@router.post("/api/ingest")
async def ingest(command: IngestCommand) -> dict:
    try:
        result = await ingestion.execute(command)
    except BandConfigError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    except (BandOperationError, OSError, httpx.HTTPError, RuntimeError) as exc:
        db.log_action("web", command.kind, "error", type(exc).__name__)
        raise HTTPException(502, detail=f"{command.kind} 采集失败，请检查设备或网络连接") from exc
    return {"ok": True, "kind": command.kind, "data": result}
