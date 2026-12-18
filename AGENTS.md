# Person Evoke Engineering Guide

## Architecture
- `host_ble_bridge/`: Host macOS BLE HTTP bridge (`127.0.0.1:18923`, `BRIDGE_TOKEN` auth). Split into `ble_bridge.py` (routes), `ble_manager.py` (`SharedBlePool`/`BleSession`), `macos_host.py` (host context).
- `docker_agent/evoke/`: Core Python package (`config.py`, `db.py`, `state.py`, `utils.py`, `bridge_client.py`, `app.py`, `cli.py`, `mcp_server.py`) with `miwear/`, `schemas/`, `services/`, `routers/`. Root `docker_agent/*.py` files are thin compatibility shims.
- `docker_agent/static/`: Zero-build frontend (`index.html`, `css/{tokens,layout,components}.css`, `js/{store,api,charts,sse,main}.js`, `js/views/*.js`).
- `host_apple_reader/`: Optional read-only Swift helper; do not break LaunchAgent behavior.

## Code & Stack Rules
- Keep separation strict: Pydantic models in `evoke/schemas/`, business/protocol logic in `evoke/services/` & `evoke/miwear/`, thin HTTP handlers in `evoke/routers/`.
- Use configured libraries instead of hand-rolling: `pydantic-settings` (`config.py`), `httpx`, `icalendar` (`.ics` parsing), `apscheduler` (`AsyncIOScheduler`), `sse-starlette` (`EventSourceResponse`), `typer` (`cli.py`), `Chart.js` (`charts.js` + SVG fallback), `pytest`.
- DB access goes through `evoke.db.db.connect()` / `db.transaction()`. Any schema change must be additive (`CREATE TABLE IF NOT EXISTS` / `_MIGRATIONS`).
- Host bridge deps: keep `host_ble_bridge/requirements.txt` strictly `bleak<1.0`.
- Frontend: expose all HTML `on*` handlers on `window` in `static/js/main.js`; keep `STATIC_DIR` working both installed and in-tree.
- New routes/features must preserve existing REST paths, JSON response shapes, SSE events, CLI commands, and MCP tool names.

## Safety & Data Invariants
- NEVER delete, overwrite, or reset `data/evoke.db`.
- NEVER commit secrets or runtime state (`.env`, `.bridge_token`, `*.db`, `band_rpk/sign/`).
- Tests in `docker_agent/tests/` must isolate SQLite with `tmp_path` + `EVOKE_DB_PATH` + `reset_settings_cache()` + `create_app(..., enable_scheduler=False)`.

## Verify & Deploy
- Host bridge syntax: `host_ble_bridge/.venv/bin/python -m py_compile host_ble_bridge/*.py`
- Build & test:
  - `docker build -t person-evoke:latest docker_agent`
  - `docker run --rm --entrypoint pytest person-evoke:latest -v tests/`
  - `docker run --rm --entrypoint python3 person-evoke:latest -m evoke.miwear.selftest`
- Live stack: `./start.sh` / `./stop.sh` (or `docker compose up -d --build` for container only).
