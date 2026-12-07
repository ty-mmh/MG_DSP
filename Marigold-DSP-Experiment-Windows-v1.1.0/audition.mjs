// Only call setProfile with the Original returned by prepareExperiment(). No hardware API is used here.
const SAMPLE_RATE = 96000;
const Q30 = 2 ** 30;
const PEAK_CEILING = 10 ** (-3 / 20);
const FADE_TIME = 0.025;

function poleRadius([, a1, a2]) {
  const discriminant = a1 * a1 - 4 * a2;
  if (discriminant < 0) return Math.sqrt(a2);
  return (Math.abs(a1) + Math.sqrt(discriminant)) / 2;
}

function filtersFor(profile) {
  if (profile?.name !== 'Original' || profile.sampleRate !== SAMPLE_RATE ||
      profile.bands?.length !== 8 || !Number.isFinite(profile.preampDb)) {
    throw new Error('完全な実機Originalと96 kHzの係数が必要です。');
  }
  const filters = [];
  for (const [index, band] of profile.bands.entries()) {
    const words = band?.coefficientsQ30;
    if (band?.index !== index || band.type !== 'PK' || typeof band.enabled !== 'boolean' ||
        !Array.isArray(words) || words.length !== 5 ||
        !words.every(word => Number.isInteger(word) && word >= -(2 ** 31) && word < 2 ** 31)) {
      throw new Error('バンドの実機係数を確認できません。');
    }
    const [b0, b1, b2, feedback1, feedback2] = words.map(word => word / Q30);
    const a = [1, -feedback1, -feedback2];
    const b = [b0, b1, b2];
    if (b.every((value, i) => value === a[i])) continue;
    if (!band.enabled || b0 <= 0 || poleRadius(a) >= 0.99999 ||
        poleRadius(b.map(value => value / b0)) >= 0.99999) {
      throw new Error('バイパスまたは逆フィルターの安定性を確認できないバンドがあります。');
    }
    filters.push({a, b});
  }
  return filters;
}

async function renderFilters(input, filters, inverse) {
  if (!filters.length) return input;
  const offline = new OfflineAudioContext(input.numberOfChannels, input.length, SAMPLE_RATE);
  if (offline.sampleRate !== SAMPLE_RATE) throw new Error('96 kHzでの補正を準備できません。');
  const source = offline.createBufferSource();
  source.buffer = input;
  let tail = source;
  const sections = inverse ? [...filters].reverse() : filters;
  for (const {a, b} of sections) {
    const filter = offline.createIIRFilter(inverse ? a : b, inverse ? b : a);
    tail.connect(filter);
    tail = filter;
  }
  tail.connect(offline.destination);
  source.start();
  return offline.startRendering();
}

async function samplePeak(buffer, check) {
  let peak = 0;
  let sinceYield = performance.now();
  for (let channel = 0; channel < buffer.numberOfChannels; channel++) {
    const values = buffer.getChannelData(channel);
    for (let offset = 0; offset < values.length; offset += 65536) {
      const end = Math.min(offset + 65536, values.length);
      for (let i = offset; i < end; i++) peak = Math.max(peak, Math.abs(values[i]));
      if (!Number.isFinite(peak)) throw new Error('音声または補正結果に無効なサンプルがあります。');
      if (performance.now() - sinceYield >= 16) {
        await new Promise(resolve => setTimeout(resolve, 0));
        check();
        sinceYield = performance.now();
      }
    }
  }
  return peak;
}

export class Audition {
  #change;
  #ctx;
  #profile;
  #buffers;
  #voice;
  #generation = 0;
  #playRequest = 0;
  #releaseUntil = 0;
  #offset = 0;
  #preparing = false;
  #fileName = '';
  #mode = 'original';
  #reason = '';
  #gain = 1;

  constructor({onChange} = {}) { this.#change = onChange; }

  get state() {
    const duration = this.#buffers?.original.duration ?? 0;
    const elapsed = this.#voice ? Math.max(0, this.#ctx.currentTime - this.#voice.start) : 0;
    return {
      loaded: !!this.#buffers, preparing: this.#preparing, playing: !!this.#voice,
      canFlat: !!this.#buffers?.flat, mode: this.#mode, reason: this.#reason, fileName: this.#fileName,
      duration, position: Math.min(duration, this.#offset + elapsed),
      headroomDb: this.#buffers ? 20 * Math.log10(this.#gain) : null
    };
  }

  #notify() { this.#change?.(this.state); }

  #stopVoice(immediate) {
    ++this.#playRequest;
    const voice = this.#voice;
    if (!voice) return;
    this.#offset = this.state.position;
    this.#voice = null;
    const now = this.#ctx.currentTime;
    const end = immediate ? now : now + FADE_TIME;
    this.#releaseUntil = end;
    if (immediate) voice.master.disconnect();
    else {
      voice.master.gain.cancelScheduledValues(now);
      voice.master.gain.setTargetAtTime(0, now, FADE_TIME / 6);
    }
    for (const source of voice.sources) source.stop(end);
  }

  #resetFile() {
    ++this.#generation;
    this.#stopVoice(true);
    this.#buffers = null;
    this.#fileName = '';
    this.#gain = 1;
    this.#offset = 0;
    this.#mode = 'original';
    this.#reason = '';
    this.#preparing = false;
  }

