import { chooseDevice, captureEq, loadDemo, releaseDevice, toolVersion } from './capture.mjs';
import { createExperimentPanel } from './experiment-panel.mjs';

const byId = id => document.getElementById(id);
const controls = ['choose-device', 'read-eq', 'load-demo', 'load-file', 'save-json'];
const statusLabels = {
  'not-read': '未取得',
  read: '取得済み',
  error: '取得エラー',
  unavailable: '照会不可'
};
const supported = !!navigator.hid && window.isSecureContext;
let current = null;
let imported = false;
let busy = false;
let canRead = false;
let detached = false;
const experiment = createExperimentPanel();

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content != null) element.textContent = String(content);
  if (className) element.className = className;
  return element;
}

function say(message, problem = false) {
  const status = byId('status');
  status.textContent = message;
  status.classList.toggle('problem', problem);
}

function syncControls() {
  for (const id of controls) byId(id).disabled = busy;
  byId('choose-device').disabled = busy || !supported;
  byId('read-eq').disabled = busy || !canRead || detached;
  byId('save-json').disabled = busy || !current;
  byId('save-experiment').disabled = busy;
}

function setBusy(value) {
  busy = value;
  syncControls();
}

function hex(value, len = 4) {
  return Number.isInteger(value) ? '0x' + value.toString(16).padStart(len, '0').toUpperCase() : '—';
}

function numeric(value) {
  return Number.isFinite(value) ? String(value) : '—';
}

function signed(value) {
  return value > 0 ? '+' + numeric(value) : numeric(value);
}

function available(value, yes = '対応', no = '非対応') {
  return value === true ? yes : value === false ? no : '不明';
}

function renderPlot(bands) {
  const plot = byId('plot');
  const axis = node('div', null, 'plot-axis');
  const field = node('div', null, 'plot-field');
  const labels = node('div', null, 'plot-indices');
  // A point marks a configured band gain. Its area extends only to the zero line.
  const values = (bands ?? []).map(band => band.gainDb).filter(Number.isFinite);
  const high = Math.max(6, ...values);
  const low = Math.min(-12, ...values);
  const y = value => ((high - value) / (high - low)) * 100;
  const top = (el, percent) => { el.style.top = percent + '%'; };
  for (const tick of [high, 0, low]) {
    const label = node('span', signed(tick), 'plot-tick');
    const rule = node('span', null, tick === 0 ? 'plot-rule zero' : 'plot-rule');
    top(label, y(tick));
    top(rule, y(tick));
    axis.append(label);
    field.append(rule);
  }
  if (bands?.length) {
    const lanes = node('div', null, 'plot-lanes');
    for (const band of bands) {
      const lane = node('div', null, 'plot-lane');
      labels.append(node('span', band.index + 1, 'plot-index'));
      if (Number.isFinite(band.gainDb)) {
        const bar = node('span', null, 'plot-bar');
        top(bar, Math.min(y(band.gainDb), y(0)));
        bar.style.height = Math.abs(y(0) - y(band.gainDb)) + '%';
        const dot = node('span', null, 'plot-dot');
        top(dot, y(band.gainDb));
        lane.append(bar, dot);
      }
      lanes.append(lane);
    }
    field.append(lanes);
    plot.setAttribute('aria-label', '各バンドの設定ゲイン。数値は次の表に表示しています。');
  } else {
    const empty = node('div', null, 'plot-empty');
    empty.append(node('span', '表示するEQデータがありません'));
    field.append(empty);
    plot.setAttribute('aria-label', 'EQデータ未取得');
  }
  plot.replaceChildren(axis, field, node('div'), labels);
}

function renderEq(report) {
  const bands = report?.eq?.bands;
  const preamp = report?.eq?.preampDb;
  byId('preamp').textContent = signed(preamp);
  byId('slot').textContent = numeric(report?.eq?.slot);
  byId('band-count').textContent = bands ? String(bands.length) : '—';
  const status = report?.eqStatus || 'not-read';
  byId('eq-state').textContent = statusLabels[status];
  byId('eq-table-wrap').hidden = !bands?.length;
  const body = byId('bands');
  body.replaceChildren();
  for (const band of bands || []) {
    const tr = node('tr');
    const cells = [band.index + 1, band.type ?? '不明', numeric(band.frequencyHz),
      signed(band.gainDb), numeric(band.q), available(band.enabled, '有効', '無効')];
    for (const value of cells) tr.append(node('td', value));
    body.append(tr);
  }
  renderPlot(bands);
}

