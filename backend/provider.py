"""Single native Gemini Live session per browser connection."""
from contextlib import asynccontextmanager

from dotenv import dotenv_values
from google import genai
from google.genai import types

from backend.gemini_smoke import DEFAULT_MODEL, ENV_FILE, LIVE_MODELS


class LiveUnavailable(Exception):
    """A user-facing explanation that contains no provider payload."""


@asynccontextmanager
async def connect_live(mode, transcription=False, handle=None):
    settings = dotenv_values(ENV_FILE, interpolate=False)
    key = (settings.get("GEMINI_API_KEY") or "").strip()
    model = (settings.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if not key or model not in LIVE_MODELS:
        raise LiveUnavailable("Set a free-tier Gemini key and supported model in the local .env.")
    optimized = mode == "optimized"
    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL) if model == "gemini-4-live" else None,
        input_audio_transcription=types.AudioTranscriptionConfig() if transcription else None,
        output_audio_transcription=types.AudioTranscriptionConfig() if transcription else None,
        system_instruction=(
            "You are a voice assistant. Answer from the conversation and current camera view. "
            "Be concise unless asked for more detail. Say when you cannot see something clearly."
        ),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=True if optimized else None,
                prefix_padding_ms=None if optimized else 160,
                silence_duration_ms=None if optimized else 560,
            ),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_AUDIO_ACTIVITY_AND_ALL_VIDEO,
        ),
        session_resumption=types.SessionResumptionConfig(handle=handle),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if optimized else None,
    )
    async with genai.Client(
        api_key=key, enterprise=False,
        http_options=types.HttpOptions(api_version="v1beta", base_url="https://generativelanguage.googleapis.com"),
    ).aio as client:
        async with client.live.connect(model=model, config=config) as session:
            if session.setup_complete is None:
                raise LiveUnavailable("Gemini Live did not confirm session setup.")
            yield model, session
