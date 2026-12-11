import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO
from struct import pack

import pytest
from fastapi.testclient import TestClient
from google.genai import types
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from backend.app import app
from backend import session
from backend.media import AUDIO, HEADER, OUTPUT, PCM_BYTES, VIDEO, VoiceActivity, Vision, describe_jpeg, frame, parse_media

VOICE = pack("<320h", *([1200, -1200] * 160))
QUIET = bytes(PCM_BYTES)
ORIGIN = "http://127.0.0.1:8000"
WS = "ws://127.0.0.1:8000/live"


def jpeg(size, color):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def test_versioned_media_format_and_payload_validation():
    assert parse_media(frame(AUDIO, 0, 0, VOICE)) == (AUDIO, 0, VOICE)
    data = jpeg((32, 24), "red")
    assert parse_media(frame(VIDEO, 9, 0, data)) == (VIDEO, 9, data)
    for invalid in (b"", frame(AUDIO, 1, 2, VOICE), frame(AUDIO, 0, 0, VOICE[:-1]), frame(VIDEO, 9, 0, VOICE)):
        with pytest.raises(ValueError):
            parse_media(invalid)


def test_vad_retains_pre_roll_and_known_endpoint():
    vad = VoiceActivity(silence_ms=200)
    for index in range(8):
        assert vad.push(index, QUIET) == (None, ())
    assert vad.push(8, VOICE) == (None, ())
    transition, packets = vad.push(9, VOICE)
    assert transition == "start"
    assert packets == (QUIET,) * 6 + (VOICE, VOICE)
    for index in range(10, 19):
        assert vad.push(index, QUIET) == (None, (QUIET,))
    assert vad.push(19, QUIET) == ("end", (QUIET,))
    assert vad.last_voice == 9


def test_vision_is_rate_limited_adaptive_and_refreshes_static_scenes():
    red, blue = jpeg((640, 480), "red"), jpeg((640, 480), "blue")
    vision = Vision(adaptive=True)
    vision.add(0, red, describe_jpeg(red))
    assert vision.due(0) == red
    vision.add(.6, blue, describe_jpeg(blue))
    assert vision.due(.9, prioritize=True) is None
    assert vision.due(1) == blue
    vision.add(1.1, blue, describe_jpeg(blue))
    assert vision.due(2) is None
    vision.add(3.4, blue, describe_jpeg(blue))
    assert vision.due(3.5) == blue
    assert vision.sent == 3
    assert describe_jpeg(jpeg((641, 12), "red")) is None
    assert describe_jpeg(b"\xff\xd8invalid\xff\xd9") is None


@pytest.fixture
def fake_live(monkeypatch):
    class FakeLive:
        def __init__(self):
            self.responses = asyncio.Queue()
            self.turn = 0
            self.audio_received = 0

        def publish(self, **data):
            self.responses.put_nowait(types.LiveServerMessage(server_content=types.LiveServerContent(**data)))

        def audio(self, value):
            self.publish(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(
                data=pack("<h", value), mime_type="audio/pcm;rate=24000",
            ))]))

        async def send_realtime_input(self, **fields):
            if "audio" in fields:
                self.audio_received += 1
            if "activity_start" in fields and self.turn == 1:
                self.audio(777)
                self.publish(interrupted=True)
                self.audio(888)
                self.publish(turn_complete=True)
            if "activity_end" in fields:
                self.turn += 1
                self.audio(self.turn)
                if self.turn > 1:
                    self.publish(turn_complete=True)

        async def receive(self):
            while True:
                response = await self.responses.get()
                yield response
                if response.server_content.turn_complete:
                    return

    provider = FakeLive()

    @asynccontextmanager
    async def connect(mode, transcription):
        assert mode == "optimized"
        yield "offline-fixture", provider

    monkeypatch.setattr(session, "connect_live", connect)
    monkeypatch.setattr(session, "VoiceActivity", lambda: VoiceActivity(silence_ms=200))
    return provider


def test_live_session_rejects_foreign_origin_and_requires_opt_in(fake_live):
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(WS, headers={"origin": "http://other.example"}):
                pass
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as websocket:
            websocket.send_json({"version": 1, "type": "start", "mode": "optimized", "free_tier": False})
            assert websocket.receive_json()["type"] == "error"


