"""Versioned binary media, acoustic endpointing, and frame selection."""
from array import array
from collections import deque
from io import BytesIO
from math import ceil, sqrt
from struct import Struct
from sys import byteorder

from PIL import Image, UnidentifiedImageError

HEADER = Struct("!BBII")
AUDIO, VIDEO, OUTPUT, JPEG_MORE, JPEG_END = 1, 2, 3, 4, 5
MAX_JPEG_CHUNK = 8192
PCM_BYTES = 640
MAX_JPEG = 256 * 1024
MAX_MESSAGE = HEADER.size + MAX_JPEG


def frame(kind, sequence, epoch, payload):
    return HEADER.pack(1, kind, sequence, epoch) + payload


def parse_media(data):
    if len(data) <= HEADER.size or len(data) > MAX_MESSAGE:
        raise ValueError("Invalid media size")
    version, kind, sequence, epoch = HEADER.unpack_from(data)
    payload = data[HEADER.size:]
    if version != 1 or epoch != 0:
        raise ValueError("Invalid media header")
    if kind == AUDIO and len(payload) == PCM_BYTES:
        return kind, sequence, payload
    if kind == VIDEO and payload.startswith(b"\xff\xd8") and payload.endswith(b"\xff\xd9"):
        return kind, sequence, payload
    if kind in (JPEG_MORE, JPEG_END) and len(payload) <= MAX_JPEG_CHUNK:
        return kind, sequence, payload
    raise ValueError("Unsupported media frame")


class VoiceActivity:
    """20 ms PCM packets, adaptive noise floor, 160 ms pre-roll and a pause-tolerant endpoint."""
    def __init__(self, silence_ms=520):
        self.history = deque(maxlen=8)
        self.active = False
        self.noise = 0.003
        self.voiced = 0
        self.quiet = 0
        self.last_voice = 0
        self.end_frames = ceil(silence_ms / 20)

    def push(self, seq, pcm):
        samples = array("h", pcm)
        if byteorder != "little":
            samples.byteswap()
        rms = sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768
        voiced = rms >= (max(0.008, self.noise * 2) if self.active else max(0.012, self.noise * 3))
        if voiced:
            self.last_voice = seq
        if self.active:
            self.quiet = 0 if voiced else self.quiet + 1
            if self.quiet >= self.end_frames:
                self.active = False
                self.quiet = self.voiced = 0
                return "end", (pcm,)
            return None, (pcm,)

        self.history.append(pcm)
        if not voiced:
            self.noise = self.noise * 0.97 + min(rms, 0.02) * 0.03
        self.voiced = self.voiced + 1 if voiced else 0
        if self.voiced < 2:
            return None, ()
        self.active = True
        buffered = tuple(self.history)
        self.history.clear()
        return "start", buffered


def describe_jpeg(data):
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            width, height = image.size
            if not (0 < width <= 640 and 0 < height <= 480):
                return None
            rgb = image.convert("RGB").resize((24, 18), Image.Resampling.BOX)
            gray = list(rgb.convert("L").get_flattened_data())
            edge = tuple(abs(a - b) for i, (a, b) in enumerate(zip(gray, gray[1:])) if i % 24 != 23)
            color = tuple(rgb.resize((8, 6), Image.Resampling.BOX).tobytes())
            return tuple(gray), edge, color
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return None


class Vision:
    def __init__(self, adaptive):
        self.adaptive = adaptive
        self.recent = deque(maxlen=6)
        self.last = None
        self.last_sent = float("-inf")
        self.received = self.analyzed = self.sent = self.invalid = self.replaced = 0
        self.bytes_sent = 0
        self.last_age_ms = None

    def add(self, timestamp, data, descriptor):
        self.analyzed += 1
        if descriptor is None:
            self.invalid += 1
        else:
            self.recent.append((timestamp, data, descriptor))

    def due(self, now, prioritize=False):
        if now - self.last_sent < 1 or not self.recent:
            return None
        timestamp, data, descriptor = self.recent[-1]
        if now - timestamp > 3:
            self.recent.clear()
            return None
        if self.adaptive and self.last is not None and now - self.last_sent < 2.5:
            # Use the most recent meaningful candidate, comparing to the transmitted frame.
            for timestamp, data, descriptor in reversed(self.recent):
                if now - timestamp <= 0.45 and self.changed(descriptor, 0.75 if prioritize else 1):
                    break
            else:
                return None
        self.recent.clear()
        self.last = descriptor
        self.last_sent = now
        self.sent += 1
        self.bytes_sent += len(data)
        self.last_age_ms = round((now - timestamp) * 1000)
        return data

    def changed(self, descriptor, scale):
        for current, previous, limit in zip(descriptor, self.last, (8, 5, 9)):
            if sum(abs(a - b) for a, b in zip(current, previous)) / len(current) >= limit * scale:
                return True
        return False
