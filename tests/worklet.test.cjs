const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const source = readFileSync("frontend/assets/pcm-worklet.js", "utf8");

function makeWorklet(rate) {
  const events = [];
  let PCM;
  const scope = {
    sampleRate: rate, currentFrame: 0,
    AudioWorkletProcessor: class {
      constructor() { this.port = { postMessage: (message) => events.push(message) }; }
    },
    registerProcessor: (_, implementation) => { PCM = implementation; },
  };
  vm.runInNewContext(source, scope);
  const worklet = new PCM();
  return {
    events,
    bypassEcho: () => { worklet.isPlaybackEcho = () => false; },
    send: (message) => worklet.port.onmessage({ data: message }),
    render(sample, quanta) {
      let buffer;
      for (let i = 0; i < quanta; i++) {
        const input = typeof sample === "function"
          ? Float32Array.from({ length: 128 }, (_, offset) => sample(scope.currentFrame + offset))
          : new Float32Array(128).fill(sample);
        buffer = new Float32Array(128);
        worklet.process([[input]], [[buffer]]);
        scope.currentFrame += 128;
      }
      return buffer;
    },
  };
}

test("captures 16 kHz PCM packets with continuous sequence at 48 and 44.1 kHz", () => {
  for (const rate of [48000, 44100]) {
    const worklet = makeWorklet(rate);
    worklet.send({ type: "capture" });
    worklet.render(0.25, Math.ceil(rate / 128));
    const packets = worklet.events.filter((event) => event.type === "capture");
    assert.equal(packets.length, 50);
    packets.forEach(({ pcm, seq }, index) => {
      assert.equal(seq, index);
      assert.equal(pcm.byteLength, 640);
      assert.equal(new DataView(pcm).getInt16(0, true), 8192);
    });
  }
});

test("acoustic onset clears rendered audio and rejects old audio across an epoch change", () => {
  const worklet = makeWorklet(48000);
  const pcm = new Int16Array(24000).fill(4096).buffer;
  worklet.send({ type: "audio", epoch: 0, pcm });
  worklet.send({ type: "capture" });
  assert.ok(worklet.render(0, 8).every((value) => value > 0));
  assert.ok(worklet.render(0.25, 34).every((value) => value === 0));
  const onset = worklet.events.find((event) => event.type === "local_onset");
  assert.ok(onset.hadAudio);
  worklet.send({ type: "audio", epoch: 0, pcm });
  assert.ok(worklet.render(0, 1).every((value) => value === 0));
  worklet.send({ type: "clear", epoch: 1, seq: onset.seq });
  worklet.send({ type: "audio", epoch: 0, pcm });
  assert.ok(worklet.render(0, 1).every((value) => value === 0));
  worklet.send({ type: "audio", epoch: 1, pcm });
  assert.ok(worklet.render(0, 1).every((value) => value > 0));
});

test("continuous microphone input starts at packet zero only after capture is enabled", () => {
  for (const rate of [44100, 48000, 96000]) {
    const worklet = makeWorklet(rate);
    worklet.render(0.18, Math.ceil(rate * 2 / 128));
    assert.equal(worklet.events.length, 0);
    worklet.send({ type: "capture" });
    for (let second = 0; second < 3; second++) {
      const blocks = Math.floor((second + 1) * rate / 128) - Math.floor(second * rate / 128);
      for (let block = 0; block < blocks; block++) {
        worklet.render(0.06 * Math.sin(block * 0.73), 1);
      }
    }
    const packets = worklet.events.filter((event) => event.type === "capture");
    assert.ok(packets.length >= 149 && packets.length <= 150);
    packets.forEach((packet, index) => assert.equal(packet.seq, index));
  }
});

test("an isolated loud mic block during playback does not flush the response", () => {
  const worklet = makeWorklet(48000);
  const pcm = new Int16Array(10000).fill(4096).buffer;
  worklet.send({ type: "audio", epoch: 0, pcm });
  worklet.send({ type: "capture" });
  worklet.render(0.3, 6);
  assert.ok(worklet.render(0, 16).every((value) => value > 0));
  assert.equal(worklet.events.filter((event) => event.type === "local_onset").length, 0);
});

