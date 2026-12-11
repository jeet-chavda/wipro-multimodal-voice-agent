from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.mock import MODE, run_mock_session
from backend.session import run_live

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"

app = FastAPI(title="Wipro Multimodal Voice Agent", docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


@app.get("/smoke.js", include_in_schema=False)
async def smoke_script() -> FileResponse:
    return FileResponse(FRONTEND / "smoke.js", media_type="text/javascript")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "mode": MODE}


def same_origin(websocket: WebSocket) -> bool:
    scheme = "https" if websocket.url.scheme == "wss" else "http"
    origin = f"{scheme}://{websocket.headers['host']}"
    return websocket.headers.getlist("origin") == [origin]


@app.websocket("/ws")
async def websocket_smoke(websocket: WebSocket) -> None:
    if not same_origin(websocket):
        await websocket.close(code=1008)
        return
    await run_mock_session(websocket)


@app.websocket("/live")
async def websocket_live(websocket: WebSocket) -> None:
    if not same_origin(websocket):
        await websocket.close(code=1008)
        return
    await run_live(websocket)
