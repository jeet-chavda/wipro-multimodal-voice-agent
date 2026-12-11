import { Transcript } from "./transcript.mjs";
import { MediaTransport } from "./media-transport.mjs";

const $ = (id) => document.getElementById(id);
const header = 10;
let active;
const transcript = new Transcript($("transcript"), $("empty"));
const timingFields = {
  endpoint_backend_ms: "endpoint-latency", dispatch_ms: "dispatch-latency",
  upstream_wait_ms: "upstream-latency", backend_send_queue_ms: "send-latency",
};
let startAfterConsent = false;

function showState(state, detail) {
  $("state").textContent = state;
  $("status-live").textContent = detail;
}

function setDevices(stream) {
  for (const [kind, button] of [["audio", "mic-toggle"], ["video", "cam-toggle"]]) {
    const track = stream?.getTracks().find((item) => item.kind === kind);
    $(button).disabled = !track;
    $(button).setAttribute("aria-pressed", String(Boolean(track?.enabled)));
    if (kind === "video") {
      $("camera-state").hidden = Boolean(track?.enabled);
      $("camera").style.visibility = track?.enabled ? "visible" : "hidden";
    }
  }
}

function stop(session, status) {
  if (active !== session) return;
  active = undefined;
  clearInterval(session.cameraTimer);
  session.transport?.close();
  clearTimeout(session.connectTimer);
  session.stream?.getTracks().forEach((track) => track.stop());
  session.context?.close().catch(() => {});
  session.socket?.close(1000);
  $("camera").srcObject = null;
  $("start").disabled = $("mode").disabled = $("consent").disabled = false;
  $("stop").disabled = true;
  setDevices(null);
  transcript.finishAssistant(session.epoch, session.firstReceived && !session.complete);
  showState("Disconnected", status);
}

const ms = (value) => Number.isFinite(value) ? `${Math.max(0, Math.round(value))} ms` : "—";
const audioTime = (session, frame) => performance.now() + (frame / session.context.sampleRate - session.context.currentTime) * 1000;

function handlePCM(session, data) {
  if (active !== session) return;
  if (data.type === "overflow") return stop(session, "Playback fell behind. Restart the session.");
  if (data.type === "local_onset") {
    session.localOnset = { seq: data.seq, time: audioTime(session, data.onset), hadAudio: data.hadAudio };
    if (data.hadAudio) {
      $("quiet").textContent = ms((data.frame - data.onset) / session.context.sampleRate * 1000);
    }
  }
  if (data.type === "first_render" && data.epoch === session.epoch) {
    const rendered = audioTime(session, data.frame);
    $("render").textContent = ms(rendered - session.endpoint);
    $("render-gap").textContent = ms(rendered - session.firstReceivedAt);
  }
  if (data.type === "underrun" && data.epoch === session.epoch) {
    $("underruns").textContent = ++session.underruns;
  }
  if (data.type !== "capture") return;
  const timestamp = audioTime(session, data.frame);
  session.timestamps.set(data.seq, timestamp);
  session.timestamps.delete(data.seq - 300);
  session.transport?.capture(data.seq, data.pcm, timestamp);
}

function cameraLoop(session) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  let encoding = false;
  session.cameraTimer = setInterval(async () => {
    const video = $("camera");
    if (encoding || !session.stream.getVideoTracks().some((track) => track.enabled) || video.readyState < 2 || !session.transport.canSampleVideo()) return;
    encoding = true;
    try {
      const scale = Math.min(1, 640 / video.videoWidth, 480 / video.videoHeight);
      const width = Math.max(1, Math.round(video.videoWidth * scale));
      const height = Math.max(1, Math.round(video.videoHeight * scale));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const jpeg = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", session.mode === "optimized" ? 0.60 : 0.65));
      if (!jpeg || jpeg.size > 256 * 1024) return;
      const buffer = await jpeg.arrayBuffer();
      if (active === session && session.stream.getVideoTracks().some((track) => track.enabled)) session.transport.offerVideo(buffer);
    } catch {
      stop(session, "Camera frames could not be encoded.");
    } finally { encoding = false; }
  }, 200);
}

