import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import test from 'node:test';
import { mockCapture } from './mock-capture.mjs';

const root = new URL('../', import.meta.url);
const originalSha256 = '0657faee6de8ca3bfa17f8c44e5c2ce69eff2ba5b318b66d22ab7a207cd59946';

// Use the packaged HTTP handler and OS-assigned port so concurrent test runs are independent.
async function startServer(t) {
  const launch = [['python3'], ['py', '-3'], ['python']].find(([exe, ...args]) =>
    spawnSync(exe, [...args, '--version'], {stdio: 'ignore'}).status === 0);
  assert.ok(launch, 'The application requires Python 3.');
  const code = [
    'from serve import LocalServer, AssetHandler, HOST',
    'with LocalServer((HOST, 0), AssetHandler) as server:',
    ' print(server.server_port, flush=True)',
    ' server.serve_forever()'
  ].join('\n');
  const [exe, ...args] = launch;
  const child = spawn(exe, [...args, '-B', '-c', code], {cwd: root, stdio: ['ignore', 'pipe', 'ignore']});
  t.after(() => child.kill());
  const lines = createInterface({input: child.stdout});
  const port = (await lines[Symbol.asyncIterator]().next()).value;
  lines.close();
  assert.match(port, /^\d+$/);
  return 'http://127.0.0.1:' + port + '/';
}

// The UI only needs field state, element construction and event handlers for this workflow.
function pageFrom(html, fetchUrl) {
  let download;
  class Element {
    constructor() { this.value = ''; this.style = {}; this.classList = {toggle() {}}; this.listeners = new Map(); }
    append() {} remove() {} replaceChildren() {} setAttribute() {}
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    emit(name) { return this.listeners.get(name)?.({target: this, currentTarget: this}); }
    click() {
      if (this.disabled) return;
      if (this.download) download = fetchUrl(this.href).then(response => response.json());
      else return this.emit('click');
    }
  }
  const ids = new Map();
  for (const [, tag, id] of html.matchAll(/(<[^<>]*?\sid="([^"]+)"[^<>]*>)/g)) {
    ids.set(id, Object.assign(new Element(), {disabled: /\bdisabled\b/.test(tag), hidden: /\bhidden\b/.test(tag)}));
  }
  const el = id => { assert.ok(ids.has(id), 'Missing element #' + id); return ids.get(id); };
  return {
    document: {getElementById: el, createElement: () => new Element(), body: new Element()}, el,
    async save(id) { download = null; await el(id).click(); assert.ok(download, id + ' must download'); return download; }
  };
}

class ReplayDevice extends EventTarget {
  constructor(baseline) {
    super();
    Object.assign(this, structuredClone(baseline.deviceInterfaces[baseline.targetInterfaceIndex]));
    this.requests = baseline.trace.filter(r => r.direction === 'tx');
    this.replies = baseline.trace.filter(r => r.direction === 'rx' && r.matched);
    this.sent = [];
  }
  async open() { this.opened = true; this.position = 0; }
  async close() { this.opened = false; }
  async sendReport(reportId, payload) {
    const i = this.position++;
    this.sent.push([reportId, ...payload]);
    assert.equal(this.opened, true);
    assert.equal(reportId, 0x4b);
    assert.deepEqual([...payload], this.requests[i].bytes);
    if (i === this.failAt) throw new Error('scripted read failure');
    const reply = this.replies[i];
    this.dispatchEvent(Object.assign(new Event('inputreport'), {
      reportId: reply.reportId, data: new DataView(Uint8Array.from(reply.bytes).buffer)
    }));
  }
}

async function mount(t, origin, device, {noBackup = false} = {}) {
  const fetchUrl = globalThis.fetch;
  const html = await (await fetchUrl(origin)).text();
  const entry = html.match(/<script\s+type="module"\s+src="([^"]+)"/)?.[1];
  assert.ok(entry);
  const entryFile = new URL(entry, root);
  assert.equal(await (await fetchUrl(new URL(entry, origin))).text(), await readFile(entryFile, 'utf8'));
  for (const label of ['Flatを実機に書き込む', '実機をOriginalへ復元']) {
    assert.match(html, new RegExp('<button[^>]*\\bdisabled\\b[^>]*>' + label + '</button>'));
  }
  const hid = Object.assign(new EventTarget(), {requestDevice: async () => [device]});
  const {el, save, document} = pageFrom(html, fetchUrl);
  for (const [name, value] of Object.entries({
    document, window: Object.assign(new EventTarget(), {isSecureContext: true, setTimeout}), isSecureContext: true,
    navigator: {hid, userAgent: 'UI device replay'},
    fetch: url => noBackup && url === './backups/original.json'
      ? Promise.resolve(new Response(null, {status: 404})) : fetchUrl(new URL(url, origin))
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, name, previous) : delete globalThis[name]);
  }
  entryFile.searchParams.set('test', noBackup ? 'without-backup' : 'with-backup');
  await import(entryFile);
  return {el, save};
}