  clear() { this.setProfile(null); }

  setProfile(original) {
    this.#resetFile();
    this.#profile = null;
    try {
      if (original) this.#profile = {filters: filtersFor(original), preampDb: original.preampDb};
    } catch (error) {
      this.#reason = error.message;
      throw error;
    } finally { this.#notify(); }
  }

  async load(file) {
    this.#resetFile();
    const ticket = this.#generation;
    const profile = this.#profile;
    const check = () => {
      if (ticket !== this.#generation) throw new DOMException('音声の準備を取り消しました。', 'AbortError');
    };
    this.#preparing = true;
    this.#fileName = file?.name ?? '';
    this.#notify();
    try {
      if (!file || typeof file.arrayBuffer !== 'function' || !file.size || file.size > 256 * 1024 ** 2) {
        throw new Error('256 MiB以内のローカル音声ファイルを選んでください。');
      }
      if (typeof AudioContext !== 'function' || typeof OfflineAudioContext !== 'function') {
        throw new Error('このブラウザーではWeb Audioの試聴を利用できません。');
      }
      this.#ctx ??= new AudioContext({sampleRate: SAMPLE_RATE});
      if (this.#ctx.sampleRate !== SAMPLE_RATE) throw new Error('この出力では96 kHzの試聴を準備できません。');
      const bytes = await file.arrayBuffer();
      check();
      const original = await this.#ctx.decodeAudioData(bytes);
      check();
      if (original.sampleRate !== SAMPLE_RATE || original.numberOfChannels > 2 ||
          original.duration <= 0 || original.duration > 480) {
        throw new Error('8分以内のモノラルまたはステレオ音声を選んでください。');
      }
      const dryPeak = await samplePeak(original, check);
      check();
      let flat = null;
      let peak = dryPeak;
      if (profile) {
        // Check the modeled post-DSP Original as well as both pre-DSP signals.
        const modeledPeak = await samplePeak(await renderFilters(original, profile.filters, false), check);
        check();
        flat = await renderFilters(original, profile.filters, true);
        check();
        const compensatedPeak = await samplePeak(flat, check);
        check();
        const preamp = 10 ** (profile.preampDb / 20);
        peak = Math.max(dryPeak, compensatedPeak, preamp * Math.max(dryPeak, modeledPeak));
        if (!Number.isFinite(peak) || peak > 64 * dryPeak) {
          throw new Error('補正のピークが過大なため試聴を準備できません。');
        }
      }
      this.#gain = Math.min(1, PEAK_CEILING / Math.max(peak, Number.MIN_VALUE));
      this.#buffers = {original, flat};
      if (!flat) this.#reason = '実機Originalがないため、元音のみ再生できます。';
    } catch (error) {
      check();
      this.#reason = error.message;
      throw error;
    } finally {
      if (ticket === this.#generation) { this.#preparing = false; this.#notify(); }
    }
  }

  async play() {
    if (this.#voice) return;
    if (!this.#buffers) throw new Error('先にローカル音声を準備してください。');
    const request = ++this.#playRequest;
    const ctx = this.#ctx;
    await ctx.resume();
    if (request !== this.#playRequest) return;
    if (ctx.state !== 'running') throw new Error('ブラウザーの音声出力を開始できませんでした。');
    if (this.#offset >= this.#buffers.original.duration) this.#offset = 0;
    const start = Math.max(ctx.currentTime + 0.005, this.#releaseUntil);
    const master = ctx.createGain();
    master.gain.value = 0;
    master.gain.setTargetAtTime(this.#gain, start, FADE_TIME / 6);
    master.connect(ctx.destination);
    const voice = {start, master, gains: {}, sources: []};
    for (const [name, buffer] of Object.entries(this.#buffers)) {
      if (!buffer) continue;
      const source = ctx.createBufferSource();
      const gain = ctx.createGain();
      source.buffer = buffer;
      gain.gain.value = name === this.#mode ? 1 : 0;
      source.connect(gain);
      gain.connect(master);
      voice.gains[name] = gain;
      voice.sources.push(source);
    }
    voice.sources[0].onended = () => {
      master.disconnect();
      if (voice !== this.#voice) return;
      this.#offset = this.#buffers.original.duration;
      this.#voice = null;
      this.#notify();
    };
    this.#voice = voice;
    try {
      for (const source of voice.sources) source.start(start, this.#offset);
    } catch (error) {
      master.disconnect();
      this.#voice = null;
      throw error;
    }
    this.#notify();
  }

  pause() { this.#stopVoice(false); this.#notify(); }

  setMode(mode) {
    if (!['original', 'flat'].includes(mode) || (mode === 'flat' && !this.#buffers?.flat)) {
      throw new Error('Flatを試聴できる実機データと音声を準備してください。');
    }
    if (this.#mode === mode) return;
    this.#mode = mode;
    if (this.#voice) {
      // Complementary gains with identical time constants keep the crossfade a convex mix.
      const now = this.#ctx.currentTime;
      for (const [name, node] of Object.entries(this.#voice.gains)) {
        node.gain.setTargetAtTime(name === mode ? 1 : 0, now, FADE_TIME / 6);
      }
    }
    this.#notify();
  }
}