function receive(session, data) {
  if (active !== session) return;
  if (data instanceof ArrayBuffer) {
    if (data.byteLength <= header || (data.byteLength - header) % 2) return;
    const fields = new DataView(data);
    if (fields.getUint8(0) !== 1 || fields.getUint8(1) !== 3 || fields.getUint32(6) !== session.epoch) return;
    if (!session.firstReceived) {
      session.firstReceived = true;
      session.firstReceivedAt = performance.now();
      $("first").textContent = ms(session.firstReceivedAt - session.endpoint);
      showState("Responding", "");
    }
    const pcm = data.slice(header);
    session.node.port.postMessage({ type: "audio", pcm, epoch: session.epoch }, [pcm]);
    return;
  }
  const msg = JSON.parse(data);
  switch (msg.type) {
    case "ready":
      if (!session.transport.start(msg.audio_window)) break;
      clearTimeout(session.connectTimer);
      $("model").textContent = msg.model;
      showState("Listening", "Speak to the assistant.");
      setDevices(session.stream);
      session.source.connect(session.node);
      session.node.port.postMessage({ type: "capture", bufferPlayback: true });
      cameraLoop(session);
      break;
    case "audio_ack":
      session.transport.acknowledge(msg.seq);
      break;
    case "speech_start": {
      const previousEpoch = session.epoch;
      const heardLocalCut = session.localOnset?.seq === msg.seq && session.localOnset.hadAudio;
      transcript.advance(msg.epoch, msg.cancelling || heardLocalCut);
      session.epoch = msg.epoch;
      session.onset = session.localOnset?.seq === msg.seq
        ? session.localOnset.time : session.timestamps.get(msg.seq - 1);
      session.endpoint = undefined;
      session.firstReceived = false;
      session.complete = false;
      session.node.port.postMessage({ type: "clear", epoch: msg.epoch, seq: msg.seq });
      const earlyAck = session.earlyAck;
      const earlyDelay = earlyAck?.epoch === previousEpoch ? earlyAck.at - session.onset : NaN;
      $("ack").textContent = msg.cancelling ? "Waiting"
        : earlyDelay >= 0 && earlyDelay <= 1000 ? ms(earlyDelay)
        : session.localOnset?.seq === msg.seq && session.localOnset.hadAudio ? "Local playback only" : "—";
      $("cancel-upstream").textContent = "—";
      session.earlyAck = undefined;
      showState("Listening", "");
      break;
    }
    case "speech_end":
      if (msg.epoch === session.epoch) {
        session.endpoint = session.timestamps.get(msg.seq);
        session.node.port.postMessage({ type: "input_end", epoch: msg.epoch, seq: msg.packet_seq });
      }
      showState("Responding", "Waiting for audio.");
      break;
    case "interrupted":
      if (msg.epoch === session.epoch) {
        if (msg.ack === false) session.node.port.postMessage({ type: "flush", epoch: msg.epoch });
        const at = performance.now();
        if (msg.ack === false) {
          transcript.finishAssistant(msg.epoch, true);
          session.earlyAck = { epoch: msg.epoch, at };
          $("ack").textContent = "Confirmed, timing unavailable";
        } else {
          const elapsed = at - session.onset;
          $("ack").textContent = Number.isFinite(elapsed) && elapsed >= 0 ? ms(elapsed) : "Confirmed, timing unavailable";
          $("cancel-upstream").textContent = ms(msg.dispatch_to_ack_ms);
        }
      }
      break;
    case "interruption_unconfirmed":
      if (msg.epoch === session.epoch) $("ack").textContent = "Unconfirmed";
      break;
    case "user_transcript":
      transcript.update(msg.epoch, "you", msg.text, msg);
      break;
    case "transcription":
      transcript.update(msg.epoch, "assistant", msg.text, msg);
      break;
    case "timing":
      if (msg.epoch === session.epoch) {
        for (const [key, id] of Object.entries(timingFields)) $(id).textContent = ms(msg[key]);
      }
      break;
    case "generation_complete":
      if (msg.epoch === session.epoch) session.node.port.postMessage({ type: "end", epoch: msg.epoch });
      break;
    case "turn_complete":
      if (msg.epoch === session.epoch) {
        session.complete = true;
        transcript.finishAssistant(msg.epoch, false);
        session.node.port.postMessage({ type: "end", epoch: msg.epoch });
        showState("Listening", "Ready for your next question.");
      }
      break;
    case "metrics":
      $("frames").textContent = `${msg.frames_sent} / ${msg.frames_received}`;
      $("bytes").textContent = `${(msg.video_bytes / 1024).toFixed(1)} KiB`;
      $("age").textContent = ms(msg.frame_age_ms);
      $("tokens").textContent = msg.video_tokens ?? "—";
      $("queue").textContent = `${msg.audio_queue} / ${msg.max_audio_queue} packets`;
      break;
    case "error": stop(session, msg.message); break;
  }
}

