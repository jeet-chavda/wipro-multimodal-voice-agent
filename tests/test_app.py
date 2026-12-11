import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import app

ORIGIN = "http://127.0.0.1:8000"
WS_URL = "ws://127.0.0.1:8000/ws"
HEADERS = {"origin": ORIGIN}


@pytest.fixture
def client():
    with TestClient(app, base_url=ORIGIN) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "mode": "mock"}


def test_same_origin_ui(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Mock mode" in page.text
    assert 'src="/smoke.js"' in page.text
    assert client.get("/smoke.js").status_code == 200
    assert client.get("/.env").status_code == 404


def test_non_loopback_host_is_denied(client):
    assert client.get("/health", headers={"host": "other.example"}).status_code == 400


def test_websocket_round_trip_and_stop(client):
    with client.websocket_connect(WS_URL, headers=HEADERS.copy()) as websocket:
        ready = websocket.receive_json()
        assert ready == {"type": "ready", "mode": "mock", "version": 1, "session_id": ready["session_id"]}
        assert ready["session_id"]
        websocket.send_json({"type": "ping", "version": 1})
        assert websocket.receive_json() == {**ready, "type": "pong"}
        websocket.send_json({"type": "stop", "version": 1})
        with pytest.raises(WebSocketDisconnect) as failure:
            websocket.receive_json()
        assert failure.value.code == 1000


def test_disconnect_and_reconnect_creates_new_session(client):
    with client.websocket_connect(WS_URL, headers=HEADERS.copy()) as websocket:
        first_id = websocket.receive_json()["session_id"]
    with client.websocket_connect(WS_URL, headers=HEADERS.copy()) as websocket:
        assert websocket.receive_json()["session_id"] != first_id


@pytest.mark.parametrize("headers", [{}, {"origin": "http://other.example"}, {"origin": "http://localhost:8000"}])
def test_websocket_requires_same_origin(client, headers):
    with pytest.raises(WebSocketDisconnect) as failure:
        with client.websocket_connect(WS_URL, headers=headers.copy()):
            pytest.fail("Unexpected upgrade")
    assert failure.value.code == 1008


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ("not JSON", 1008),
        ('{"version":2,"type":"ping"}', 1008),
        ('{"version":true,"type":"ping"}', 1008),
        ('{"version":1,"type":"audio"}', 1008),
        ('{"version":1,"type":"ping","extra":true}', 1008),
        ("é" * 129, 1009),
        (b"binary input", 1003),
    ],
)
def test_invalid_websocket_control_is_rejected(client, payload, code):
    with client.websocket_connect(WS_URL, headers=HEADERS.copy()) as websocket:
        websocket.receive_json()
        if isinstance(payload, bytes):
            websocket.send_bytes(payload)
        else:
            websocket.send_text(payload)
        with pytest.raises(WebSocketDisconnect) as failure:
            websocket.receive_json()
        assert failure.value.code == code
