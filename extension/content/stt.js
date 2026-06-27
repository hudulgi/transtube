// STT capture: taps the visible player's audio via captureStream(), chunks raw
// PCM, and streams it to the background (which relays to the backend /stt WS).
// Exposes window.TransTubeSTT for overlay.js (same content-script isolated world).
//
// NOTE: real-time capture means subtitles trail speech by a few seconds. A future
// enhancement can run a hidden player ahead for look-ahead; this is the verifiable core.

(() => {
  "use strict";
  const log = (...a) => console.debug("[TransTube/STT]", ...a);

  // The client just streams continuous ~0.5s frames (tagged with video time); the
  // backend runs Silero VAD to segment them into whole utterances before STT.
  const FRAME_SEC = 0.5;

  // YouTube marks the player with `ad-showing` during ads; skip capture so ad audio
  // isn't transcribed (and the content's currentTime is frozen during ads anyway).
  function isAdShowing() {
    const p = document.querySelector("#movie_player, .html5-video-player");
    return !!p && p.classList.contains("ad-showing");
  }

  // chrome.runtime messaging JSON-serializes payloads (ArrayBuffers are lost),
  // so PCM is base64-encoded for transport and decoded in the background.
  function b64FromFloat32(f32) {
    const bytes = new Uint8Array(f32.buffer, f32.byteOffset, f32.byteLength);
    let binary = "";
    const CH = 0x8000; // chunk to stay under String.fromCharCode arg limits
    for (let i = 0; i < bytes.length; i += CH) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
    }
    return btoa(binary);
  }

  const STT = {
    active: false,
    port: null,
    portAlive: false,
    ctx: null,
    nodes: null,
    buffers: [],
    bufLen: 0,
    chunkStartSec: 0,
    sampleRate: 0,
    video: null,
    onSegments: null,

    async start({ video, sourceLang, targetLang, onSegments }) {
      if (this.active) this.stop();
      this.video = video;
      this.onSegments = onSegments;

      let stream;
      try {
        stream = video.captureStream ? video.captureStream() : video.mozCaptureStream();
      } catch (e) {
        log("captureStream() failed:", e);
        return false;
      }
      const audioTracks = stream.getAudioTracks();
      if (!audioTracks.length) {
        log("no audio track from captureStream() — capture not possible");
        return false;
      }

      this.ctx = new AudioContext();
      await this.ctx.resume().catch(() => {});
      this.sampleRate = this.ctx.sampleRate;

      try {
        await this.ctx.audioWorklet.addModule(chrome.runtime.getURL("content/pcm-worklet.js"));
      } catch (e) {
        log("audioWorklet.addModule failed:", e);
        this.stop();
        return false;
      }

      const source = this.ctx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(this.ctx, "pcm-capture", {
        processorOptions: { frameSize: 2048 },
      });
      const silent = this.ctx.createGain();
      silent.gain.value = 0; // process audio without playing it back
      source.connect(node);
      node.connect(silent);
      silent.connect(this.ctx.destination);
      this.nodes = { source, node, silent };

      this.buffers = [];
      this.bufLen = 0;

      node.port.onmessage = (e) => {
        if (!this.active || this.video.paused || isAdShowing()) {
          // Drop any partial frame so we don't straddle the pause/ad gap.
          if (this.bufLen) { this.buffers = []; this.bufLen = 0; }
          return;
        }
        if (this.bufLen === 0) this.chunkStartSec = this.video.currentTime; // frame start time
        this.buffers.push(e.data); // Float32Array copy from the worklet
        this.bufLen += e.data.length;
        if (this.bufLen >= this.sampleRate * FRAME_SEC) this._flush();
      };

      this.port = chrome.runtime.connect({ name: "stt" });
      this.portAlive = true;
      this.port.onMessage.addListener((msg) => {
        if (msg?.type === "segments" && this.onSegments) this.onSegments(msg.segments);
        else if (msg?.type === "error") log("backend:", msg.message);
      });
      this.port.onDisconnect.addListener(() => {
        this.portAlive = false;
        const err = chrome.runtime.lastError?.message;
        log("stt port disconnected" + (err ? ` (${err})` : "") + " — stopping capture");
        this.stop();
      });
      try {
        this.port.postMessage({ type: "init", sourceLang, targetLang });
      } catch (e) {
        log("init post failed:", e);
        this.stop();
        return false;
      }

      this.active = true;
      log("started", { sampleRate: this.sampleRate });
      return true;
    },

    _flush() {
      const total = this.bufLen;
      const merged = new Float32Array(total);
      let off = 0;
      for (const b of this.buffers) { merged.set(b, off); off += b.length; }
      this.buffers = [];
      this.bufLen = 0;
      if (!this.port || !this.portAlive) return;
      try {
        this.port.postMessage({
          type: "audio",
          startSec: this.chunkStartSec,
          sampleRate: this.sampleRate,
          pcmB64: b64FromFloat32(merged), // base64; ArrayBuffers don't survive messaging
        });
      } catch (e) {
        this.portAlive = false;
        log("audio post failed — stopping:", e.message);
        this.stop();
      }
    },

    stop() {
      this.active = false;
      try { if (this.nodes) { if (this.nodes.node) this.nodes.node.port.onmessage = null; this.nodes.source.disconnect(); this.nodes.node.disconnect(); this.nodes.silent.disconnect(); } } catch {}
      try { if (this.ctx) this.ctx.close(); } catch {}
      try { if (this.port) this.port.disconnect(); } catch {}
      this.nodes = null; this.ctx = null; this.port = null; this.portAlive = false; this.buffers = []; this.bufLen = 0;
      log("stopped");
    },
  };

  window.TransTubeSTT = STT;
})();
