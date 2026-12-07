// Offline calculations for the verified Marigold native layout. This module has no device I/O.
import { matchesMarigold, upstream } from './profile.mjs';
import { supportsEqInterface } from './reader.mjs';

const RATE = 96000; // Design rate used by the pinned native PK encoder.
const SCALE = 2 ** 30;
const HALF_LSB = 0.5 / SCALE;
const HALF_Q8 = 0.5 / 256;
const BAND_COUNT = 8;
const READS = [
  {command: 'slot', bandIndex: null, tx: [128, 15, 0]},
  ...Array.from({length: BAND_COUNT}, (_, i) => ({command: 'band', bandIndex: i, tx: [128, 9, 24, 0, i, 0]})),
  {command: 'preamp', bandIndex: null, tx: [128, 3]}
];

function requireEvidence(condition, message) {
  if (!condition) throw new Error(message);
}

function equalArray(left, right) {
  return Array.isArray(left) && Array.isArray(right) && left.length === right.length &&
    left.every((value, i) => value === right[i]);
}

function checkIdentity(report) {
  requireEvidence(report?.format === 'marigold-diagnostic' && report.schemaVersion === 1 &&
    report.source === 'hardware' && report.eqStatus === 'read' && report.eq?.complete === true &&
    Array.isArray(report.errors) && report.errors.length === 0,
    '実機で正常終了した診断JSONが必要です。');
  requireEvidence(report.eq.protocol === 'MoondropHID/native' &&
    report.upstream?.commit === upstream.commit && report.upstream?.profile === upstream.profile &&
    report.capabilities?.profile === upstream.profile && report.capabilities?.protocol === 'native',
    '診断JSONのプロファイルまたは参照実装を確認できません。');
  const devices = report.deviceInterfaces;
  const index = report.targetInterfaceIndex;
  const selected = Array.isArray(devices) && Number.isInteger(index) && index >= 0 && devices[index];
  requireEvidence(selected && selected.index === index && matchesMarigold(selected) &&
    selected.vendorId === 0x35d8 && selected.productId === 0x011c &&
    selected.matchesMarigold === true && selected.hasEqReports === true &&
    devices.every(d => d?.vendorId === selected.vendorId && d.productId === selected.productId) &&
    devices.filter(d => matchesMarigold(d) && supportsEqInterface(d)).length === 1 &&
    supportsEqInterface(selected), '読み取り対象のMarigold（35D8:011C）を一意に確認できません。');
  return {vendorId: selected.vendorId, productId: selected.productId, productName: selected.productName};
}

function matchedReads(report) {
  requireEvidence(Array.isArray(report.trace), '送受信記録がありません。');
  const log = report.transport;
  if (Object.hasOwn(report, 'transport')) {
    requireEvidence(log?.scope === 'webhid-selected-interface' && log.complete === true &&
      log.incompleteReason === null && log.droppedReports === 0 && log.droppedBytes === 0 &&
      log.capturedReports === report.trace.length && Array.isArray(log.transactions) &&
      log.transactions.length === READS.length,
      '送受信の完全記録が中断または省略されています。');
  }
  const records = [];
  let payloadBytes = 0;
  for (const [i, r] of report.trace.entries()) {
    requireEvidence(r?.sequence === i + 1 && Number.isInteger(r.reportId) && r.reportId >= 0 && r.reportId <= 255 &&
      Array.isArray(r.bytes) && r.bytes.every(b => Number.isInteger(b) && b >= 0 && b <= 255),
      '送受信記録の順序・ID・バイト列に欠落または不正な値があります。');
    payloadBytes += r.bytes.length;
    if (r.direction === 'rx' && r.matched === false) continue;
    requireEvidence((r.direction === 'tx' && r.matched === null) ||
      (r.direction === 'rx' && r.matched === true), '送受信の対応が不明です。');
    records.push(r);
  }
  if (log) requireEvidence(payloadBytes === log.payloadBytes, '送受信バイト数の記録が一致しません。');
  requireEvidence(records.length === READS.length * 2, '10件の要求と対応する10件の応答が必要です。');
  return READS.map(({command, bandIndex, tx: expected}, i) => {
    const tx = records[2*i], rx = records[2*i + 1];
    requireEvidence(tx.direction === 'tx' && rx.direction === 'rx' && tx.command === command &&
      rx.command === command && tx.bandIndex === bandIndex && rx.bandIndex === bandIndex &&
      tx.reportId === 0x4b && rx.reportId === 0x4b && equalArray(tx.bytes, expected) &&
      rx.bytes.length === 63 && rx.bytes[0] === expected[0] && rx.bytes[1] === expected[1] &&
      (bandIndex === null || (rx.bytes[2] === 24 && rx.bytes[4] === bandIndex)),
      '要求と実機応答の対応、バンド番号、または63バイトのレポート長が一致しません。');
    if (log) {
      const transaction = log.transactions[i];
      requireEvidence(transaction?.command === command && transaction.bandIndex === bandIndex &&
        transaction.txSequence === tx.sequence && transaction.rxSequence === rx.sequence &&
        transaction.outcome === 'matched' && transaction.sendStatus === 'fulfilled' &&
        tx.disposition === 'submitted' && rx.disposition === 'matched',
        '照会の完了記録と送受信の対応が一致しません。');
    }
    return new DataView(Uint8Array.from(rx.bytes).buffer);
  });
}

