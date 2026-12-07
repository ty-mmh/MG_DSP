// Wire layout follows shio265/MoondropHID native.js at 5305e7ee40ede585d7d08e6323009501de08a8cc.
import { matchesMarigold } from './profile.mjs';

const REPORT_ID = 0x4b;
const BAND_COUNT = 8;

function hasEqUsage(reports, usage) {
  return reports?.some(report => report.reportId === REPORT_ID &&
    report.items?.some(item => item.usages?.includes(usage)));
}

function eqInputIds(device) {
  const inputIds = new Set();
  function visit(collection, branch) {
    for (const r of collection.inputReports || []) branch.inputs.add(r.reportId);
    if ((collection.outputReports || []).some(r => r.reportId === REPORT_ID)) branch.hasOutput = true;
    for (const child of collection.children || []) visit(child, branch);
  }
  for (const collection of device.collections || []) {
    // This Marigold also exposes its EQ reports alongside media keys under Consumer Control.
    if (collection.usagePage === 0x0c && collection.usage === 1 &&
        hasEqUsage(collection.inputReports, 0xff010001) &&
        hasEqUsage(collection.outputReports, 0xff010002)) {
      inputIds.add(REPORT_ID);
      continue;
    }
    if (!(collection.usagePage >= 0xff00 && collection.usagePage <= 0xffff)) continue;
    const branch = { inputs: new Set(), hasOutput: false };
    visit(collection, branch);
    if (branch.hasOutput) for (const id of branch.inputs) inputIds.add(id);
  }
  return inputIds;
}

export function supportsEqInterface(device) {
  return !!device && eqInputIds(device).size > 0;
}

function failure(code, message) {
  return Object.assign(new Error(message), { code });
}

// Build every outbound byte here. There is no packet argument in the public API.
function readRequest(command, index) {
  if (command === 'slot') return Uint8Array.of(0x80, 0x0f, 0);
  if (command === 'preamp') return Uint8Array.of(0x80, 0x03);
  if (command === 'band' && Number.isInteger(index) && index >= 0 && index < BAND_COUNT) {
    return Uint8Array.of(0x80, 0x09, 0x18, 0, index, 0);
  }
  throw failure('INVALID_QUERY', 'Unknown read request.');
}

function matchesResponse(data, request) {
  if (data.byteLength < 2 || data[0] !== 0x80 || data[1] !== request[1]) return false;
  if (request[1] === 0x09) return data.byteLength >= 34 && data[4] === request[4];
  return data.byteLength >= (request[1] === 0x03 ? 5 : 4);
}

const MAX_TRACE_RECORDS = 4096;
const MAX_TRACE_PAYLOAD_BYTES = 256 * 1024;

// One listener for all input events on this handle, including the gaps between requests.
export function observeHid(device, onTrace) {
  const started = performance.now();
  const transport = {
    scope: 'webhid-selected-interface', startedAt: new Date().toISOString(), endedAt: null,
    complete: false, incompleteReason: null, droppedReports: 0, droppedBytes: 0,
    capturedReports: 0, payloadBytes: 0, unexpectedInputReports: 0,
    limits: {maxRecords: MAX_TRACE_RECORDS, maxPayloadBytes: MAX_TRACE_PAYLOAD_BYTES},
    transactions: []
  };
  const observer = {device, transport, inputIds: eqInputIds(device), pending: null, record, stop};
  function record(direction, reportId, bytes, disposition, transaction) {
    if (transport.incompleteReason || transport.capturedReports >= MAX_TRACE_RECORDS ||
        transport.payloadBytes + bytes.length > MAX_TRACE_PAYLOAD_BYTES) {
      transport.incompleteReason = 'trace-limit';
      if (direction === 'rx') {
        transport.droppedReports++;
        transport.droppedBytes += bytes.length;
      }
      return null;
    }
    const sequence = ++transport.capturedReports;
    transport.payloadBytes += bytes.length;
    onTrace?.({sequence, timestamp: new Date().toISOString(),
      elapsedMs: Math.round((performance.now() - started) * 10) / 10,
      direction, reportId, bytes: Array.from(bytes), disposition,
      matched: direction === 'tx' ? null : disposition === 'matched',
      command: transaction?.command ?? null, bandIndex: transaction?.bandIndex ?? null});
    return sequence;
  }
  function onReport(event) {
    const view = event.data;
    const bytes = new Uint8Array(view.buffer, view.byteOffset, view.byteLength);
    const pending = observer.pending;
    let disposition = 'unsolicited';
    if (!observer.inputIds.has(event.reportId)) {
      transport.unexpectedInputReports++;
      if (pending) disposition = 'unexpected-id';
    } else if (pending) {
      if (!matchesResponse(bytes, pending.request)) disposition = 'unmatched';
      else disposition = pending.transaction.rxSequence === null ? 'matched' : 'duplicate';
    }
    const sequence = record('rx', event.reportId, bytes, disposition, pending?.transaction);
    if (sequence === null) {
      pending?.finish(failure('TRACE_LIMIT', 'HID traffic exceeded the capture limit.'));
    } else if (disposition === 'matched') {
      pending.transaction.rxSequence = sequence;
      pending.reply = new DataView(bytes.slice().buffer);
      pending.finish();
    }
  }
  function stop(incompleteReason = null) {
    device.removeEventListener('inputreport', onReport);
    transport.endedAt = new Date().toISOString();
    transport.incompleteReason ??= incompleteReason;
    transport.complete = transport.incompleteReason === null;
  }
  device.addEventListener('inputreport', onReport);
  return observer;
}