test("playback starts immediately, and only a gap followed by more audio counts as an underrun", () => {
  const worklet = makeWorklet(48000);
  const tiny = new Int16Array(240).fill(4096).buffer;
  worklet.send({ type: "audio", epoch: 0, pcm: tiny });
  assert.ok(worklet.render(0, 1).some((value) => value > 0));
  worklet.render(0, 8);
  assert.equal(worklet.events.filter(({ type }) => type === "underrun").length, 0);
  worklet.send({ type: "audio", epoch: 0, pcm: tiny });
  assert.ok(worklet.render(0, 1).every((value) => value === 0));
  assert.equal(worklet.events.filter(({ type }) => type === "underrun").length, 1);
  worklet.send({ type: "end", epoch: 0 });
  assert.ok(worklet.render(0, 1).some((value) => value > 0));
  worklet.render(0, 8);
  assert.equal(worklet.events.filter(({ type }) => type === "underrun").length, 1);
});

function runColdEcho({ bypass = false, mixed = false, rate = 48000 } = {}) {
  const worklet = makeWorklet(rate);
  if (bypass) worklet.bypassEcho();
  worklet.send({ type: "capture" });
  worklet.send({ type: "clear", epoch: 1, seq: 0 });
  const pcm = Int16Array.from({ length: 24000 }, (_, i) =>
    10000 * Math.sin(i * .052 + i * i * 0.0000007) + 3000 * Math.sin(i * .097));
  worklet.send({ type: "audio", epoch: 1, pcm: pcm.buffer });
  const output = [];
  const delay = Math.round(rate * .0375);
  for (let quantum = 0; quantum < Math.ceil(rate * .9 / 128); quantum++) {
    const rendered = worklet.render((frame) => {
      const echo = .47 * (output[frame - delay] ?? 0);
      const nearEnd = mixed && frame >= rate * .18 ? .17 * Math.sin(frame * 2 * Math.PI * 413 / rate) : 0;
      return echo + nearEnd;
    }, 1);
    output.push(...rendered);
  }
  return { events: worklet.events, output };
}

test("repeated cold worklets reject render-only echo that used to cut the first response", () => {
  const before = runColdEcho({ bypass: true });
  assert.ok(before.events.some((event) => event.type === "local_onset" && event.hadAudio && event.epoch === 1));
  for (const rate of [44100, 48000, 48000]) {
    const after = runColdEcho({ rate });
    assert.ok(after.events.some((event) => event.type === "echo_rejected"));
    assert.equal(after.events.some((event) => event.type === "local_onset"), false);
    assert.ok(after.output.slice(-4096).some((value) => Math.abs(value) > 0.05));
  }
});

test("genuine speech over first-response echo still clears playback", () => {
  const { events, output } = runColdEcho({ mixed: true });
  const interrupt = events.find((event) => event.type === "local_onset");
  assert.equal(interrupt.hadAudio, true);
  assert.equal(interrupt.epoch, 1);
  assert.ok(interrupt.frame < 48000 * .26);
  assert.ok(output.slice(-4096).every((value) => value === 0));
});

test("a late flush for the cancelled epoch leaves a fresh response intact", () => {
  const worklet = makeWorklet(48000);
  worklet.send({ type: "clear", epoch: 2, seq: 0 });
  worklet.send({ type: "audio", epoch: 2, pcm: new Int16Array(2400).fill(8192).buffer });
  worklet.send({ type: "flush", epoch: 1 });
  assert.ok(worklet.render(0, 10).every((value) => value > 0));
});

test("cold playback completion is signalled after the queued response drains", () => {
  const worklet = makeWorklet(48000);
  worklet.send({ type: "clear", epoch: 1, seq: 0 });
  worklet.send({ type: "audio", epoch: 1, pcm: new Int16Array(2400).fill(8192).buffer });
  worklet.send({ type: "end", epoch: 1 });
  assert.equal(worklet.events.some((event) => event.type === "playback_complete"), false);
  worklet.render(0, 50);
  assert.equal(worklet.events.filter((event) => event.type === "playback_complete" && event.epoch === 1).length, 1);
});

