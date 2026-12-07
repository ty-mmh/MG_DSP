import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Audition} from '../audition.mjs';
import {prepareExperiment} from '../experiment.mjs';
import {mockCapture, testToneHz} from './mock-capture.mjs';

const original = prepareExperiment(await mockCapture()).original;
const audio = {name: 'test.wav', size: 50, async arrayBuffer() { return new ArrayBuffer(50); }};
const unit = 2 ** 30;

function buffer(values) {
  const data = Float32Array.from(values);
  return {numberOfChannels: 1, length: data.length, duration: data.length / 96000,
    sampleRate: 96000, getChannelData: () => data};
}

function withAudio(t, samples, options = {}) {
  const calls = {sourceStarts: [], sourceStops: [], playbackGains: [], rendered: []};
  class Node {
    connect(node) { this.output = node; return node; }
    disconnect() { this.output = null; }
  }
  class Context {
    currentTime = 1;
    sampleRate = options.rate ?? 96000;
    destination = new Node();
    state = 'suspended';
    constructor() { calls.ctx = this; }
    async decodeAudioData() { return buffer(samples); }
    async resume() { if (options.resume) await options.resume; this.state = 'running'; }
    createGain() {
      const node = new Node();
      node.gain = {value: 1, events: [], cancelScheduledValues() {}, setTargetAtTime(...event) { this.events.push(event); }};
      calls.playbackGains.push(node);
      return node;
    }
    createBufferSource() {
      const node = new Node();
      node.start = (...timing) => calls.sourceStarts.push({node, timing});
      node.stop = (...timing) => calls.sourceStops.push({node, timing});
      return node;
    }
  }
  class Offline {
    sampleRate = 96000;
    destination = new Node();
    createBufferSource() { this.source = new Node(); this.source.start = () => {}; return this.source; }
    createIIRFilter(b, a) { return Object.assign(new Node(), {b, a}); }
    async startRendering() {
      let samples = Array.from(this.source.buffer.getChannelData(0));
      for (let filter = this.source.output; filter !== this.destination; filter = filter.output) {
        const output = [];
        const {a, b} = filter;
        for (let i = 0; i < samples.length; i++) {
          output.push((b[0] * samples[i] + b[1] * (samples[i-1] ?? 0) + b[2] * (samples[i-2] ?? 0) -
            a[1] * (output[i-1] ?? 0) - a[2] * (output[i-2] ?? 0)) / a[0]);
        }
        samples = output;
      }
      const result = buffer(samples);
      calls.rendered.push(result);
      return result;
    }
  }
  Object.defineProperty(globalThis, 'AudioContext', {value: Context, configurable: true});
  Object.defineProperty(globalThis, 'OfflineAudioContext', {value: Offline, configurable: true});
  t.after(() => { delete globalThis.AudioContext; delete globalThis.OfflineAudioContext; });
  return calls;
}

test('96 kHz synthetic coefficients: a tone is cut in the device model and restored by inverse', async t => {
  const samples = Array.from({length: 12000}, (_, i) => 0.8 * Math.sin(i * 2 * Math.PI * testToneHz / 96000));
  const calls = withAudio(t, samples);
  const player = new Audition();
  player.setProfile(original);
  await player.load(audio);
  assert.equal(calls.sourceStarts.length, 0);
  assert.equal(player.state.canFlat, true);
  const steadyLevel = pcm => Math.sqrt(pcm.getChannelData(0).slice(8040).reduce((sum, x) => sum + x*x, 0) / 3960);
  const dry = steadyLevel(buffer(samples));
  const forward = steadyLevel(calls.rendered[0]) / dry;
  const inverse = steadyLevel(calls.rendered[1]) / dry;
  assert.ok(forward < 0.35 && inverse > 2.9);
  assert.ok(Math.abs(forward * inverse - 1) < 1e-5);
  const compPeak = Math.max(...calls.rendered[1].getChannelData(0).map(Math.abs));
  const common = 10 ** (player.state.headroomDb / 20);
  assert.ok(Math.abs(compPeak * common - 10 ** (-3/20)) < 1e-6);
  await player.play();
  assert.deepEqual(calls.sourceStarts[0].timing, calls.sourceStarts[1].timing);
  calls.ctx.currentTime += 0.02;
  const position = player.state.position;
  player.setMode('flat');
  assert.equal(player.state.position, position);
  assert.equal(calls.sourceStarts.length, 2);
  const [, dryGain, compGain] = calls.playbackGains;
  assert.deepEqual(dryGain.gain.events[0].slice(1), compGain.gain.events[0].slice(1));
  assert.equal(dryGain.gain.events[0][0], 0);
  assert.equal(compGain.gain.events[0][0], 1);
  player.pause();
  await player.play();
  assert.equal(calls.sourceStarts[2].timing[1], position);
  player.clear();
  assert.equal(player.state.loaded, false);
  assert.equal(player.state.playing, false);
  assert.throws(() => player.setMode('flat'));
});

