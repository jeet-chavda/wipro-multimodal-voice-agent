# Architecture and protocol

```mermaid
flowchart LR
  mic[Microphone] --> capture[AudioWorklet capture and onset detection]
  camera[Webcam] --> sample[JPEG sampler]
  capture --> websocket[Same-origin WebSocket]
  sample --> websocket
  websocket --> audio[Bounded PCM queue and endpoint detector]
  websocket --> video[Latest JPEG and frame analysis]
  audio --> sender[Ordered upstream sender]
  video --> sender
  sender --> gemini[Persistent native Gemini Live session]
  gemini --> writer[Provider receiver and priority output]
  writer --> websocket
  websocket --> playback[Epoch-checked AudioWorklet playback]
```

The browser downmixes and resamples to mono 16 kHz PCM16 in 20 ms packets. The worklet independently renders incoming 24 kHz PCM16 and resamples to the browser audio clock. Camera preview uses the native video stream and JPEG sampling runs at up to 5 FPS with a 640 × 480 cap. Capture and encoding are bounded. The server applies audio backpressure, replaces pending JPEGs with newer ones, and processes one JPEG at a time outside the event loop.

| Configuration | Audio turn boundaries | Video upstream |
| --- | --- | --- |
| Baseline | Continuous PCM, Gemini automatic VAD with 560 ms silence | Latest frame, up to 1 FPS |
| Optimized | Noise-adapted local acoustic VAD, two voiced packets for onset, up to 160 ms pre-roll, 520 ms silence | Luminance, edge, and color changes relative to last transmitted frame, speech-end prioritization, 2.5 s static refresh, low provider media resolution |

The adaptive selector keeps up to six recent descriptors and JPEGs. It compares candidates to the last transmitted frame so gradual change can accumulate across discarded frames. Pixel features detect changes in appearance. Gemini supplies both visual understanding and native speech synthesis inside one conversational session, covering the challenge's VLM and TTS functions. Sliding-window compression keeps the context bounded. The app explicitly selects `MINIMAL` thinking for Gemini 4 Live, its fastest documented mode. When Gemini announces a session limit and has issued a resumable handle, the app can resume at an idle turn boundary. It holds handles in memory and asks for a fresh session if safe recovery fails. [Capabilities](https://aistudio.google.com/docs/live-api/capabilities) · [Session management](https://aistudio.google.com/docs/live-api/session-management)

## Live transport

`/live` accepts an exact same-origin WebSocket. Send JSON `{"version":1,"type":"start","mode":"optimized","free_tier":true}` after upgrade, then wait for `ready` before sending media. Set `mode` to `baseline` for the comparison. The browser explicitly requests Gemini's native input and output audio transcriptions with `transcription: true`. Progress and completion events carry the role, local turn epoch, and any native final marker. A delayed committed input event uses its upstream audio offset when available. Output reuses the same stale-epoch gate as PCM. The app displays transcription in memory for the current browser session. Replay retains only word-match results and metrics. `/ws` remains the [offline mock](m0.md).

The binary header is 10 bytes. Header integers use network byte order. PCM payload samples use little-endian order.

| Offset | Field |
| --- | --- |
| 0 | Protocol version, currently 1 |
| 1 | Media kind (1 input PCM, 2 complete input JPEG, 3 output PCM, 4 partial input JPEG, 5 final input JPEG piece) |
| 2–5 | Unsigned sequence per media stream |
| 6–9 | Unsigned playback epoch, zero on browser input |

Input audio is exactly 640 bytes per packet and sequences are contiguous. JPEG is capped at 256 KiB. The browser sends JPEG pieces of up to 8 KiB with a shared frame sequence, and the server reassembles one frame at a time. Complete JPEG packets remain available to replay clients.

The browser routes microphone samples into the worklet only after provider readiness. The `ready` event advertises an eight-packet audio send window. A cumulative `audio_ack` advances the window after a group of packets is consumed by the upstream sender. During brief transport stalls the browser keeps PCM in order, pauses camera uploads, and retries once capacity returns. The browser allows up to 300 ms of unsent audio before ending a persistently congested session. A `speech_start` advances the epoch. The worklet clears at local onset and rejects delayed old audio. The server sends manual `activity_start` in Optimized and relies on Gemini's automatic detection in Baseline. The provider's `interrupted` message is an acknowledgment observable at the client. Local speech starting before Gemini emits output is treated as continuation for playback and does not create an acknowledgment requirement. If output has started, the server suppresses stale audio until Gemini confirms interruption, finishes generation or the turn, or reports that it is waiting for user input. An interruption stops generation immediately and can be followed by a separate turn-complete trailer. When the boundary is missing, the server keeps the session open and drops ambiguous audio until a later boundary permits safe playback. Upstream and downstream queues close on sustained overload. 

If permissions fail, open the loopback URL and allow the devices in browser settings. If Gemini rejects the session, check the free-tier project, model, and quota. The app surfaces sanitized error categories and closes resources on disconnect. If a device disconnects or a session times out, select **Start session** to create a fresh connection.

The acoustic detector uses PCM energy, a lower speech-hold threshold for quiet syllables, and an adaptive noise floor. The browser requests echo cancellation, noise suppression, and gain control when the device supports them. Very long pauses can still split a query. Physical speaker echo and noise remain part of the manual validation matrix.

## Timing and latency changes

The `timing` event uses the backend monotonic clock to report last voiced packet arrival to the local endpoint, endpoint to actual manual dispatch, provider/network wait to first PCM, and time from first PCM queued to browser WebSocket write. Baseline uses its local endpoint as an estimate because Gemini's automatic activity-end occurs remotely. The browser independently estimates speech end to PCM arrival and render using its capture timeline. These clocks are never subtracted from each other. The provider/network interval is observable as a whole. The API supplies no model-only inference timestamp.

Optimized sends manual activity end without first uploading a JPEG. It can prioritize recently changed video during the quiet tail, within the existing one-frame-per-second limit. Adaptive selection excludes old change candidates, and the browser reuses its canvas backing size. Baseline retains automatic VAD, periodic video, and its original JPEG quality. Playback starts with a 100 ms cushion or when the response ends. An underrun increases the next buffer target by 40 ms up to 240 ms. A clean response reduces the target by 20 ms down to 100 ms. A local onset pauses playback immediately and holds queued PCM until the server confirms the turn or brief quiet allows playback to resume. The worklet ignores ordinary end-of-turn drain in the underrun count.

Immediate local playback quiet and Gemini's generation acknowledgment are distinct. A matched acknowledgment gets an elapsed time. A confirmed cancellation observed before a usable local onset is labelled confirmed with timing unavailable. Optimized also measures manual dispatch to provider acknowledgment on the backend clock.

## Echo and endpoint evidence

Browser echo cancellation remains enabled. The worklet also compares the microphone packet with a short, local history of rendered output. A strongly correlated packet with little independent speech energy is replaced with silence before local VAD and provider upload. Uncorrelated foreground speech still cancels local playback immediately. The worklet reports a local cut separately from Gemini's interruption event. An acknowledgment for the cancelled generation can update diagnostics even if its terminal event arrived first. It has no authority to clear the replacement response. When playback is interrupted after generation already completed, a provider acknowledgment may never be emitted.

Optimized uses a fixed 520 ms silence window. The experimental recognition-based shortcut was removed to protect pauses in spoken queries. The Baseline still uses provider VAD. These are silence thresholds rather than TTFAB claims. Provider acknowledgment is timed at our client or server receipt, and Gemini does not expose the internal cancellation timestamp.
