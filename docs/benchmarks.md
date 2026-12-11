# Benchmark results

Run the app first. The Mac replay uses `say` and `afconvert` to generate temporary synthetic speech, with static and changing JPEG rectangles. The local WebSocket client uses its own monotonic clock. Transcripts are held in memory for expected-word matching. The JSON records expected words, matches, denominators, timing, and failures.

```sh
.venv/bin/python -m benchmarks.replay --confirm-free-tier --barge --output benchmarks/replay-new.json --csv benchmarks/replay-new.csv
.venv/bin/python -m benchmarks.browser_smoke --confirm-free-tier --barge --mode optimized --output benchmarks/browser-new.json
```

The small paired replay uses three scored turns per configuration (static red, changed blue, context recall), plus an optional long response and interruption. Baseline and Optimized both use `gemini-4-live` on the same machine. This is a feasibility sample against the free quota. The initial run is preserved. Its first prompt was split by VAD near a sentence pause and the two subsequent scenarios in each mode were skipped after failure. The initial harness repeated the error in those skipped rows. The paired run uses single-phrase prompts and counts only executed turns. [Initial diagnostic run](../benchmarks/results-initial.json) · [Paired run](../benchmarks/results-local.json)

| Measurement | Baseline | Optimized |
| --- | ---: | ---: |
| Scored turns completed | 3/3 | 3/3 |
| Expected words matched | 3/3 | 3/3 |
| Mean end-to-first-PCM | 1,119.4 ms | 1,094.8 ms |
| Median end-to-first-PCM | 1,094.6 ms | 1,041.0 ms |
| p95 end-to-first-PCM, nearest rank | 1,200.3 ms | 1,231.5 ms |
| Strictly below 500 ms | 0/3 | 0/3 |
| Provider interruption acknowledgment | 297.0 ms | 290.0 ms |
| Frames sent / received | 28 / 141 | 11 / 126 |
| JPEG bytes sent | 226,312 | 88,881 |

The optimized mode sent about 56% fewer frames per received frame. Provider token telemetry uses the latest usage update, and absent image or video token details remain unknown. An earlier replay collector represented missing visual modality details as zero. The replay latency ends at the local WebSocket client. The browser UI estimates speech end from the last voiced input packet on its audio timeline. Provider acknowledgment is an observable cancellation proxy. The playback quiet indicator measures the worklet's render boundary, so physical output device latency requires a separate measurement.

## Browser fixture

The browser fixture injects a synthetic voice MediaStream and a generated canvas MediaStream into headless Chrome. The app still runs its own MediaStream capture, AudioWorklet, media WebSocket, and Gemini session. Chrome uses a silent output sink. The benchmark uses one browser monotonic clock from the scheduled last speech sample at the fixture source to the first response PCM received by the page. The page independently estimates end-to-first-render from the local VAD endpoint. The scheduled sample clock can include synthetic MediaStream buffering before capture.

| Browser fixture measurement | Baseline | Optimized |
| --- | ---: | ---: |
| Scheduled end → first PCM (3 turns) | 1,082.4 / 1,053.5 / 1,220.4 ms | 1,059.6 / 1,322.4 / 1,292.2 ms |
| Median, 3 turns | 1,082.4 ms | 1,292.2 ms |
| Strictly below 500 ms | 0/3 | 0/3 |
| Worklet quiet estimate, 1 interruption | 40 ms | 40 ms |
| Provider interruption acknowledgment, 1 interruption | 292 ms | 298 ms |
| Frames sent / received | 14 / 69 | 6 / 69 |
| Playback underruns | 0 | 1 |

```mermaid
xychart-beta
  title "Browser medians and latency target"
  x-axis ["Baseline", "Optimized", "Target"]
  y-axis "End to first PCM (ms)" 0 --> 1500
  bar [1082.4, 1292.2, 500]
```

Optimized sent 57% fewer frames in the paired browser fixture. The browser and replay latency comparisons differed in direction, with three scored turns per mode in each harness. The local worklet estimate comes from the detected audio-packet onset and render boundary. Physical playback and server-side cancellation time require separate measurement. The earlier headless fake-device startup stalled before reaching the server. [Baseline browser record](../benchmarks/browser-baseline.json) · [Optimized browser record](../benchmarks/browser-local.json) · [Fake-device timeout](../benchmarks/browser-fake-device-timeout.json)

## Turn-boundary regression

