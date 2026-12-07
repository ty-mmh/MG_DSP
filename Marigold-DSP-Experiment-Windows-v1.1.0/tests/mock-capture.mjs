// In-memory WebHID test double. All bands, times and device replies used by
// these tests are generated locally. The production diagnostic classifies the
// exercised WebHID path as "hardware"; the mock browser marks its provenance.
import { captureEq, chooseDevice, releaseDevice } from '../capture.mjs';

const rate = 96000;
export const testToneHz = 12000;

class MockEqDevice extends EventTarget {
  productName = 'MOONDROP Marigold';
  vendorId = 0x35d8;
  productId = 0x011c;
  collections = [{usagePage: 0xff01, inputReports: [{reportId: 0x4b}], outputReports: [{reportId: 0x4b}]}];
  async open() { this.opened = true; }
  async close() { this.opened = false; }
  async sendReport(reportId, request) {
    const data = new DataView(new ArrayBuffer(63));
    new Uint8Array(data.buffer).set(request);
    if (request[1] === 0x09) {
      const i = request[4];
      const hz = i === 0 ? testToneHz + 0.25 : 320 + 113 * i;
      const gain = i === 0 ? -10 : 0;
      const omega = 2 * Math.PI * hz / rate;
      const alpha = Math.sin(omega) / 2; // Q = 1
      const amp = 10 ** (gain / 40);
      const den = 1 + alpha / amp;
      const b1 = -2 * Math.cos(omega);
      const words = [1 + alpha * amp, b1, 1 - alpha * amp, -b1, alpha / amp - 1];
      words.forEach((word, j) => data.setInt32(7 + 4 * j, Math.round(word / den * 2**30), true));
      data.setUint16(27, Math.floor(hz), true);
      data.setInt16(29, 256, true);
      data.setInt16(31, 256 * gain, true);
      data.setUint8(33, 2);
    }
    this.dispatchEvent(Object.assign(new Event('inputreport'), {reportId, data}));
  }
}

export async function mockCapture() {
  const prior = Object.getOwnPropertyDescriptors(globalThis);
  const hid = Object.assign(new EventTarget(), {requestDevice: async () => [new MockEqDevice()]});
  Object.defineProperty(globalThis, 'navigator', {value: {hid, userAgent: 'synthetic-test-device'}, configurable: true});
  Object.defineProperty(globalThis, 'isSecureContext', {value: true, configurable: true});
  try {
    await chooseDevice();
    const report = await captureEq();
    if (report.eqStatus !== 'read') throw new Error('Mock EQ capture failed.');
    return report;
  } finally {
    releaseDevice();
    for (const key of ['navigator', 'isSecureContext']) {
      if (prior[key]) Object.defineProperty(globalThis, key, prior[key]);
      else delete globalThis[key];
    }
  }
}