function exchange(observer, command, bandIndex, timeout, signal) {
  const request = readRequest(command, bandIndex);
  const {device, transport} = observer;
  if (signal?.aborted) throw failure('ABORTED', 'EQ read interrupted.');
  if (transport.incompleteReason) throw failure('TRACE_LIMIT', 'HID traffic exceeded the capture limit.');
  if (timeout <= 0) throw failure('TIMEOUT', 'EQ read deadline exceeded.');
  return new Promise((resolve, reject) => {
    const transaction = {command, bandIndex, txSequence: null, rxSequence: null,
      sendStatus: 'pending', sendSettledAt: null, outcome: 'pending', endedAt: null};
    const pending = {request, transaction, reply: null, finish};
    const timer = setTimeout(() => finish(failure('TIMEOUT', 'No completed read transaction within the deadline.')), timeout);
    function finish(error) {
      if (transaction.outcome !== 'pending') return;
      if (!error && (transaction.sendStatus !== 'fulfilled' || !pending.reply)) return;
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
      observer.pending = null;
      transaction.endedAt = new Date().toISOString();
      if (error) {
        transaction.outcome = {ABORTED:'aborted', TIMEOUT:'timeout', TRACE_LIMIT:'trace-limit', SEND_FAILED:'send-failed'}[error.code] || 'error';
        reject(error);
      } else {
        transaction.outcome = 'matched';
        resolve(pending.reply);
      }
    }
    function onAbort() { finish(failure('ABORTED', 'EQ read interrupted.')); }
    function sendSettled(error) {
      // Do not rewrite an exported snapshot if native I/O settles after this capture closes.
      if (transport.endedAt) return;
      transaction.sendStatus = error ? 'rejected' : 'fulfilled';
      transaction.sendSettledAt = new Date().toISOString();
      if (error) transaction.sendError = error.message;
      finish(error);
    }
    transaction.txSequence = observer.record('tx', REPORT_ID, request, 'submitted', transaction);
    if (transaction.txSequence === null) {
      finish(failure('TRACE_LIMIT', 'HID traffic exceeded the capture limit.'));
      return;
    }
    transport.transactions.push(transaction);
    observer.pending = pending;
    signal?.addEventListener('abort', onAbort, {once: true});
    try {
      Promise.resolve(device.sendReport(REPORT_ID, request)).then(
        () => sendSettled(null),
        err => sendSettled(failure('SEND_FAILED', err?.message || 'HID read query could not be sent.')));
    } catch (err) {
      sendSettled(failure('SEND_FAILED', err?.message || 'HID read query could not be sent.'));
    }
  });
}

function decodeBand(view, index) {
  const frequencyHz = view.getUint16(27, true);
  const typeCode = view.getUint8(33);
  const type = ({ 1: 'LSQ', 2: 'PK', 3: 'HSQ' })[typeCode] ?? 'unknown';
  // Keep original decoded register values, including out-of-profile values.
  return {
    index, type, typeCode, frequencyHz,
    q: view.getInt16(29, true) / 256,
    gainDb: view.getInt16(31, true) / 256,
    enabled: frequencyHz > 10 && frequencyHz < 24000,
    enabledBasis: 'sdk-frequency-heuristic'
  };
}

export async function readEq(device, { onTrace, signal, timeoutMs = 1000, observation } = {}) {
  const result = {
    protocol: 'MoondropHID/native', slot: null, preampDb: null, bands: [],
    complete: false, omittedUnmatchedReports: 0, ignoredNonVendorReports: 0
  };
  let requestContext = null;
  let observer;
  try {
    if (!device || !matchesMarigold(device)) throw failure('UNSUPPORTED_DEVICE', 'Device is outside the Marigold registry.');
    if (!supportsEqInterface(device)) throw failure('UNSUPPORTED_INTERFACE', 'No matching EQ input and output reports.');
    if (!device.opened) throw failure('DEVICE_CLOSED', 'HID interface is closed.');
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > 5000) {
      throw failure('INVALID_TIMEOUT', 'Per-query timeout must be greater than 0 and at most 5000 ms.');
    }
    if (observation && observation.device !== device) throw failure('WRONG_OBSERVER', 'Observation is for a different handle.');
    observer = observation || observeHid(device, onTrace);
    const deadline = performance.now() + timeoutMs * (BAND_COUNT + 2);
    function query(command, index = null) {
      requestContext = {command, bandIndex: index};
      return exchange(observer, command, index, Math.min(timeoutMs, deadline - performance.now()), signal);
    }
    result.slot = (await query('slot')).getUint8(3);
    for (let index = 0; index < BAND_COUNT; index++) {
      const view = await query('band', index);
      result.bands.push(decodeBand(view, index));
    }
    result.preampDb = (await query('preamp')).getInt16(3, true) / 256;
    result.complete = true;
    return result;
  } catch (cause) {
    const error = cause instanceof Error ? cause : new Error(String(cause));
    error.partial = result;
    error.requestContext = requestContext;
    throw error;
  } finally {
    if (observer) {
      result.ignoredNonVendorReports = observer.transport.unexpectedInputReports;
      if (!observation) observer.stop();
    }
  }
}