function renderCollections(collections) {
  const list = node('ul', null, 'collections');
  for (const collection of collections) {
    const li = node('li');
    li.append(node('span', 'Usage Page ' + hex(collection.usagePage) + ' / Usage ' + hex(collection.usage)));
    const reportIds = (key) => (collection[key] ?? []).map(report => hex(report.reportId, 2)).join(', ') || '—';
    const ids = 'IN ' + reportIds('inputReports') + '　OUT ' + reportIds('outputReports') + '　FEATURE ' + reportIds('featureReports');
    li.append(node('span', ids, 'collection-meta'));
    if (collection.children?.length) li.append(renderCollections(collection.children));
    list.append(li);
  }
  return list;
}

function renderInterfaces(report) {
  const container = byId('interfaces');
  container.replaceChildren();
  const devices = report?.deviceInterfaces ?? [];
  if (!devices.length) {
    container.append(node('p', '機器を選択すると、識別情報とコレクションを確認できます。', 'muted'));
    return;
  }
  for (const [index, device] of devices.entries()) {
    const box = node('div', null, 'interface');
    const heading = node('h3', device.productName || '製品名なし');
    if (index === report.targetInterfaceIndex) heading.append(node('small', 'EQ照会先', 'interface-target'));
    box.append(heading);
    box.append(node('p', 'VID ' + hex(device.vendorId) + '　PID ' + hex(device.productId), 'ident'));
    const info = node('details');
    const collections = device.collections || [];
    info.append(node('summary', 'トップレベルコレクション　' + collections.length + ' 件'));
    if (collections.length) info.append(renderCollections(collections));
    box.append(info);
    container.append(box);
  }
}

function renderProfile(report) {
  const container = byId('profile');
  container.replaceChildren();
  const c = report?.capabilities;
  if (!c) {
    const msg = report ? '選択した機器に一致するプロファイルがありません。' : '機種に対応するプロファイルをここに表示します。';
    container.append(node('p', msg, 'muted'));
    return;
  }
  const dl = node('dl');
  const rows = [
    ['プロファイル', c.profile ?? '不明'],
    ['EQ', numeric(c.maxBands) + ' バンド / ' + (c.types?.join('・') || '不明')],
    ['バンドゲイン', c.gainDb?.map(signed).join(' ～ ') + ' dB'],
    ['Q', c.q?.map(numeric).join(' ～ ')],
    ['手動プリアンプ', available(c.manualPreamp)],
    ['設定の読み出し', available(c.supportsRead)]
  ];
  for (const [key, value] of rows) dl.append(node('dt', key), node('dd', value));
  container.append(dl);
}

function renderRaw() {
  byId('raw-json').textContent = current && byId('raw-details').open
    ? JSON.stringify(current, null, 2) : (current ? '' : 'データ未取得');
}

