"""Run the live UI in headless Chrome with explicitly synthetic media devices."""
import argparse
import base64
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen

from websockets.sync.client import connect

from benchmarks.replay import synthesize

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def finish(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=8)


def run(args):
    with TemporaryDirectory(prefix="wipro-browser-", ignore_cleanup_errors=True) as temporary, ExitStack() as stack:
        path = Path(temporary)
        loopback = getattr(args, "loopback", False)
        verify_playback = getattr(args, "verify_playback", False) or loopback
        echo_gain = getattr(args, "echo_gain", 0.5)
        pcm = synthesize(path, "voice", "Describe the rectangle in one complete sentence" if verify_playback else "Say the color of the rectangle")
        ends = [len(pcm) / 32000]
        if args.barge:
            pcm += bytes(32000 * 3) + synthesize(path, "count", "Count slowly from one to eighty")
            ends.append(len(pcm) / 32000)
            pcm += bytes(43200) + synthesize(path, "stop", "Stop counting and say stopped")
            ends.append(len(pcm) / 32000)
        chrome = subprocess.Popen([
            args.chrome, "--headless", "--remote-debugging-port=0",
            f"--user-data-dir={path / 'chrome'}", "--no-first-run",
            "--disable-background-networking", "--autoplay-policy=no-user-gesture-required",
            args.url,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(finish, chrome)

        deadline = time.monotonic() + 12
        port_file = path / "chrome" / "DevToolsActivePort"
        while not port_file.exists():
            if chrome.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Headless Chrome did not start")
            time.sleep(.1)
        port = int(port_file.read_text().splitlines()[0])
        with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as response:
            target = next(page for page in json.load(response) if page["type"] == "page")
        with connect(target["webSocketDebuggerUrl"], open_timeout=3) as socket:
            command = 0

            def evaluate(expression):
                nonlocal command
                command += 1
                socket.send(json.dumps({
                    "id": command, "method": "Runtime.evaluate",
                    "params": {"expression": expression, "returnByValue": True, "userGesture": True},
                }))
                while True:
                    message = json.loads(socket.recv(timeout=5))
                    if message.get("id") == command:
                        return message.get("result", {}).get("result", {}).get("value")

            while not evaluate("document.readyState === 'complete' && !!document.querySelector('#start:not([disabled])')"):
                if time.monotonic() > deadline:
                    raise RuntimeError("Voice agent UI did not load")
                time.sleep(.1)
            encoded = json.dumps(base64.b64encode(pcm).decode())
            evaluate("""
            window.AudioContext = class extends window.AudioContext {
              constructor(options) {
                super({ ...options, sinkId: { type: 'none' } });
                window.appAudioContext ??= this;
              }
            };
            window.trace = { echoes: 0, localCuts: [], localEchoScores: [], providerAcks: [], completedPlayback: [], renderedSamples: {}, pcmSamples: {} };
            window.AudioWorkletNode = class extends window.AudioWorkletNode {
              constructor(context, name, options) {
                super(context, name, options);
                if (name !== 'voice-pcm') return;
                let epoch = 0;
                this.port.addEventListener('message', ({data}) => {
                  if (data.type === 'first_render') epoch = data.epoch;
                  if (data.type === 'playback_complete') window.trace.completedPlayback.push(data.epoch);
                  if (data.type === 'echo_rejected') window.trace.echoes++;
                  if (data.type === 'local_onset' && data.hadAudio) {
                    window.trace.localCuts.push(data.epoch);
                    window.trace.localEchoScores.push(data.echoScore ?? null);
                  }
                });
                const meter = context.createScriptProcessor(256, 1, 1);
                meter.onaudioprocess = ({inputBuffer}) => {
                  if (!epoch) return;
                  let nonzero = 0;
                  for (const sample of inputBuffer.getChannelData(0)) if (Math.abs(sample) > .002) nonzero++;
                  window.trace.renderedSamples[epoch] = (window.trace.renderedSamples[epoch] ?? 0) + nonzero;
                };
                this.connect(meter);
                meter.connect(context.destination);
                if (window.echoInput) this.connect(window.echoInput);
              }
            };
            window.WebSocket = class extends window.WebSocket {
              constructor(...args) {
                super(...args);
                this.addEventListener('message', ({data}) => {
                  if (typeof data === 'string') {
                    const event = JSON.parse(data);
                    if (event.type === 'interrupted') window.trace.providerAcks.push(event.epoch);
                    return;
                  }
                  if (!(data instanceof ArrayBuffer) || !window.fixtureEnds) return;
                  const epoch = new DataView(data).getUint32(6);
                  window.trace.pcmSamples[epoch] = (window.trace.pcmSamples[epoch] ?? 0) + (data.byteLength - 10) / 2;
                  if (epoch > 0 && epoch <= window.fixtureEnds.length) {
                    window.fixtureFirstMs[epoch] ??= performance.now() - window.fixtureEnds[epoch - 1];
                  }
                });
              }
            };
            navigator.mediaDevices.getUserMedia = async () => {
              const context = window.appAudioContext;
              await context.resume();
              const raw = Uint8Array.from(atob(""" + encoded + """), c => c.charCodeAt(0));
              const input = new DataView(raw.buffer);
              const buffer = context.createBuffer(1, raw.length / 2, 16000);
              const samples = buffer.getChannelData(0);
              for (let i = 0; i < samples.length; i++) samples[i] = input.getInt16(i * 2, true) / 32768;
              const source = context.createBufferSource();
              source.buffer = buffer;
              const output = context.createMediaStreamDestination();
              source.connect(output);
              if (""" + json.dumps(loopback) + """) {
                const delay = context.createDelay();
                const gain = context.createGain();
                delay.delayTime.value = .036;
                gain.gain.value = """ + json.dumps(echo_gain) + """;
                delay.connect(gain).connect(output);
                window.echoInput = delay;
              }
              const start = context.currentTime + 4;
              window.fixtureFirstMs = {};
              const clockStart = performance.now() + (start - context.currentTime) * 1000;
              window.fixtureEnds = """ + json.dumps(ends) + """.map(end => clockStart + end * 1000);
              source.start(start);
              const canvas = document.createElement('canvas');
              canvas.width = 640; canvas.height = 480;
              const ctx = canvas.getContext('2d');
              const draw = () => {
                ctx.fillStyle = '#eee'; ctx.fillRect(0, 0, 640, 480);
                ctx.fillStyle = 'blue'; ctx.fillRect(160, 120, 320, 240);
              };
              draw();
              const timer = setInterval(draw, 100);
              window.fixtureCleanup = () => { clearInterval(timer); context.close(); };
              return new MediaStream([...output.stream.getAudioTracks(), ...canvas.captureStream(10).getVideoTracks()]);
            };
            document.querySelector('#mode').value = """ + json.dumps(args.mode) + """;
            document.querySelector('#consent').checked = true;
            document.querySelector('#start').click();
            """)
            deadline = time.monotonic() + 26
            result = {}
            while time.monotonic() < deadline:
                result = evaluate("""Object.fromEntries(
                  ['status-live','model','first','render','frames','quiet','ack','underruns'].map(
                    id => [id, document.getElementById(id).textContent]
                  )
                )""") or {}
                if (
                    "Ready for your next question" in result.get("status-live", "")
                    and evaluate(f"window.fixtureFirstMs?.[{len(ends)}] !== undefined")
                ):
                    # The provider can complete while PCM is still queued to render.
                    if not verify_playback or evaluate(f"window.trace.completedPlayback.includes({len(ends)})"):
                        time.sleep(.3)
                        break
                time.sleep(.15)
            rows = evaluate("""Object.fromEntries(['you', 'assistant'].map(role =>
              [role, [...document.querySelectorAll('#transcript .' + role + ' p')].filter(p => p.textContent.trim()).length]
            ))""")
            known_end_ms = evaluate("window.fixtureFirstMs")
            trace = evaluate("({...window.trace, renderSampleRate: window.appAudioContext.sampleRate})")
            evaluate("window.fixtureCleanup?.(); document.querySelector('#stop').click()")
            return {
                "mode": args.mode,
                "fixture": "Chrome canvas MediaStream and 16 kHz synthesized voice MediaStream, silent render sink",
                "browser_fixture_end_to_first_pcm_ms": {
                    epoch: round(value, 1) for epoch, value in (known_end_ms or {}).items()
                },
                "metrics": result,
                "transcript_rows": rows,
                "playback_trace": trace,
                "synthetic_loopback": loopback,
                "loopback_gain": echo_gain if loopback else None,
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-free-tier", action="store_true", required=True)
    parser.add_argument("--barge", action="store_true")
    parser.add_argument("--loopback", action="store_true", help="Feed delayed assistant output into the synthetic mic.")
    parser.add_argument("--echo-gain", type=float, choices=[0.18, 0.5], default=0.5)
    parser.add_argument("--mode", choices=["optimized", "baseline"], default="optimized")
    parser.add_argument("--chrome", default=CHROME)
    parser.add_argument("--url", default="http://127.0.0.1:8000/")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-transcript", action="store_true")
    parser.add_argument("--verify-playback", action="store_true")
    options = parser.parse_args()
    results = run(options)
    record = json.dumps(results, indent=2)
    options.output.write_text(record + "\n")
    print(record)
    if options.loopback or options.verify_playback:
        trace = results["playback_trace"]
        rendered = trace["renderedSamples"].get("1", 0) / trace["renderSampleRate"]
        if (options.loopback and not trace["echoes"]) or 1 in trace["localCuts"] or 1 not in trace["completedPlayback"] or rendered < .5:
            raise SystemExit("First response playback was incomplete")
    if options.verify_transcript and not all((results.get("transcript_rows") or {}).get(role) for role in ("you", "assistant")):
        raise SystemExit("Both transcript roles were not visible")
    durations = results["browser_fixture_end_to_first_pcm_ms"].values()
    if len(durations) < (3 if options.barge else 1) or any(value < 0 for value in durations):
        raise SystemExit("Missing or misaligned fixture response epochs")
