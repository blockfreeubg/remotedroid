'use strict';
const test = require('node:test');
const assert = require('node:assert');
const RD = require('../../src/rdcommon.js');

test('xboxInput: greeting and controllers, byte by byte', () => {
  const hi = new DataView(RD.xboxInput(0, 1.5, null));
  assert.deepStrictEqual([hi.byteLength, hi.getUint16(0, true), hi.getFloat64(6, true), hi.getUint8(14)], [15, 8, 1.5, 1]);
  const d = new DataView(RD.xboxInput(7, 2, [{ n: 0, b: 0, lt: 0, rt: 0, a: [0, 0, 0, 0] }, { n: 2, b: 1 | 1 << 6 | 1 << 9 | 1 << 16, lt: 0, rt: 0.5, a: [1, -1, 0.5, 2] }]));
  assert.deepStrictEqual([d.byteLength, d.getUint16(0, true), d.getUint32(2, true), d.getUint8(14)], [61, 2, 7, 2]);
  const o = 38;
  assert.deepStrictEqual([d.getUint8(o), d.getUint16(o + 1, true), d.getInt16(o + 3, true), d.getInt16(o + 5, true), d.getInt16(o + 7, true), d.getInt16(o + 9, true)], [2, 16 | 4 | 2, 32767, 32767, 16384, -32767]);
  assert.deepStrictEqual([d.getUint16(o + 11, true), d.getUint16(o + 13, true), d.getUint32(o + 15, true), d.getUint32(o + 19, false)], [65535, 32768, 1, 1]);
});

test('xboxInput: every button has a bit of its own', () => {
  const seen = new Set();
  for (let i = 0; i < 17; i++) { if (i !== 6 && i !== 7) seen.add(new DataView(RD.xboxInput(1, 1, [{ n: 0, b: 1 << i, lt: 0, rt: 0, a: [0, 0, 0, 0] }])).getUint16(16, true)); }
  assert.strictEqual(seen.size, 15);
  assert.ok(!seen.has(0));
});
