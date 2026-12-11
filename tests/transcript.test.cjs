const assert = require("node:assert/strict");
const { test } = require("node:test");

class Element {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.textContent = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren() { this.children = []; }
  insertBefore(child, before) {
    const index = before ? this.children.indexOf(before) : this.children.length;
    this.children.splice(index, 0, child);
  }
}

test("interim changes replace hypotheses and final fragments retain both labelled turns", async () => {
  const { Transcript } = await import("../frontend/assets/transcript.mjs");
  globalThis.document = { createElement: () => new Element() };
  const list = new Element();
  list.parentElement = { scrollHeight: 0, scrollTop: 0, clientHeight: 10 };
  const transcript = new Transcript(list, {});
  transcript.advance(1);
  transcript.update(1, "you", "Can you see a cap", { interim: true });
  transcript.update(1, "you", "Can you see a cat", { interim: true });
  transcript.update(1, "you", "Can you see", {});
  assert.equal(list.children[0].children[1].textContent, "Can you see a cat");
  transcript.update(1, "you", "a cat?", { finished: true });
  transcript.update(1, "you", "Can you see a cat?", { finished: true });
  transcript.update(1, "assistant", "Yes, I can see a ca");
  transcript.update(1, "assistant", "t.");
  transcript.update(1, "assistant", "Yes, I can see a cat.", { finished: true });
  assert.deepEqual(list.children.map((row) => row.children.slice(0, 2).map((item) => item.textContent)), [
    ["You", "Can you see a cat?"], ["Assistant", "Yes, I can see a cat."],
  ]);
});

test("late user finals remain in their own turn; interrupted output is frozen", async () => {
  const { Transcript } = await import("../frontend/assets/transcript.mjs");
  globalThis.document = { createElement: () => new Element() };
  const list = new Element();
  list.parentElement = { scrollHeight: 0, scrollTop: 0, clientHeight: 10 };
  const transcript = new Transcript(list, {});
  transcript.advance(1);
  transcript.update(1, "assistant", "There is");
  transcript.advance(2, true);
  transcript.update(2, "you", "Stop", { interim: true });
  transcript.update(1, "you", "What is this?", { finished: true });
  transcript.update(1, "assistant", " stale text", { finished: true });
  transcript.update(2, "assistant", "Okay.", { finished: true });
  assert.deepEqual(list.children.map((row) => row.children.map((item) => item.textContent)), [
    ["You", "What is this?", ""], ["Assistant", "There is", "Interrupted"],
    ["You", "Stop", ""], ["Assistant", "Okay.", ""],
  ]);
});

test("rapid transcript updates batch layout and preserve manual scroll", async (t) => {
  const { Transcript } = await import("../frontend/assets/transcript.mjs");
  globalThis.document = { createElement: () => new Element() };
  const frames = [];
  globalThis.requestAnimationFrame = (callback) => frames.push(callback);
  t.after(() => { delete globalThis.requestAnimationFrame; });
  const list = new Element();
  let reads = 0;
  list.parentElement = { get scrollHeight() { reads++; return 500; }, scrollTop: 400, clientHeight: 100 };
  const transcript = new Transcript(list, {});
  transcript.advance(1);
  transcript.update(1, "assistant", "A");
  transcript.update(1, "assistant", " short");
  transcript.update(1, "assistant", " reply.");
  assert.equal(reads, 0);
  assert.equal(frames.length, 1);
  list.parentElement.scrollTop = 100;
  frames.shift()();
  assert.equal(reads, 1);
  assert.equal(list.parentElement.scrollTop, 100);
  assert.equal(list.children[0].children[1].textContent, "A short reply.");
});
