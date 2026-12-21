// Streaming box-filter resampling, with fractional input samples carried between bins.
class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super(); this.remaining = sampleRate / 16000; this.sum = 0;
    this.frame = new Int16Array(1600); this.index = 0;
  }
  process(inputs) {
    const channels = inputs[0];
    if (!channels || !channels.length || !channels[0].length) return true;
    for (let i = 0; i < channels[0].length; i++) {
      let value = 0;
      for (const channel of channels) value += channel[i] || 0;
      value /= channels.length;
      let available = 1;
      while (available > 1e-8) {
        const take = Math.min(available, this.remaining);
        this.sum += value * take; this.remaining -= take; available -= take;
        if (this.remaining < 1e-8) {
          const x = Math.max(-1, Math.min(1, this.sum / (sampleRate / 16000)));
          this.frame[this.index++] = x < 0 ? Math.round(x * 32768) : Math.round(x * 32767);
          this.sum = 0; this.remaining = sampleRate / 16000;
          if (this.index === this.frame.length) {
            const packet = new ArrayBuffer(3201); const view = new DataView(packet);
            view.setUint8(0, 1);
            for (let j = 0; j < this.frame.length; j++) view.setInt16(1 + j * 2, this.frame[j], true);
            this.port.postMessage(packet, [packet]); this.index = 0;
          }
        }
      }
    }
    return true;
  }
}
registerProcessor('capture-processor', CaptureProcessor);