// src/handlers/native.js at upstream.commit: 96 kHz RBJ PK, signed Q2.30,
// feedback with reversed sign. Native does not special-case zero gain or clamp.
function nativeCoefficients(frequencyHz, q, gainDb) {
  const omega = 2 * Math.PI * frequencyHz / RATE;
  const alpha = Math.sin(omega) / (2 * q);
  const amplitude = Math.pow(10, gainDb / 40);
  const a0 = 1 + alpha / amplitude;
  const b1 = -2 * Math.cos(omega);
  const values = [1 + alpha * amplitude, b1, 1 - alpha * amplitude, -b1, -(1 - alpha / amplitude)];
  const words = values.map(value => Math.round(value / a0 * SCALE));
  requireEvidence(words.every(n => Number.isInteger(n) && n >= -(2**31) && n < 2**31),
    'PK係数が符号付きQ2.30の範囲を超えます。');
  return words;
}

// The Jury conditions for a real second-order polynomial with positive leading coefficient.
// Integer comparisons avoid cancellation near DC. Test both the filter and its inverse.
function stablePolynomial(first, middle, last) {
  return first > Math.abs(last) && first + middle + last > 0 && first - middle + last > 0;
}

// Check the measured words against the displayed parameters without assuming that the
// device originally designed its filters from the rounded Q8.8 parameter registers.
// Starting with each coefficient's half-LSB interval, invert the native PK equations.
// At valid frequencies below 24 kHz sin(omega) increases monotonically.
function validateNativeBand(words, frequencyHz, q, gainDb, label) {
  const [b0, b1, b2, fb1, fb2] = words;
  requireEvidence(stablePolynomial(SCALE, -fb1, -fb2) && stablePolynomial(b0, b1, b2),
    label + ' の実測係数またはその逆特性が安定条件を満たしません。');
  requireEvidence(Math.abs(b1 + fb1) <= 1 && Math.abs(b0 + b2 + fb2 - SCALE) <= 1,
    label + ' の生係数とPKの係数関係が一致しません。');
  const n0 = b0 / SCALE, n1 = fb1 / SCALE, n2 = fb2 / SCALE;
  // 1 - n2 = 2 / (1 + alpha/A). The supported frequencies imply nonnegative cosine.
  const cosLo = Math.max(0, (n1 - HALF_LSB) / (1 - n2 + HALF_LSB));
  const cosHi = Math.min(1, (n1 + HALF_LSB) / (1 - n2 - HALF_LSB));
  requireEvidence(cosLo <= cosHi, label + ' の係数から中心周波数を確認できません。');
  // The native serializer stores Hz by integer truncation and Q/gain by nearest Q8.8.
  const omegaLo = Math.max(Math.acos(cosHi), 2 * Math.PI * frequencyHz / RATE);
  const omegaHi = Math.min(Math.acos(cosLo), 2 * Math.PI * (frequencyHz + 1) / RATE);
  requireEvidence(omegaLo <= omegaHi, label + ' の生係数と中心周波数が一致しません。');
  const xLo = (1 + n2 - HALF_LSB) / (1 - n2 + HALF_LSB); // x = alpha/A
  const xHi = (1 + n2 + HALF_LSB) / (1 - n2 - HALF_LSB);
  const yLo = (n0 - HALF_LSB) * (1 + xLo) - 1;          // y = alpha*A
  const yHi = (n0 + HALF_LSB) * (1 + xHi) - 1;
  requireEvidence(xLo > 0 && yLo > 0, label + ' の生係数からQとゲインを確認できません。');
  const qLo = Math.sin(omegaLo) / (2 * Math.sqrt(xHi * yHi));
  const qHi = Math.sin(omegaHi) / (2 * Math.sqrt(xLo * yLo));
  const gainLo = 20 * Math.log10(yLo / xHi), gainHi = 20 * Math.log10(yHi / xLo);
  requireEvidence(qLo <= q + HALF_Q8 && qHi >= q - HALF_Q8 &&
    gainLo <= gainDb + HALF_Q8 && gainHi >= gainDb - HALF_Q8,
    label + ' の生係数がQまたはゲインの量子化区間と整合しません。');
}

