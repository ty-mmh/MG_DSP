import { matchesMarigold, upstream, profileDescription } from './profile.mjs';
import { observeHid, supportsEqInterface, readEq } from './reader.mjs';

export const toolVersion = '1.1.0';
let selected = null;
let pendingPicker = false;
const busyDevices = new WeakSet();

function problem(code, message) {
  return Object.assign(new Error(message), { code });
}

function evidenceError(stage, error) {
  return {stage, code: typeof error.code === 'string' ? error.code : error.name || 'ERROR', message: error.message || String(error),
    ...(error.requestContext ? {request: error.requestContext} : {})};
}

function describeDevice(device, index) {
  // WebHID supplies collections as WebIDL dictionaries (including HIDReportInfo and HIDReportItem).
  // Snapshot only the public descriptors; never serialize or import a live device handle.
  return {
    index, productName: device.productName, vendorId: device.vendorId, productId: device.productId,
    collections: structuredClone(device.collections),
    matchesMarigold: matchesMarigold(device), hasEqReports: supportsEqInterface(device)
  };
}

function createReport(devices) {
  const capturedAt = new Date().toISOString();
  return {
    format: 'marigold-diagnostic', schemaVersion: 1, toolVersion,
    source: 'hardware', capturedAt, descriptorsAt: capturedAt, upstream,
    browser: navigator.userAgent, deviceInterfaces: devices.map(describeDevice),
    targetInterfaceIndex: null, capabilities: devices.some(matchesMarigold) ? profileDescription() : null,
    eqStatus: 'not-read', eq: null, trace: [], errors: [], canQueryAgain: false
  };
}

export function releaseDevice() {
  if (!selected) return;
  const previous = selected;
  selected = null;
  navigator.hid.removeEventListener('disconnect', previous.onDisconnect);
  previous.controller?.abort();
}

// This function is invoked directly by a user gesture. Descriptor inspection does not call open().
export async function chooseDevice() {
  if (pendingPicker || selected?.controller) throw problem('BUSY', '実行中の操作が終わるまでお待ちください。');
  releaseDevice();
  if (!globalThis.isSecureContext || !navigator.hid?.requestDevice) {
    throw problem('WEBHID_UNAVAILABLE', 'WindowsのEdgeまたはChromeで、起動時に表示されたローカルURLを開いてください。');
  }
  pendingPicker = true;
  let devices;
  try {
    devices = await navigator.hid.requestDevice({filters: []});
    if (!devices.length) throw problem('CANCELLED', '機器の選択をキャンセルしました。');
  } catch (error) {
    if (['NotFoundError', 'AbortError'].includes(error.name)) throw problem('CANCELLED', '機器の選択をキャンセルしました。');
    throw error;
  } finally {
    pendingPicker = false;
  }

  const report = createReport(devices);
  const candidates = devices.filter(device => matchesMarigold(device) && supportsEqInterface(device));
  const usbPairs = new Set(devices.map(device => [device.vendorId, device.productId].join('/')));
  let limitation;
  if (!report.capabilities) limitation = problem('MODEL_MISMATCH', '製品名またはVIDがMarigoldの公開定義と一致しません。');
  else if (!candidates.length) limitation = problem('NO_EQ_INTERFACE', '選択結果のHID記述子に、EQ照会用の入出力レポートの組が見つかりません。');
  else if (usbPairs.size !== 1 || candidates.length !== 1) limitation = problem('AMBIGUOUS_INTERFACE', '選択結果からEQ照会先を一意に特定できません。');
  else if (busyDevices.has(candidates[0])) limitation = problem('HANDLE_BUSY', '前のHID操作が終了していません。機器を再接続してください。');

  if (limitation) {
    report.eqStatus = 'unavailable';
    report.errors.push(evidenceError('select-interface', limitation));
    return {report, canRead: false};
  }

  const device = candidates[0];
  report.targetInterfaceIndex = devices.indexOf(device);
  const session = {device, report, controller: null, disconnectedAt: null, onDisconnect(event) {
    if (event.device !== device) return;
    session.disconnectedAt = new Date().toISOString();
    releaseDevice();
    globalThis.dispatchEvent(new Event('marigold-detached'));
  }};
  selected = session;
  navigator.hid.addEventListener('disconnect', session.onDisconnect);
  return {report, canRead: true};
}

function bounded(nativePromise, milliseconds, signal, stage) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => finish(reject, problem('TIMEOUT', stage + 'がタイムアウトしました。')), milliseconds);
    function finish(settle, value) {
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
      settle(value);
    }
    function onAbort() { finish(reject, problem('ABORTED', stage + 'が中断されました。')); }
    signal?.addEventListener('abort', onAbort, {once: true});
    nativePromise.then(value => finish(resolve, value), error => finish(reject, error));
    if (signal?.aborted) onAbort();
  });
}

export async function captureEq(onProgress) {
  const session = selected;
  if (!session) throw problem('NO_DEVICE', '先に機器を選択してください。');
  const {device} = session;
  if (session.controller || busyDevices.has(device)) throw problem('BUSY', 'この機器でHID操作が進行中です。');

  const report = structuredClone(session.report);
  const controller = new AbortController();
  session.controller = controller;
  busyDevices.add(device);
  report.capturedAt = new Date().toISOString();
  report.eqStartedAt = report.capturedAt;
  const observation = observeHid(device, record => {
    report.trace.push(record);
    if (record.direction === 'tx') {
      const text = {slot:'現在のスロットを照会中', band:'EQバンド ' + (record.bandIndex + 1) + ' / 8 を照会中', preamp:'プリアンプを照会中'};
      onProgress?.(text[record.command]);
    }
  });
  report.transport = observation.transport;
  let opening;
  let stage = 'open';
  try {
    // A native open can resolve after our timeout. Cleanup below retains ownership until it settles.
    opening = Promise.resolve().then(() => device.opened ? undefined : device.open());
    await bounded(opening, 4000, controller.signal, 'HIDオープン');
    stage = 'eq-read';
    report.eq = await readEq(device, {signal: controller.signal, observation});
    report.eqStatus = 'read';
  } catch (error) {
    report.eqStatus = 'error';
    report.eq = error.partial || null;
    report.errors.push(evidenceError(stage, error));
  } finally {
    report.eqEndedAt = new Date().toISOString();
    // Never issue another query on a handle that is still settling. Even a late open is closed.
    const closing = opening.catch(() => {}).then(async () => {
      if (device.opened) await device.close();
      busyDevices.delete(device);
    });
    let closeError = null;
    try {
      await bounded(closing, 2000, undefined, 'HIDクローズ');
    } catch (error) {
      closeError = error;
      report.errors.push(evidenceError('close', error));
    }
    observation.stop(closeError ? 'close-unconfirmed' : null);
    if (report.transport.incompleteReason === 'trace-limit' && !report.errors.some(error => error.code === 'TRACE_LIMIT')) {
      report.errors.push(evidenceError('capture', problem('TRACE_LIMIT', 'HID通信記録が上限に達しました。')));
    }
    session.controller = null;
    if (session.disconnectedAt) report.disconnectedAt = session.disconnectedAt;
    report.canQueryAgain = selected === session && report.eqStatus === 'read' && !report.errors.length;
    if (!report.canQueryAgain && selected === session) releaseDevice();
  }
  return report;
}

export async function loadDemo() {
  const response = await fetch('./demo.json', {cache: 'no-store'});
  if (!response.ok) throw new Error('同梱の合成データを開けませんでした。');
  return response.json();
}
