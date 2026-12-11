const HEADER = 10;
const AUDIO = 1;
const JPEG_MORE = 4;
const JPEG_END = 5;
const PCM_PACKET_BYTES = HEADER + 640;
const JPEG_CHUNK_BYTES = 8192;
const AUDIO_QUEUE_MS = 300;
const AUDIO_QUEUE_PACKETS = AUDIO_QUEUE_MS / 20;

function media(kind, seq, payload) {
  const bytes = new Uint8Array(HEADER + payload.byteLength);
  const fields = new DataView(bytes.buffer);
  fields.setUint8(0, 1);
  fields.setUint8(1, kind);
  fields.setUint32(2, seq);
  bytes.set(payload instanceof Uint8Array ? payload : new Uint8Array(payload), HEADER);
  return bytes;
}

export class MediaTransport {
  constructor(socket, fail) {
    this.socket = socket;
    this.fail = fail;
    this.audio = [];
    this.nextAudio = 0;
    this.sent = this.acked = -1;
    this.videoSequence = 0;
    this.window = 0;
  }

  start(window) {
    if (this.window || this.socket.readyState !== WebSocket.OPEN) return false;
    if (!Number.isInteger(window) || window < 3 || window > 12) {
      this.fail("The server did not advertise a compatible audio transport. Reload the page.");
      return false;
    }
    this.window = window;
    return true;
  }

  close() {
    this.window = 0;
    clearTimeout(this.retry);
    this.retry = undefined;
    this.audio.length = 0;
    this.video = this.latest = undefined;
  }

  capture(seq, pcm, timestamp) {
    if (!this.window || this.socket.readyState !== WebSocket.OPEN) return;
    if (seq !== this.nextAudio++) {
      this.fail("The microphone stream lost audio packets. Start a new session.");
      return;
    }
    if (this.audio.length >= AUDIO_QUEUE_PACKETS) return this.overloaded();
    this.audio.push({ seq, pcm, timestamp });
    this.pump();
  }

  acknowledge(seq) {
    if (!this.window || !Number.isInteger(seq) || seq <= this.acked || seq > this.sent) return;
    this.acked = seq;
    this.pump();
  }

  canSampleVideo() {
    return this.window && !this.audio.length && !this.socket.bufferedAmount && this.sent - this.acked < this.window - 1;
  }

  discardPendingVideo() {
    this.latest = undefined;
    this.video = undefined;
  }

  offerVideo(jpeg) {
    if (!this.canSampleVideo()) return;
    this.latest = jpeg;
    this.pump();
  }

  overloaded() {
    this.close();
    this.fail("Audio transport stayed congested. Start a new session to avoid delayed or missing speech.");
  }

  pump() {
    clearTimeout(this.retry);
    this.retry = undefined;
    if (!this.window || this.socket.readyState !== WebSocket.OPEN) return;
    if (this.audio.length && performance.now() - this.audio[0].timestamp > AUDIO_QUEUE_MS) return this.overloaded();
    try {
      while (this.audio.length && this.sent - this.acked < this.window &&
             this.socket.bufferedAmount + PCM_PACKET_BYTES <= 3 * PCM_PACKET_BYTES) {
        const { seq, pcm } = this.audio.shift();
        this.socket.send(media(AUDIO, seq, pcm));
        this.sent = seq;
      }
      if (!this.audio.length && !this.socket.bufferedAmount && this.sent - this.acked < this.window - 1) {
        if (!this.video && this.latest) {
          this.video = { jpeg: this.latest, offset: 0, seq: this.videoSequence++ };
          this.latest = undefined;
        }
        if (this.video) {
          const { jpeg, offset, seq } = this.video;
          const end = Math.min(jpeg.byteLength, offset + JPEG_CHUNK_BYTES);
          const chunk = new Uint8Array(jpeg, offset, end - offset);
          this.socket.send(media(end === jpeg.byteLength ? JPEG_END : JPEG_MORE, seq, chunk));
          if (end === jpeg.byteLength) this.video = undefined;
          else this.video.offset = end;
        }
      }
    } catch {
      this.close();
      this.fail("The local WebSocket closed while sending media. Start a new session.");
      return;
    }
    if (this.audio.length || this.video || this.latest) this.retry = setTimeout(() => this.pump(), 8);
  }
}
