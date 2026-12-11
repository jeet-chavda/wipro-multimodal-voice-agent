class VoicePCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.packet = new ArrayBuffer(640);
    this.view = new DataView(this.packet);
    this.index = 0;
    this.weight = 0;
    this.sum = 0;
    this.seq = 0;
    this.capture = false;
    this.chunks = [];
    this.queued = 0;
    this.position = 0;
    this.epoch = 0;
    this.wasPlaying = false;
    this.gap = false;
    this.ended = false;
    this.rebufferUntil = 0;
    this.bufferMs = 100;
    this.underran = false;
    this.localPause = false;
    this.pauseQuiet = 0;
    this.renderedEpoch = -1;
    this.completedEpoch = -1;
    this.muted = false;
    this.muteUntilSeq = -1;
    this.noise = 0.003;
    this.voiced = this.quiet = this.energy = 0;
    this.speaking = false;
    this.lastVoiceSeq = -1;
    // 4 kHz playback reference, covering up to 250 ms of acoustic delay.
    this.reference = new Float32Array(2048);
    this.microphone = new Float32Array(80);
    this.micBands = new Float32Array(4);
    this.referenceSum = this.referenceFrames = 0;
    this.referenceClock = this.referencePhase = 0;
    this.lastRender = -2048;
    this.echoRun = false;
    this.echoPath = null;
    this.playbackCandidates = [];
    this.playbackNoise = 0.006;
    this.port.onmessage = ({ data }) => {
      if (data.type === "capture") {
        this.capture = true;
        this.startBuffer = Boolean(data.bufferPlayback);
      }
      if (data.type === "end" && data.epoch === this.epoch) {
        this.ended = true;
        this.gap = false;
        this.reportPlaybackComplete();
      }
      if (data.type === "flush" && data.epoch === this.epoch) this.clearPlayback();
      if (data.type === "input_end" && data.epoch === this.epoch && this.lastVoiceSeq <= data.seq) {
        this.speaking = false;
        this.voiced = this.quiet = 0;
      }
      if (data.type === "clear" && data.epoch > this.epoch) {
        const newerPause = this.localPause && data.seq < this.muteUntilSeq;
        const pauseQuiet = this.pauseQuiet;
        this.clearPlayback();
        this.epoch = data.epoch;
        this.muted = this.localPause = newerPause;
        if (newerPause) this.pauseQuiet = pauseQuiet;
      }
      if (data.type === "audio" && data.epoch === this.epoch && (!this.muted || this.localPause)) {
        const view = new DataView(data.pcm);
        const samples = new Float32Array(view.byteLength / 2);
        if (this.queued + samples.length > 24000 * 8) {
          this.port.postMessage({ type: "overflow" });
          return;
        }
        for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
        if (this.gap) {
          this.gap = false;
          this.port.postMessage({ type: "underrun", epoch: this.epoch });
          this.underran = true;
          this.bufferMs = Math.min(240, this.bufferMs + 40);
          this.beginBuffering();
        }
        if (this.startBuffer && this.renderedEpoch !== this.epoch && !this.chunks.length) {
          this.beginBuffering();
        }
        this.chunks.push(samples);
        this.queued += samples.length;
      }
    };
  }

  beginBuffering() {
    this.rebufferUntil = currentFrame + Math.round(sampleRate * this.bufferMs / 1000);
  }

  reportPlaybackComplete() {
    if (this.ended && !this.chunks.length && !this.muted &&
        this.renderedEpoch === this.epoch && this.completedEpoch !== this.epoch) {
      this.completedEpoch = this.epoch;
      if (!this.underran) this.bufferMs = Math.max(100, this.bufferMs - 20);
      this.port.postMessage({ type: "playback_complete", epoch: this.epoch });
    }
  }

  clearPlayback() {
    const hadAudio = this.queued > 0 || this.wasPlaying;
    this.chunks = [];
    this.queued = this.position = 0;
    this.wasPlaying = false;
    this.localPause = false;
    this.pauseQuiet = 0;
    this.underran = false;
    this.gap = this.ended = false;
    this.rebufferUntil = 0;
    return hadAudio;
  }

  isPlaybackEcho() {
    const size = 80;
    if (this.referenceClock - this.lastRender > 1000 + size) return false;
    let sum = 0;
    let squares = 0;
    this.micBands.fill(0);
    for (let i = 0; i < size; i++) {
      const at = i * 8;
      const value = (this.view.getInt16(at, true) + this.view.getInt16(at + 2, true) +
        this.view.getInt16(at + 4, true) + this.view.getInt16(at + 6, true)) / 131072;
      this.microphone[i] = value;
      sum += value;
      squares += value * value;
      this.micBands[Math.floor(i / 20)] += value * value;
    }
    const energy = squares - sum * sum / size;
    if (energy < size * 0.000036) return false;
    // A strongly matched render signal with little independent residual is
    // echo. Keep mixed speech, even if it overlaps with much louder playback.
    const latest = this.referenceClock - size;
    let best = 0;
    let matchesTrackedPath = false;
    let bestPath = null;
    const path = this.echoPath;
    const recentPath = path && this.referenceClock - path.clock < 2000;
    const inputRms = Math.sqrt(energy / size);
    const residualLimit = Math.max(size * 0.000064, energy * 0.075);
    for (let lag = 0; lag <= 1000 && latest - lag >= 0; lag++) {
      let referenceSum = 0;
      let referenceSquares = 0;
      let cross = 0;
      for (let i = 0; i < size; i++) {
        const reference = this.reference[(latest - lag + i) & 2047];
        referenceSum += reference;
        referenceSquares += reference * reference;
        cross += reference * this.microphone[i];
      }
      const variance = referenceSquares - referenceSum * referenceSum / size;
      if (variance < size * 0.000016) continue;
      const covariance = cross - referenceSum * sum / size;
      const gain = covariance / variance;
      const matched = covariance * gain;
      if (gain > 0.025 && gain < 2.5) {
        const score = matched / energy;
        best = Math.max(best, score);
        if (matched >= 0.82 * energy && energy - matched < residualLimit) {
          const candidate = { lag, gain, clock: this.referenceClock, score: matched / energy };
          if (recentPath && Math.abs(lag - path.lag) <= 8) {
            this.echoPath = candidate;
            return true;
          }
          if (!bestPath || candidate.score > bestPath.score) bestPath = candidate;
        }
        if (recentPath && Math.abs(lag - path.lag) <= 64) {
          const predicted = path.gain * Math.sqrt(referenceSquares / size);
          const similarWave = matched >= 0.32 * energy;
          if (!similarWave && (Math.abs(lag - path.lag) > 12 || Math.abs(inputRms - predicted) > predicted * 0.18 + 0.003)) {
            continue;
          }
          if (inputRms > predicted * 1.25 + 0.009 || inputRms < predicted * 0.6) continue;
          // Require the short-term energy envelope to track the calibrated
          // echo path. Independent near-end energy can break this match.
          let mismatches = 0;
          for (let block = 0; block < 4; block++) {
            let blockPower = 0;
            for (let i = block * 20; i < (block + 1) * 20; i++) {
              const reference = this.reference[(latest - lag + i) & 2047];
              blockPower += reference * reference;
            }
            const micRms = Math.sqrt(this.micBands[block] / 20);
            const renderRms = path.gain * Math.sqrt(blockPower / 20);
            if (micRms > renderRms * 1.35 + 0.012 || micRms < renderRms * 0.5) mismatches++;
          }
          if (mismatches <= (similarWave ? 1 : 0)) matchesTrackedPath = true;
        }
      }
    }
    this.echoScore = best;
    if (bestPath && !matchesTrackedPath) this.echoPath = bestPath;
    return Boolean(bestPath || matchesTrackedPath);
  }

  sendCapture(packet, suppress = false) {
    if (suppress) new Uint8Array(packet.pcm).fill(0);
    this.port.postMessage(packet, [packet.pcm]);
  }

  capturePacket(frame, echo) {
    const packet = { type: "capture", pcm: this.packet, seq: this.seq, frame };
    const rms = Math.sqrt(this.energy / 320) / 32768;
    const nearPlayback = this.queued > 0 || this.referenceClock - this.lastRender <= 1080;
    if (!this.speaking && (nearPlayback || this.playbackCandidates.length)) {
      const threshold = Math.max(0.032, this.noise * 3, this.playbackNoise * 2);
      if (!echo && rms >= threshold) {
        this.playbackCandidates.push(packet);
        if (this.playbackCandidates.length < 4) {
          this.energy = 0;
          return;
        }
        const first = this.playbackCandidates[0];
        this.voiced = 1;
        this.detectOnset(frame, first);
        for (const candidate of this.playbackCandidates.splice(0)) this.sendCapture(candidate);
        return;
      }
      for (const candidate of this.playbackCandidates.splice(0)) this.sendCapture(candidate, true);
      if (!echo && rms < threshold) this.playbackNoise += (rms - this.playbackNoise) * 0.08;
      this.voiced = 0;
      this.energy = 0;
      this.sendCapture(packet, true);
      return;
    }
    this.detectOnset(frame);
    this.sendCapture(packet);
  }

  detectOnset(frame, first) {
    const rms = Math.sqrt(this.energy / 320) / 32768;
    this.energy = 0;
    const voiced = rms >= (this.speaking ? Math.max(0.008, this.noise * 2) : Math.max(0.012, this.noise * 3));
    if (voiced) this.lastVoiceSeq = this.seq;
    if (this.localPause) {
      this.pauseQuiet = rms >= Math.max(0.023, this.playbackNoise * 1.5) ? 0 : this.pauseQuiet + 1;
      if (this.pauseQuiet >= 6) {
        // No server turn change confirmed the local onset. Resume at the
        // same sample after brief quiet, instead of losing the rest of the reply.
        this.localPause = false;
        this.muted = false;
      }
    }
    if (this.speaking) {
      this.quiet = voiced ? 0 : this.quiet + 1;
      if (this.quiet >= 26) {
        this.speaking = false;
        this.voiced = this.quiet = 0;
      }
      return;
    }
    if (!voiced) this.noise = this.noise * 0.97 + Math.min(rms, 0.02) * 0.03;
    this.voiced = voiced ? this.voiced + 1 : 0;
    if (this.voiced < 2) return;
    this.speaking = true;
    this.muted = true;
    this.muteUntilSeq = first ? first.seq + 1 : this.seq;
    const hadAudio = this.queued > 0 || this.wasPlaying;
    this.localPause = true;
    this.pauseQuiet = 0;
    this.port.postMessage({
      type: "local_onset", epoch: this.epoch, seq: this.muteUntilSeq, frame, onset: (first?.frame ?? frame) - Math.round(sampleRate * (first ? 0.02 : 0.04)), hadAudio, echoScore: this.echoScore,
    });
  }

  process(inputs, outputs) {
    const channels = inputs[0];
    const out = outputs[0][0];
    const interval = sampleRate / 16000;
    const step = 24000 / sampleRate;
    for (let i = 0; i < out.length; i++) {
      if (this.capture && channels.length) {
        let sample = 0;
        for (const channel of channels) sample += channel[i] / channels.length;
        let left = 1;
        while (left > 1e-8) {
          const weight = Math.min(left, interval - this.weight);
          this.sum += weight * sample;
          this.weight += weight;
          left -= weight;
          if (this.weight >= interval - 1e-8) {
            const pcm = Math.round(Math.max(-1, Math.min(0.99996948, this.sum / interval)) * 32768);
            this.energy += pcm * pcm;
            this.view.setInt16(this.index++ * 2, pcm, true);
            this.weight = this.sum = 0;
            if (this.index === 320) {
              const echo = this.energy >= 320 * (0.008 * 32768) ** 2 && this.isPlaybackEcho();
              if (echo) {
                new Uint8Array(this.packet).fill(0);
                this.energy = 0;
                if (!this.echoRun) this.port.postMessage({ type: "echo_rejected", epoch: this.epoch, seq: this.seq });
              }
              this.echoRun = echo;
              this.capturePacket(currentFrame + i, echo);
              this.seq++;
              this.packet = new ArrayBuffer(640);
              this.view = new DataView(this.packet);
              this.index = 0;
            }
          }
        }
      }
      if (!this.muted && this.chunks.length && (!this.rebufferUntil || this.ended ||
          this.queued >= this.bufferMs * 24 || currentFrame + i >= this.rebufferUntil)) {
        this.rebufferUntil = 0;
        const chunk = this.chunks[0];
        const at = Math.floor(this.position);
        const first = chunk[at];
        const second = chunk[at + 1] ?? this.chunks[1]?.[0] ?? first;
        out[i] = first + (second - first) * (this.position - at);
        if (this.renderedEpoch !== this.epoch) {
          this.renderedEpoch = this.epoch;
          this.port.postMessage({ type: "first_render", epoch: this.epoch, frame: currentFrame + i });
        }
        this.wasPlaying = true;
        this.position += step;
        while (this.chunks.length && this.position >= this.chunks[0].length) {
          const length = this.chunks.shift().length;
          this.queued -= length;
          this.position -= length;
        }
        if (!this.chunks.length) this.position = 0;
      } else if (!this.muted && this.wasPlaying && !this.chunks.length) {
        this.gap = !this.ended;
        this.wasPlaying = false;
      }
      this.referenceSum += out[i];
      this.referenceFrames++;
      this.referencePhase += 4000;
      if (this.referencePhase >= sampleRate) {
        this.referencePhase -= sampleRate;
        const average = this.referenceSum / this.referenceFrames;
        this.reference[this.referenceClock & 2047] = average;
        if (Math.abs(average) > 0.004) this.lastRender = this.referenceClock;
        this.referenceClock++;
        this.referenceSum = this.referenceFrames = 0;
      }
    }
    this.reportPlaybackComplete();
    return true;
  }
}

registerProcessor("voice-pcm", VoicePCM);
