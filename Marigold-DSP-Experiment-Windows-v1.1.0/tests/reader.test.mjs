import assert from 'node:assert/strict';
import test from 'node:test';
import { readEq, supportsEqInterface } from '../reader.mjs';

const outputId = 0x4b;
const inputId = 0x35;  // Deliberately different from the output report ID.
const vendor = () => ({ usagePage: 0xff01, children: [
  { inputReports: [{ reportId: inputId }], outputReports: [{ reportId: outputId }] }
] });

class FakeDevice extends EventTarget {
  productName = 'Marigold';
  vendorId = 0x35d8;
  productId = 0x1234;
  opened = true;
  collections = [vendor()];
  sent = [];
  listeners = new Set();
  constructor(reply) { super(); this.reply = reply; }
  addEventListener(type, cb) {
    super.addEventListener(type, cb);
    if (type === 'inputreport') this.listeners.add(cb);
  }
  removeEventListener(type, cb) {
    super.removeEventListener(type, cb);
    if (type === 'inputreport') this.listeners.delete(cb);
  }
  sendReport(id, packet) {
    this.sent.push([id, ...packet]);
    return this.reply ? this.reply(this, packet) : this.respond(packet);
  }
  respond(packet, { bandIndex = packet[4], id = inputId, size = 61, typeCode = 2 } = {}) {
    const bytes = new Uint8Array(80);
    bytes.fill(0xde);
    const view = new DataView(bytes.buffer, 5, size);
    const contents = new Uint8Array(bytes.buffer, view.byteOffset, view.byteLength);
    contents.fill(0);
    contents.set(packet.subarray(0, 2));
    if (size >= 34 && packet[1] === 9) {
      view.setUint8(4, bandIndex);
      view.setUint16(27, bandIndex === 7 ? 0 : 500 + bandIndex, true);
      view.setInt16(29, 192, true);
      view.setInt16(31, -704, true);
      view.setUint8(33, typeCode);
    } else if (size >= 4 && packet[1] === 15) view.setUint8(3, 6);
    else if (size >= 5 && packet[1] === 3) view.setInt16(3, -416, true);
    const event = new Event('inputreport');
    Object.defineProperties(event, { data: { value: view }, reportId: { value: id } });
    this.dispatchEvent(event);
  }
}

test('Only ten fixed read queries, correct endianness, DataView slice, chronology and current slot', async () => {
  const records = [];
  const device = new FakeDevice();
  const eq = await readEq(device, { onTrace: r => records.push(r) });
  assert.deepEqual(device.sent, [
    [outputId, 128, 15, 0],
    ...Array.from({ length: 8 }, (_, i) => [outputId, 128, 9, 24, 0, i, 0]),
    [outputId, 128, 3]
  ]);
  assert.equal(device.listeners.size, 0);
  assert.equal(eq.complete, true);
  assert.equal(eq.slot, 6);
  assert.equal(eq.preampDb, -1.625);
  assert.equal(eq.bands.length, 8);
  assert.deepEqual(eq.bands[2], { index: 2, type: 'PK', typeCode: 2, frequencyHz: 502,
    q: 0.75, gainDb: -2.75, enabled: true, enabledBasis: 'sdk-frequency-heuristic' });
  assert.equal(eq.bands[7].enabled, false);
  assert.equal(eq.bands[7].gainDb, -2.75);
  assert.equal(records.length, 20);
  assert.deepEqual(records.map(r => r.sequence), Array.from({ length: 20 }, (_, i) => i+1));
  const reply = records[1];
  assert.equal(reply.direction, 'rx');
  assert.equal(reply.reportId, inputId);
  assert.equal(reply.matched, true);
  assert.ok(Number.isFinite(Date.parse(reply.timestamp)));
  assert.ok(reply.elapsedMs >= 0);
  assert.equal(reply.bytes.length, 61);
  assert.deepEqual(reply.bytes.slice(0, 4), [0x80, 0x0f, 0, 6]);
});