def test_live_turns_preserve_epoch_and_drop_old_provider_audio(fake_live):
    with TestClient(app) as client:
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as websocket:
            websocket.send_json({"version": 1, "type": "start", "mode": "optimized", "free_tier": True})
            assert websocket.receive_json()["model"] == "offline-fixture"
            for seq in range(12):
                websocket.send_bytes(frame(AUDIO, seq, 0, VOICE if seq < 2 else QUIET))
            speech = websocket.receive_json()
            assert speech["type"] == "speech_start" and speech["epoch"] == 1
            while (event := websocket.receive_json())["type"] == "audio_ack":
                pass
            assert event["type"] == "speech_end"
            while (message := websocket.receive()).get("text"):
                assert json.loads(message["text"])["type"] in {"audio_ack", "timing"}
            audio = message["bytes"]
            assert HEADER.unpack_from(audio)[1:] == (OUTPUT, 0, 1)
            assert audio[HEADER.size:] == pack("<h", 1)

            for seq in range(12, 24):
                websocket.send_bytes(frame(AUDIO, seq, 0, VOICE if seq < 14 else QUIET))
            while (speech := websocket.receive_json())["type"] == "audio_ack":
                pass
            assert speech["type"] == "speech_start" and speech["cancelling"]
            acknowledgments = []
            while True:
                event = websocket.receive()
                if event.get("bytes"):
                    second_audio = event["bytes"]
                    break
                acknowledgments.append(event["text"])
            assert any('"interrupted"' in event for event in acknowledgments)
            assert HEADER.unpack_from(second_audio)[1:] == (OUTPUT, 1, 2)
            assert second_audio[HEADER.size:] == pack("<h", 2)
            assert fake_live.audio_received == 24
            websocket.send_text('{"version":1,"type":"stop"}')
            while websocket.receive()["type"] != "websocket.close":
                pass


def test_provider_goaway_resumes_only_at_idle_checkpoint():
    async def run():
        requested = []

        class Expiring:
            async def receive(self):
                yield types.LiveServerMessage(session_resumption_update=types.LiveServerSessionResumptionUpdate(
                    new_handle="local-test-checkpoint", resumable=True,
                ))
                yield types.LiveServerMessage(go_away=types.LiveServerGoAway())

        class Resumed:
            async def receive(self):
                await asyncio.Event().wait()
                yield

        resumed = Resumed()

        async def reconnect(handle):
            requested.append(handle)
            return resumed

        current = session.Session(None, Expiring(), "offline-fixture", "optimized", reconnect=reconnect)
        task = asyncio.create_task(current.receive_provider())
        try:
            _, _, event = await asyncio.wait_for(current.out.get(), 1)
            assert event["type"] == "resumed"
            assert requested == ["local-test-checkpoint"]
            assert current.provider is resumed
            assert current.resume_handle is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_audio_sequence_gap_closes_without_forwarding_bad_packet(fake_live):
    with TestClient(app) as client:
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as websocket:
            websocket.send_json({"version": 1, "type": "start", "mode": "optimized", "free_tier": True})
            assert websocket.receive_json()["type"] == "ready"
            websocket.send_bytes(frame(AUDIO, 1, 0, VOICE))
            assert websocket.receive_json()["type"] == "error"
            with pytest.raises(WebSocketDisconnect) as closed:
                websocket.receive_bytes()
            assert closed.value.code == 1008
            assert fake_live.audio_received == 0


def test_session_bounds_and_replaces_video_before_analysis():
    class Browser:
        calls = 0

        async def receive(self):
            sequence = self.calls
            self.calls += 1
            if sequence == 4:
                return {"type": "websocket.disconnect"}
            return {"type": "websocket.receive", "bytes": frame(VIDEO, sequence, 0, data)}

    data = jpeg((32, 24), "red")
    current = session.Session(Browser(), None, "offline-fixture", "optimized")
    asyncio.run(current.read_browser())
    assert current.frames.qsize() == 1
    assert current.vision.received == 4
    assert current.vision.replaced == 3


