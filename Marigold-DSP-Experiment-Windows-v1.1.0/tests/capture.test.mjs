import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { chooseDevice, captureEq, releaseDevice } from '../capture.mjs';

const vendorCollection = {
  usagePage: 0xff01, usage: 1, children: [],
  inputReports: [{reportId: 0x24, items: []}],
  outputReports: [{reportId: 0x4b, items: []}], featureReports: []
};
const consumerCollection = {
  usagePage: 0x0c, usage: 1, children: [],
  inputReports: [{reportId: 1, items: []}], outputReports: [], featureReports: []
};

// Report layout captured from a Marigold (35d8:011c) under Windows WebHID.
function marigoldConsumerCollection() {
  function report(reportId, usage, isConstant) {
    return {reportId, items: [{usages: [usage], reportSize: 8, reportCount: 63, isConstant}]};
  }
  return {
    usagePage: 0x0c, usage: 1, type: 1, children: [], featureReports: [],
    inputReports: [
      {reportId: 0x03, items: [{usages: [0x000c00e9], reportSize: 1, reportCount: 1}]},
      report(0x4b, 0xff010001, true), report(0x54, 0xff010003, true)
    ],
    outputReports: [report(0x4b, 0xff010002, false), report(0x54, 0xff010004, false)]
  };
}

// This mock includes a granted device separate from the user's picker result.
class Picker extends EventTarget {
  devices = [];
  granted = [];
  choices = 0;
  priorGrantChecks = 0;
  async requestDevice() {
    this.choices++;
    return this.devices;
  }
  async getDevices() {
    this.priorGrantChecks++;
    return this.granted;
  }
  disconnect(device) {
    this.dispatchEvent(Object.assign(new Event('disconnect'), {device}));
  }
}

class Device extends EventTarget {
  productName = 'MOONDROP Marigold';
  vendorId = 0x35d8;
  productId = 0x1111;
  collections = [structuredClone(vendorCollection)];
  opened = false;
  opens = 0;
  closes = 0;
  requests = [];
  slot = 3;
  stopAtBand = null;
  responseIds = [0x24];

  constructor(fields = {}) { super(); Object.assign(this, fields); }
  async open() { this.opened = true; this.opens++; }
  async close() { this.opened = false; this.closes++; }
  async sendReport(reportId, request) {
    assert.equal(this.opened, true);
    this.requests.push([reportId, ...request]);
    const command = request[1];
    if (command === 9 && request[4] === this.stopAtBand) {
      picker.disconnect(this);
      return;
    }
    const view = new DataView(new ArrayBuffer(34));
    view.setUint8(0, 0x80);
    view.setUint8(1, command);
    if (command === 15) view.setUint8(3, this.slot);
    if (command === 9) {
      view.setUint8(4, request[4]);
      view.setUint16(27, 1000, true);
      view.setInt16(29, 256, true);
      view.setUint8(33, 2);
    }
    for (const id of this.responseIds) {
      this.dispatchEvent(Object.assign(new Event('inputreport'), {reportId: id, data: view}));
    }
  }
}

let picker;
let detachedEvents;
const globalNames = ['navigator', 'isSecureContext', 'dispatchEvent'];
const original = Object.getOwnPropertyDescriptors(globalThis);

function install(name, value) {
  Object.defineProperty(globalThis, name, {value, configurable: true});
}
beforeEach(() => {
  picker = new Picker();
  detachedEvents = [];
  install('navigator', {userAgent: 'node test', hid: picker});
  install('isSecureContext', true);
  install('dispatchEvent', event => { detachedEvents.push(event.type); return true; });
});
afterEach(() => {
  releaseDevice();
  for (const name of globalNames) {
    if (original[name]) Object.defineProperty(globalThis, name, original[name]);
    else delete globalThis[name];
  }
});

function assertUntouched(device) {
  assert.deepEqual([device.opens, device.closes, device.requests.length], [0, 0, 0]);
}

function emitInput(device, reportId, bytes) {
  const data = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  device.dispatchEvent(Object.assign(new Event('inputreport'), {reportId, data}));
}

