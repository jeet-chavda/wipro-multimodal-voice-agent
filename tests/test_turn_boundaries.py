"""Realistic-duration PCM and adversarial sequences of Gemini Live events."""
import asyncio
from math import pi, sin
from struct import pack

import pytest
from google.genai import types

from backend.media import HEADER, OUTPUT, PCM_BYTES, VoiceActivity
from backend.session import Session

QUIET = bytes(PCM_BYTES)
# A voiced harmonic signal, with a quieter variant for word tails.
VOICE = pack("<320h", *(int(2400 * sin(2 * pi * 180 * i / 16000) +
                            550 * sin(2 * pi * 360 * i / 16000)) for i in range(320)))
TAIL = pack("<320h", *(int(430 * sin(2 * pi * 180 * i / 16000)) for i in range(320)))


class Provider:
    def __init__(self):
        self.starts = self.ends = self.pcm = 0

    async def send_realtime_input(self, **message):
        self.starts += "activity_start" in message
        self.ends += "activity_end" in message
        self.pcm += "audio" in message


class Conversation:
    def __init__(self, mode):
        self.provider = Provider()
        self.session = Session(None, self.provider, "test-fixture", mode)
        self.seq = 0

    async def speak(self, pcm, duration_ms):
        for _ in range(duration_ms // 20):
            await self.session.send_audio(self.seq, pcm)
            self.seq += 1

    async def utterance(self):
        await self.speak(VOICE, 260)
        await self.speak(QUIET, 560)

    def provider_content(self, sample=None, **fields):
        if sample is not None:
            fields["model_turn"] = types.Content(parts=[types.Part(inline_data=types.Blob(
                mime_type="audio/pcm;rate=24000", data=pack("<h", sample),
            ))])
        self.session.handle_content(types.LiveServerContent(**fields))

    def output(self):
        results = []
        while not self.session.out.empty():
            _, _, payload = self.session.out.get_nowait()
            if isinstance(payload, bytes):
                _, kind, _, epoch = HEADER.unpack_from(payload)
                assert kind == OUTPUT
                results.append(("pcm", epoch, payload[HEADER.size:]))
            elif payload["type"] != "audio_ack":
                results.append((payload["type"], payload["epoch"], payload))
        return results

    @staticmethod
    def signals(events, kind):
        return [payload for event, _, payload in events if event == kind]


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_natural_clause_pauses_stay_in_one_turn(mode):
    async def run():
        call = Conversation(mode)
        # Drain telemetry as the live writer would during a longer sentence.
        events = []
        for _ in range(5):
            await call.speak(VOICE, 360)
            await call.speak(TAIL, 80)
            await call.speak(QUIET, 380)
            events += call.output()
        assert len(call.signals(events, "speech_start")) == 1
        assert not call.signals(events, "speech_end")
        await call.speak(QUIET, 180)
        assert len(call.signals(call.output(), "speech_end")) == 1
        assert call.provider.starts == call.provider.ends == int(mode == "optimized")
        if mode == "baseline":
            assert call.provider.pcm == call.seq

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_resuming_before_model_output_requires_no_ack(mode):
    async def run():
        call = Conversation(mode)
        await call.utterance()
        call.output()
        await call.speak(VOICE, 220)
        start = call.signals(call.output(), "speech_start")[0]
        assert start["cancelling"] is False
        await call.speak(QUIET, 540)
        call.provider_content(22, turn_complete=True)
        events = call.output()
        assert ("pcm", 2, pack("<h", 22)) in events
        assert not call.signals(events, "interrupted")

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
@pytest.mark.parametrize("boundary", ["ack", "terminal", "generation", "waiting"])
def test_observed_barge_in_drops_stale_pcm_and_recovers_with_different_markers(mode, boundary):
    async def run():
        call = Conversation(mode)
        await call.utterance()
        call.provider_content(11)  # This generation has begun and may still be playing.
        call.output()
        await call.speak(VOICE, 220)
        start = call.signals(call.output(), "speech_start")[0]
        assert start["cancelling"] is True
        await call.speak(QUIET, 560)
        call.provider_content(999)
        fields = {
            "ack": {"interrupted": True},
            "terminal": {"turn_complete": True},
            "generation": {"generation_complete": True},
            "waiting": {"waiting_for_input": True},
        }[boundary]
        call.provider_content(**fields)
        if boundary in ("ack", "generation"):
            call.provider_content(turn_complete=True)
        call.provider_content(22)
        if boundary == "terminal":
            call.provider_content(interrupted=True)  # Late ack must not flush the new audio.
        call.provider_content(turn_complete=True)
        events = call.output()
        assert [(epoch, pcm) for kind, epoch, pcm in events if kind == "pcm"] == [(2, pack("<h", 22))]
        assert bool(call.signals(events, "interrupted")) == (boundary in ("ack", "terminal"))

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_missing_boundary_drops_ambiguous_reply_without_ending_session(mode):
    async def run():
        call = Conversation(mode)
        await call.utterance()
        call.provider_content(11)
        call.output()
        await call.utterance()
        call.provider_content(998)
        assert not call.signals(call.output(), "pcm")
        await call.utterance()
        call.provider_content(999, turn_complete=True)
        assert not call.signals(call.output(), "pcm")
        await call.utterance()
        call.provider_content(44, turn_complete=True)
        assert ("pcm", 4, pack("<h", 44)) in call.output()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_minutes_of_contiguous_audio_and_multiple_turns_keep_one_session(mode):
    async def run():
        call = Conversation(mode)
        session_id = call.session.id
        for turn in range(1, 151):
            await call.speak(VOICE, 440)
            await call.speak(QUIET, 320)
            await call.speak(VOICE, 320)
            await call.speak(QUIET, 600)
            call.provider_content(turn, generation_complete=True)
            call.provider_content(turn_complete=True)
            events = call.output()
            assert len(call.signals(events, "speech_start")) == 1
            assert ("pcm", turn, pack("<h", turn)) in events
            assert call.session.id == session_id
        assert call.seq * 20 >= 240_000
        assert call.provider.starts == call.provider.ends == (150 if mode == "optimized" else 0)
        assert call.session.response == "idle"

    asyncio.run(run())


def test_late_native_input_uses_its_audio_offset_and_interrupted_output_is_dropped():
    async def run():
        call = Conversation("baseline")
        call.session.transcription = True
        await call.utterance()
        call.provider_content(11, output_transcription=types.Transcription(text="first"))
        call.output()
        await call.speak(VOICE, 200)
        call.output()
        call.provider_content(
            input_transcription=types.Transcription(text="first question", start_offset="0.2s", finished=True),
            output_transcription=types.Transcription(text="stale output", finished=True),
        )
        events = call.output()
        assert call.signals(events, "user_transcript")[0] == {
            "version": 1, "type": "user_transcript", "epoch": 1,
            "text": "first question", "interim": False, "finished": True,
        }
        assert not call.signals(events, "transcription")

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
def test_recognized_greeting_does_not_shorten_endpoint_during_a_pause(mode):
    async def run():
        call = Conversation(mode)
        call.session.transcription = True
        for sequence in range(16):
            await call.session.send_audio(sequence, VOICE)
        call.provider_content(input_transcription=types.Transcription(text="Hello!", finished=True))
        for sequence in range(16, 34):
            await call.session.send_audio(sequence, QUIET)
        assert not call.signals(call.output(), "speech_end")
        for sequence in range(34, 65):
            await call.session.send_audio(sequence, VOICE)
        for sequence in range(65, 91):
            await call.session.send_audio(sequence, QUIET)
        assert len(call.signals(call.output(), "speech_end")) == 1

    asyncio.run(run())
