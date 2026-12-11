const assert = require("node:assert/strict");
const { test } = require("node:test");

test("delayed readiness, realistic camera frame, audio congestion and recovery", async (t) => {
  const { MediaTransport } = await import("../frontend/assets/media-transport.mjs");
  t.mock.method(globalThis.performance, "now", () => clock);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let clock = 0;
  const wire = [];
  const errors = [];
  const socket = {
    readyState: WebSocket.CONNECTING,
    bufferedAmount: 0,
    send(bytes) {
      wire.push([bytes[1], new DataView(bytes.buffer).getUint32(2), bytes.byteLength]);
      this.bufferedAmount += bytes.byteLength;
    },
  };
  const transport = new MediaTransport(socket, (error) => errors.push(error));
  const pcm = new ArrayBuffer(640);
  const jpeg = new ArrayBuffer(110000);
  const drain = () => { socket.bufferedAmount = 0; };
  const tick = (ms) => { clock += ms; t.mock.timers.tick(ms); };

  transport.capture(0, pcm, clock);
  socket.readyState = WebSocket.OPEN;
  for (let seq = 0; seq < 100; seq++) {
    transport.capture(seq, pcm, clock);
    transport.offerVideo(jpeg);
    tick(20);
  }
  assert.deepEqual(wire, []);
  assert.equal(transport.start(8), true);
  assert.equal(transport.start(8), false);
  transport.offerVideo(jpeg);
  // The old frontend enqueued 110,010 bytes here, so the next mic packet stopped the session.
  assert.deepEqual(wire, [[4, 0, 8202]]);
  for (let seq = 0; seq < 6; seq++) {
    transport.capture(seq, pcm, clock);
    tick(20);
  }
  assert.equal(transport.audio.length, 6);
  assert.deepEqual(errors, []);
  drain();
  tick(8);
  assert.deepEqual(wire.filter(([kind]) => kind === 1).map(([, seq]) => seq), [0, 1, 2]);
  drain();
  transport.acknowledge(2);
  assert.deepEqual(wire.filter(([kind]) => kind === 1).map(([, seq]) => seq), [0, 1, 2, 3, 4, 5]);
  // Continue at 50 packets/s while the large JPEG completes between audio sends.
  for (let seq = 6; seq < 80; seq++) {
    drain();
    transport.capture(seq, pcm, clock);
    drain();
    if ((seq + 1) % 3 === 0) transport.acknowledge(seq);
    drain();
    tick(8);
    drain();
    tick(12);
  }
  const audio = wire.filter(([kind]) => kind === 1);
  assert.deepEqual(audio.map(([, seq]) => seq), Array.from({ length: 80 }, (_, seq) => seq));
  const video = wire.filter(([kind]) => kind !== 1);
  assert.equal(video.reduce((sum, [, , bytes]) => sum + bytes - 10, 0), jpeg.byteLength);
  assert.equal(video.at(-1)[0], 5);
  assert.ok(video.every(([, seq, bytes]) => seq === 0 && bytes <= 8202));
  assert.deepEqual(errors, []);
  transport.close();
});

test("withheld acknowledgments bound the burst and fail only after sustained congestion", async (t) => {
  const { MediaTransport } = await import("../frontend/assets/media-transport.mjs");
  t.mock.method(globalThis.performance, "now", () => clock);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let clock = 0;
  const errors = [];
  let sent = 0;
  const socket = { readyState: WebSocket.OPEN, bufferedAmount: 0, send: () => sent++ };
  const transport = new MediaTransport(socket, (error) => errors.push(error));
  transport.start(8);
  for (let seq = 0; seq < 14; seq++) {
    transport.capture(seq, new ArrayBuffer(640), clock);
    clock += 20;
    t.mock.timers.tick(20);
  }
  assert.equal(sent, 8);
  assert.equal(transport.audio.length, 6);
  assert.deepEqual(errors, []);
  transport.acknowledge(5);
  assert.equal(sent, 14);
  assert.deepEqual(errors, []);
  transport.capture(14, new ArrayBuffer(640), clock);
  clock += 500;
  t.mock.timers.tick(500);
  assert.match(errors[0], /stayed congested/);
  assert.equal(transport.audio.length, 0);
});
