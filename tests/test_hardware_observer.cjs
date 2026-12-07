"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {installRecorder} = require("../hardware_lab/observer/observer.js");
const manifest = require("../hardware_lab/observer/manifest.json");

function fixture() {
  const calls = [], hid = new EventTarget();
  class Device extends EventTarget {
    vendorId = 0x35d8;
    productId = 0x011c;
    productName = "simulated";
    collections = [{inputReports: [{reportId: 75}], outputReports: [{reportId: 75}]}];
    call(method, args) {
      calls.push({method, args, receiver: this});
      if (this.failSync) throw this.failSync;
      this.result = this.failAsync ? Promise.reject(this.failAsync) : Promise.resolve(this.reply);
      return this.result;
    }
    open() { return this.call("open", []); }
    close() { return this.call("close", []); }
    sendReport(...args) { return this.call("sendReport", args); }
    sendFeatureReport(...args) { return this.call("sendFeatureReport", args); }
    receiveFeatureReport(...args) { return this.call("receiveFeatureReport", args); }
    emitInput(id, data) {
      this.dispatchEvent(Object.assign(new Event("inputreport"), {reportId: id, data}));
    }
  }
  return {recorder: installRecorder(Device.prototype, hid), Device, hid, calls};
}

test("manifest confines observation to the official top frame at document start", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.permissions, undefined);
  assert.equal(manifest.background, undefined);
  assert.deepEqual(manifest.content_scripts, [{
    matches: ["https://hub.moondroplab.tech/*"], js: ["observer.js"],
    run_at: "document_start", world: "MAIN", all_frames: false
  }]);
});

test("installation, markers and snapshots produce zero native calls", () => {
  const {recorder, calls} = fixture();
  recorder.mark("before");
  assert.throws(() => recorder.mark(""));
  assert.deepEqual(recorder.snapshot().events.map(x => x.phase), ["operator-mark"]);
  assert.deepEqual(calls, []);
});

test("observes the page's calls once with original receiver, arguments and Promise", async () => {
  const {recorder, Device, calls} = fixture();
  const d = new Device();
  await d.open();
  const backing = Uint8Array.of(42, 0x80, 3, 42);
  const payload = backing.subarray(1, 3);
  const promise = d.sendReport(75, payload);
  assert.equal(promise, d.result);
  assert.equal(calls.at(-1).receiver, d);
  assert.equal(calls.at(-1).args[1], payload);
  const data = new DataView(backing.buffer, 1, 2);
  d.emitInput(75, data);
  backing.fill(99);
  await promise;
  await d.close();
  const trace = recorder.snapshot();
  assert.deepEqual(calls.map(x => x.method), ["open", "sendReport", "close"]);
  const tx = trace.events.find(x => x.direction === "host-to-device");
  const rx = trace.events.find(x => x.direction === "device-to-host");
  assert.deepEqual(tx.bytes, [0x80, 3]);
  assert.deepEqual(rx.bytes, [0x80, 3]);
  assert.equal(rx.call, null);
  assert.equal(trace.events.find(x => x.seq > rx.seq).call, tx.call);
  assert.deepEqual(trace.events.map(x => x.seq), trace.events.map((_, i) => i + 1));
  assert.equal(trace.status.pending, 0);
  assert.equal(trace.status.unclassifiedOut, 0);
  assert.deepEqual(trace.status.warnings, []);
  tx.bytes[0] = 0;
  assert.equal(recorder.snapshot().events.find(x => x.direction === "host-to-device").bytes[0], 0x80);
});

test("feature results preserve DataView extent; rejection or throw does not trigger retries", async () => {
  const {recorder, Device, calls} = fixture();
  const d = new Device();
  await d.open();
  d.reply = new DataView(Uint8Array.of(9, 11, 12, 9).buffer, 1, 2);
  assert.equal(await d.receiveFeatureReport(75), d.reply);
  await d.sendFeatureReport(75, Uint8Array.of(11).buffer);
  d.failAsync = new Error("synthetic");
  await assert.rejects(d.sendReport(75, Uint8Array.of(11)), e => e === d.failAsync);
  d.failSync = new TypeError("synthetic");
  assert.throws(() => d.sendReport(75, Uint8Array.of(12)), e => e === d.failSync);
  const trace = recorder.snapshot();
  assert.equal(calls.length, 5);
  assert.equal(trace.status.pending, 0);
  assert.equal(trace.status.unclassifiedOut, 3);
  assert.deepEqual(trace.events.filter(x => x.method === "receiveFeatureReport").at(-1).bytes, [11, 12]);
  assert.deepEqual(trace.events.filter(x => x.error).map(x => x.phase), ["rejected", "threw"]);
  assert.ok(trace.status.warnings.includes("api-failure"));
});

test("classifies exact known reads or 63-byte zero padding and keeps every transmitted byte", async () => {
  const {recorder, Device} = fixture();
  const d = new Device();
  await d.open();
  for (const prefix of [[128, 3], [128, 15, 0], [128, 9, 24, 0, 7, 0]]) {
    await d.sendReport(75, Uint8Array.from(prefix));
    const data = new Uint8Array(63);
    data.set(prefix);
    await d.sendReport(75, data);
  }
  assert.equal(recorder.status().unclassifiedOut, 0);
  const nonzero = new Uint8Array(63);
  nonzero.set([128, 3]); nonzero[62] = 1;
  for (const bytes of [nonzero, [128, 3, 0], [128, 9, 24, 0, 8, 0], new Uint8Array(64)]) {
    await d.sendReport(75, Uint8Array.from(bytes));
  }
  const trace = recorder.snapshot();
  assert.equal(trace.status.unclassifiedOut, 4);
  assert.equal(trace.events.filter(x => x.bytes?.length === 63).length, 4);
});

test("excludes unrelated devices, records no consumer report payload and separates disconnect", async () => {
  const {recorder, Device, hid} = fixture();
  const other = new Device();
  other.productId = 12;
  await other.open();
  await other.sendReport(75, Uint8Array.of(99));
  other.emitInput(75, Uint8Array.of(99));
  assert.deepEqual(recorder.snapshot().events, []);
  const d = new Device();
  await d.open();
  d.emitInput(1, Uint8Array.of(99));
  await new Device().open();
  hid.dispatchEvent(Object.assign(new Event("disconnect"), {device: other}));
  hid.dispatchEvent(Object.assign(new Event("disconnect"), {device: d}));
  const trace = recorder.snapshot();
  assert.equal(trace.events.filter(x => x.phase === "disconnect").length, 1);
  assert.ok(trace.events.every(x => x.bytes === undefined));
  assert.deepEqual(trace.status.warnings, ["unexpected-report-id", "another-matching-handle", "disconnected"]);
});

test("surfaces capture gaps and limits without delaying or dropping official calls", async () => {
  const {recorder, Device, calls} = fixture();
  const d = new Device();
  const large = new Uint8Array(1024 * 1024 + 1);
  await d.sendReport(75, large);
  Device.prototype.close = () => Promise.resolve();
  const status = recorder.status();
  assert.deepEqual(status.warnings, ["missing-open", "trace-limit", "replaced-hook-close"]);
  assert.equal(status.dropped, 1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].args[1], large);
});