test('picker snapshots all sibling descriptors without opening; EQ opens only the selected vendor interface', async () => {
  const media = new Device({collections: [consumerCollection]});
  const eq = new Device();
  picker.devices = [media, eq];
  const {report, canRead} = await chooseDevice();
  assert.equal(canRead, true);
  assert.equal(report.targetInterfaceIndex, 1);
  assert.deepEqual(report.deviceInterfaces.map(d => d.collections[0].usagePage), [0x0c, 0xff01]);
  assert.equal(report.deviceInterfaces[1].productId, 0x1111);
  assert.equal(report.eqStatus, 'not-read');
  assert.equal(report.capabilities.basis, 'upstream-registry');
  assertUntouched(media);
  assertUntouched(eq);
  const captured = await captureEq();
  assert.equal(captured.eqStatus, 'read');
  assert.equal(eq.opens, 1);
  assert.equal(eq.closes, 1);
  assertUntouched(media);
});

test('wrong identity, unqualified collection and ambiguous interfaces keep a descriptor-only snapshot', async () => {
  const cases = [
    [[new Device({productName: 'FreeDSP Pro'})], 'MODEL_MISMATCH'],
    [[new Device({vendorId: 0x2222})], 'MODEL_MISMATCH'],
    [[new Device({collections: [consumerCollection]})], 'NO_EQ_INTERFACE'],
    [[new Device(), new Device()], 'AMBIGUOUS_INTERFACE'],
    [[new Device(), new Device({productId: 0x2111, collections: [consumerCollection]})], 'AMBIGUOUS_INTERFACE']
  ];
  for (const [devices, expected] of cases) {
    picker.devices = devices;
    const chosen = await chooseDevice();
    assert.equal(chosen.canRead, false);
    assert.equal(chosen.report.eqStatus, 'unavailable');
    assert.equal(chosen.report.errors[0].code, expected);
    assert.equal(chosen.report.deviceInterfaces.length, devices.length);
    assert.equal(chosen.report.eq, null);
    await assert.rejects(captureEq(), {code: 'NO_DEVICE'});
    devices.forEach(assertUntouched);
  }
});

test('captured Consumer Control layout qualifies and only 0x4b replies complete its EQ queries', async () => {
  const device = new Device({productId: 0x011c, collections: [marigoldConsumerCollection()],
    responseIds: [0x03, 0x54, 0x4b]});
  picker.devices = [device];
  const {report, canRead} = await chooseDevice();
  assert.equal(canRead, true);
  assert.equal(report.targetInterfaceIndex, 0);
  assert.equal(report.deviceInterfaces[0].hasEqReports, true);
  assertUntouched(device);

  const captured = await captureEq();
  assert.equal(captured.eqStatus, 'read');
  assert.equal(captured.eq.complete, true);
  assert.equal(captured.eq.bands.length, 8);
  assert.equal(captured.eq.ignoredNonVendorReports, 20);
  assert.equal(captured.trace.length, 40);
  assert.deepEqual(captured.trace.slice(0, 4).map(r => [r.direction, r.reportId]),
    [['tx', 0x4b], ['rx', 0x03], ['rx', 0x54], ['rx', 0x4b]]);
  assert.equal(captured.trace.filter(r => r.disposition === 'unexpected-id').length, 20);
  assert.equal(captured.trace.filter(r => r.matched === true).length, 10);
  assert.deepEqual(captured.trace.filter(r => r.direction === 'tx').map(r => [r.reportId, ...r.bytes]),
    device.requests);
  assert.deepEqual([device.opens, device.closes, device.requests.length], [1, 1, 10]);
});

test('session trace observes reports during open and close and records duplicate replies once each', async () => {
  const bytes = Uint8Array.of(0xee, 0xa1, 0x02, 0xee).subarray(1, 3);
  class NoisyDevice extends Device {
    async open() {
      await super.open();
      emitInput(this, 0x67, bytes);
    }
    async close() {
      bytes[0] = 0xb2;
      emitInput(this, 0x68, bytes);
      await super.close();
    }
  }
  const device = new NoisyDevice({responseIds: [0x24, 0x24]});
  picker.devices = [device];
  await chooseDevice();
  const report = await captureEq();
  assert.equal(report.eqStatus, 'read');
  assert.equal(report.transport.complete, true);
  assert.equal(report.transport.droppedReports, 0);
  assert.equal(report.transport.transactions.length, 10);
  assert.ok(report.transport.transactions.every(t => t.sendStatus === 'fulfilled' && t.outcome === 'matched'));
  const extra = report.trace.filter(r => r.disposition === 'unsolicited');
  assert.deepEqual(extra.map(r => [r.reportId, ...r.bytes]), [[0x67, 0xa1, 2], [0x68, 0xb2, 2]]);
  assert.equal(report.trace[0], extra[0]);
  assert.equal(report.trace.at(-1), extra[1]);
  assert.equal(report.trace.filter(r => r.disposition === 'duplicate').length, 10);
  assert.equal(report.trace.filter(r => r.matched === true).length, 10);
  emitInput(device, 0x69, bytes);
  assert.equal(report.trace.length, 32);
});

