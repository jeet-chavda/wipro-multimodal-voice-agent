from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from backend.protocol import MAX_CONTROL_BYTES, PROTOCOL_VERSION, parse_control

MODE = "mock"


async def run_mock_session(websocket: WebSocket) -> None:
    """Acknowledge transport messages for the lifetime of one socket."""
    session = {"version": PROTOCOL_VERSION, "mode": MODE, "session_id": uuid4().hex}
    await websocket.accept()
    try:
        await websocket.send_json({"type": "ready", **session})
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:
                await websocket.close(code=1003)
                return
            if len(text.encode("utf-8")) > MAX_CONTROL_BYTES:
                await websocket.close(code=1009)
                return
            control = parse_control(text)
            if control == "ping":
                await websocket.send_json({"type": "pong", **session})
            elif control == "stop":
                await websocket.close(code=1000)
                return
            else:
                await websocket.close(code=1008)
                return
    except WebSocketDisconnect:
        return
