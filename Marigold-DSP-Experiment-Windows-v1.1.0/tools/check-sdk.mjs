// Offline replay against an external checkout. Node.js and Git are the only prerequisites.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { prepareExperiment } from '../experiment.mjs';
import { upstream } from '../profile.mjs';

const usage = 'node tools/check-sdk.mjs <MoondropHID checkout> [capture.json] [flat.json]';
const readJson = path => JSON.parse(readFileSync(path, 'utf8'));

function sdkConfig(profile) {
  return {
    filters: profile.bands.map(band => ({
      type: band.type, freq: band.frequencyHz, q: band.q, gain: band.gainDb, disabled: !band.enabled
    })),
    globalGain: profile.preampDb
  };
}

async function main([checkout, capturePath, flatPath, ...extra]) {
  if (!checkout || extra.length) throw new Error(usage);
  const git = (...args) => execFileSync('git', ['-C', checkout, ...args], {encoding: 'utf8'}).trim();
  assert.equal(git('rev-parse', 'HEAD'), upstream.commit, 'SDK checkout must be at ' + upstream.commit);
  assert.equal(git('status', '--porcelain', '--untracked-files=all', '--', 'src', 'package.json'), '',
    'Use the unmodified SDK source and package metadata for this comparison.');

  const moduleUrl = path => pathToFileURL(resolve(checkout, path)).href;
  const { createClient } = await import(moduleUrl('src/index.js'));
  const { prepareConfig, selectSlot } = await import(moduleUrl('src/client/validation.js'));
  const captureFile = capturePath ?? new URL('../backups/original.json', import.meta.url);
  if (!existsSync(captureFile)) throw new Error('Specify a locally saved diagnostic JSON. ' + usage);
  const report = readJson(captureFile);
  const { original, flat } = prepareExperiment(report);
  const descriptor = report.deviceInterfaces[report.targetInterfaceIndex];
  // Only the recorded transactions can advance the replay. The fake never opens a physical device.
  let cursor = 0;
  let requests = 0;
  const device = Object.assign(new EventTarget(), {
    productName: descriptor.productName, vendorId: descriptor.vendorId,
    productId: descriptor.productId, collections: descriptor.collections, opened: false,
    async open() { this.opened = true; },
    async close() { this.opened = false; },
    async sendReport(id, bytes) {
      assert.ok(this.opened);
      assert.equal(id, 0x4b);
      assert.equal(bytes[0], 0x80, 'Replay accepts only read requests.');
      const tx = report.trace[cursor++];
      assert.equal(tx?.direction, 'tx', 'SDK issued an unexpected request.');
      assert.equal(id, tx.reportId);
      assert.deepEqual(Array.from(bytes), tx.bytes, 'SDK request differs from the capture.');
      requests++;
      while (report.trace[cursor]?.direction === 'rx') {
        const rx = report.trace[cursor++];
        const data = new DataView(Uint8Array.from(rx.bytes).buffer);
        this.dispatchEvent(Object.assign(new Event('inputreport'), {reportId: rx.reportId, data}));
      }
    }
  });
  const hid = Object.assign(new EventTarget(), {
    async requestDevice() { return [device]; },
    async getDevices() { return [device]; }
  });
  const client = createClient({hid});
  try {
    const info = await client.connect();
    assert.equal(info.protocol, 'native');
    const result = await client.readConfig();
    assert.equal(cursor, report.trace.length);
    assert.equal(requests, 10);
    const expected = sdkConfig(original);
    assert.deepEqual(result, {...expected, slot: original.slot, complete: true},
      'SDK readConfig disagrees with the decoded capture.');
    assert.deepEqual(prepareConfig(expected, info), expected);

    const defaultFlat = new URL('../profiles/flat.json', import.meta.url);
    const flatFile = flatPath ?? (!capturePath && existsSync(defaultFlat) ? defaultFlat : null);
    const flatInput = flatFile ? readJson(flatFile) : {sdkConfig: sdkConfig(flat)};
    assert.ok(flatInput.sdkConfig?.filters, 'flat.json must include sdkConfig.filters.');
    const prepared = prepareConfig(flatInput.sdkConfig, info);
    // The SDK treats a missing disabled flag as false.
    const canonical = prepared.filters.map(filter => ({...filter, disabled: filter.disabled === true}));
    assert.deepEqual({...prepared, filters: canonical}, sdkConfig(flat),
      'The validated Flat export differs from the Flat profile for this capture.');
    const writable = selectSlot(info);
    assert.equal(writable, 7);
    console.log('SDK ' + upstream.version + ' (' + upstream.commit + ')');
    console.log('readConfig: 10 recorded reads matched; slot ' + original.slot +
      ', eight EQ bands and the returned globalGain matched.');
    console.log('prepareConfig: Original and ' + (flatFile ? 'exported' : 'calculated') +
      ' Flat accepted. SDK default writable slot: ' + writable + '.');
    console.log('Offline replay only. No device writes, slot changes or restore operations were tested.');
  } finally {
    await client.disconnect();
  }
}

if (process.argv.includes('--help')) console.log(usage);
else main(process.argv.slice(2)).catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