Gemini Live replay completed a 3.82-second, two-clause question with a 360 ms pause, recalled its code word on the next turn, and acknowledged a genuine interruption in both modes. Provider interruption acknowledgments were 287.5 ms in Baseline and 294.0 ms in Optimized. The paused query reached first PCM at 1,312.8 ms and 1,341.5 ms respectively at the local replay client. The longer silence threshold favors complete questions and adds endpoint delay. [Turn regression results](../benchmarks/turn-regression.json)

```sh
.venv/bin/python -m benchmarks.replay --confirm-free-tier --natural-pauses --barge --output benchmarks/turn-regression-new.json
```

## Physical browser checks

1. Allow microphone and camera in a normal Chrome session on the loopback URL. Ask about an object, exchange its color or label, then ask what appeared first.
2. Use a longer answer and speak over its beginning, middle, and end. Check that playback stops, speech is retained, and a fresh answer starts without old audio. Repeat with room noise and speaker echo.
3. Exercise camera and microphone denial, device removal, Stop, and reconnect. For timing, annotate the spoken end and interruption onset and record physical output using a synchronized loopback recording. Compare a larger paired set before making claims about visual accuracy or target attainment.

## Transcript and performance update

The instrumented pre-change replay (3 turns per mode) measured median end-to-first-PCM of 1,104.3 ms in Baseline and 987.0 ms in Optimized. The backend speech endpoint took about 520 ms in both. The median upstream interval was 595.6 ms in Baseline (anchored at the local endpoint) and 481.6 ms in Optimized (anchored at manual activity end). Median dispatch and server send queueing each stayed under 1 ms. The application retains the pause-safe endpoint from the turn-boundary fix. The server's upstream interval includes network and provider time. [Instrumented pre-change replay](../benchmarks/ui-perf-before.json)

Headless Chrome exercised three synthetic turns per mode with real Gemini output and a silent audio sink. Both transcripts contained three user and three assistant rows. The browser fixture median was 1,412.9 ms in Baseline and 1,042.0 ms in Optimized. Local render quiet was estimated at 40 ms in both. Gemini interruption acknowledgment was 170 ms in Baseline and 414 ms in Optimized in one interruption each. Baseline sent 15 of 74 frames and reported zero playback underruns. Optimized sent 6 of 70 frames and reported one. The new underrun counter requires playback to resume after a gap, so previously reported end-of-turn drains are excluded. [Baseline browser result](../benchmarks/ui-browser-baseline.json) · [Optimized browser result](../benchmarks/ui-browser-optimized.json)

Run a larger paired replay with identical 16 kHz speech and JPEG fixtures:

```sh
.venv/bin/python -m benchmarks.replay --confirm-free-tier --rounds 10 --barge \
  --output benchmarks/ui-perf-new.json --csv benchmarks/ui-perf-new.csv
```

Each round runs both modes in alternating order, with three scored turns per mode and barge-in on the first round. The command stops on a reported quota error. Frame and visual token telemetry are snapshots. Visual tokens use the latest provider usage report per session rather than a billable-usage total.

### Paired run after the changes

All 30 scored turns per mode completed on the free-tier project. These are synthetic local-WebSocket measurements from the fixture's speech end to first native Gemini PCM. The before-change sample contains three turns per mode, so the before/after medians should be read as observed values, with limited evidence about change over time. The new modes comparison uses ten paired rounds and alternating order. [Full 60-trial record](../benchmarks/ui-perf-after.json)

| Measurement | Baseline | Optimized |
| --- | ---: | ---: |
| Pre-change median (3 turns each) | 1,104.3 ms | 987.0 ms |
| Post-change mean (30 each) | 1,231.1 ms | 1,411.7 ms |
| Post-change median | 1,092.2 ms | 1,239.8 ms |
| Post-change p95 | 2,498.9 ms | 2,607.1 ms |
| Post-change minimum–maximum | 931.0–2,604.9 ms | 958.3–3,171.7 ms |
| Strictly below 500 ms | 0/30 (0%) | 0/30 (0%) |
| Visual expected words matched | 19/20 | 20/20 |
| Context expected words matched | 10/10 | 10/10 |
| JPEG frames sent / received | 200 / 1,009 | 89 / 1,035 |
| JPEG bytes sent | 1,620,116 | 720,795 |
| Median last-reported visual tokens per round | 329 | 329 |
| Median backend speech endpoint | 520.9 ms | 520.8 ms |
| Median upstream interval | 587.3 ms | 734.2 ms |
| Median endpoint dispatch / backend send queue | 0.0 / 0.2 ms | 0.0 / 0.2 ms |
| Provider interruption acknowledgment (one replay each) | 270.1 ms | 293.4 ms |

