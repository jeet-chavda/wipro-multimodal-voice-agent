"""Bounded, independently scheduled browser and Gemini streams."""
import asyncio
import json
from collections import deque
from contextlib import AsyncExitStack
from itertools import count
from time import monotonic
from uuid import uuid4

from fastapi import WebSocketDisconnect
from google.genai import errors, types
from websockets.exceptions import InvalidStatus

from backend.gemini_smoke import provider_failure
from backend.media import (
    AUDIO, VIDEO, OUTPUT, HEADER, JPEG_MORE, JPEG_END, MAX_JPEG,
    VoiceActivity, Vision, describe_jpeg, frame, parse_media,
)
from backend.protocol import MAX_CONTROL_BYTES, parse_control
from backend.provider import LiveUnavailable, connect_live


AUDIO_WINDOW = 8
AUDIO_ACK_INTERVAL = 3


class SessionClosed(Exception):
    def __init__(self, message, code=1011):
        super().__init__(message)
        self.code = code


class Session:
    def __init__(self, websocket, provider, model, mode, transcription=False, reconnect=None):
        self.websocket = websocket
        self.provider = provider
        self.model = model
        self.mode = mode
        self.transcription = transcription
        self.reconnect = reconnect
        self.resume_handle = None
        self.resume_requested = False
        self.provider_lock = asyncio.Lock()
        self.id = uuid4().hex
        self.audio = asyncio.Queue(maxsize=25)
        self.frames = asyncio.Queue(maxsize=1)
        self.out = asyncio.PriorityQueue(maxsize=64)
        self.order = count()
        self.pcm_sequence = count()
        self.vad = VoiceActivity()
        self.vision = Vision(mode == "optimized")
        self.epoch = 0
        self.response = "idle"
        self.previous = None
        self.cancelling_epoch = None
        self.cancel_dispatched_at = None
        self.invalidated_epoch = None
        self.late_interrupt = None
        self.tokens = {}
        self.max_audio_queue = 0
        self.audio_arrival = {}
        self.last_voice_arrival = None
        self.endpoint_at = self.dispatch_at = None
        self.first_pcm_sent = False
        self.input_spans = deque(maxlen=32)
        self.upstream_packets = 0
        self.final_input_epoch = 0

    def queue_output(self, payload, priority=1):
        try:
            self.out.put_nowait((priority, next(self.order), payload))
        except asyncio.QueueFull:
            raise SessionClosed("Playback transport is falling behind. Restart the session.", 1013) from None

    def event(self, kind, priority=0, **fields):
        self.queue_output({"version": 1, "type": kind, **fields}, priority)

    async def read_browser(self):
        last_audio = last_video = -1
        jpeg = bytearray()
        jpeg_seq = None
        jpeg_started = None
        while True:
            message = await self.websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                text = message["text"]
                if len(text.encode("utf-8")) <= MAX_CONTROL_BYTES and parse_control(text) == "stop":
                    return
                raise SessionClosed("Unexpected session control.", 1008)
            received_at = monotonic()
            try:
                kind, sequence, data = parse_media(message["bytes"])
                if kind == AUDIO:
                    if sequence != last_audio + 1:
                        raise ValueError("Invalid audio sequence")
                    last_audio = sequence
                else:
                    if sequence <= last_video or (jpeg_seq is not None and sequence < jpeg_seq):
                        raise ValueError("Invalid video sequence")
                    if jpeg_seq is not None and sequence > jpeg_seq:
                        # Camera mute can abandon an incomplete frame. A newer frame
                        # must start with its own JPEG header and never use old bytes.
                        jpeg.clear()
                        jpeg_seq = None
                    if kind in (JPEG_MORE, JPEG_END):
                        if jpeg_seq is None:
                            if not data.startswith(b"\xff\xd8"):
                                raise ValueError("Missing JPEG start")
                            jpeg_started = received_at
                        if len(jpeg) + len(data) > MAX_JPEG:
                            raise ValueError("JPEG too large")
                        jpeg_seq = sequence
                        jpeg.extend(data)
                        if kind == JPEG_MORE:
                            continue
                        if not jpeg.endswith(b"\xff\xd9"):
                            raise ValueError("Missing JPEG end")
                        data = bytes(jpeg)
                        received_at = jpeg_started
                        jpeg.clear()
                        jpeg_seq = None
                    elif jpeg_seq is not None:
                        raise ValueError("Incomplete JPEG")
                    last_video = sequence
            except ValueError:
                raise SessionClosed("Invalid media packet or sequence.", 1008) from None
            if kind == AUDIO:
                try:
                    self.audio.put_nowait((sequence, data))
                except asyncio.QueueFull:
                    raise SessionClosed("Audio input backlog exceeded 500 ms. Restart the session.", 1013) from None
                self.audio_arrival[sequence] = received_at
                self.max_audio_queue = max(self.max_audio_queue, self.audio.qsize())
            else:
                self.vision.received += 1
                if self.frames.full():
                    self.frames.get_nowait()
                    self.vision.replaced += 1
                self.frames.put_nowait((received_at, data))

    async def analyze_frames(self):
        while True:
            timestamp, data = await self.frames.get()
            self.vision.add(timestamp, data, await asyncio.to_thread(describe_jpeg, data))

    async def send_live(self, **message):
        async with self.provider_lock:
            await self.provider.send_realtime_input(**message)

    async def send_video(self, prioritize=False):
        jpeg = self.vision.due(monotonic(), prioritize)
        if jpeg is not None:
            await self.send_live(video=types.Blob(data=jpeg, mime_type="image/jpeg"))

    async def send_provider(self):
        while True:
            try:
                seq, pcm = await asyncio.wait_for(self.audio.get(), 0.05)
            except TimeoutError:
                await self.send_video()
                continue
            await self.send_audio(seq, pcm)
            if self.audio.empty():
                await self.send_video(prioritize=self.mode == "optimized" and self.vad.active and self.vad.quiet >= 8)

    async def send_audio(self, seq, pcm):
        manual = self.mode == "optimized"
        arrived = self.audio_arrival.pop(seq, None)
        transition, packets = self.vad.push(seq, pcm)
        if self.vad.last_voice == seq:
            self.last_voice_arrival = arrived
        if transition == "start":
            self.epoch += 1
            self.first_pcm_sent = False
            self.endpoint_at = self.dispatch_at = None
            cancelling = self.response == "generating"
            if cancelling:
                self.previous = "discard"
                self.cancelling_epoch = self.epoch
                self.late_interrupt = None
                self.cancel_dispatched_at = None
            elif self.response == "draining" and self.previous is None:
                self.previous = "trailer"
            self.response = "input"
            self.event("speech_start", epoch=self.epoch, seq=seq, cancelling=cancelling)
            if manual:
                if cancelling:
                    self.cancel_dispatched_at = monotonic()
                await self.send_live(activity_start=types.ActivityStart())
        if not manual:
            packets = (pcm,)
        for packet in packets:
            if self.transcription:
                if not self.input_spans or self.input_spans[-1][1] != self.epoch:
                    self.input_spans.append((self.upstream_packets, self.epoch))
                self.upstream_packets += 1
            await self.send_live(audio=types.Blob(data=packet, mime_type="audio/pcm;rate=16000"))
        if transition == "end":
            self.endpoint_at = monotonic()
            self.event("speech_end", epoch=self.epoch, seq=self.vad.last_voice, packet_seq=seq)
            self.response = "awaiting"
            if manual:
                self.dispatch_at = monotonic()
                await self.send_live(activity_end=types.ActivityEnd())
            else:
                self.dispatch_at = self.endpoint_at
        if (seq + 1) % AUDIO_ACK_INTERVAL == 0:
            self.event("audio_ack", seq=seq)

    def input_transcript(self, transcript, interim):
        if not self.transcription or not transcript or not (transcript.text or (transcript.finished and not interim)) or not self.epoch:
            return
        if interim and self.out.qsize() >= 32:
            return
        owner = self.epoch
        offset = transcript.start_offset
        if offset is not None:
            try:
                packet = int(float(offset.removesuffix("s")) * 50 + 0.00001)
            except (ValueError, OverflowError):
                packet = None
            if packet is not None:
                owner = next((epoch for start, epoch in reversed(self.input_spans) if start <= packet), 0)
                # Transport epochs may lag the independent provider timeline. Only
                # use an older mapping for a committed update with a known offset.
                if interim:
                    owner = self.epoch
        if not owner or (interim and owner <= self.final_input_epoch):
            return
        if transcript.finished and not interim:
            self.final_input_epoch = max(self.final_input_epoch, owner)
        self.event(
            "user_transcript", priority=1, epoch=owner, text=transcript.text or "",
            interim=interim, finished=bool(transcript.finished and not interim),
        )

    def report_interrupted(self, epoch, dispatched_at):
        elapsed = round((monotonic() - dispatched_at) * 1000, 1) if dispatched_at is not None else None
        self.event("interrupted", epoch=epoch, dispatch_to_ack_ms=elapsed)

    def handle_content(self, content):
        """Track observed output separately from input endpoints and old turn trailers."""
        # Input transcription is independent of output cancellation and can arrive late.
        self.input_transcript(content.interim_input_transcription, interim=True)
        self.input_transcript(content.input_transcription, interim=False)
        terminal = content.turn_complete and content.interaction_status != types.InteractionStatus.IN_PROGRESS
        if content.interrupted:
            if self.cancelling_epoch == self.epoch:
                self.report_interrupted(self.epoch, self.cancel_dispatched_at)
            elif self.late_interrupt is not None:
                epoch, dispatched_at = self.late_interrupt
                self.late_interrupt = None
                self.report_interrupted(epoch, dispatched_at)
                return
            elif self.response == "generating":
                # Automatic VAD can win the race with the local detector.
                self.invalidated_epoch = self.epoch
                self.response = "idle"
                self.event("interrupted", epoch=self.epoch, ack=False)
            elif self.previous != "discard":
                return
            self.cancelling_epoch = None
            self.previous = None if terminal else "trailer"
            return

        if self.previous == "discard":
            if terminal or content.generation_complete or content.waiting_for_input:
                self.previous = None if terminal or content.waiting_for_input else "trailer"
                if self.cancelling_epoch is not None:
                    if self.cancelling_epoch == self.epoch:
                        self.event("interruption_unconfirmed", epoch=self.epoch)
                    self.late_interrupt = (self.cancelling_epoch, self.cancel_dispatched_at)
                self.cancelling_epoch = None
            return

        parts = content.model_turn.parts if content.model_turn else None
        has_output = bool(parts or (content.output_transcription and content.output_transcription.text))
        if self.previous == "trailer":
            if not has_output:
                if terminal:
                    self.previous = None
                return
            if self.vad.active:
                return
            # An interruption or generation-complete marker already ended the old output.
            self.previous = None

        if self.vad.active:
            if has_output and not terminal and not content.generation_complete:
                self.previous = "discard"
            return
        if not self.epoch or self.invalidated_epoch == self.epoch:
            return
        if has_output:
            self.response = "generating"
            for part in parts or ():
                blob = part.inline_data
                if blob and blob.data and (blob.mime_type or "").startswith("audio/pcm") and len(blob.data) % 2 == 0:
                    if not self.first_pcm_sent:
                        self.first_pcm_sent = True
                        now = monotonic()
                        delay = lambda end, start: round((end - start) * 1000, 1) if end is not None and start is not None else None
                        self.event(
                            "timing", priority=1, epoch=self.epoch, measured_at=now,
                            endpoint_backend_ms=delay(self.endpoint_at, self.last_voice_arrival),
                            dispatch_ms=delay(self.dispatch_at, self.endpoint_at),
                            upstream_wait_ms=delay(now, self.dispatch_at),
                            upstream_anchor="activity_end" if self.mode == "optimized" else "local_endpoint",
                        )
                    for offset in range(0, len(blob.data), 9600):
                        self.queue_output(frame(OUTPUT, next(self.pcm_sequence), self.epoch, blob.data[offset:offset + 9600]))
        if self.transcription and content.output_transcription:
            transcript = content.output_transcription
            if transcript.text or transcript.finished:
                self.event(
                    "transcription", priority=1, epoch=self.epoch,
                    text=transcript.text or "", finished=bool(transcript.finished),
                )
        if content.generation_complete:
            self.event("generation_complete", priority=1, epoch=self.epoch)
        if terminal or content.waiting_for_input:
            self.response = "idle"
            self.event("turn_complete", priority=1, epoch=self.epoch)
        elif content.generation_complete:
            self.response = "draining"

    def can_resume(self):
        return not self.vad.active and self.response in ("idle", "draining") and self.previous != "discard"

    async def receive_provider(self):
        while True:
            async for response in self.provider.receive():
                if response.session_resumption_update:
                    update = response.session_resumption_update
                    self.resume_handle = update.new_handle if update.resumable else None
                if response.go_away:
                    if not self.reconnect or not self.resume_handle:
                        raise SessionClosed("Gemini reached its time limit without a resume point. Start a fresh session.", 1012)
                    self.resume_requested = True
                    if self.can_resume():
                        break
                if response.usage_metadata:
                    usage = response.usage_metadata
                    self.tokens = {key: getattr(usage, key) for key in (
                        "prompt_token_count", "response_token_count", "total_token_count"
                    ) if getattr(usage, key) is not None}
                    visual_tokens = [
                        item.token_count for item in usage.prompt_tokens_details or []
                        if item.modality in ("VIDEO", "IMAGE") and item.token_count is not None
                    ]
                    self.tokens["video_tokens"] = sum(visual_tokens) if visual_tokens else None
                if response.server_content:
                    self.handle_content(response.server_content)
                    if self.resume_requested and self.can_resume():
                        break
            if self.resume_requested and self.can_resume():
                async with self.provider_lock:
                    if not self.can_resume():
                        continue
                    if not self.resume_handle:
                        raise SessionClosed("The provider resume point expired. Start a fresh session.", 1012)
                    async with asyncio.timeout(5):
                        self.provider = await self.reconnect(self.resume_handle)
                    self.resume_requested = False
                    self.resume_handle = None
                    self.input_spans.clear()
                    self.upstream_packets = 0
                self.event("resumed")

    async def write_browser(self):
        while True:
            _, _, payload = await self.out.get()
            if isinstance(payload, bytes):
                if HEADER.unpack_from(payload)[3] == self.epoch != self.invalidated_epoch and not self.vad.active:
                    await self.websocket.send_bytes(payload)
            else:
                if payload["type"] == "transcription" and (payload["epoch"] != self.epoch or payload["epoch"] == self.invalidated_epoch):
                    continue
                if payload["type"] == "timing":
                    if payload["epoch"] != self.epoch or self.vad.active:
                        continue
                    payload["backend_send_queue_ms"] = round((monotonic() - payload.pop("measured_at")) * 1000, 1)
                await self.websocket.send_json(payload)

    async def report(self):
        while True:
            await asyncio.sleep(1)
            vision = self.vision
            self.event(
                "metrics", priority=2, frames_received=vision.received,
                frames_analyzed=vision.analyzed, frames_sent=vision.sent,
                frames_replaced=vision.replaced, invalid_frames=vision.invalid,
                video_bytes=vision.bytes_sent, frame_age_ms=vision.last_age_ms,
                audio_queue=self.audio.qsize(), max_audio_queue=self.max_audio_queue, **self.tokens,
            )

    async def run(self):
        self.event("ready", model=self.model, mode=self.mode, session_id=self.id, audio_window=AUDIO_WINDOW)
        tasks = [asyncio.create_task(worker()) for worker in (
            self.read_browser, self.analyze_frames, self.send_provider,
            self.receive_provider, self.write_browser, self.report,
        )]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run_live(websocket):
    await websocket.accept()
    code = 1000
    error = None
    try:
        async with AsyncExitStack() as stack:
            async with asyncio.timeout(15):
                text = await websocket.receive_text()
                if len(text.encode("utf-8")) > 128:
                    raise SessionClosed("Invalid session configuration.", 1008)
                try:
                    start = json.loads(text)
                except ValueError:
                    start = None
                if (
                    not isinstance(start, dict)
                    or not {"version", "type", "mode", "free_tier"} <= start.keys()
                    or start.keys() - {"version", "type", "mode", "free_tier", "transcription"}
                    or type(start["version"]) is not int
                    or start["version"] != 1
                    or start["type"] != "start"
                    or start["mode"] not in ("baseline", "optimized")
                    or start["free_tier"] is not True
                    or type(start.get("transcription", False)) is not bool
                ):
                    raise SessionClosed("Choose a mode and confirm use of a free-tier project.", 1008)
                transcription = start.get("transcription", False)
                model, provider = await stack.enter_async_context(connect_live(start["mode"], transcription))

            async def reconnect(handle):
                await stack.aclose()
                _, resumed = await stack.enter_async_context(connect_live(start["mode"], transcription, handle))
                return resumed

            await Session(websocket, provider, model, start["mode"], transcription, reconnect).run()
    except WebSocketDisconnect:
        return
    except SessionClosed as exc:
        error, code = str(exc), exc.code
    except LiveUnavailable as exc:
        error, code = str(exc), 1011
    except errors.APIError as exc:
        error, code = provider_failure(exc.code, str(exc.details)), 1011
    except InvalidStatus as exc:
        error, code = provider_failure(exc.response.status_code), 1011
    except TimeoutError:
        error, code = "Timed out connecting to Gemini Live.", 1011
    except Exception:
        error, code = "Gemini Live or the local transport disconnected.", 1011
    try:
        if error:
            await websocket.send_json({"version": 1, "type": "error", "message": error})
        await websocket.close(code)
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