test('rejected send and pending send with a reply are distinguishable in the exported transactions', async () => {
  for (const expectedStatus of ['rejected', 'pending']) {
    let finishSend;
    const device = new Device({sendReport(id, request) {
      if (expectedStatus === 'rejected') return Promise.reject(new Error('mock transport failure'));
      emitInput(this, 0x24, Uint8Array.of(0x80, 0x0f, 0, 7));
      return new Promise(resolve => { finishSend = resolve; });
    }});
    picker.devices = [device];
    await chooseDevice();
    const report = await captureEq();
    assert.equal(report.eqStatus, 'error');
    assert.equal(report.errors[0].code, expectedStatus === 'rejected' ? 'SEND_FAILED' : 'TIMEOUT');
    const [transaction] = report.transport.transactions;
    assert.equal(transaction.sendStatus, expectedStatus);
    assert.equal(transaction.outcome, expectedStatus === 'rejected' ? 'send-failed' : 'timeout');
    assert.deepEqual(report.trace[0].bytes, [0x80, 0x0f, 0]);
    assert.equal(report.trace.filter(r => r.matched === true).length, expectedStatus === 'rejected' ? 0 : 1);
    const exported = JSON.stringify(report);
    finishSend?.();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(JSON.stringify(report), exported);
  }
});

test('event and byte budgets abort a noisy read and mark its trace incomplete', async () => {
  for (const [count, payloadSize] of [[4100, 1], [300, 1024]]) {
    const bytes = new Uint8Array(payloadSize);
    const device = new Device({sendReport(id, request) {
      this.requests.push([id, ...request]);
      for (let i = 0; i < count; i++) emitInput(this, 0x03, bytes);
    }});
    picker.devices = [device];
    await chooseDevice();
    const report = await captureEq();
    assert.equal(report.eqStatus, 'error');
    assert.equal(report.transport.complete, false);
    assert.ok(report.transport.droppedReports > 0);
    assert.ok(report.trace.length <= 4096);
    assert.ok(report.trace.reduce((size, r) => size + r.bytes.length, 0) <= 256 * 1024);
    assert.equal(device.requests.length, 1);
    assert.equal(device.closes, 1);
  }
});

test('overflow during close preserves the decoded EQ and marks the session incomplete', async () => {
  const device = new Device({async close() {
    for (let i = 0; i < 4100; i++) emitInput(this, 0x03, Uint8Array.of(2));
    await Device.prototype.close.call(this);
  }});
  picker.devices = [device];
  await chooseDevice();
  const report = await captureEq();
  assert.equal(report.eq.complete, true);
  assert.equal(report.transport.complete, false);
  assert.equal(report.transport.incompleteReason, 'trace-limit');
  assert.equal(report.trace.length, report.transport.limits.maxRecords);
  assert.equal(report.transport.droppedReports, 4120 - report.trace.length);
  assert.equal(report.transport.droppedBytes, report.transport.droppedReports);
  assert.ok(report.errors.some(error => error.code === 'TRACE_LIMIT'));
  assert.equal(report.canQueryAgain, false);
});

test('a late close keeps ownership and cannot rewrite the exported capture', async () => {
  let finishClose;
  const device = new Device({async close() {
    await new Promise(resolve => { finishClose = resolve; });
    emitInput(this, 0x24, Uint8Array.of(0x80, 0x03, 0, 0, 0));
    await Device.prototype.close.call(this);
  }});
  picker.devices = [device];
  await chooseDevice();
  const report = await captureEq();
  assert.equal(report.transport.complete, false);
  assert.equal(report.transport.incompleteReason, 'close-unconfirmed');
  assert.ok(report.errors.some(error => error.stage === 'close' && error.code === 'TIMEOUT'));
  assert.equal(report.canQueryAgain, false);
  const exported = JSON.stringify(report);
  const busy = await chooseDevice();
  assert.equal(busy.report.errors[0].code, 'HANDLE_BUSY');
  finishClose();
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(JSON.stringify(report), exported);
  assert.equal(device.opened, false);
  assert.equal((await chooseDevice()).canRead, true);
});