test('public checkout can read and export all ten mock transactions without a private baseline', async t => {
  const origin = await startServer(t);
  const device = new ReplayDevice(await mockCapture());
  const {el, save} = await mount(t, origin, device, {noBackup: true});
  const deadline = Date.now() + 3000;
  while (!el('reference-status').textContent?.includes('ローカル保管') && Date.now() < deadline) await delay(10);
  assert.match(el('reference-status').textContent, /ローカル保管/);
  assert.equal(el('save-original').hidden, true);
  assert.equal(el('save-flat').disabled, true);
  assert.equal(el('track').disabled, true);
  await el('choose-device').click();
  await el('read-eq').click();
  assert.deepEqual(device.sent, device.requests.map(r => [r.reportId, ...r.bytes]));
  const capture = await save('save-json');
  assert.equal(capture.eq.complete, true);
  assert.equal(capture.transport.complete, true);
  const experiment = await save('save-experiment');
  assert.deepEqual(experiment.baseline, {sha256: null, capture: null});
  assert.equal(experiment.profiles, null);
});

test('local baseline: served UI verifies Original, compares a live replay and preserves failed/imported evidence', {
  skip: existsSync(new URL('../backups/original.json', import.meta.url)) ? false : 'requires the private reference capture'
}, async t => {
  const origin = await startServer(t);
  const bytes = Buffer.from(await (await fetch(origin + 'backups/original.json')).arrayBuffer());
  assert.equal(createHash('sha256').update(bytes).digest('hex'), originalSha256);
  const baseline = JSON.parse(bytes);
  const device = new ReplayDevice(baseline);
  const {el, save} = await mount(t, origin, device);
  const deadline = Date.now() + 3000;
  while (el('save-flat').disabled && Date.now() < deadline) await delay(10);
  assert.equal(el('save-flat').disabled, false, el('reference-status').textContent);
  assert.equal(el('save-original').hidden, false);
  const flat = await save('save-flat');
  assert.equal(flat.baselineSha256, originalSha256);
  assert.equal(flat.hardwareWriteAllowed, false);
  assert.deepEqual(flat.profile.bands.map(b => b.gainDb), Array(8).fill(0));
  assert.equal(device.sent.length, 0);

  await el('choose-device').click();
  assert.equal(el('read-eq').disabled, false);
  await el('read-eq').click();
  assert.match(el('comparison').textContent, /一致しました/);
  const success = await save('save-experiment');
  assert.equal(success.baseline.sha256, originalSha256);
  assert.deepEqual(success.baseline.capture, baseline);
  const live = success.observations.find(row => row.kind === 'live-read');
  assert.equal(live.comparison.matches, true);
  assert.equal(live.report.transport.complete, true);
  assert.deepEqual(live.report.trace.filter(r => r.direction === 'rx').map(r => r.bytes), device.replies.map(r => r.bytes));
  assert.deepEqual(device.sent, device.requests.map(r => [r.reportId, ...r.bytes]));

  device.failAt = 2;
  await el('read-eq').click();
  const imported = structuredClone(baseline);
  imported.eq.bands[0].gainDb += 1; // The replayed raw bytes still describe the original gain.
  el('json-file').files = [new File([JSON.stringify(imported)], 'edited.json')];
  await el('json-file').emit('change');
  const result = await save('save-experiment');
  assert.deepEqual(result.baseline, success.baseline);
  assert.deepEqual(result.profiles, success.profiles);
  const partial = result.observations.filter(row => row.kind === 'live-read').at(-1);
  assert.equal(partial.report.eqStatus, 'error');
  assert.equal(partial.report.eq.bands.length, 1);
  assert.equal(partial.report.transport.transactions.at(-1).sendStatus, 'rejected');
  assert.equal(partial.comparison.matches, false);
  const savedImport = result.observations.find(row => row.kind === 'import');
  assert.deepEqual(savedImport.report, imported);
  assert.equal(savedImport.comparison.matches, false);
  assert.equal(result.hardware.writesPerformed, 0);
  assert.equal(result.hardware.writesAllowed, false);
  assert.deepEqual(device.sent.slice(10), device.requests.slice(0, 3).map(r => [r.reportId, ...r.bytes]));
});