function showReport(report, fromFile = false) {
  current = report;
  imported = fromFile;
  experiment.observe(report, fromFile ? 'import' : report.source === 'synthetic' ? 'demo' :
    report.eqStartedAt ? 'live-read' : 'descriptors');
  const source = report.source === 'synthetic' ? '合成データ' : '実機取得';
  byId('source-label').textContent = imported ? '保存済みJSON ／ ' + source : source;
  byId('capture-time').textContent = report.capturedAt;
  const errors = byId('errors');
  errors.replaceChildren();
  if (report.errors.length) {
    const ul = node('ul', null, 'error-list');
    for (const error of report.errors) ul.append(node('li', error.stage + ' ／ ' + error.message));
    errors.append(ul);
  }
  renderEq(report);
  renderInterfaces(report);
  renderProfile(report);
  renderRaw();
  syncControls();
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function verifyFile(value) {
  const fail = () => { throw new Error('このアプリの診断JSON（形式 v1）を選んでください。'); };
  const usbId = id => Number.isInteger(id) && id >= 0 && id <= 65535;
  const array = (data, limit) => Array.isArray(data) && data.length <= limit;
  if (!isRecord(value) || value.schemaVersion !== 1 || value.format !== 'marigold-diagnostic' ||
      !['hardware', 'synthetic'].includes(value.source) || typeof value.capturedAt !== 'string' ||
      !Number.isFinite(Date.parse(value.capturedAt)) || !Object.hasOwn(statusLabels, value.eqStatus) ||
      !array(value.deviceInterfaces, 128) || !Array.isArray(value.trace) || !array(value.errors, 512)) fail();
  for (const error of value.errors) {
    if (!isRecord(error) || typeof error.stage !== 'string' || typeof error.message !== 'string') fail();
  }
  let count = 0;
  function visit(collection, depth) {
    if (!isRecord(collection) || ++count > 2048 || depth > 32 ||
        !usbId(collection.usagePage) || !usbId(collection.usage)) fail();
    for (const key of ['inputReports', 'outputReports', 'featureReports']) {
      if (collection[key] == null) continue;
      if (!array(collection[key], 256) || collection[key].some(r =>
        !isRecord(r) || !Number.isInteger(r.reportId) || r.reportId < 0 || r.reportId > 255)) fail();
    }
    if (collection.children != null) {
      if (!array(collection.children, 2048)) fail();
      for (const child of collection.children) visit(child, depth + 1);
    }
  }
  for (const d of value.deviceInterfaces) {
    if (!isRecord(d) || typeof d.productName !== 'string' || !usbId(d.vendorId) ||
        !usbId(d.productId) || !array(d.collections, 2048)) fail();
    for (const collection of d.collections) visit(collection, 0);
  }
  const c = value.capabilities;
  const range = v => array(v, 2) && v.length === 2 && v.every(Number.isFinite) && v[0] <= v[1];
  if (c !== null && (!isRecord(c) || typeof c.profile !== 'string' || !Number.isInteger(c.maxBands) ||
      !array(c.types, 64) || !c.types.every(t => typeof t === 'string') || !range(c.gainDb) || !range(c.q) ||
      typeof c.manualPreamp !== 'boolean' || typeof c.supportsRead !== 'boolean')) fail();
  const eq = value.eq;
  if (eq !== null) {
    if (!['read', 'error'].includes(value.eqStatus) || !isRecord(eq) || !array(eq.bands, 8) ||
        !(eq.preampDb === null || Number.isFinite(eq.preampDb)) ||
        !(eq.slot === null || (Number.isInteger(eq.slot) && eq.slot >= 0 && eq.slot <= 255))) fail();
    if (value.eqStatus === 'read' && (eq.complete !== true || eq.bands.length !== 8 ||
        eq.preampDb === null || eq.slot === null)) fail();
    if (value.eqStatus === 'error' && eq.complete !== false) fail();
    const used = new Set();
    for (const band of eq.bands) {
      if (!isRecord(band) || !Number.isInteger(band.index) || band.index < 0 || band.index > 7 ||
          used.has(band.index) || !(typeof band.type === 'string' || band.type == null) ||
          ![band.frequencyHz, band.gainDb, band.q].every(v => v === null || Number.isFinite(v)) ||
          !(band.enabled == null || typeof band.enabled === 'boolean')) fail();
      used.add(band.index);
    }
  } else if (value.eqStatus === 'read') fail();
  // Limit nesting in unrendered metadata as well. It will be serialized for export and inspection.
  const pending = [[value, 0]];
  while (pending.length) {
    const [obj, depth] = pending.pop();
    if (depth > 64) fail();
    for (const child of Object.values(obj)) {
      if (child !== null && typeof child === 'object') pending.push([child, depth + 1]);
    }
  }
  return value;
}

function explain(err) {
  return err instanceof Error ? err.message : String(err);
}

byId('choose-device').addEventListener('click', async () => {
  if (busy) return;
  experiment.selectionChanged('picker');
  setBusy(true);
  canRead = false;
  detached = false;
  say('選択した機器のUSB識別情報とHID記述子を取得します。');
  try {
    const selected = await chooseDevice();
    if (!selected?.report) {
      say('機器の選択をキャンセルしました。');
      return;
    }
    canRead = selected.canRead;
    showReport(selected.report);
    say(canRead ? 'USB/HID記述子を取得しました。現在の設定を確認するには「EQを読み取る」を選んでください。'
      : 'USB/HID記述子を取得しました。EQ照会に使えるインターフェースは確認できませんでした。');
  } catch (err) {
    const cancel = err?.code === 'CANCELLED' || err?.name === 'NotFoundError' || err?.name === 'AbortError';
    say(cancel ? '機器の選択をキャンセルしました。' : '機器を選択できませんでした。' + explain(err), !cancel);
  } finally {
    setBusy(false);
  }
});

byId('read-eq').addEventListener('click', async () => {
  if (busy || !canRead || detached) return;
  setBusy(true);
  say('現在のEQ設定を照会しています。');
  try {
    const result = await captureEq(message => { if (!detached) say(message); });
    canRead = result.canQueryAgain === true && !detached;
    showReport(result);
    if (result.eqStatus === 'read') {
      if (result.errors.length) {
        say('EQ設定を取得しました。終了処理に警告があります。診断記録をJSONで保存できます。', true);
      } else {
        say(detached ? 'EQ設定を取得しました。機器は取り外されています。' : '現在のEQ設定を取得しました。JSONを保存できます。');
      }
    } else {
      say('EQ設定の取得は完了しませんでした。診断記録をJSONで保存できます。再試行するには機器を選び直してください。', true);
    }
  } catch (err) {
    canRead = false;
    say('EQ設定を取得できませんでした。機器を選び直してください。' + explain(err), true);
  } finally {
    setBusy(false);
  }
});

async function leaveDevice() {
  canRead = false;
  detached = false;
  await releaseDevice();
}

byId('load-demo').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true);
  try {
    await leaveDevice();
    showReport(await loadDemo());
    say('合成データを表示しています。USB機器との通信は発生しません。');
  } catch (err) {
    say('合成データを開けませんでした。' + explain(err), true);
  } finally {
    setBusy(false);
  }
});

