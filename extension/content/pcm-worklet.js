// AudioWorkletProcessor that captures mono PCM and posts it to the main thread in
// modest blocks (default 2048 frames) to keep message overhead low. Replaces the
// deprecated ScriptProcessorNode.
class PCMCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this._frame = (options.processorOptions && options.processorOptions.frameSize) || 2048;
    this._buf = new Float32Array(this._frame);
    this._n = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        this._buf[this._n++] = ch[i];
        if (this._n >= this._frame) {
          this.port.postMessage(this._buf.slice(0, this._n));
          this._n = 0;
        }
      }
    }
    return true; // keep the processor alive
  }
}

registerProcessor("pcm-capture", PCMCapture);