function readBand(view, decoded, index) {
  const label = 'バンド' + (index + 1);
  const frequencyHz = view.getUint16(27, true), q = view.getInt16(29, true) / 256;
  const gainDb = view.getInt16(31, true) / 256, typeCode = view.getUint8(33);
  requireEvidence(decoded?.index === index && decoded.frequencyHz === frequencyHz && decoded.q === q &&
    decoded.gainDb === gainDb && decoded.typeCode === typeCode && decoded.type === 'PK' && typeCode === 2 &&
    decoded.enabled === true && frequencyHz >= 20 && frequencyHz <= 20000 &&
    q >= 0.1 && q <= 10 && gainDb >= -12 && gainDb <= 6,
    label + ' のデコード値、PK形式、または実験で扱う周波数・Q・ゲインの範囲を確認できません。');
  const coefficientsQ30 = Array.from({length: 5}, (_, i) => view.getInt32(7 + 4*i, true));
  validateNativeBand(coefficientsQ30, frequencyHz, q, gainDb, label);
  return {index, type: 'PK', typeCode, frequencyHz, q, gainDb, enabled: true, coefficientsQ30};
}

export function prepareExperiment(report) {
  const device = checkIdentity(report);
  const replies = matchedReads(report);
  const slot = replies[0].getUint8(3), preampDb = replies.at(-1).getInt16(3, true) / 256;
  requireEvidence(slot === report.eq.slot && preampDb === report.eq.preampDb &&
    Array.isArray(report.eq.bands) && report.eq.bands.length === BAND_COUNT,
    'スロット、プリアンプ、バンド数の記録と実機応答が一致しません。');
  requireEvidence(preampDb >= -128 && preampDb <= 127,
    'プリアンプが公開SDKの設定範囲（−128～+127 dB）を超えています。');
  const bands = report.eq.bands.map((band, i) => readBand(replies[i + 1], band, i));
  const original = {name: 'Original', device, slot, preampDb, sampleRate: RATE, bands};
  const deltas = bands.map(b => {
    const regenerated = nativeCoefficients(b.frequencyHz, b.q, b.gainDb);
    return regenerated.map((word, i) => Math.abs(word - b.coefficientsQ30[i]));
  });
  const flatBands = bands.map(b => {
    const coefficientsQ30 = nativeCoefficients(b.frequencyHz, b.q, 0);
    const [b0, b1, b2, fb1, fb2] = coefficientsQ30;
    requireEvidence(b0 === SCALE && b1 === -fb1 && b2 === -fb2 && stablePolynomial(SCALE, -fb1, -fb2),
      'Flat係数の安定性または量子化後の伝達関数1を確認できません。');
    return {...b, gainDb: 0, coefficientsQ30};
  });
  const exactRegeneration = deltas.every(words => words.every(delta => delta === 0));
  const validation = {
    originalStable: true, flatUnity: true, exactRegeneration,
    maxCoefficientDeltaLsb: Math.max(...deltas.flat()),
    exactCoefficientCount: deltas.flat().filter(delta => delta === 0).length,
    warnings: exactRegeneration ? [] :
      ['表示されたQ・ゲインから再生成した係数には実測値との差があります。Originalには応答の生係数を採用しました。']
  };
  return {original, flat: {name: 'Flat', device: {...device}, slot: null, preampDb, sampleRate: RATE, bands: flatBands}, validation};
}

// Compare prepared profiles or a new validated readback. Flat has no destination slot.
export function compareProfiles(expected, observed) {
  const differences = [];
  function differs(key, a, b) {
    if (a !== b) differences.push(key + ' が異なります。');
  }
  requireEvidence(expected?.device && observed?.device && Array.isArray(expected.bands) &&
    Array.isArray(observed.bands) && expected.bands.length === BAND_COUNT && observed.bands.length === BAND_COUNT,
    '比較には検証済みの8バンドプロファイルが必要です。');
  for (const key of ['vendorId', 'productId', 'productName']) differs(key, expected.device[key], observed.device[key]);
  const slotCompared = expected.slot !== null;
  if (slotCompared) differs('スロット', expected.slot, observed.slot);
  differs('プリアンプ', expected.preampDb, observed.preampDb);
  differs('係数の設計周波数', expected.sampleRate, observed.sampleRate);
  for (const [i, band] of expected.bands.entries()) {
    const other = observed.bands[i], label = 'バンド' + (i + 1) + ' ';
    for (const key of ['index', 'type', 'typeCode', 'enabled', 'frequencyHz', 'q', 'gainDb']) {
      differs(label + key, band[key], other[key]);
    }
    if (!equalArray(band.coefficientsQ30, other.coefficientsQ30)) differences.push(label + 'の生係数が異なります。');
  }
  return {matches: differences.length === 0, slotCompared, differences};
}