byId('load-file').addEventListener('click', () => byId('json-file').click());
byId('json-file').addEventListener('change', async event => {
  const input = event.currentTarget;
  const file = input.files[0];
  input.value = '';
  if (!file || busy) return;
  setBusy(true);
  try {
    if (file.size > 8 * 1024 * 1024) throw new Error('8 MiB以下の診断JSONを選んでください。');
    const parsed = verifyFile(JSON.parse(await file.text()));
    await leaveDevice();
    showReport(parsed, true);
    say('保存済みの診断記録を表示しています。取得元はJSON内の記載に基づきます。');
  } catch (err) {
    say('JSONを開けませんでした。' + explain(err), true);
  } finally {
    setBusy(false);
  }
});

byId('save-json').addEventListener('click', () => {
  if (!current) return;
  const stamp = new Date(current.capturedAt).toISOString().replace(/[:.]/g, '-');
  const blob = new Blob([JSON.stringify(current, null, 2) + '\n'], { type: 'application/json;charset=utf-8' });
  const href = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = href;
  anchor.download = 'marigold-' + current.source + '-' + stamp + '.json';
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 1500);
  say('診断JSONのダウンロードを開始しました。');
});

byId('raw-details').addEventListener('toggle', renderRaw);
window.addEventListener('marigold-detached', () => {
  experiment.selectionChanged('disconnect');
  detached = true;
  canRead = false;
  syncControls();
  say('USB機器が取り外されました。表示中の記録は保存できます。再取得するには機器を選び直してください。', true);
});

byId('tool-version').textContent = 'v' + toolVersion;
renderPlot(null);
syncControls();
if (!supported) {
  say('実機の診断はWindows版EdgeまたはChromeでローカルアプリを開いて行えます。この環境では合成データと保存済みJSONを表示できます。');
}
