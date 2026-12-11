"""Run one opt-in Gemini Live turn from a free-tier project."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path
from time import perf_counter

from dotenv import dotenv_values
from google import genai
from google.genai import errors, types
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
DEFAULT_MODEL = "gemini-4-live"
LIVE_MODELS = (DEFAULT_MODEL, "gemini-3.8-live", "gemini-3.1-flash-live-preview")
PROMPT = "Say 'Hello from the Wipro connectivity check' aloud in one short sentence."
TIMEOUT_SECONDS = 20


class SmokeFailure(Exception):
    """An expected failure with a message safe to print."""


async def check_audio(api_key: str, model: str) -> tuple[float, int]:
    config = types.LiveConnectConfig(response_modalities=[types.Modality.AUDIO])
    async with asyncio.timeout(TIMEOUT_SECONDS):
        async with genai.Client(
            api_key=api_key,
            enterprise=False,
            http_options=types.HttpOptions(
                api_version="v1beta",
                base_url="https://generativelanguage.googleapis.com",
            ),
        ).aio as client:
            async with client.live.connect(model=model, config=config) as session:
                if session.setup_complete is None:
                    raise SmokeFailure("Gemini did not acknowledge Live session setup.")
                requested_at = perf_counter()
                await session.send_realtime_input(text=PROMPT)
                first_audio_ms = None
                audio_bytes = 0
                async for response in session.receive():
                    content = response.server_content
                    if content is None:
                        continue
                    if content.interrupted:
                        raise SmokeFailure("Gemini interrupted the smoke-test turn.")
                    if content.model_turn:
                        for part in content.model_turn.parts or []:
                            blob = part.inline_data
                            if blob and blob.data and (blob.mime_type or "").split(";", 1)[0] == "audio/pcm":
                                if first_audio_ms is None:
                                    first_audio_ms = (perf_counter() - requested_at) * 1000
                                audio_bytes += len(blob.data)
                if first_audio_ms is not None and audio_bytes % 2 == 0:
                    return first_audio_ms, audio_bytes
                raise SmokeFailure("Gemini sent no complete PCM16 audio response for the test turn.")


def provider_failure(code: int | None, detail: str = "") -> str:
    # Inspect close reasons locally because the SDK can surface them as 1008 or 1011.
    # Provider error text may include request details, so return only fixed messages.
    detail = detail.lower()
    if code == 429 or any(word in detail for word in ("resource_exhausted", "quota", "rate limit")):
        return "Rate limit or quota blocker (429 or equivalent). Check free-tier quota in AI Studio."
    if code == 404 or any(word in detail for word in ("not_found", "not found", "not supported", "unsupported model")):
        return "Model or Live endpoint unavailable (404 or equivalent). Check model access and v1beta support."
    if code in (401, 402, 403) or any(word in detail for word in ("permission", "api key", "api_key", "billing")):
        return "Authentication, access, or billing restriction. Check the key's free-tier project in AI Studio."
    if type(code) is int and 100 <= code <= 4999:
        return f"Gemini rejected or closed the connection (status {code})."
    return "Gemini rejected or closed the connection."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-free-tier",
        action="store_true",
        help="Send one live test request with a key from a free-tier project with billing disabled.",
    )
    if not parser.parse_args().confirm_free_tier:
        print("BLOCKED: Opt in with --confirm-free-tier after verifying that project billing is disabled.", file=sys.stderr)
        return 2

    try:
        settings = dotenv_values(ENV_FILE, interpolate=False)
    except (OSError, UnicodeError):
        print("BLOCKED: Could not read the local .env file.", file=sys.stderr)
        return 2
    api_key = (settings.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        print("BLOCKED: Set GEMINI_API_KEY in the local .env file.", file=sys.stderr)
        return 2
    model = (settings.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if model not in LIVE_MODELS:
        print(f"BLOCKED: GEMINI_MODEL must be one of {', '.join(LIVE_MODELS)}.", file=sys.stderr)
        return 2

    try:
        first_audio_ms, audio_bytes = asyncio.run(check_audio(api_key, model))
    except SmokeFailure as exc:
        failure = str(exc)
    except TimeoutError:
        failure = f"Gemini Live timed out after {TIMEOUT_SECONDS} seconds."
    except errors.APIError as exc:
        failure = provider_failure(exc.code, str(exc.details))
    except InvalidStatus as exc:
        body = bytes(exc.response.body or b"").decode("utf-8", errors="replace")
        failure = provider_failure(exc.response.status_code, body)
    except ConnectionClosed as exc:
        failure = provider_failure(exc.rcvd.code, exc.rcvd.reason) if exc.rcvd else provider_failure(None)
    except (OSError, WebSocketException):
        failure = "Could not establish or maintain the Gemini Live WebSocket connection."
    except Exception:
        failure = "The installed SDK could not complete the Gemini Live request."
    else:
        print(f"PASS model={model} request_to_first_audio_ms={first_audio_ms:.1f} audio_bytes={audio_bytes}")
        return 0

    print(f"FAIL model={model}: {failure}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())
