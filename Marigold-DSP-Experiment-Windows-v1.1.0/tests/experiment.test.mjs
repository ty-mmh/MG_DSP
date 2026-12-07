import assert from 'node:assert/strict';
import test from 'node:test';
import {prepareExperiment, compareProfiles} from '../experiment.mjs';
import {mockCapture} from './mock-capture.mjs';

const fixture = await mockCapture();
// Also exercise pre-1.1 reports that carried the trace without a transport summary.
delete fixture.transport;
const capture = () => structuredClone(fixture);
function bandRx(report, index) {
  return report.trace.find(r => r.direction === 'rx' && r.command === 'band' && r.bandIndex === index);
}
function editResponse(record, callback) {
  const bytes = Uint8Array.from(record.bytes);
  callback(new DataView(bytes.buffer));
  record.bytes = Array.from(bytes);
}
function rejectMutation(callback) {
  const report = capture();
  callback(report);
  assert.throws(() => prepareExperiment(report));
}

test('retains raw Original and derives a stable unity Flat with unchanged Q, Hz and preamp', () => {
  const report = capture();
  const {original, flat, validation} = prepareExperiment(report);
  assert.deepEqual(report, capture());
  assert.deepEqual(original.device, {vendorId: 0x35d8, productId: 0x011c, productName: 'MOONDROP Marigold'});
  assert.equal(original.slot, 0);
  assert.equal(flat.slot, null);
  assert.equal(original.preampDb, 0);
  assert.equal(flat.preampDb, original.preampDb);
  assert.equal(original.sampleRate, 96000);
  for (const band of original.bands) {
    const response = new DataView(Uint8Array.from(bandRx(report, band.index).bytes).buffer);
    assert.deepEqual(band.coefficientsQ30, Array.from({length: 5}, (_, i) => response.getInt32(7 + 4*i, true)));
  }
  assert.equal(validation.flatUnity, true);
  assert.equal(validation.exactRegeneration, false);
  assert.ok(validation.exactCoefficientCount < 40);
  assert.ok(validation.maxCoefficientDeltaLsb > 0);
  assert.ok(validation.warnings.length);
  flat.bands.forEach((band, i) => {
    const [b0, b1, b2, fb1, fb2] = band.coefficientsQ30;
    assert.deepEqual([b0, b1, b2], [2**30, -fb1, -fb2]);
    assert.deepEqual([band.frequencyHz, band.q, band.gainDb], [original.bands[i].frequencyHz, original.bands[i].q, 0]);
  });
});

test('validates independently generated readback and compares Original exactly', () => {
  const report = capture();
  const expected = prepareExperiment(report);
  // Simulated later observation on a different observed slot, with Flat's exact native words.
  for (const band of expected.flat.bands) {
    report.eq.bands[band.index].gainDb = 0;
    editResponse(bandRx(report, band.index), view => {
      view.setInt16(31, 0, true);
      band.coefficientsQ30.forEach((word, i) => view.setInt32(7 + i*4, word, true));
    });
  }
  report.trace[1].bytes[3] = report.eq.slot = 6;
  const readback = prepareExperiment(report);
  assert.equal(readback.validation.exactRegeneration, true);
  assert.deepEqual(compareProfiles(expected.flat, readback.original), {matches: true, slotCompared: false, differences: []});
  const different = compareProfiles(expected.original, readback.original);
  assert.equal(different.matches, false);
  assert.equal(different.slotCompared, true);
  assert.ok(different.differences.some(s => s.includes('スロット')));
  assert.ok(different.differences.some(s => s.includes('生係数')));
  assert.deepEqual(compareProfiles(expected.original, prepareExperiment(capture()).original),
    {matches: true, slotCompared: true, differences: []});
});