test('digital headroom includes original preamp and forward gains', async t => {
  const profile = structuredClone(original);
  profile.preampDb = 6;
  for (const band of profile.bands) band.coefficientsQ30 = [unit, 0, 0, 0, 0];
  // A gain-only section isolates the pre-DSP and post-DSP ceiling computation.
  profile.bands[0].coefficientsQ30[0] = 1.5 * unit;
  withAudio(t, [0, 0.8]);
  const player = new Audition();
  player.setProfile(profile);
  await player.load(audio);
  assert.ok(Math.abs(player.state.headroomDb - (-3 - 6 - 20 * Math.log10(0.8 * 1.5))) < 1e-5);
});

test('refuses non-minimum phase, near-unit inverse poles, missing evidence, and changed device state', async t => {
  withAudio(t, [0]);
  const player = new Audition();
  for (const words of [[unit, -unit, 0, 0, 0], [unit, -unit + 10, 0, 0, 0], [0, 0, 0, 0, 0], null]) {
    const profile = structuredClone(original);
    profile.bands[0].coefficientsQ30 = words;
    assert.throws(() => player.setProfile(profile));
  }
  await player.load(audio);
  assert.equal(player.state.canFlat, false);
  assert.throws(() => player.setMode('flat'));
  assert.equal(player.state.headroomDb, 0);
  player.setProfile(original);
  assert.equal(player.state.loaded, false);
  assert.equal(player.state.playing, false);
});

test('wrong context rate and empty file never start playback', async t => {
  withAudio(t, [0], {rate: 48000});
  const player = new Audition();
  player.setProfile(original);
  await assert.rejects(player.load(audio), /96 kHz/);
  await assert.rejects(player.load({...audio, size: 0}), /256 MiB/);
  assert.equal(player.state.loaded, false);
});

test('late file read and pending playback resume are cancelled on clear', async t => {
  let finishRead, finishResume;
  const calls = withAudio(t, [0, 0.1], {resume: new Promise(resolve => {finishResume = resolve;})});
  const player = new Audition();
  player.setProfile(original);
  const loading = player.load({...audio, arrayBuffer: () => new Promise(resolve => {finishRead = resolve;})});
  player.clear();
  finishRead(new ArrayBuffer(2));
  await assert.rejects(loading, {name: 'AbortError'});
  player.setProfile(original);
  await player.load(audio);
  const playing = player.play();
  player.clear();
  finishResume();
  await playing;
  assert.equal(calls.sourceStarts.length, 0);
  assert.equal(player.state.playing, false);
});

test('non-finite PCM cannot be auditioned or left over from a previous file', async t => {
  withAudio(t, [NaN]);
  const player = new Audition();
  player.setProfile(original);
  await assert.rejects(player.load(audio), /無効なサンプル/);
  assert.equal(player.state.canFlat, false);
  assert.equal(player.state.loaded, false);
});

test('a natural end restarts at zero; a stale ended event cannot stop a new track', async t => {
  const calls = withAudio(t, [0, 0.1, 0]);
  const player = new Audition();
  player.setProfile(original);
  await player.load(audio);
  await player.play();
  const oldVoice = calls.sourceStarts[0].node;
  oldVoice.onended();
  assert.equal(player.state.position, player.state.duration);
  await player.play();
  assert.equal(calls.sourceStarts[2].timing[1], 0);
  oldVoice.onended();
  assert.equal(player.state.playing, true);
});