def test_audio_queue_saturation_closes_instead_of_discarding_audio():
    class Browser:
        calls = 0

        async def receive(self):
            sequence = self.calls
            self.calls += 1
            return {"type": "websocket.receive", "bytes": frame(AUDIO, sequence, 0, QUIET)}

    current = session.Session(Browser(), None, "offline-fixture", "optimized")
    with pytest.raises(session.SessionClosed) as failure:
        asyncio.run(current.read_browser())
    assert failure.value.code == 1013
    assert current.audio.qsize() == current.audio.maxsize


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_delayed_setup_and_congested_upstream_resume_in_order(monkeypatch, mode):
    from threading import Event

    connecting = Event()
    entered = Event()
    first_send = Event()
    release_send = Event()
    finished = []

    class Provider:
        async def send_realtime_input(self, **fields):
            if not finished:
                first_send.set()
                assert await asyncio.to_thread(release_send.wait, 3)
            if "audio" in fields:
                finished.append(fields["audio"].data)

        async def receive(self):
            await asyncio.Event().wait()
            yield

    @asynccontextmanager
    async def connect(config, transcription):
        assert config == mode
        connecting.set()
        assert await asyncio.to_thread(entered.wait, 3)
        yield "offline-delayed", Provider()

    monkeypatch.setattr(session, "connect_live", connect)
    with TestClient(app) as client:
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as websocket:
            websocket.send_json({"version": 1, "type": "start", "mode": mode, "free_tier": True})
            assert connecting.wait(3)
            assert not first_send.is_set()
            entered.set()
            ready = websocket.receive_json()
            assert ready["type"] == "ready" and ready["audio_window"] == 8
            packets = [pack("<320h", *([1200 + seq, -1200 - seq] * 160)) for seq in range(9)]
            for seq in range(ready["audio_window"]):
                websocket.send_bytes(frame(AUDIO, seq, 0, packets[seq]))
            assert first_send.wait(3)
            assert not finished
            release_send.set()
            acks = []
            while len(acks) < 2:
                event = websocket.receive_json()
                if event["type"] == "audio_ack":
                    acks.append(event["seq"])
            websocket.send_bytes(frame(AUDIO, 8, 0, packets[8]))
            assert websocket.receive_json() == {"version": 1, "type": "audio_ack", "seq": 8}
            assert acks == [2, 5]
            assert finished == packets
            websocket.send_json({"version": 1, "type": "stop"})
            with pytest.raises(WebSocketDisconnect):
                websocket.receive_json()


def test_large_jpeg_reassembles_with_interleaved_pcm():
    from backend.media import JPEG_END, JPEG_MORE, MAX_JPEG_CHUNK

    buffer = BytesIO()
    # A detailed JPEG is large enough to have tripped the old browser's 32,000-byte cutoff.
    noise = Image.effect_noise((640, 480), 60).convert("RGB")
    noise.save(buffer, "JPEG", quality=85)
    data = buffer.getvalue()
    assert len(data) > 32000

    class Browser:
        def __init__(self):
            self.messages = iter([
                item
                for index, start in enumerate(range(0, len(data), MAX_JPEG_CHUNK))
                for item in (
                    frame(AUDIO, index, 0, VOICE),
                    frame(JPEG_END if start + MAX_JPEG_CHUNK >= len(data) else JPEG_MORE,
                          0, 0, data[start:start + MAX_JPEG_CHUNK]),
                )
            ])

        async def receive(self):
            packet = next(self.messages, None)
            if packet is None:
                return {"type": "websocket.disconnect"}
            return {"type": "websocket.receive", "bytes": packet}

    current = session.Session(Browser(), None, "offline-fixture", "optimized")
    asyncio.run(current.read_browser())
    assert current.vision.received == 1
    assert current.frames.get_nowait()[1] == data
    assert current.audio.qsize() > 3


def test_live_transport_module_is_served_as_javascript():
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/assets/media-transport.mjs")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]


def test_camera_resume_replaces_an_abandoned_partial_jpeg():
    from backend.media import JPEG_END, JPEG_MORE

    data = jpeg((32, 24), "red")

    class Browser:
        packets = iter([frame(JPEG_MORE, 0, 0, data[:50]), frame(JPEG_END, 1, 0, data)])

        async def receive(self):
            packet = next(self.packets, None)
            return {"type": "websocket.receive", "bytes": packet} if packet else {"type": "websocket.disconnect"}

    current = session.Session(Browser(), None, "offline-fixture", "optimized")
    asyncio.run(current.read_browser())
    assert current.vision.received == 1
    assert current.frames.get_nowait()[1] == data


def test_vision_uses_fresh_changes_and_preserves_refresh():
    red, blue = jpeg((64, 48), "red"), jpeg((64, 48), "blue")
    vision = Vision(adaptive=True)
    vision.add(0, red, describe_jpeg(red))
    assert vision.due(0) == red
    vision.add(0.2, blue, describe_jpeg(blue))
    vision.add(0.95, red, describe_jpeg(red))
    assert vision.due(1.01) is None
    vision.add(1.11, blue, describe_jpeg(blue))
    assert vision.due(1.12) == blue
    assert vision.last_age_ms == 10