test('Short, wrong-ID and wrong-index replies remain in the trace with their raw payloads', async () => {
  const device = new FakeDevice((d, p) => {
    if (p[1] === 9 && p[4] === 0) {
      d.respond(p, { size: 2 });
      d.respond(p, { id: 1 });
      for (let i = 0; i < 10; i++) d.respond(p, { bandIndex: 1 });
      d.respond(p, { typeCode: 0xe3 });
    } else d.respond(p);
  });
  const records = [];
  const eq = await readEq(device, { onTrace: e => records.push(e) });
  assert.equal(eq.bands[0].type, 'unknown');
  assert.equal(eq.bands[0].typeCode, 0xe3);
  assert.equal(records.filter(r => r.matched === false).length, 12);
  assert.equal(eq.omittedUnmatchedReports, 0);
  assert.equal(eq.ignoredNonVendorReports, 1);
  assert.equal(records.filter(r => r.disposition === 'unmatched').length, 11);
  const unexpected = records.find(r => r.disposition === 'unexpected-id');
  assert.equal(unexpected.reportId, 1);
  assert.equal(unexpected.bytes.length, 61);
  assert.deepEqual(unexpected.bytes.slice(0, 5), [0x80, 0x09, 0, 0, 0]);
});

test('Fail closed on VID, model, closed handle or missing vendor report pair', async () => {
  for (const overrides of [{ vendorId: 1 }, { productName: 'FreeDSP Pro' }, { opened: false },
    { collections: [{ usagePage: 0xc, inputReports: [{ reportId: 55 }], outputReports: [{ reportId: 0x4b }] }] },
    { collections: [{ usagePage: 0xff00, inputReports: [{ reportId: 55 }] },
      { usagePage: 0xff01, outputReports: [{ reportId: 0x4b }] }] }
  ]) {
    const device = Object.assign(new FakeDevice(), overrides);
    await assert.rejects(readEq(device));
    assert.deepEqual(device.sent, []);
  }
  assert.equal(supportsEqInterface({ collections: [vendor()] }), true);
});

test('Missing preamp returns captured eight bands with null gain and no retry', async () => {
  const device = new FakeDevice((d,p) => { if (p[1] !== 3) d.respond(p); });
  await assert.rejects(readEq(device, { timeoutMs: 40 }), e => {
    assert.equal(e.code, 'TIMEOUT');
    assert.equal(e.partial.bands.length, 8);
    assert.equal(e.partial.slot, 6);
    assert.equal(e.partial.preampDb, null);
    assert.equal(e.partial.complete, false);
    assert.deepEqual(e.requestContext, { command: 'preamp', bandIndex: null });
    return true;
  });
  assert.equal(device.sent.length, 10);
  assert.equal(device.listeners.size, 0);
});

test('Timeout applies to a hanging native send even when a matching response arrives', async () => {
  const device = new FakeDevice((d,p) => { d.respond(p); return new Promise(() => {}); });
  await assert.rejects(readEq(device, { timeoutMs: 20 }), { code: 'TIMEOUT' });
  assert.equal(device.sent.length, 1);
  assert.equal(device.listeners.size, 0);
});

test('Send rejection and abort clean up. Already aborted sends no queries', async () => {
  for (const cb of [() => { throw new Error('transport error'); }, () => Promise.reject(new Error('failed'))]) {
    const device = new FakeDevice(cb);
    await assert.rejects(readEq(device), { code: 'SEND_FAILED' });
    assert.equal(device.listeners.size, 0);
    assert.equal(device.sent.length, 1);
  }
  const controller = new AbortController();
  const device = new FakeDevice((d,p) => {
    if (p[1] === 9 && p[4] === 1) controller.abort();
    else d.respond(p);
  });
  await assert.rejects(readEq(device, { signal: controller.signal }), e => {
    assert.equal(e.code, 'ABORTED');
    assert.equal(e.partial.bands.length, 1);
    return true;
  });
  assert.equal(device.listeners.size, 0);
  const untouched = new FakeDevice();
  await assert.rejects(readEq(untouched, { signal: controller.signal }), { code: 'ABORTED' });
  assert.equal(untouched.sent.length, 0);
});