test('rejects wrong device, incomplete reads, duplicate/reordered or malformed evidence, and conflicting parameters', () => {
  const mutations = [
    d => { d.source = 'synthetic'; }, d => { d.deviceInterfaces[0].productId = 0x011d; },
    d => { d.deviceInterfaces[0].collections = []; }, d => { d.targetInterfaceIndex = null; },
    d => { d.eq.complete = false; }, d => { d.eq.bands.pop(); }, d => { d.eq.slot = 7; },
    d => { d.upstream.commit = ''; }, d => { d.eq.preampDb = NaN; },
    d => { d.trace.splice(3, 1); }, d => { d.trace.push(d.trace.at(-1)); },
    d => { d.trace[0].bytes[0] = 1; }, d => { d.trace[0].bytes.push(0); },
    d => { d.trace[1].matched = false; }, d => { bandRx(d, 2).reportId = 0x54; },
    d => { bandRx(d, 7).bytes.length = 33; }, d => { bandRx(d, 0).bytes[4] = 2; },
    d => { bandRx(d, 0).bytes[8] = 256; }, d => { d.eq.bands[5].index = 0; },
    d => { d.eq.bands[3].q += 1/256; }, d => { bandRx(d, 5).bytes[33] = 1; }
  ];
  mutations.forEach(rejectMutation);
});

test('rejects unstable or inconsistent PK words even when scalar summary matches the raw registers', () => {
  rejectMutation(d => editResponse(bandRx(d, 0), v => v.setInt32(23, -(2**30), true)));
  rejectMutation(d => editResponse(bandRx(d, 1), v => v.setInt32(7, 0, true)));
  rejectMutation(d => editResponse(bandRx(d, 1), v => v.setInt32(19, 0, true)));
  rejectMutation(d => {
    d.eq.bands[0].gainDb = -4;
    editResponse(bandRx(d, 0), v => v.setInt16(31, -4*256, true));
  });
  rejectMutation(d => {
    d.eq.bands[0].frequencyHz = 140;
    editResponse(bandRx(d, 0), v => v.setUint16(27, 140, true));
  });
});

test('candidate preflight honors SDK limits even for correctly encoded register frequencies or preamp', () => {
  for (const frequencyHz of [19, 20001]) {
    const d = capture();
    d.eq.bands[0].frequencyHz = frequencyHz;
    editResponse(bandRx(d, 0), v => v.setUint16(27, frequencyHz, true));
    assert.throws(() => prepareExperiment(d), /範囲/);
  }
  const d = capture();
  d.eq.preampDb = 127 + 1/256;
  editResponse(d.trace.at(-1), v => v.setInt16(3, 127*256 + 1, true));
  assert.throws(() => prepareExperiment(d), /プリアンプ.*範囲/);
});

test('complete new transport records allow side traffic and disallow missing, dropped or contradicted transactions', () => {
  const d = capture();
  d.trace.splice(1, 0, {...d.trace[1], direction: 'rx', matched: false, reportId: 0x54, bytes: [1, 2]});
  d.trace.forEach((r, i) => {
    r.sequence = i + 1;
    r.disposition = r.direction === 'tx' ? 'submitted' : r.matched ? 'matched' : 'unexpected-id';
  });
  const tx = d.trace.filter(r => r.direction === 'tx'), rx = d.trace.filter(r => r.matched);
  d.transport = {
    scope: 'webhid-selected-interface', complete: true, incompleteReason: null, droppedReports: 0, droppedBytes: 0,
    capturedReports: d.trace.length, payloadBytes: d.trace.reduce((sum, r) => sum + r.bytes.length, 0),
    transactions: tx.map((r, i) => ({command: r.command, bandIndex: r.bandIndex, txSequence: r.sequence,
      rxSequence: rx[i].sequence, outcome: 'matched', sendStatus: 'fulfilled'}))
  };
  assert.equal(prepareExperiment(d).original.slot, 0);
  for (const mutate of [r => {r.transport.droppedReports++;}, r => {r.transport.payloadBytes--;},
    r => {r.transport.transactions[0].outcome = 'timeout';}, r => {r.transport.transactions[1].rxSequence = 3;}]) {
    const broken = structuredClone(d);
    mutate(broken);
    assert.throws(() => prepareExperiment(broken));
  }
});
