// Product IDs are learned from the selected device. The upstream registry shares these VIDs across models.
export const upstream = Object.freeze({
  repository: 'https://github.com/shio265/MoondropHID',
  commit: '5305e7ee40ede585d7d08e6323009501de08a8cc',
  version: '0.1.2',
  profile: 'peq8Band6dBPkOnly'
});

const sharedVendors = new Set([
  0x0104, 0x011b, 0x011d, 0x0661, 0x0663, 0x0666, 0x0762, 0x0d8c, 0x2fc6,
  0x3302, 0x34be, 0x35d8, 0x36a7, 0x373b, 0x60c1, 0x60e1, 0xb445, 0xb44d
]);

export function matchesMarigold(device) {
  return sharedVendors.has(device.vendorId) &&
    (device.productName === 'Marigold' || device.productName === 'MOONDROP Marigold');
}

export function profileDescription() {
  return {
    basis: 'upstream-registry', profile: upstream.profile, protocol: 'native',
    maxBands: 8, types: ['PK'], gainDb: [-12, 6], q: [0.1, 10],
    manualPreamp: true, supportsRead: true, deviceHandlesPregain: false,
    supportsEqToggle: false, extraSettings: [], declaredSlots: [{id: 7, name: 'Custom'}]
  };
}