test("a fresh response can absorb a short delivery gap before its first render", () => {
  const worklet = makeWorklet(48000);
  const pcm = new Int16Array(480).fill(8192).buffer;
  worklet.send({ type: "capture", bufferPlayback: true });
  worklet.send({ type: "clear", epoch: 1, seq: 0 });
  worklet.send({ type: "audio", epoch: 1, pcm });
  assert.ok(worklet.render(0, 10).every((sample) => sample === 0));
  for (let i = 0; i < 4; i++) worklet.send({ type: "audio", epoch: 1, pcm });
  assert.ok(worklet.render(0, 10).every((sample) => sample > 0));
  assert.equal(worklet.events.some(({ type }) => type === "underrun"), false);
});

test("an unconfirmed local onset pauses but does not discard the rest of the reply", () => {
  const worklet = makeWorklet(48000);
  const packet = new Int16Array(24000).fill(4096).buffer;
  worklet.send({ type: "capture" });
  worklet.send({ type: "clear", epoch: 1, seq: 0 });
  worklet.send({ type: "audio", epoch: 1, pcm: packet });
  worklet.render(0, 8);
  assert.ok(worklet.render(0.25, 34).every((value) => value === 0));
  worklet.send({ type: "audio", epoch: 1, pcm: packet });
  worklet.send({ type: "end", epoch: 1 });
  assert.ok(worklet.render(0, 48).some((value) => value > 0));
  worklet.render(0, 800);
  assert.equal(worklet.events.filter(({ type }) => type === "local_onset").length, 1);
  assert.deepEqual(worklet.events.filter(({ type }) => type === "playback_complete").map(({ epoch }) => epoch), [1]);
});

test("three consecutive responses retain every sample through delivery stalls", () => {
  const worklet = makeWorklet(48000);
  const initial = new Int16Array(2400).fill(8192).buffer;
  const tail = new Int16Array(360).fill(8192).buffer;
  worklet.send({ type: "capture", bufferPlayback: true });
  for (let epoch = 1; epoch <= 3; epoch++) {
    worklet.send({ type: "clear", epoch, seq: epoch * 1000 });
    worklet.send({ type: "audio", epoch, pcm: initial });
    let rendered = 0;
    const sample = (quanta) => {
      for (let i = 0; i < quanta; i++) {
        rendered += worklet.render(0, 1).filter((value) => value > 0).length;
      }
    };
    sample(60); // The next WS message can be delayed while the page is busy.
    worklet.send({ type: "audio", epoch, pcm: tail });
    sample(16);
    worklet.send({ type: "end", epoch });
    sample(60);
    assert.equal(rendered, 5520);
  }
  assert.deepEqual(worklet.events.filter(({ type }) => type === "playback_complete").map(({ epoch }) => epoch), [1, 2, 3]);
  assert.deepEqual(worklet.events.filter(({ type }) => type === "underrun").map(({ epoch }) => epoch), [1]);
});

test("an unconfirmed onset before the first packet does not mute the whole response", () => {
  const worklet = makeWorklet(48000);
  worklet.send({ type: "clear", epoch: 1, seq: 0 });
  worklet.send({ type: "capture", bufferPlayback: true });
  worklet.render(.2, 18);
  worklet.send({ type: "audio", epoch: 1, pcm: new Int16Array(4800).fill(8192).buffer });
  worklet.send({ type: "end", epoch: 1 });
  worklet.render(0, 150);
  assert.deepEqual(worklet.events.filter(({ type }) => type === "playback_complete").map(({ epoch }) => epoch), [1]);
});

test("continuous background and a transient do not reach either VAD during playback", () => {
  const worklet = makeWorklet(48000);
  worklet.send({ type: "capture" });
  for (let epoch = 1; epoch <= 3; epoch++) {
    worklet.send({ type: "clear", epoch, seq: epoch * 1000 });
    worklet.send({ type: "audio", epoch, pcm: new Int16Array(48000).fill(4096).buffer });
    worklet.send({ type: "end", epoch });
    worklet.render(frame => .035 * Math.sin(frame * .61), 22);
    worklet.render(frame => .12 * Math.sin(frame * .61), 18);
    worklet.render(frame => .035 * Math.sin(frame * .61), 713);
  }
  const captures = worklet.events.filter(({ type }) => type === "capture");
  assert.ok(captures.every(({ seq, pcm }, index) => seq === index && new Uint8Array(pcm).every(value => !value)));
  assert.equal(worklet.events.filter(({ type }) => type === "local_onset").length, 0);
  assert.deepEqual(worklet.events.filter(({ type }) => type === "playback_complete").map(({ epoch }) => epoch), [1, 2, 3]);
});