Optimized transmitted about 57% fewer frames per received frame. Reported visual token snapshots were unchanged at the median. Median latest frame age in the Optimized replay snapshots was 130 ms, compared with 134 ms in the pre-change single-round snapshot. The replay used the same JPEG fixture encoding for both modes. The provider and network interval remains a major latency cost, and the full live replay shows slower Optimized latency for this sample. The browser samples used a silent sink and have separate timings and underrun counts. Physical-device TTFAB, underruns, and playback cancellation need a new paired hardware run.

## Cold playback and endpoint follow-up

The cold-start loopback fixture sends a delayed copy of the actual first rendered reply into the synthetic microphone. Its trace distinguishes render-only echo, an application-side playback cut, and Gemini's interruption event. The pre-refinement trace reproduced a first-epoch local cut with later provider acknowledgment in Baseline. Optimized also cut epoch 1 locally without receiving a provider acknowledgment. Misaligned epochs in those failure records are diagnostic data, not latency trials. [Baseline failure trace](../benchmarks/cold-echo-baseline-1.json) · [Optimized failure trace](../benchmarks/cold-echo-optimized-1.json)

The endpoint comparison used synthesized “Hello,” a two-clause camera question with a 360 ms pause, and a contextual follow-up. The fixed Optimized reference used three turns and had a 1,282.0 ms median to first PCM. The paired run after introducing the guarded native greeting hint used six turns per mode. Native recognition did not supply a qualified fast hint before these greeting deadlines, so the backend still detected the endpoint in about 520–521 ms. The 140 ms confirmed-hint path is covered offline. No measured live latency gain can be attributed to it. [Fixed reference](../benchmarks/endpoint-fixed-reference.json) · [Paired endpoint run](../benchmarks/endpoint-adaptive.json)

| Synthetic replay after changes | Baseline | Optimized |
| --- | ---: | ---: |
| Mean | 1,284.1 ms | 1,449.7 ms |
| Median | 1,256.2 ms | 1,285.8 ms |
| p95 (nearest rank) | 1,590.7 ms | 2,118.8 ms |
| Minimum–maximum | 1,028.0–1,590.7 ms | 1,160.2–2,118.8 ms |
| Strictly under 500 ms | 0/6 | 0/6 |
| Visual answer matches | 2/2 | 2/2 |
| Context answer matches | 1/2 | 1/2 |
| Frames sent / received | 52 / 262 | 20 / 232 |
| Observed provider interruption event (one each) | 294.8 ms | 285.2 ms |

Optimized sent about 57% fewer frames per received frame. The device report of 865 ms to first audio and 521 ms to endpoint is a separate physical observation. The local playback and upstream acknowledgment clocks represent different events. If generation had finished before local playback was interrupted, Gemini may have no in-progress generation to cancel. The client cannot infer or time an internal server cancellation from playback quiet.

```sh
.venv/bin/python -m benchmarks.browser_smoke --confirm-free-tier --verify-transcript --loopback --mode optimized --output benchmarks/cold-new.json
.venv/bin/python -m benchmarks.replay --confirm-free-tier --endpoint-study --barge --rounds 2 --output benchmarks/endpoint-new.json
```

### Fresh playback verification

Two new Chrome profiles and Gemini sessions per mode completed the queued first response without injected echo. The worklet reported a completed epoch with no local cut in all four. The assistant transcript was present in every session. This verifies cold initialization, provider streaming, and normal queue drain with synthetic input. [Baseline cold run](../benchmarks/cold-clean-baseline-2.json) · [Optimized cold run](../benchmarks/cold-clean-optimized-2.json)

The synthetic echo injection bypasses the hardware and browser microphone canceller. It remains a stress case. At a gain of 0.18, one of four runs reached the next-question state with no local cut and rendered roughly 2.82 seconds of non-silent first-response audio. Three still ended early. At a gain of 0.5 the test still reproduced first-epoch cuts. Browser-native cancellation is requested for all system audio on devices that advertise it, with the usual browser cancellation retained on other devices. Real speaker and microphone testing is still needed. [Moderate loopback success](../benchmarks/cold-moderate-optimized-1.json) · [Strong loopback cutoff](../benchmarks/cold-playback-optimized-2.json)

The offline fixture reproduces a worklet-local cut independently of Gemini and verifies that mixed foreground speech can still cut first-response playback. The full clean browser run can be repeated with `--verify-playback --verify-transcript`. Add `--loopback --echo-gain 0.18` for the moderate echo fixture and use `0.5` for the strong one.