async function start() {
  if (active) return;
  if (!$("consent").checked) {
    startAfterConsent = true;
    $("privacy-dialog").showModal();
    return;
  }
  $("start").disabled = $("mode").disabled = $("consent").disabled = true;
  $("stop").disabled = false;
  const session = { timestamps: new Map(), epoch: 0, underruns: 0, mode: $("mode").value };
  transcript.reset();
  active = session;
  for (const id of ["model", "first", "render", "quiet", "ack", "frames", "bytes", "age", "tokens", "queue", "render-gap", "cancel-upstream", ...Object.values(timingFields)]) $(id).textContent = "—";
  $("underruns").textContent = "0";
  showState("Connecting", "Requesting microphone and camera access…");
  try {
    const context = new AudioContext({ latencyHint: "interactive" });
    session.context = context;
    const resume = context.resume();
    resume.catch(() => {});
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: { width: { ideal: 640 }, height: { ideal: 480 } },
    });
    if (active !== session) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    session.stream = stream;
    const microphone = stream.getAudioTracks()[0];
    if (microphone?.getCapabilities?.().echoCancellation?.includes("all")) {
      // Gemini audio is rendered through Web Audio, outside a remote WebRTC track.
      // Retain the already-enabled browser cancellation if this preference fails.
      await microphone.applyConstraints({ ...microphone.getConstraints(), echoCancellation: { ideal: "all" } }).catch(() => {});
      if (active !== session) return;
    }
    stream.getTracks().forEach((track) => track.addEventListener("ended", () => stop(session, "A media device disconnected.")));
    $("camera").srcObject = stream;
    setDevices(stream);
    $("status-live").textContent = "Initializing browser audio…";
    await Promise.race([resume, new Promise((_, reject) => {
      session.connectTimer = setTimeout(reject, 5000);
    })]);
    clearTimeout(session.connectTimer);
    await context.audioWorklet.addModule("/assets/pcm-worklet.js");
    if (active !== session) return;
    session.node = new AudioWorkletNode(context, "voice-pcm", { outputChannelCount: [1] });
    session.node.port.onmessage = ({ data }) => handlePCM(session, data);
    session.node.onprocessorerror = () => stop(session, "The audio processor stopped. Start a new session.");
    session.source = context.createMediaStreamSource(stream);
    session.node.connect(context.destination);
    const url = new URL("/live", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = session.socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    session.transport = new MediaTransport(socket, (message) => stop(session, message));
    showState("Connecting", "Opening the live session…");
    session.connectTimer = setTimeout(() => stop(session, "Gemini Live connection timed out."), 18000);
    socket.onopen = () => socket.send(JSON.stringify({ version: 1, type: "start", mode: session.mode, free_tier: true, transcription: true }));
    socket.onmessage = ({ data }) => receive(session, data);
    socket.onclose = () => stop(session, "The connection closed. Select Start session to reconnect.");
  } catch {
    stop(session, "Could not start audio or video. Check device permissions and use the local URL.");
  }
}
$("start").addEventListener("click", start);
$("privacy").addEventListener("click", () => {
  startAfterConsent = false;
  $("privacy-dialog").showModal();
});
$("consent").addEventListener("change", () => {
  $("privacy-accept").disabled = !$("consent").checked;
});
$("privacy-dialog").querySelector("form").addEventListener("submit", (event) => {
  if (event.submitter?.value !== "accept" || !$("consent").checked) return;
  $("privacy-dialog").dataset.consented = "true";
  // Start the audio context while the Continue click still has user activation.
  if (startAfterConsent) start();
});
$("privacy-dialog").addEventListener("close", () => {
  if ($("privacy-dialog").returnValue !== "accept") $("consent").checked = $("privacy-dialog").dataset.consented === "true";
  $("privacy-accept").disabled = !$("consent").checked;
  $("privacy-dialog").returnValue = "";
  startAfterConsent = false;
});
for (const [kind, button] of [["audio", "mic-toggle"], ["video", "cam-toggle"]]) {
  $(button).addEventListener("click", () => {
    const track = active?.stream?.getTracks().find((item) => item.kind === kind);
    if (!track) return;
    track.enabled = !track.enabled;
    if (kind === "video" && !track.enabled) active.transport?.discardPendingVideo();
    setDevices(active.stream);
  });
}
$("stop").addEventListener("click", () => { if (active) stop(active, "Session stopped."); });
window.addEventListener("pagehide", () => { if (active) stop(active, "Session stopped."); });
$("start").disabled = false;
