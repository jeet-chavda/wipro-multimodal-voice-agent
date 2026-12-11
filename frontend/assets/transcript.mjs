function merge(current, incoming, inferSpace = true) {
  if (!incoming || current.trim() === incoming.trim()) return current;
  if (!current || incoming.startsWith(current)) return incoming;
  if (current.startsWith(incoming)) return current;
  // Realtime fragments can overlap a previously delivered word or phrase.
  for (let n = Math.min(current.length, incoming.length); n >= 2; n--) {
    if (current.endsWith(incoming.slice(0, n)) &&
        (n === incoming.length || /\s|[.,!?;:]/.test(incoming[n]))) {
      return current + incoming.slice(n);
    }
  }
  const separator = !inferSpace || /^[\s.,!?;:’']/u.test(incoming) || /\s$/u.test(current) ? "" : " ";
  return current + separator + incoming;
}

export class Transcript {
  constructor(list, placeholder) {
    this.list = list;
    this.placeholder = placeholder;
    this.reset();
  }

  reset() {
    this.entries = new Map();
    this.pendingText = new Map();
    this.paintScheduled = false;
    this.activeEpoch = 0;
    this.list.replaceChildren();
    this.placeholder.hidden = false;
  }

  advance(epoch, interrupted) {
    if (epoch <= this.activeEpoch) return;
    if (interrupted) this.finishAssistant(this.activeEpoch, true);
    else this.finishAssistant(this.activeEpoch, false);
    this.activeEpoch = epoch;
  }

  update(epoch, role, text, { interim = false, finished = false } = {}) {
    if (!Number.isInteger(epoch) || epoch < 1 || epoch > this.activeEpoch) return;
    if ((role === "assistant" || interim) && epoch !== this.activeEpoch) return;
    const key = epoch * 2 + (role === "assistant" ? 1 : 0);
    let entry = this.entries.get(key);
    if (!entry && !text.trim()) return;
    if (!entry) {
      const row = document.createElement("li");
      const label = document.createElement("strong");
      const message = document.createElement("p");
      const state = document.createElement("small");
      label.textContent = role === "assistant" ? "Assistant" : "You";
      row.className = `message ${role}`;
      row.append(label, message, state);
      row.dataset.order = String(key);
      const next = Array.from(this.list.children).find((item) => Number(item.dataset.order) > key);
      this.list.insertBefore(row, next ?? null);
      this.entries.set(key, entry = { row, message, state, confirmed: "", preview: "" });
      this.placeholder.hidden = true;
    }
    if (entry.done) return;
    if (interim) {
      entry.preview = text;
    } else {
      entry.confirmed = merge(entry.confirmed, text || (finished ? entry.preview : ""), role === "you");
      if (finished || !entry.preview.startsWith(entry.confirmed)) entry.preview = "";
    }
    const display = entry.preview.startsWith(entry.confirmed) ? entry.preview : merge(entry.confirmed, entry.preview);
    this.pendingText.set(entry.message, display);
    if (finished) entry.done = true;
    if (this.paintScheduled) return;
    this.paintScheduled = true;
    const pending = this.pendingText;
    const paint = () => {
      if (pending !== this.pendingText) return;
      this.paintScheduled = false;
      const box = this.list.parentElement;
      const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
      for (const [message, value] of pending) {
        if (message.textContent !== value) message.textContent = value;
      }
      pending.clear();
      if (follow) box.scrollTop = box.scrollHeight;
    };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(paint);
    else paint();
  }

  finishAssistant(epoch, interrupted) {
    const entry = this.entries.get(epoch * 2 + 1);
    if (!entry) return;
    entry.done = true;
    if (interrupted) entry.state.textContent = "Interrupted";
  }
}
