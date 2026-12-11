import asyncio
import json
import sys
from contextlib import asynccontextmanager

import pytest
from google.genai import errors, live

from backend import gemini_smoke

FAKE_KEY = "unit-test-value"


@pytest.mark.parametrize("mime", ["audio/pcm;rate=24000", "application/octet-stream"])
def test_installed_sdk_serializes_live_turn_and_decodes_response(monkeypatch, mime):
    sent = []
    responses = iter([
        {"setupComplete": {"sessionId": "test-session"}},
        {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": mime, "data": "AAE="}}]}}},
        {"serverContent": {"turnComplete": True, "interactionStatus": "IDLE"}},
    ])

    class LocalWebSocket:
        async def send(self, message):
            sent.append(json.loads(message))

        async def recv(self, *, decode):
            assert decode is False
            return json.dumps(next(responses)).encode()

    @asynccontextmanager
    async def connect(uri, *, additional_headers, **kwargs):
        assert uri == "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        assert additional_headers["x-goog-api-key"] == FAKE_KEY
        yield LocalWebSocket()

    monkeypatch.setattr(live, "ws_connect", connect)
    if mime.startswith("audio/pcm"):
        elapsed, size = asyncio.run(gemini_smoke.check_audio(FAKE_KEY, gemini_smoke.DEFAULT_MODEL))
        assert elapsed >= 0
        assert size == 2
    else:
        with pytest.raises(gemini_smoke.SmokeFailure, match="no complete PCM16"):
            asyncio.run(gemini_smoke.check_audio(FAKE_KEY, gemini_smoke.DEFAULT_MODEL))

    assert len(sent) == 2
    assert sent[0]["setup"]["model"] == "models/gemini-4-live"
    assert sent[0]["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert sent[1] == {"realtime_input": {"text": gemini_smoke.PROMPT}}


@pytest.mark.parametrize("opt_in", [False, True])
def test_missing_opt_in_or_key_stops_before_client_creation(monkeypatch, tmp_path, capsys, opt_in):
    def unexpected_client(**kwargs):
        pytest.fail("Unexpected Google SDK client creation")

    monkeypatch.setattr(gemini_smoke.genai, "Client", unexpected_client)
    monkeypatch.setattr(gemini_smoke, "ENV_FILE", tmp_path / ".env")
    args = ["gemini_smoke"]
    if opt_in:
        args.append("--confirm-free-tier")
    monkeypatch.setattr(sys, "argv", args)
    assert gemini_smoke.main() == 2
    assert ("Set GEMINI_API_KEY" if opt_in else "Opt in") in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "detail", "diagnostic"),
    [(429, "", "quota blocker"), (403, "", "access"), (404, "", "Model or Live endpoint unavailable"),
     (1008, "model is not found", "Model or Live endpoint unavailable"), (1011, "Quota exceeded", "quota blocker")],
)
def test_reports_provider_blockers_without_leaking_error_details(monkeypatch, tmp_path, capsys, status, detail, diagnostic):
    async def rejected(api_key, model):
        assert api_key == FAKE_KEY
        assert model == "gemini-3.8-live"
        raise errors.APIError(status, f"{detail} {api_key}")

    dotenv = tmp_path / ".env"
    dotenv.write_text(f"GEMINI_API_KEY={FAKE_KEY}\nGEMINI_MODEL=gemini-3.8-live\n")
    monkeypatch.setattr(gemini_smoke, "ENV_FILE", dotenv)
    monkeypatch.setattr(gemini_smoke, "check_audio", rejected)
    monkeypatch.setattr(sys, "argv", ["gemini_smoke", "--confirm-free-tier"])
    assert gemini_smoke.main() == 1
    output = capsys.readouterr().err
    assert "model=gemini-3.8-live" in output
    assert diagnostic in output
    assert FAKE_KEY not in output