test('a composite interface requires both matching vendor usages on the 0x4b reports in one collection', async () => {
  for (const [direction, usages] of [
    ['inputReports', []], ['outputReports', []],
    ['inputReports', [0x000c0001]], ['outputReports', [0x000c0002]],
    ['inputReports', [0xff010003]], ['outputReports', [0xff010001]]
  ]) {
    const collection = marigoldConsumerCollection();
    collection[direction].find(report => report.reportId === 0x4b).items[0].usages = usages;
    const device = new Device({productId: 0x011c, collections: [collection]});
    picker.devices = [device];
    const {report, canRead} = await chooseDevice();
    assert.equal(canRead, false);
    assert.equal(report.errors[0].code, 'NO_EQ_INTERFACE');
    assertUntouched(device);
  }

  const inputOnly = marigoldConsumerCollection();
  const outputOnly = marigoldConsumerCollection();
  inputOnly.outputReports = [];
  outputOnly.inputReports = [];
  const device = new Device({productId: 0x011c, collections: [inputOnly, outputOnly]});
  picker.devices = [device];
  const {report, canRead} = await chooseDevice();
  assert.equal(canRead, false);
  assert.equal(report.errors[0].code, 'NO_EQ_INTERFACE');
  assertUntouched(device);
});

test('a previous grant or selection never replaces an unsupported/cancelled picker result', async () => {
  const trusted = new Device();
  const unrelated = new Device({productName: 'Other device'});
  picker.granted = [trusted];
  picker.devices = [trusted];
  assert.equal((await chooseDevice()).canRead, true);
  picker.devices = [unrelated];
  assert.equal((await chooseDevice()).canRead, false);
  await assert.rejects(captureEq(), {code: 'NO_DEVICE'});
  picker.devices = [];
  await assert.rejects(chooseDevice(), {code: 'CANCELLED'});
  await assert.rejects(captureEq(), {code: 'NO_DEVICE'});
  assert.equal(picker.priorGrantChecks, 0);
  assert.equal(picker.choices, 3);
  assertUntouched(trusted);
  assertUntouched(unrelated);
});

test('unavailable WebHID context fails before opening a picker', async () => {
  install('isSecureContext', false);
  await assert.rejects(chooseDevice(), {code: 'WEBHID_UNAVAILABLE'});
  assert.equal(picker.choices, 0);
  install('isSecureContext', true);
  install('navigator', {userAgent: 'test without WebHID'});
  await assert.rejects(chooseDevice(), {code: 'WEBHID_UNAVAILABLE'});
});

test('disconnect halfway retains completed replies, partial band results, and blocks implicit retries', async () => {
  const device = new Device({stopAtBand: 2});
  picker.devices = [device];
  await chooseDevice();
  const report = await captureEq();
  assert.deepEqual(detachedEvents, ['marigold-detached']);
  assert.equal(report.eqStatus, 'error');
  assert.equal(report.errors[0].code, 'ABORTED');
  assert.ok(Number.isFinite(Date.parse(report.disconnectedAt)));
  assert.deepEqual(report.errors[0].request, {command: 'band', bandIndex: 2});
  assert.deepEqual(report.eq.bands.map(b => b.index), [0, 1]);
  assert.equal(report.eq.slot, 3);
  assert.equal(report.eq.preampDb, null);
  assert.equal(report.trace.filter(e => e.direction === 'rx').length, 3);
  assert.equal(report.trace.at(-1).direction, 'tx');
  assert.equal(report.canQueryAgain, false);
  assert.equal(device.closes, 1);
  await assert.rejects(captureEq(), {code: 'NO_DEVICE'});
  assert.equal(device.requests.length, 4);
});

test('repeat reads close their handles and retain separate immutable-in-time observations', async () => {
  const device = new Device();
  picker.devices = [device];
  const chosen = await chooseDevice();
  const first = await captureEq();
  device.slot = 5;
  const second = await captureEq();
  assert.deepEqual([chosen.report.eq, chosen.report.trace.length], [null, 0]);
  assert.deepEqual([first.eq.slot, second.eq.slot], [3, 5]);
  for (const report of [first, second]) {
    assert.equal(report.canQueryAgain, true);
    assert.equal(report.eq.complete, true);
    assert.equal(report.trace.length, 20);
    assert.ok(!Number.isNaN(Date.parse(report.eqEndedAt)));
  }
  assert.notStrictEqual(first.trace, second.trace);
  assert.deepEqual([device.opens, device.closes, device.opened], [2, 2, false]);
  releaseDevice();
  await assert.rejects(captureEq(), {code: 'NO_DEVICE'});
});
