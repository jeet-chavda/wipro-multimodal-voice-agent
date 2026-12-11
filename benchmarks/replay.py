"""Quota-limited real Gemini replay via the same HTTP app and media WebSocket."""
import argparse
import asyncio
from array import array
import csv
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import platform
import re
import statistics
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
import wave

from PIL import Image, ImageDraw
from websockets.asyncio.client import connect

from backend.media import AUDIO, HEADER, PCM_BYTES, VIDEO, frame


def synthesize(directory, name, prompt):
    aiff = directory / f"{name}.aiff"
    wav = directory / f"{name}.wav"
    subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), prompt], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)], check=True)
    with wave.open(str(wav), "rb") as handle:
        assert (handle.getframerate(), handle.getsampwidth(), handle.getnchannels()) == (16000, 2, 1)
        pcm = handle.readframes(handle.getnframes())
    samples = array("h", pcm)
    end = next((index + 1 for index in reversed(range(len(samples))) if abs(samples[index]) >= 200), len(samples))
    return pcm[:end * 2]


def scene(color):
    image = Image.new("RGB", (640, 480), "#ebeef2")
    ImageDraw.Draw(image).rectangle((170, 105, 470, 375), fill=color)
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=70)
    return stream.getvalue()


class Replay:
    def __init__(self, socket):
        self.socket = socket
        self.results = asyncio.Queue()
        self.first_pcm = {}
        self.transcripts = {}
        self.ack = {}
        self.detected_start = {}
        self.detected_end = {}
        self.timings = {}
        self.stats = {}
        self.audio = bytes(PCM_BYTES)
        self.image = scene("red")
        self.packets = iter(())
        self.input_end = None
        self.onset = None
        self.next_onset = False
        self.max_late_ms = 0.0

    async def feed(self):
        seq = 0
        start = perf_counter()
        while True:
            await asyncio.sleep(max(0, start + seq * .02 - perf_counter()))
            self.max_late_ms = max(self.max_late_ms, (perf_counter() - start - seq * .02) * 1000)
            packet = next(self.packets, None)
            if packet is None:
                payload = self.audio
            else:
                payload, final = packet
                if self.next_onset:
                    self.onset = perf_counter()
                    self.next_onset = False
                if final:
                    self.input_end = perf_counter() + len(payload) / 32000
                payload = payload.ljust(PCM_BYTES, b"\0")
            await self.socket.send(frame(AUDIO, seq, 0, payload))
            if seq % 10 == 0:
                await self.socket.send(frame(VIDEO, seq // 10, 0, self.image))
            seq += 1

    def speak(self, pcm):
        self.input_end = self.onset = None
        self.next_onset = True
        self.packets = iter(
            (pcm[index:index + PCM_BYTES], index + PCM_BYTES >= len(pcm))
            for index in range(0, len(pcm), PCM_BYTES)
        )

    async def listen(self):
        async for message in self.socket:
            now = perf_counter()
            if isinstance(message, bytes):
                _, _, _, epoch = HEADER.unpack_from(message)
                self.first_pcm.setdefault(epoch, now)
                continue
            event = json.loads(message)
            kind = event["type"]
            epoch = event.get("epoch")
            if kind == "speech_start":
                self.detected_start[epoch] = now
            elif kind == "timing":
                self.timings[epoch] = {key: value for key, value in event.items() if key.endswith("_ms") or key == "upstream_anchor"}
            elif kind == "speech_end":
                self.detected_end[epoch] = now
            elif kind == "transcription":
                self.transcripts[epoch] = self.transcripts.get(epoch, "") + event["text"]
            elif kind == "interrupted" and event.get("ack", True):
                self.ack.setdefault(epoch, now)
            elif kind == "metrics":
                self.stats = event
            elif kind in ("turn_complete", "error"):
                self.results.put_nowait(event)

    async def turn(self, name, pcm, expected, epoch):
        self.speak(pcm)
        async with asyncio.timeout(12):
            while True:
                event = await self.results.get()
                if event["type"] == "error":
                    raise RuntimeError(event["message"])
                if event["epoch"] == epoch and epoch in self.first_pcm:
                    break
        text = self.transcripts.get(epoch, "").lower()
        accuracy = bool(re.search(rf"\b{expected}\b", text)) if text else None
        return {
            "scenario": name, "input_duration_ms": round(len(pcm) / 32),
            "replay_end_to_first_pcm_ms": round((self.first_pcm[epoch] - self.input_end) * 1000, 1),
            "vad_onset_ms": round((self.detected_start[epoch] - self.onset) * 1000, 1) if epoch in self.detected_start else None,
            "vad_endpoint_ms": round((self.detected_end[epoch] - self.input_end) * 1000, 1) if epoch in self.detected_end else None,
            "expected": expected, "match": accuracy,
            "timing": self.timings.get(epoch),
        }


def aggregate(rows):
    values = sorted(row["replay_end_to_first_pcm_ms"] for row in rows if "replay_end_to_first_pcm_ms" in row)
    scores = [row["match"] for row in rows if row.get("match") is not None]
    return {
        "attempted": len(rows), "successful": len(values),
        "mean_ms": round(statistics.mean(values), 1) if values else None,
        "median_ms": round(statistics.median(values), 1) if values else None,
        "p95_ms_nearest_rank": values[(95 * len(values) + 99) // 100 - 1] if values else None,
        "below_500_ms": sum(value < 500 for value in values),
        "minimum_ms": min(values, default=None), "maximum_ms": max(values, default=None),
        "percent_below_500_ms": round(100 * sum(value < 500 for value in values) / len(rows), 1) if rows else None,
        "scoreable": len(scores), "expected_word_matches": sum(scores),
    }


async def run_mode(args, mode, turns, barge_prompts):
    result = {"turns": [], "barge_in": {}}
    attempted = 0
    feeder = listener = None
    try:
        async with connect(args.ws, origin=args.origin, open_timeout=4) as socket:
            await socket.send(json.dumps({"version": 1, "type": "start", "mode": mode, "free_tier": True, "transcription": True}))
            ready = json.loads(await asyncio.wait_for(socket.recv(), 18))
            if ready["type"] != "ready":
                raise RuntimeError(ready.get("message", "Gemini did not start."))
            result["model"] = ready["model"]
            replay = Replay(socket)
            feeder = asyncio.create_task(replay.feed())
            listener = asyncio.create_task(replay.listen())
            try:
                for epoch, (name, pcm, expected, color) in enumerate(turns, 1):
                    if color:
                        replay.image = scene(color)
                    await asyncio.sleep(2.7 if color else .5)
                    attempted += 1
                    result["turns"].append(await replay.turn(name, pcm, expected, epoch))
                if args.barge:
                    long_voice, interrupt_voice = barge_prompts
                    await asyncio.sleep(.3)
                    prior = len(turns) + 1
                    replay.speak(long_voice)
                    async with asyncio.timeout(12):
                        while prior not in replay.first_pcm:
                            await asyncio.sleep(.01)
                    answer = await replay.turn("interruption", interrupt_voice, "stopped", prior + 1)
                    ack = replay.ack.get(prior + 1)
                    result["barge_in"] = {
                        "provider_ack_ms": round((ack - replay.onset) * 1000, 1) if ack else None,
                        "follow_up": answer,
                    }
            finally:
                for task in (feeder, listener):
                    task.cancel()
                await asyncio.gather(feeder, listener, return_exceptions=True)
                result["frame_and_token_snapshot"] = replay.stats
                result["peak_replay_scheduling_lateness_ms"] = round(replay.max_late_ms, 1)
    except Exception as exc:
        result["error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        result["unattempted"] = [name for name, _, _, _ in turns[attempted:]]
        if attempted > len(result["turns"]):
            result["turns"].append({"scenario": turns[attempted - 1][0], "error": result["error"]})
    result["summary"] = aggregate(result["turns"])
    return result


async def run(args):
    with TemporaryDirectory(prefix="wipro-replay-") as directory:
        fixtures = Path(directory)
        prompts = [
            ("static", "Say the color of the rectangle", "red", "red"),
            ("scene_change", "Say the current rectangle color", "blue", "blue"),
            ("context", "What was its first color", "red", None),
        ]
        turns = [(name, synthesize(fixtures, name, prompt), expected, color) for name, prompt, expected, color in prompts]
        if args.natural_pauses:
            first = synthesize(fixtures, "first-clause", "Remember the code word orchid")
            second = synthesize(fixtures, "second-clause", "and tell me the word I just gave you")
            follow_up = synthesize(fixtures, "follow-up", "What was the code word")
            turns = [
                ("paused_question", first + bytes(32000 * 36 // 100) + second, "orchid", "red"),
                ("context", follow_up, "orchid", None),
            ]
        if args.endpoint_study:
            greeting = synthesize(fixtures, "greeting", "Hello")
            first = synthesize(fixtures, "visual-start", "Look at the rectangle")
            second = synthesize(fixtures, "visual-end", "and say its color")
            turns = [("greeting", greeting, "(?:hello|hi|hey)", "red"),
                     ("paused_visual", first + bytes(11520) + second, "blue", "blue"),
                     ("context", synthesize(fixtures, "recall", "What was its color"), "blue", None)]
        barge_prompts = (
            synthesize(fixtures, "long", "Count slowly from one to eighty"),
            synthesize(fixtures, "interrupt", "Stop counting and say stopped"),
        ) if args.barge else ()
    results = {
        "recorded_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {"host": platform.platform(), "fixture": "macOS Samantha, PCM16 16 kHz, JPEG color rectangles"},
        "metric": "Replay client clock from scheduled fixture end to first PCM at the local WebSocket",
        "modes": {},
    }
    if args.rounds == 1:
        for mode in args.modes:
            results["modes"][mode] = await run_mode(args, mode, turns, barge_prompts)
    else:
        batches = {mode: {"turns": [], "rounds": []} for mode in args.modes}
        barge = args.barge
        stop_for_quota = False
        for round_index in range(1, args.rounds + 1):
            ordered = args.modes if round_index % 2 else list(reversed(args.modes))
            args.barge = barge and round_index == 1
            for mode in ordered:
                outcome = await run_mode(args, mode, turns, barge_prompts)
                records = outcome.pop("turns")
                batches[mode]["turns"].extend({"round": round_index, **record} for record in records)
                batches[mode]["rounds"].append({"round": round_index, **outcome})
                if any(word in outcome.get("error", "").lower() for word in ("quota", "rate limit", "429")):
                    stop_for_quota = True
                    break
            if stop_for_quota:
                results["stop_reason"] = "Provider rate or quota limit"
                break
        for batch in batches.values():
            batch["summary"] = aggregate(batch["turns"])
        results["modes"] = batches
    encoded = json.dumps(results, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded + "\n")
    print(encoded)
    if args.csv:
        columns = (
            "mode", "round", "scenario", "input_duration_ms", "replay_end_to_first_pcm_ms",
            "vad_onset_ms", "vad_endpoint_ms", "expected", "match", "error",
        )
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for mode, result in results["modes"].items():
                writer.writerows({"mode": mode, **turn} for turn in result["turns"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-free-tier", action="store_true", required=True)
    parser.add_argument("--endpoint-study", action="store_true", help="Compare a greeting, a visual request with a 360 ms pause, and a follow-up.")
    parser.add_argument("--natural-pauses", action="store_true", help="Use a two-clause voice question with a 360 ms pause and a context follow-up.")
    parser.add_argument("--barge", action="store_true", help="Add two prompts per configuration to measure provider interruption acknowledgment.")
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=1, help="Paired rounds of three turns per mode.")
    parser.add_argument("--modes", nargs="+", choices=["baseline", "optimized"], default=["baseline", "optimized"])
    parser.add_argument("--ws", default="ws://127.0.0.1:8000/live")
    parser.add_argument("--origin", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path, help="Optional per-turn timing and accuracy export.")
    asyncio.run(run(parser.parse_args()))
