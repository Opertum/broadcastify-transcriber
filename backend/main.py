from __future__ import annotations
import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

import aiofiles
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .config import load_config, get_config
from . import database as db
from .models import (
    ChannelResponse, TransmissionResponse, TransmissionListResponse, StatsResponse,
)
from .capturer import start_capturer
from .transcriber import transcription_queue, transcription_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"


class ConnectionManager:
    def __init__(self):
        self._connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.append(websocket)
        logger.info(f"WS client connected. Total: {len(self._connections)}")

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self._connections:
            self._connections.remove(websocket)
        logger.info(f"WS client disconnected. Total: {len(self._connections)}")

    async def broadcast(self, message: dict) -> None:
        dead = []
        for ws in self._connections:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    @property
    def count(self) -> int:
        return len(self._connections)


ws_manager = ConnectionManager()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ──────────────────────────────────────────────
    config = load_config()
    logger.info("Starting Broadcastify Transcriber")
    logger.info(f"Database:     {config.database_path}")
    logger.info(f"Audio dir:    {config.audio_dir}")
    logger.info(f"Whisper:      {config.whisper_model} on {config.transcription_device}")
    logger.info(f"Channels:     {len(config.channels)}")
    logger.info(f"Keep audio:   {config.keep_audio}")

    await db.init_db(config.database_path)
    config.audio_dir.mkdir(parents=True, exist_ok=True)

    # Upsert channels from config into DB
    for ch in config.channels:
        await db.upsert_channel(ch.id, ch.name, ch.stream_url)

    # Re-queue transmissions that were pending/processing when we last stopped
    pending = await db.get_pending_transmissions()
    for tx in pending:
        await transcription_queue.put(tx.id)
    if pending:
        logger.info(f"Re-queued {len(pending)} pending transcription(s)")

    transcriber_task = asyncio.create_task(
        transcription_worker(ws_manager), name="transcriber"
    )
    capturer_task = asyncio.create_task(
        start_capturer(ws_manager), name="capturer"
    )

    logger.info(f"Web UI: http://{config.web_host}:{config.web_port}")
    yield

    # ── Shutdown ─────────────────────────────────────────────
    capturer_task.cancel()
    transcriber_task.cancel()
    for task in (capturer_task, transcriber_task):
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Broadcastify Transcriber", lifespan=lifespan)


# ── REST API ──────────────────────────────────────────────────────────────────

@app.get("/api/channels", response_model=list[ChannelResponse])
async def list_channels():
    channels = await db.get_channels()
    return [ChannelResponse(**ch) for ch in channels]


@app.get("/api/transmissions", response_model=TransmissionListResponse)
async def list_transmissions(
    page:       int            = Query(1, ge=1),
    limit:      int            = Query(50, ge=1, le=200),
    channel_id: Optional[str] = Query(None),
    search:     Optional[str] = Query(None),
    date_from:  Optional[str] = Query(None),
    date_to:    Optional[str] = Query(None),
):
    df = datetime.fromisoformat(date_from) if date_from else None
    # If date_to is a plain date (YYYY-MM-DD), extend to end of day
    if date_to:
        dt = datetime.fromisoformat(
            date_to + "T23:59:59" if "T" not in date_to else date_to
        )
    else:
        dt = None

    transmissions, total = await db.get_transmissions(
        page=page,
        limit=limit,
        channel_id=channel_id,
        search=search,
        date_from=df,
        date_to=dt,
    )
    return TransmissionListResponse(
        transmissions=[TransmissionResponse.model_validate(t) for t in transmissions],
        total=total,
        page=page,
        limit=limit,
    )


@app.get("/api/transmissions/{tx_id}", response_model=TransmissionResponse)
async def get_transmission(tx_id: int):
    tx = await db.get_transmission(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transmission not found")
    return TransmissionResponse.model_validate(tx)


@app.get("/api/stats", response_model=StatsResponse)
async def get_stats():
    stats = await db.get_stats()
    return StatsResponse(**stats)


@app.get("/audio/{filename}")
async def serve_audio(filename: str):
    config = get_config()
    # Sanitize: strip any path separators to prevent traversal
    safe_name = Path(filename).name
    filepath  = config.audio_dir / safe_name
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    mime = "audio/wav" if filepath.suffix.lower() == ".wav" else "audio/mpeg"
    return FileResponse(filepath, media_type=mime)


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        stats = await db.get_stats()
        await websocket.send_json({"type": "connected", "data": stats})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)


# ── Frontend ──────────────────────────────────────────────────────────────────

@app.get("/")
async def index():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        async with aiofiles.open(index_file, "r") as f:
            content = await f.read()
        return HTMLResponse(content)
    return HTMLResponse("<h1>Frontend not found</h1>", status_code=404)


# Mount static files (JS/CSS) — must be after specific routes
if FRONTEND_DIR.exists():
    app.mount(
        "/static",
        StaticFiles(directory=str(FRONTEND_DIR / "static")),
        name="static",
    )
