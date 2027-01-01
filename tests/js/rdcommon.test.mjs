// Unit tests for src/rdcommon.js (and tools/sync_common.py).   Run: node --test tests/js
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import * as nodeCrypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SRC_PATH = path.join(ROOT, 'src', 'rdcommon.js');
const SRC = fs.readFileSync(SRC_PATH, 'utf8');
const RD = require(SRC_PATH);
const VECTORS = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests', 'vectors.json'), 'utf8'));
const HAS_WEBCRYPTO = !!(globalThis.crypto && globalThis.crypto.subtle);

const hex = (bytes) => Buffer.from(bytes).toString('hex');
const strHex = (s) => Buffer.from(s, 'utf8').toString('hex');
function crlf(s) { return s.replace(/\n/g, '\r\n'); }
const PURE = { forcePureJs: true };
const MARKERS = ['/*RD-COMMON-BEGIN*/', '/*RD-COMMON-END*/', '/*RD-VIEWER-INPUT-BEGIN*/', '/*RD-VIEWER-INPUT-END*/'];

// =============================================================================================
// Constants, source hygiene, UMD
// =============================================================================================
test('constants match SPEC.md', () => {
  assert.equal(RD.VERSION, '1.0.0');
  assert.equal(RD.PROTO, 2);
  assert.equal(RD.ID_PREFIX, 'rdroid-');
  assert.equal(RD.KDF_SALT, 'remotedroid.v1');
  assert.equal(RD.KDF_ITERATIONS, 20000);
  assert.equal(RD.CODE_ALPHABET, '23456789ABCDEFGHJKMNPQRSTUVWXYZ');
  assert.equal(new Set(RD.CODE_ALPHABET).size, 31);
  assert.ok(!/[01ILO]/.test(RD.CODE_ALPHABET));
  assert.equal(RD.MAX_MSG_BYTES, 16384);
  assert.deepEqual(RD.PEERJS_URLS, [
    'https://cdn.jsdelivr.net/npm/peerjs@1.5.5/dist/peerjs.min.js',
    'https://unpkg.com/peerjs@1.5.5/dist/peerjs.min.js',
  ]);
  assert.equal(RD.PEERJS_SRI, 'sha384-x0YgkOr/3UOZP2CRDxGW9e0Q+2Qjyr3uJrm4xU32Y7ZCNAo7Cc7bjhrZMi/dwczu');
  const specPath = path.join(ROOT, 'SPEC.md');
  if (fs.existsSync(specPath)) {
    const spec = fs.readFileSync(specPath, 'utf8');
    for (const s of [RD.PEERJS_SRI, RD.PEERJS_URLS[0], RD.PEERJS_URLS[1], RD.CODE_ALPHABET, RD.KDF_SALT]) {
      assert.ok(spec.includes(s), 'SPEC.md mentions ' + s);
    }
  }
});

test('source is safe to inline into an HTML <script> element and parses as a classic script', () => {
  assert.ok(!/<\/script/i.test(SRC), 'no end-script tag');
  assert.ok(!SRC.includes('<!--'), 'no HTML comment opener');
  for (const m of MARKERS) assert.ok(!SRC.includes(m), 'no sync marker ' + m);
  assert.ok(!/\(\?<[=!]/.test(SRC), 'no regex lookbehind (unsupported before Safari 16.4)');
  assert.ok(!/(\?\?=|\|\|=|&&=)/.test(SRC), 'no logical assignment operators');
  assert.ok(!/^\s*(import|export)\s/m.test(SRC), 'no ES module syntax');
  new vm.Script(SRC, { filename: 'rdcommon.js' }); // throws on syntax errors
});

test('UMD: browser-like global gets RD; works without WebCrypto; never uses Math.random for codes', async () => {
  // No `module`, no `crypto`: like an old/insecure browser context.
  const ctx = vm.createContext({ TextEncoder, URL, setTimeout, clearTimeout });
  vm.runInContext(SRC, ctx);
  const R = ctx.RD;
  assert.equal(typeof R, 'object');
  assert.equal(R.VERSION, '1.0.0');
  const c = VECTORS.cases[0];
  const k = await R.deriveKeys(c.code);
  assert.equal(k.peerId, c.peerId);
  assert.equal(R.toHex(k.authKey), c.authKeyHex);
  assert.equal(await R.hostProof(k.authKey, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp), c.hostProof);
  assert.throws(() => R.generateCode(), /getRandomValues/);
  assert.throws(() => R.randomHex(16), /getRandomValues/);

  // Insecure context (http://192.168.x.x): getRandomValues but no crypto.subtle.
  const ctx2 = vm.createContext({ crypto: { getRandomValues: (a) => nodeCrypto.webcrypto.getRandomValues(a) }, URL, setTimeout, clearTimeout });
  vm.runInContext(SRC, ctx2);
  const R2 = ctx2.RD;
  assert.equal(R2.validateCode(R2.generateCode()).ok, true);
  assert.match(R2.randomHex(16), /^[0-9a-f]{32}$/);
  const k2 = await R2.deriveKeys(VECTORS.cases[1].code);
  assert.equal(k2.peerId, VECTORS.cases[1].peerId);
  assert.equal(R2.toHex(k2.authKey), VECTORS.cases[1].authKeyHex);
});

test('API surface used by the other components exists', () => {
  const fns = ['normalizeCode', 'validateCode', 'formatCode', 'generateCode', 'codeStrength', 'utf8', 'toHex', 'fromHex',
    'sha256', 'hmacSha256', 'pbkdf2Sha256', 'deriveKeys', 'hmacHex', 'hostProof', 'viewerProof', 'randomHex', 'safeEqual',
    'loadPeerJS', 'parsePeerServer', 'peerOptions', 'parseIceServers', 'sdpPreferVideoCodec', 'sdpTuneOpus', 'jsonSize',
    'validateViewerMessage', 'validateHostMessage', 'clamp', 'isNum',
    // DTLS binding (SPEC section 3, protocol v2)
    'generateCertificate', 'sdpFingerprint', 'pcFingerprints', 'fingerprintsMatch', 'waitForFingerprints',
    // video bandwidth-estimate hints and diagnostics (SPEC sections 5 and 10)
    'sdpVideoBitrate', 'videoBitrateHints', 'videoVerdict',
    // direct signaling and the video scale (SPEC sections 5 and 10)
    'directSignaling', 'rateLimit', 'snapVideoScale',
    // several monitors (SPEC section 17)
    'screenSource', 'matchScreens',
    // audio devices (SPEC section 18)
    'audioDevice', 'audioCable'];
  for (const f of fns) assert.equal(typeof RD[f], 'function', f);
  for (const c of ['VIDEO_START_KBPS', 'VIDEO_BWE_MAX_KBPS']) assert.equal(typeof RD[c], 'number', c);
  // round-1 variants are gone: exactly one proof API
  for (const gone of ['proofMessage', 'sdpFingerprints']) assert.equal(RD[gone], undefined, gone);
  assert.equal(RD.hostProof.length, 8);
  assert.equal(RD.viewerProof.length, 8);
});

// =============================================================================================
// SHA-256 / HMAC / PBKDF2 (pure JS)
// =============================================================================================
const NIST_SHA256 = [
  ['', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'],
  ['abc', 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'],
  ['abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq', '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1'],
  ['abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu',
    'cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1'],
];

test('SHA-256: NIST vectors ("", "abc", 448-bit, 896-bit, 1,000,000 x "a")', () => {
  for (const [msg, want] of NIST_SHA256) {
    assert.equal(hex(RD.sha256(msg)), want, JSON.stringify(msg));
    assert.equal(hex(RD.sha256(Buffer.from(msg))), want);
    assert.equal(nodeCrypto.createHash('sha256').update(msg).digest('hex'), want); // sanity of the constant
  }
  const million = new Uint8Array(1000000).fill(0x61);
  assert.equal(hex(RD.sha256(million)), 'cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0');
  // the same, fed incrementally in odd-sized chunks
  const h = new RD._internal.Sha256();
  for (let off = 0; off < million.length; off += 997) h.update(million.subarray(off, Math.min(million.length, off + 997)));
  assert.equal(hex(h.digest()), 'cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0');
});

test('SHA-256: every length 0..300 and random inputs match node:crypto; input types', () => {
  for (let n = 0; n <= 300; n++) {
    const b = nodeCrypto.randomBytes(n);
    assert.equal(hex(RD.sha256(b)), nodeCrypto.createHash('sha256').update(b).digest('hex'), 'len ' + n);
  }
  for (let i = 0; i < 20; i++) {
    const b = nodeCrypto.randomBytes(1000 + Math.floor(Math.random() * 70000));
    assert.equal(hex(RD.sha256(b)), nodeCrypto.createHash('sha256').update(b).digest('hex'));
  }
  const b = nodeCrypto.randomBytes(100);
  const want = nodeCrypto.createHash('sha256').update(b).digest('hex');
  assert.equal(hex(RD.sha256(b.buffer.slice(b.byteOffset, b.byteOffset + 100))), want); // ArrayBuffer
  assert.equal(hex(RD.sha256(Array.from(b))), want); // plain array
  assert.equal(hex(RD.sha256(new DataView(b.buffer, b.byteOffset, 100))), want); // other view
  assert.equal(hex(RD.sha256('héllo \u{1F600}')), nodeCrypto.createHash('sha256').update('héllo \u{1F600}', 'utf8').digest('hex'));
  assert.throws(() => RD.sha256(42), TypeError);
  assert.throws(() => RD.sha256(undefined), TypeError);
});

const RFC4231 = [
  { key: '0b'.repeat(20), data: strHex('Hi There'), mac: 'b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7' },
  { key: strHex('Jefe'), data: strHex('what do ya want for nothing?'), mac: '5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843' },
  { key: 'aa'.repeat(20), data: 'dd'.repeat(50), mac: '773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe' },
  { key: '0102030405060708090a0b0c0d0e0f10111213141516171819', data: 'cd'.repeat(50), mac: '82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b' },
  { key: '0c'.repeat(20), data: strHex('Test With Truncation'), mac: 'a3b6167473100ee06e0c796c2955552b' /* truncated to 128 bits */ },
  { key: 'aa'.repeat(131), data: strHex('Test Using Larger Than Block-Size Key - Hash Key First'), mac: '60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54' },
  { key: 'aa'.repeat(131), data: strHex('This is a test using a larger than block-size key and a larger than block-size data. The key needs to be hashed before being used by the HMAC algorithm.'),
    mac: '9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2' },
];

test('HMAC-SHA256: RFC 4231 test cases 1-7 (pure JS, hmacHex pure and WebCrypto)', async () => {
  for (const [i, tc] of RFC4231.entries()) {
    const key = RD.fromHex(tc.key), data = RD.fromHex(tc.data);
    const full = hex(RD.hmacSha256(key, data));
    assert.ok(full.startsWith(tc.mac), 'case ' + (i + 1));
    assert.equal(full.length, 64);
    assert.ok((await RD.hmacHex(key, data, PURE)).startsWith(tc.mac));
    assert.ok((await RD.hmacHex(key, data)).startsWith(tc.mac));
  }
});

test('HMAC-SHA256: random keys/messages, pure JS == node:crypto == WebCrypto', async () => {
  for (let i = 0; i < 150; i++) {
    const key = nodeCrypto.randomBytes(i % 3 === 0 ? 1 + (i % 140) : 32);
    const msg = nodeCrypto.randomBytes((i * 37) % 400);
    const want = nodeCrypto.createHmac('sha256', key).update(msg).digest('hex');
    assert.equal(hex(RD.hmacSha256(key, msg)), want);
    assert.equal(await RD.hmacHex(key, msg, PURE), want);
    assert.equal(await RD.hmacHex(key, msg), want);
  }
  // string messages are UTF-8
  const key = nodeCrypto.randomBytes(32);
  const s = 'rd1|host|é\u{1F600}|x';
  assert.equal(await RD.hmacHex(key, s), nodeCrypto.createHmac('sha256', key).update(s, 'utf8').digest('hex'));
  assert.equal(await RD.hmacHex(key, s, PURE), nodeCrypto.createHmac('sha256', key).update(s, 'utf8').digest('hex'));
  // empty key (WebCrypto may refuse it; the pure-JS fallback must still answer correctly)
  assert.equal(await RD.hmacHex(new Uint8Array(0), 'x'), nodeCrypto.createHmac('sha256', Buffer.alloc(0)).update('x').digest('hex'));
  await assert.rejects(RD.hmacHex(undefined, 'x'), TypeError);
});

test('PBKDF2-HMAC-SHA256: RFC 7914 section 11 vectors', () => {
  assert.equal(hex(RD.pbkdf2Sha256('passwd', 'salt', 1, 64)),
    '55ac046e56e3089fec1691c22544b605f94185216dde0465e68b9d57c20dacbc49ca9cccf179b645991664b39d77ef317c71b845b1e30bd509112041d3a19783');
  assert.equal(hex(RD.pbkdf2Sha256('Password', 'NaCl', 80000, 64)),
    '4ddcd8f60b98be21830cee5ef22701f9641a4418d04c0414aeff08876b34ab56a1d425a1225833549adb841b51c9b3176a272bdebba1d078478f62b397f33c8d');
});

test('PBKDF2-HMAC-SHA256: random parameters match node:crypto and WebCrypto; bad parameters throw', async () => {
  for (let i = 0; i < 60; i++) {
    const pwd = nodeCrypto.randomBytes((i * 7) % 150); // includes 0 and > 64 bytes (hashed key)
    const salt = nodeCrypto.randomBytes((i * 5) % 80);
    const c = 1 + ((i * 131) % 400);
    const len = 1 + ((i * 17) % 100); // 1..100: partial last blocks, several blocks
    const want = nodeCrypto.pbkdf2Sync(pwd, salt, c, len, 'sha256').toString('hex');
    assert.equal(hex(RD.pbkdf2Sha256(pwd, salt, c, len)), want, `pwd ${pwd.length} salt ${salt.length} c ${c} len ${len}`);
    if (HAS_WEBCRYPTO && pwd.length > 0) {
      const key = await crypto.subtle.importKey('raw', pwd, 'PBKDF2', false, ['deriveBits']);
      const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', salt, iterations: c, hash: 'SHA-256' }, key, len * 8);
      assert.equal(hex(new Uint8Array(bits)), want);
    }
  }
  assert.equal(hex(RD.pbkdf2Sha256('ABCDEFGHJKMN', RD.KDF_SALT, 20000, 32)),
    nodeCrypto.pbkdf2Sync('ABCDEFGHJKMN', 'remotedroid.v1', 20000, 32, 'sha256').toString('hex'));
  for (const bad of [0, -1, 1.5, NaN, Infinity, '10', undefined]) {
    assert.throws(() => RD.pbkdf2Sha256('p', 's', bad, 32), /iterations/);
  }
  for (const bad of [0, -1, 2.5, NaN, undefined]) {
    assert.throws(() => RD.pbkdf2Sha256('p', 's', 1, bad), /dkLen/);
  }
});

test('PBKDF2 pure JS is fast enough (20000 iterations)', () => {
  const t0 = process.hrtime.bigint();
  RD.pbkdf2Sha256('K7M2P9QX4HZT', RD.KDF_SALT, RD.KDF_ITERATIONS, 32);
  const ms = Number(process.hrtime.bigint() - t0) / 1e6;
  assert.ok(ms < 1000, 'took ' + ms + ' ms');
});

// =============================================================================================
// UTF-8 / hex / misc helpers
// =============================================================================================
function randomJsString(len) {
  let s = '';
  for (let i = 0; i < len; i++) {
    const r = Math.random();
    if (r < 0.4) s += String.fromCharCode(Math.floor(Math.random() * 128));
    else if (r < 0.6) s += String.fromCharCode(0x80 + Math.floor(Math.random() * 0x780));
    else if (r < 0.75) s += String.fromCharCode(0x800 + Math.floor(Math.random() * 0xd000));
    else if (r < 0.9) s += String.fromCodePoint(0x10000 + Math.floor(Math.random() * 0x100000));
    else s += String.fromCharCode(0xd800 + Math.floor(Math.random() * 0x800)); // lone surrogate
  }
  return s;
}

test('utf8: pure-JS encoder == TextEncoder (incl. lone surrogates, astral chars); utf8Length', () => {
  const te = new TextEncoder();
  const fixed = ['', 'abc', 'é', '€', '\u{1F600}', '\ud800', '\udc00', 'a\ud800b', '\udc00\ud800', '￿', '\u0000'];
  for (const s of fixed) {
    assert.deepEqual(Array.from(RD._internal.utf8Js(s)), Array.from(te.encode(s)), JSON.stringify(s));
    assert.deepEqual(Array.from(RD.utf8(s)), Array.from(te.encode(s)));
    assert.equal(RD._internal.utf8Length(s), te.encode(s).length);
  }
  for (let i = 0; i < 300; i++) {
    const s = randomJsString(Math.floor(Math.random() * 40));
    const want = Array.from(te.encode(s));
    assert.deepEqual(Array.from(RD._internal.utf8Js(s)), want);
    assert.equal(RD._internal.utf8Length(s), want.length);
  }
});

test('toHex / fromHex', () => {
  for (let n = 0; n < 50; n++) {
    const b = nodeCrypto.randomBytes(n);
    assert.equal(RD.toHex(b), b.toString('hex'));
    assert.deepEqual(Array.from(RD.fromHex(b.toString('hex'))), Array.from(b));
  }
  assert.deepEqual(Array.from(RD.fromHex('00FFaB')), [0, 255, 171]);
  assert.equal(RD.toHex(new Uint8Array([0, 1, 15, 16, 255])), '00010f10ff');
  for (const bad of ['abc', 'zz', '0x00', ' 00', null, 12]) assert.throws(() => RD.fromHex(bad), /hex/);
});

test('clamp / isNum', () => {
  assert.equal(RD.clamp(5, 0, 10), 5);
  assert.equal(RD.clamp(-5, 0, 10), 0);
  assert.equal(RD.clamp(50, 0, 10), 10);
  assert.equal(RD.clamp(NaN, 1, 8), 1);
  assert.equal(RD.clamp(Infinity, -1, 1), 1);
  assert.equal(RD.clamp(-Infinity, -1, 1), -1);
  for (const v of [0, -1.5, 1e300, -0]) assert.equal(RD.isNum(v), true);
  for (const v of [NaN, Infinity, -Infinity, '1', null, undefined, true, [], {}]) assert.equal(RD.isNum(v), false);
});

test('randomHex / safeEqual', () => {
  const a = RD.randomHex(16);
  assert.match(a, /^[0-9a-f]{32}$/);
  assert.match(RD.randomHex(), /^[0-9a-f]{32}$/);
  assert.match(RD.randomHex(1), /^[0-9a-f]{2}$/);
  assert.equal(RD.randomHex(100000).length, 200000);
  const seen = new Set();
  for (let i = 0; i < 1000; i++) seen.add(RD.randomHex(16));
  assert.equal(seen.size, 1000);
  assert.throws(() => RD.randomHex(-1));
  assert.throws(() => RD.randomHex(1.5));

  assert.equal(RD.safeEqual('', ''), true);
  assert.equal(RD.safeEqual(a, a.slice()), true);
  assert.equal(RD.safeEqual(a, a.slice(0, 31) + (a[31] === '0' ? '1' : '0')), false);
  assert.equal(RD.safeEqual(a, a + '0'), false);
  assert.equal(RD.safeEqual('abc', 'abd'), false);
  for (const [x, y] of [[undefined, undefined], [null, null], [1, 1], ['1', 1], [a, undefined], [[], []]]) {
    assert.equal(RD.safeEqual(x, y), false);
  }
});

test('jsonSize equals the UTF-8 byte length of JSON.stringify', () => {
  const samples = [{}, { t: 'ping', id: 1, ts: 1.5 }, { t: 'txt', s: 'é€\u{1F600}' }, [1, 'x'], 'str', 42, null,
    { t: 'x', s: '\ud800 lone' }, { nested: { a: [1, 2, { b: '中文' }] } }];
  for (const s of samples) assert.equal(RD.jsonSize(s), Buffer.byteLength(JSON.stringify(s), 'utf8'), JSON.stringify(s));
  for (let i = 0; i < 100; i++) {
    const o = { t: 'txt', s: randomJsString(50) };
    assert.equal(RD.jsonSize(o), Buffer.byteLength(JSON.stringify(o), 'utf8'));
  }
  const cyclic = {}; cyclic.self = cyclic;
  assert.equal(RD.jsonSize(cyclic), Infinity);
  assert.equal(RD.jsonSize({ big: 10n }), Infinity);
  assert.equal(RD.jsonSize(undefined), 0);
});

test('cleanText sanitizes display strings', () => {
  assert.equal(RD.cleanText('  Alice  ', 32), 'Alice');
  assert.equal(RD.cleanText('a\u0000b\u0007c\u001bd\u007fe\u0085f', 32), 'abcde f'); // U+0085 (NEL) is whitespace
  assert.equal(RD.cleanText('a\u0000b\u0007c\u001bd\u007fe\u009bx', 32), 'abcdex');
  assert.equal(RD.cleanText('x\t\n\r y 　z', 32), 'x y z');
  assert.equal(RD.cleanText('‮evil‬​‎⁦﻿name', 32), 'evilname');
  assert.equal(RD.cleanText('\u{1F468}‍\u{1F469}‍\u{1F467}', 32), '\u{1F468}‍\u{1F469}‍\u{1F467}'); // ZWJ kept
  assert.equal(RD.cleanText('lone\ud800 \udc00x', 32), 'lone x');
  assert.equal(RD.cleanText('a'.repeat(40), 32), 'a'.repeat(32));
  assert.equal(RD.cleanText('a'.repeat(31) + '\u{1F600}', 32), 'a'.repeat(31)); // never splits a surrogate pair
  assert.equal(RD.cleanText('a'.repeat(30) + '\u{1F600}', 32), 'a'.repeat(30) + '\u{1F600}');
  assert.equal(RD.cleanText('abc' + ' '.repeat(40) + 'def', 5), 'abc d');
  assert.equal(RD.cleanText('abc' + ' '.repeat(40) + 'def', 4), 'abc'); // no dangling space
  assert.equal(RD.cleanText(42, 32), '');
  assert.equal(RD.cleanText(null, 32), '');
  assert.equal(RD.cleanText('\u0001\u0002', 32), '');
});

// =============================================================================================
// Codes
// =============================================================================================
test('normalizeCode / validateCode: cross-language cases from tests/vectors.json', () => {
  assert.ok(VECTORS.normalizeCases.length >= 10);
  for (const c of VECTORS.normalizeCases) {
    assert.equal(RD.normalizeCode(c.input), c.norm, JSON.stringify(c.input));
    assert.equal(RD.validateCode(c.norm).ok, c.valid, JSON.stringify(c.input));
  }
});

test('normalizeCode edge cases', () => {
  const N = RD.normalizeCode;
  assert.equal(N('abcd-efgh-jkmn'), 'ABCDEFGHJKMN');
  assert.equal(N(' a b\tc\rd\ne-f_g.h '), 'ABCDEFGH');
  assert.equal(N('ＡＢＣｄｅｆ'), 'ABCDEF'); // fullwidth letters
  assert.equal(N('１２３４５６７８９０'), '1234567890'); // fullwidth digits
  assert.equal(N('abc－def＿ghi．jk'), 'ABCDEFGHIJK'); // fullwidth - _ . become ASCII via NFKC
  assert.equal(N('abc　def ghi'), 'ABCDEFGHI'); // ideographic space, NBSP -> U+0020
  assert.equal(N('²①Ⅷx'), '21VIIIX'); // superscript, circled digit, roman numeral
  assert.equal(N('ﬁxyz'), 'FIXYZ'); // ligature fi
  assert.equal(N('straße'), 'STRAßE'); // only a-z are uppercased
  assert.equal(N('ıİabc'), 'ıİABC'); // Turkish i untouched
  assert.equal(N('abc‐def'), 'ABC‐DEF'); // U+2010 hyphen is not ASCII '-'
  assert.equal(N('a/b,c'), 'A/B,C');
  assert.equal(N(123456789012), '123456789012');
  assert.equal(N(null), '');
  assert.equal(N(undefined), '');
  assert.equal(N({}), '');
  assert.equal(N('é'), 'é'); // NFKC composes
});

test('validateCode rules', () => {
  const ok = (s) => RD.validateCode(s).ok;
  for (const s of ['ABCDEF', 'ABC123', 'A23456', '1234567890', '12345678901234567890', 'A'.repeat(64), 'Z9Y8X7W6V5U4']) assert.equal(ok(s), true, s);
  for (const s of ['', 'ABCDE', '12345', '123456789', 'A'.repeat(65), 'abcdef', 'ABC-DEF', 'ABC DEF', 'ABCÄEF', 'ABCDEF\n', 'ＡBCDEF']) {
    const r = RD.validateCode(s);
    assert.equal(r.ok, false, JSON.stringify(s));
    assert.equal(typeof r.error, 'string');
    assert.ok(r.error.length > 5);
  }
  for (const v of [null, undefined, 123456, {}]) assert.equal(RD.validateCode(v).ok, false);
  assert.match(RD.validateCode('123456789').error, /digit/i);
  assert.match(RD.validateCode('ABC').error, /short/i);
  assert.match(RD.validateCode('A'.repeat(65)).error, /long/i);
  assert.deepEqual(RD.validateCode('ABCDEF'), { ok: true });
});

test('formatCode / codeStrength', () => {
  assert.equal(RD.formatCode('ABCDEFGHJKMN'), 'ABCD-EFGH-JKMN');
  assert.equal(RD.formatCode('ABCDEFG'), 'ABCD-EFG');
  assert.equal(RD.formatCode('ABCD'), 'ABCD');
  assert.equal(RD.formatCode('abcd-efgh-jk'), 'ABCD-EFGH-JK');
  assert.equal(RD.formatCode(RD.formatCode('ABCDEFGHJKMN')), 'ABCD-EFGH-JKMN');
  assert.equal(RD.formatCode(''), '');
  assert.equal(RD.codeStrength('ABCDEF'), 'weak');
  assert.equal(RD.codeStrength('ABCDEFGHJ'), 'weak');
  assert.equal(RD.codeStrength('ABCDEFGHJK'), 'ok');
  assert.equal(RD.codeStrength('1234567890'), 'ok');
  assert.equal(RD.codeStrength(''), 'weak');
});

test('generateCode: 12 chars from the alphabet, valid, unique, unbiased', () => {
  const counts = new Map();
  const seen = new Set();
  const N = 10000;
  for (let i = 0; i < N; i++) {
    const c = RD.generateCode();
    assert.equal(c.length, 12);
    assert.ok(/^[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{12}$/.test(c), c);
    if (i < 500) assert.equal(RD.validateCode(RD.normalizeCode(c)).ok, true);
    seen.add(c);
    for (const ch of c) counts.set(ch, (counts.get(ch) || 0) + 1);
  }
  assert.equal(seen.size, N);
  assert.equal(counts.size, 31);
  const expected = (N * 12) / 31; // ~3871, sd ~61
  for (const [ch, n] of counts) assert.ok(Math.abs(n - expected) < expected * 0.12, ch + ': ' + n);
});

// =============================================================================================
// deriveKeys / proofs
// =============================================================================================
test('vectors.json has 5 complete cases', () => {
  assert.equal(VECTORS.cases.length, 5);
  for (const c of VECTORS.cases) {
    for (const k of ['code', 'norm', 'peerId', 'authKeyHex', 'vn', 'hn', 'viewerId', 'hostId', 'viewerFp', 'hostFp', 'hostProof', 'viewerProof']) {
      assert.equal(typeof c[k], 'string', k);
    }
    assert.match(c.viewerFp, /^sha-256 [0-9A-F]{2}(?::[0-9A-F]{2}){31}$/);
    assert.match(c.hostFp, /^sha-256 [0-9A-F]{2}(?::[0-9A-F]{2}){31}$/);
    assert.notEqual(c.viewerFp, c.hostFp);
    assert.match(c.vn, /^[0-9a-f]{32}$/);
    assert.match(c.hn, /^[0-9a-f]{32}$/);
    assert.match(c.peerId, /^rdroid-[0-9a-f]{32}$/);
    assert.match(c.authKeyHex, /^[0-9a-f]{64}$/);
    assert.match(c.hostProof, /^[0-9a-f]{64}$/);
    assert.match(c.viewerProof, /^[0-9a-f]{64}$/);
  }
});

test('deriveKeys: vectors, pure JS and WebCrypto identical, independent node:crypto derivation', async () => {
  for (const c of VECTORS.cases) {
    const web = await RD.deriveKeys(c.code);
    const pure = await RD.deriveKeys(c.code, PURE);
    for (const k of [web, pure]) {
      assert.equal(k.norm, c.norm);
      assert.equal(k.peerId, c.peerId);
      assert.ok(k.authKey instanceof Uint8Array);
      assert.equal(k.authKey.length, 32);
      assert.equal(RD.toHex(k.authKey), c.authKeyHex);
    }
    const master = nodeCrypto.pbkdf2Sync(Buffer.from(c.norm, 'utf8'), Buffer.from('remotedroid.v1'), 20000, 32, 'sha256');
    assert.equal('rdroid-' + nodeCrypto.createHmac('sha256', master).update('peer-id').digest('hex').slice(0, 32), c.peerId);
    assert.equal(nodeCrypto.createHmac('sha256', master).update('auth-key').digest('hex'), c.authKeyHex);
  }
});

test('deriveKeys: random codes, pure JS == WebCrypto; formatting-insensitive', async () => {
  for (let i = 0; i < 6; i++) {
    const code = RD.generateCode();
    const a = await RD.deriveKeys(code);
    const b = await RD.deriveKeys(code, PURE);
    const c = await RD.deriveKeys(RD.formatCode(code).toLowerCase().replace(/-/g, ' - '));
    assert.equal(a.peerId, b.peerId);
    assert.equal(hex(a.authKey), hex(b.authKey));
    assert.equal(c.peerId, a.peerId);
    assert.equal(a.norm, code);
    assert.ok(a.peerId.length === 39 && a.peerId.startsWith('rdroid-'));
  }
});

test('deriveKeys rejects invalid codes with Error(message)', async () => {
  for (const bad of ['', '12345', '123456789', 'abc', 'A'.repeat(65), 'ÄBCDEFG', null, undefined, {}]) {
    await assert.rejects(RD.deriveKeys(bad), (e) => e instanceof Error && typeof e.message === 'string' && e.message.length > 5);
    await assert.rejects(RD.deriveKeys(bad, PURE), Error);
  }
  await assert.rejects(RD.deriveKeys('123456789'), { message: RD.validateCode('123456789').error });
});

// hostProof / viewerProof (protocol v2) are tested with the DTLS binding below.

// =============================================================================================
// PeerJS helpers
// =============================================================================================
test('parsePeerServer', () => {
  for (const v of ['', '   ', 'cloud', ' Cloud ', 'CLOUD', null, undefined]) assert.equal(RD.parsePeerServer(v), null);
  assert.deepEqual(RD.parsePeerServer('http://127.0.0.1:9000/rd'), { host: '127.0.0.1', port: 9000, path: '/rd', secure: false, key: 'peerjs' });
  assert.deepEqual(RD.parsePeerServer('https://peer.example.com'), { host: 'peer.example.com', port: 443, path: '/', secure: true, key: 'peerjs' });
  assert.deepEqual(RD.parsePeerServer(' https://Peer.Example.com:8443/a/b/ ', 'myKey'), { host: 'peer.example.com', port: 8443, path: '/a/b/', secure: true, key: 'myKey' });
  assert.deepEqual(RD.parsePeerServer('http://192.168.1.10/'), { host: '192.168.1.10', port: 80, path: '/', secure: false, key: 'peerjs' });
  assert.deepEqual(RD.parsePeerServer('wss://p.example.com/rd', ''), { host: 'p.example.com', port: 443, path: '/rd', secure: true, key: 'peerjs' });
  assert.deepEqual(RD.parsePeerServer('ws://p.example.com:9000/rd', null), { host: 'p.example.com', port: 9000, path: '/rd', secure: false, key: 'peerjs' });
  assert.equal(RD.parsePeerServer('http://[::1]:9000/rd').host, '[::1]');
  assert.equal(RD.parsePeerServer('https://p.example.com:443/').port, 443);
  for (const bad of ['not a url', 'ftp://x.example.com/', 'localhost:9000', '//x.example.com', 'http://user:pw@x.example.com/', 'file:///tmp/x', 'javascript:alert(1)']) {
    assert.throws(() => RD.parsePeerServer(bad), Error, bad);
  }
  for (const badKey of ['bad key', 'a&b', 'a/b', 'x'.repeat(129)]) assert.throws(() => RD.parsePeerServer('https://p.example.com', badKey), /key/);
});

test('peerOptions', () => {
  const plain = RD.peerOptions({});
  assert.deepEqual(plain, { debug: 0 });
  assert.ok(!('host' in plain) && !('config' in plain) && !('port' in plain) && !('path' in plain) && !('key' in plain));
  assert.deepEqual(RD.peerOptions(), { debug: 0 });
  assert.deepEqual(RD.peerOptions({ peerServer: null, iceServers: null, debug: 2 }), { debug: 2 });
  assert.deepEqual(RD.peerOptions({ debug: 9 }), { debug: 0 });
  const ps = RD.parsePeerServer('http://127.0.0.1:9000/rd');
  assert.deepEqual(RD.peerOptions({ peerServer: ps }), { debug: 0, host: '127.0.0.1', port: 9000, path: '/rd', secure: false, key: 'peerjs' });
  const ice = [{ urls: 'stun:stun.example.org:3478' }];
  assert.deepEqual(RD.peerOptions({ iceServers: ice }), { debug: 0, config: { iceServers: ice } });
  assert.deepEqual(RD.peerOptions({ iceServers: [] }), { debug: 0, config: { iceServers: [] } });
  // the object shape Python sends in config.peerServer
  assert.deepEqual(RD.peerOptions({ peerServer: { host: 'h.example.com', port: 443, path: '/', secure: true, key: 'k' }, iceServers: ice, debug: 1 }),
    { debug: 1, host: 'h.example.com', port: 443, path: '/', secure: true, key: 'k', config: { iceServers: ice } });
});

test('parseIceServers', () => {
  for (const v of ['', '  \n', null, undefined, 'null']) assert.equal(RD.parseIceServers(v), null);
  assert.deepEqual(RD.parseIceServers('[{"urls":"stun:stun.l.google.com:19302"}]'), [{ urls: 'stun:stun.l.google.com:19302' }]);
  assert.deepEqual(RD.parseIceServers('[]'), []);
  assert.deepEqual(RD.parseIceServers('{"urls":["stun:a.example.com","stun:b.example.com:3478"]}'), [{ urls: ['stun:a.example.com', 'stun:b.example.com:3478'] }]);
  assert.deepEqual(RD.parseIceServers('{"iceServers":[{"urls":"stun:a.example.com"}]}'), [{ urls: 'stun:a.example.com' }]);
  const turn = '[{"urls":["turn:t.example.com:3478?transport=udp","turns:t.example.com:5349?transport=tcp"],"username":"u","credential":"p","credentialType":"password","extra":1}]';
  assert.deepEqual(RD.parseIceServers(turn), [{ urls: ['turn:t.example.com:3478?transport=udp', 'turns:t.example.com:5349?transport=tcp'], username: 'u', credential: 'p' }]);
  assert.deepEqual(RD.parseIceServers([{ url: 'STUN:x.example.com' }]), [{ urls: 'STUN:x.example.com' }]); // already-parsed input, legacy `url`
  assert.deepEqual(RD.parseIceServers('[{"urls":" stun:x.example.com "}]'), [{ urls: 'stun:x.example.com' }]);
  assert.deepEqual(RD.parseIceServers('[{"urls":"turn:t.example.com","username":"","credential":""}]'), [{ urls: 'turn:t.example.com', username: '', credential: '' }]);
  const bad = [
    ['[{"urls":"stun:x"', /invalid JSON/],
    ['42', /array/],
    ['"stun:x.example.com"', /array/],
    ['[42]', /#1/],
    ['[{"urls":[]}]', /urls/],
    ['[{"urls":5}]', /urls/],
    ['[{}]', /urls/],
    ['[{"urls":"http://x.example.com"}]', /stun:, turn: or turns:/],
    ['[{"urls":"stun:"}]', /unsupported URL/],
    ['[{"urls":"stun:a b"}]', /unsupported URL/],
    ['[{"urls":[1]}]', /string/],
    ['[{"urls":"turn:t.example.com"}]', /username/],
    ['[{"urls":"turn:t.example.com","username":"u"}]', /credential/],
    ['[{"urls":"stun:a.example.com"},{"urls":"turns:t.example.com","credential":"p"}]', /#2/],
    ['[{"urls":"stun:a.example.com","username":5}]', /username/],
    ['[{"urls":"turn:t.example.com","username":"u","credential":{}}]', /credential/],
    [JSON.stringify(Array.from({ length: 21 }, () => ({ urls: 'stun:a.example.com' }))), /too many/],
  ];
  for (const [text, re] of bad) assert.throws(() => RD.parseIceServers(text), re, text);
});

// --- loadPeerJS with a fake DOM -----------------------------------------------------------------
function makeFakeDom(staticSrcs) {
  const injected = [];
  const live = [];
  const mk = (tag) => {
    const el = {
      tagName: String(tag).toUpperCase(), attrs: {}, parentNode: null, onload: null, onerror: null, async: false,
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    };
    Object.defineProperty(el, 'src', { get() { return this.attrs.src || ''; } });
    return el;
  };
  const statics = (staticSrcs || []).map((s) => { const el = mk('script'); el.setAttribute('src', s); return el; });
  const head = {
    onAppend: null,
    appendChild(el) {
      el.parentNode = head; injected.push(el); live.push(el);
      const cb = head.onAppend;
      if (cb) setTimeout(() => cb(el), 1);
      return el;
    },
    removeChild(el) { el.parentNode = null; const i = live.indexOf(el); if (i >= 0) live.splice(i, 1); return el; },
  };
  const doc = { head, createElement: mk, getElementsByTagName: (t) => (t === 'script' ? statics.concat(live) : []) };
  return { doc, head, injected, live };
}

test('loadPeerJS: existing global, fallback injection with SRI, failure, retry, timeout', async () => {
  const saved = { document: globalThis.document, Peer: globalThis.Peer, peerjs: globalThis.peerjs, setTimeout: globalThis.setTimeout };
  function FakePeer() {}
  try {
    delete globalThis.document; delete globalThis.Peer; delete globalThis.peerjs;
    RD._internal.resetPeerLoader();
    await assert.rejects(RD.loadPeerJS(), /browser/);

    globalThis.Peer = FakePeer;
    assert.equal(await RD.loadPeerJS(), FakePeer);
    delete globalThis.Peer;
    globalThis.peerjs = { Peer: FakePeer };
    assert.equal(await RD.loadPeerJS(), FakePeer);
    delete globalThis.peerjs;

    // The page's static jsdelivr <script> failed -> only the unpkg fallback is injected, with SRI + CORS.
    RD._internal.resetPeerLoader();
    let dom = makeFakeDom([RD.PEERJS_URLS[0]]);
    globalThis.document = dom.doc;
    dom.head.onAppend = (el) => { globalThis.Peer = FakePeer; el.onload && el.onload(); };
    const delays = [];
    globalThis.setTimeout = (fn, ms) => { delays.push(ms); return saved.setTimeout(fn, ms); };
    const p1 = RD.loadPeerJS();
    const p2 = RD.loadPeerJS();
    assert.equal(p1, p2, 'concurrent calls share one load');
    assert.equal(await p1, FakePeer);
    globalThis.setTimeout = saved.setTimeout;
    assert.ok(delays.includes(15000), 'default timeout is 15 s');
    assert.equal(dom.injected.length, 1);
    const el = dom.injected[0];
    assert.equal(el.tagName, 'SCRIPT');
    assert.equal(el.getAttribute('src'), RD.PEERJS_URLS[1]);
    assert.equal(el.getAttribute('integrity'), RD.PEERJS_SRI);
    assert.equal(el.getAttribute('crossorigin'), 'anonymous');
    assert.equal(el.onload, null);
    delete globalThis.Peer;

    // Every source fails -> rejects with a helpful Error; failed elements are removed.
    RD._internal.resetPeerLoader();
    dom = makeFakeDom([RD.PEERJS_URLS[0]]);
    globalThis.document = dom.doc;
    dom.head.onAppend = (e) => e.onerror && e.onerror();
    await assert.rejects(RD.loadPeerJS(), (e) => e instanceof Error && /PeerJS/.test(e.message) && e.message.includes(RD.PEERJS_URLS[1]));
    assert.deepEqual(dom.injected.map((e) => e.getAttribute('src')), [RD.PEERJS_URLS[1]]);
    assert.equal(dom.live.length, 0);
    // A later retry (network back) tries every URL again, starting with the primary CDN.
    dom.head.onAppend = (e) => { globalThis.Peer = FakePeer; e.onload(); };
    assert.equal(await RD.loadPeerJS(), FakePeer);
    assert.equal(dom.injected[1].getAttribute('src'), RD.PEERJS_URLS[0]);
    delete globalThis.Peer;

    // Script loads but does not define Peer -> next URL; then success.
    RD._internal.resetPeerLoader();
    dom = makeFakeDom([]);
    globalThis.document = dom.doc;
    let n = 0;
    dom.head.onAppend = (e) => { if (++n === 2) globalThis.Peer = FakePeer; e.onload(); };
    assert.equal(await RD.loadPeerJS(), FakePeer);
    assert.deepEqual(dom.injected.map((e) => e.getAttribute('src')), RD.PEERJS_URLS);
    delete globalThis.Peer;

    // Nothing ever fires -> per-script timeout, then rejection.
    RD._internal.resetPeerLoader();
    dom = makeFakeDom([]);
    globalThis.document = dom.doc;
    await assert.rejects(RD.loadPeerJS({ timeoutMs: 20 }), /timed out/);
    assert.equal(dom.injected.length, 2);
  } finally {
    globalThis.setTimeout = saved.setTimeout;
    for (const k of ['document', 'Peer', 'peerjs']) {
      if (saved[k] === undefined) delete globalThis[k]; else globalThis[k] = saved[k];
    }
    RD._internal.resetPeerLoader();
  }
});

// =============================================================================================
// SDP munging
// =============================================================================================
// ---- Real SDP captured from headless Google Chrome 158 and Firefox 161 on macOS (Dec 2026). ----
const CHROME_VIDEO_OFFER = crlf(`v=0
o=- 5915358396722853254 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=extmap-allow-mixed
a=msid-semantic: WMS 23c6671a-17ed-48e4-9a90-d1824a6ef589
m=video 9 UDP/TLS/RTP/SAVPF 96 97 102 103 104 107 108 109 114 115 116 117 39 40 45 46 98 99 100 101 118 119 49 50 122 123 124
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:4c9t
a=ice-pwd:nMRAipFV+AsI5/ok2v7JFmGX
a=ice-options:trickle
a=fingerprint:sha-256 A1:59:A7:96:98:AC:F7:EF:2B:AE:4C:2D:8B:DE:5A:93:F8:32:9F:C7:E8:E7:0C:F2:1D:49:B4:C5:45:EC:70:95
a=setup:actpass
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 urn:3gpp:video-orientation
a=extmap:4 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:9 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=sendrecv
a=msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:96 VP8/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:102 H264/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f
a=rtpmap:103 rtx/90000
a=fmtp:103 apt=102
a=rtpmap:104 H264/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42001f
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=104
a=rtpmap:108 H264/90000
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=fmtp:108 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:114 H264/90000
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=fmtp:114 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42e01f
a=rtpmap:115 rtx/90000
a=fmtp:115 apt=114
a=rtpmap:116 H264/90000
a=rtcp-fb:116 goog-remb
a=rtcp-fb:116 transport-cc
a=rtcp-fb:116 ccm fir
a=rtcp-fb:116 nack
a=rtcp-fb:116 nack pli
a=fmtp:116 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f
a=rtpmap:117 rtx/90000
a=fmtp:117 apt=116
a=rtpmap:39 H264/90000
a=rtcp-fb:39 goog-remb
a=rtcp-fb:39 transport-cc
a=rtcp-fb:39 ccm fir
a=rtcp-fb:39 nack
a=rtcp-fb:39 nack pli
a=fmtp:39 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=4d001f
a=rtpmap:40 rtx/90000
a=fmtp:40 apt=39
a=rtpmap:45 AV1/90000
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=fmtp:45 level-idx=5;profile=0;tier=0
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:98 VP9/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 VP9/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 profile-id=2
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:118 H264/90000
a=rtcp-fb:118 goog-remb
a=rtcp-fb:118 transport-cc
a=rtcp-fb:118 ccm fir
a=rtcp-fb:118 nack
a=rtcp-fb:118 nack pli
a=fmtp:118 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f
a=rtpmap:119 rtx/90000
a=fmtp:119 apt=118
a=rtpmap:49 H265/90000
a=rtcp-fb:49 goog-remb
a=rtcp-fb:49 transport-cc
a=rtcp-fb:49 ccm fir
a=rtcp-fb:49 nack
a=rtcp-fb:49 nack pli
a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:50 rtx/90000
a=fmtp:50 apt=49
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=fmtp:123 apt=122
a=rtpmap:124 ulpfec/90000
a=ssrc-group:FID 1910591504 221276035
a=ssrc:1910591504 cname:c5sXAwiKxGiowmKL
a=ssrc:1910591504 msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
a=ssrc:221276035 cname:c5sXAwiKxGiowmKL
a=ssrc:221276035 msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
`);
const CHROME_VIDEO_ANSWER = crlf(`v=0
o=- 374015850606011164 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=extmap-allow-mixed
a=msid-semantic: WMS
m=video 9 UDP/TLS/RTP/SAVPF 96 97 102 103 104 107 108 109 114 115 116 117 39 40 45 46 98 99 100 101 118 119 49 50 122 123 124
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:i43H
a=ice-pwd:b5bCAoel7TYPgx8+pjTR7Cfu
a=ice-options:trickle
a=fingerprint:sha-256 A0:AD:C7:F4:6E:C3:B0:AF:39:97:13:DA:22:C0:42:47:DE:28:E2:90:70:90:84:37:DD:F2:5A:2E:62:27:BF:C3
a=setup:active
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 urn:3gpp:video-orientation
a=extmap:4 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:9 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=recvonly
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:96 VP8/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:102 H264/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f
a=rtpmap:103 rtx/90000
a=fmtp:103 apt=102
a=rtpmap:104 H264/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42001f
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=104
a=rtpmap:108 H264/90000
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=fmtp:108 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:114 H264/90000
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=fmtp:114 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42e01f
a=rtpmap:115 rtx/90000
a=fmtp:115 apt=114
a=rtpmap:116 H264/90000
a=rtcp-fb:116 goog-remb
a=rtcp-fb:116 transport-cc
a=rtcp-fb:116 ccm fir
a=rtcp-fb:116 nack
a=rtcp-fb:116 nack pli
a=fmtp:116 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f
a=rtpmap:117 rtx/90000
a=fmtp:117 apt=116
a=rtpmap:39 H264/90000
a=rtcp-fb:39 goog-remb
a=rtcp-fb:39 transport-cc
a=rtcp-fb:39 ccm fir
a=rtcp-fb:39 nack
a=rtcp-fb:39 nack pli
a=fmtp:39 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=4d001f
a=rtpmap:40 rtx/90000
a=fmtp:40 apt=39
a=rtpmap:45 AV1/90000
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=fmtp:45 level-idx=5;profile=0;tier=0
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:98 VP9/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 VP9/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 profile-id=2
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:118 H264/90000
a=rtcp-fb:118 goog-remb
a=rtcp-fb:118 transport-cc
a=rtcp-fb:118 ccm fir
a=rtcp-fb:118 nack
a=rtcp-fb:118 nack pli
a=fmtp:118 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f
a=rtpmap:119 rtx/90000
a=fmtp:119 apt=118
a=rtpmap:49 H265/90000
a=rtcp-fb:49 goog-remb
a=rtcp-fb:49 transport-cc
a=rtcp-fb:49 ccm fir
a=rtcp-fb:49 nack
a=rtcp-fb:49 nack pli
a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:50 rtx/90000
a=fmtp:50 apt=49
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=fmtp:123 apt=122
a=rtpmap:124 ulpfec/90000
`);
const CHROME_AUDIO_OFFER = crlf(`v=0
o=- 4992910223605912066 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=extmap-allow-mixed
a=msid-semantic: WMS c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab
m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 0 8 13 110 126
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:a6q3
a=ice-pwd:HeMsBIpvG9NFk3mQPtcpbnxD
a=ice-options:trickle
a=fingerprint:sha-256 A8:F2:F6:E7:A3:29:C2:0F:43:CF:DD:00:2B:59:93:D1:60:D3:93:44:97:49:7C:88:3B:C2:EB:36:B1:B7:56:6A
a=setup:actpass
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=sendrecv
a=msid:c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab cf013d45-1cf4-4b35-81b7-4c132e345972
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=rtpmap:63 red/48000/2
a=fmtp:63 111/111
a=rtpmap:9 G722/8000
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:13 CN/8000
a=rtpmap:110 telephone-event/48000
a=rtpmap:126 telephone-event/8000
a=ssrc:534819217 cname:QC0CDvEN2ymAuKrO
a=ssrc:534819217 msid:c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab cf013d45-1cf4-4b35-81b7-4c132e345972
`);
const CHROME_AUDIO_ANSWER = crlf(`v=0
o=- 4302160977215279379 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=extmap-allow-mixed
a=msid-semantic: WMS
m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 0 8 13 110 126
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:slxd
a=ice-pwd:jOZGBw7OJW/nz707lxsjCPlo
a=ice-options:trickle
a=fingerprint:sha-256 56:AA:DB:7D:5E:7E:74:94:EB:0C:09:77:79:D3:85:2C:79:76:DD:09:3F:B5:E8:6A:58:2E:DE:97:04:9D:39:E2
a=setup:active
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=recvonly
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=rtpmap:63 red/48000/2
a=fmtp:63 111/111
a=rtpmap:9 G722/8000
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:13 CN/8000
a=rtpmap:110 telephone-event/48000
a=rtpmap:126 telephone-event/8000
`);
const CHROME_MULTI_OFFER = crlf(`v=0
o=- 6804721684850113422 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0 1 2 3
a=extmap-allow-mixed
a=msid-semantic: WMS 23c6671a-17ed-48e4-9a90-d1824a6ef589 c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab
m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 0 8 13 110 126
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:/+j3
a=ice-pwd:HM/fjMcgZSs7zQJqfjW11eXC
a=ice-options:trickle
a=fingerprint:sha-256 F5:A0:D8:28:4F:86:A9:73:36:B8:15:30:A1:16:DE:9C:66:20:A5:64:F0:97:7B:EF:04:0C:4B:DE:0F:A7:83:62
a=setup:actpass
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=sendrecv
a=msid:c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab cf013d45-1cf4-4b35-81b7-4c132e345972
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=rtpmap:63 red/48000/2
a=fmtp:63 111/111
a=rtpmap:9 G722/8000
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:13 CN/8000
a=rtpmap:110 telephone-event/48000
a=rtpmap:126 telephone-event/8000
a=ssrc:1248945388 cname:FbA4bj6LosXGSTzg
a=ssrc:1248945388 msid:c3f5c2ed-4fc2-4dd1-b37e-05438854f4ab cf013d45-1cf4-4b35-81b7-4c132e345972
m=video 9 UDP/TLS/RTP/SAVPF 96 97 102 103 104 107 108 109 114 115 116 117 39 40 45 46 98 99 100 101 118 119 49 50 122 123 124
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:/+j3
a=ice-pwd:HM/fjMcgZSs7zQJqfjW11eXC
a=ice-options:trickle
a=fingerprint:sha-256 F5:A0:D8:28:4F:86:A9:73:36:B8:15:30:A1:16:DE:9C:66:20:A5:64:F0:97:7B:EF:04:0C:4B:DE:0F:A7:83:62
a=setup:actpass
a=mid:1
a=extmap:14 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:13 urn:3gpp:video-orientation
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=sendrecv
a=msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:96 VP8/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:102 H264/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f
a=rtpmap:103 rtx/90000
a=fmtp:103 apt=102
a=rtpmap:104 H264/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42001f
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=104
a=rtpmap:108 H264/90000
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=fmtp:108 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:114 H264/90000
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=fmtp:114 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42e01f
a=rtpmap:115 rtx/90000
a=fmtp:115 apt=114
a=rtpmap:116 H264/90000
a=rtcp-fb:116 goog-remb
a=rtcp-fb:116 transport-cc
a=rtcp-fb:116 ccm fir
a=rtcp-fb:116 nack
a=rtcp-fb:116 nack pli
a=fmtp:116 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f
a=rtpmap:117 rtx/90000
a=fmtp:117 apt=116
a=rtpmap:39 H264/90000
a=rtcp-fb:39 goog-remb
a=rtcp-fb:39 transport-cc
a=rtcp-fb:39 ccm fir
a=rtcp-fb:39 nack
a=rtcp-fb:39 nack pli
a=fmtp:39 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=4d001f
a=rtpmap:40 rtx/90000
a=fmtp:40 apt=39
a=rtpmap:45 AV1/90000
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=fmtp:45 level-idx=5;profile=0;tier=0
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:98 VP9/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 VP9/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 profile-id=2
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:118 H264/90000
a=rtcp-fb:118 goog-remb
a=rtcp-fb:118 transport-cc
a=rtcp-fb:118 ccm fir
a=rtcp-fb:118 nack
a=rtcp-fb:118 nack pli
a=fmtp:118 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f
a=rtpmap:119 rtx/90000
a=fmtp:119 apt=118
a=rtpmap:49 H265/90000
a=rtcp-fb:49 goog-remb
a=rtcp-fb:49 transport-cc
a=rtcp-fb:49 ccm fir
a=rtcp-fb:49 nack
a=rtcp-fb:49 nack pli
a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:50 rtx/90000
a=fmtp:50 apt=49
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=fmtp:123 apt=122
a=rtpmap:124 ulpfec/90000
a=ssrc-group:FID 2013749347 118814209
a=ssrc:2013749347 cname:FbA4bj6LosXGSTzg
a=ssrc:2013749347 msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
a=ssrc:118814209 cname:FbA4bj6LosXGSTzg
a=ssrc:118814209 msid:23c6671a-17ed-48e4-9a90-d1824a6ef589 3f68b976-6e50-47a9-8d40-4060f06f21b5
m=video 9 UDP/TLS/RTP/SAVPF 96 97 98 99 100 101 35 36 37 38 102 103 104 107 108 109 114 115 116 117 39 40 41 42 43 44 45 46 47 48 118 119 120 121 49 50 51 52 122 123 124 53
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:/+j3
a=ice-pwd:HM/fjMcgZSs7zQJqfjW11eXC
a=ice-options:trickle
a=fingerprint:sha-256 F5:A0:D8:28:4F:86:A9:73:36:B8:15:30:A1:16:DE:9C:66:20:A5:64:F0:97:7B:EF:04:0C:4B:DE:0F:A7:83:62
a=setup:actpass
a=mid:2
a=extmap:14 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:13 urn:3gpp:video-orientation
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=recvonly
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:96 VP8/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:98 VP9/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 VP9/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 profile-id=2
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:35 VP9/90000
a=rtcp-fb:35 goog-remb
a=rtcp-fb:35 transport-cc
a=rtcp-fb:35 ccm fir
a=rtcp-fb:35 nack
a=rtcp-fb:35 nack pli
a=fmtp:35 profile-id=1
a=rtpmap:36 rtx/90000
a=fmtp:36 apt=35
a=rtpmap:37 VP9/90000
a=rtcp-fb:37 goog-remb
a=rtcp-fb:37 transport-cc
a=rtcp-fb:37 ccm fir
a=rtcp-fb:37 nack
a=rtcp-fb:37 nack pli
a=fmtp:37 profile-id=3
a=rtpmap:38 rtx/90000
a=fmtp:38 apt=37
a=rtpmap:102 H264/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f
a=rtpmap:103 rtx/90000
a=fmtp:103 apt=102
a=rtpmap:104 H264/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42001f
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=104
a=rtpmap:108 H264/90000
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=fmtp:108 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:114 H264/90000
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=fmtp:114 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42e01f
a=rtpmap:115 rtx/90000
a=fmtp:115 apt=114
a=rtpmap:116 H264/90000
a=rtcp-fb:116 goog-remb
a=rtcp-fb:116 transport-cc
a=rtcp-fb:116 ccm fir
a=rtcp-fb:116 nack
a=rtcp-fb:116 nack pli
a=fmtp:116 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f
a=rtpmap:117 rtx/90000
a=fmtp:117 apt=116
a=rtpmap:39 H264/90000
a=rtcp-fb:39 goog-remb
a=rtcp-fb:39 transport-cc
a=rtcp-fb:39 ccm fir
a=rtcp-fb:39 nack
a=rtcp-fb:39 nack pli
a=fmtp:39 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=4d001f
a=rtpmap:40 rtx/90000
a=fmtp:40 apt=39
a=rtpmap:41 H264/90000
a=rtcp-fb:41 goog-remb
a=rtcp-fb:41 transport-cc
a=rtcp-fb:41 ccm fir
a=rtcp-fb:41 nack
a=rtcp-fb:41 nack pli
a=fmtp:41 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=f4001f
a=rtpmap:42 rtx/90000
a=fmtp:42 apt=41
a=rtpmap:43 H264/90000
a=rtcp-fb:43 goog-remb
a=rtcp-fb:43 transport-cc
a=rtcp-fb:43 ccm fir
a=rtcp-fb:43 nack
a=rtcp-fb:43 nack pli
a=fmtp:43 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=f4001f
a=rtpmap:44 rtx/90000
a=fmtp:44 apt=43
a=rtpmap:45 AV1/90000
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=fmtp:45 level-idx=5;profile=0;tier=0
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:47 AV1/90000
a=rtcp-fb:47 goog-remb
a=rtcp-fb:47 transport-cc
a=rtcp-fb:47 ccm fir
a=rtcp-fb:47 nack
a=rtcp-fb:47 nack pli
a=fmtp:47 level-idx=5;profile=1;tier=0
a=rtpmap:48 rtx/90000
a=fmtp:48 apt=47
a=rtpmap:118 H264/90000
a=rtcp-fb:118 goog-remb
a=rtcp-fb:118 transport-cc
a=rtcp-fb:118 ccm fir
a=rtcp-fb:118 nack
a=rtcp-fb:118 nack pli
a=fmtp:118 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f
a=rtpmap:119 rtx/90000
a=fmtp:119 apt=118
a=rtpmap:120 H264/90000
a=rtcp-fb:120 goog-remb
a=rtcp-fb:120 transport-cc
a=rtcp-fb:120 ccm fir
a=rtcp-fb:120 nack
a=rtcp-fb:120 nack pli
a=fmtp:120 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=64001f
a=rtpmap:121 rtx/90000
a=fmtp:121 apt=120
a=rtpmap:49 H265/90000
a=rtcp-fb:49 goog-remb
a=rtcp-fb:49 transport-cc
a=rtcp-fb:49 ccm fir
a=rtcp-fb:49 nack
a=rtcp-fb:49 nack pli
a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:50 rtx/90000
a=fmtp:50 apt=49
a=rtpmap:51 H265/90000
a=rtcp-fb:51 goog-remb
a=rtcp-fb:51 transport-cc
a=rtcp-fb:51 ccm fir
a=rtcp-fb:51 nack
a=rtcp-fb:51 nack pli
a=fmtp:51 level-id=180;profile-id=2;tier-flag=0;tx-mode=SRST
a=rtpmap:52 rtx/90000
a=fmtp:52 apt=51
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=fmtp:123 apt=122
a=rtpmap:124 ulpfec/90000
a=rtpmap:53 flexfec-03/90000
a=rtcp-fb:53 goog-remb
a=rtcp-fb:53 transport-cc
a=fmtp:53 repair-window=10000000
m=application 9 UDP/DTLS/SCTP webrtc-datachannel
c=IN IP4 0.0.0.0
a=ice-ufrag:/+j3
a=ice-pwd:HM/fjMcgZSs7zQJqfjW11eXC
a=ice-options:trickle
a=fingerprint:sha-256 F5:A0:D8:28:4F:86:A9:73:36:B8:15:30:A1:16:DE:9C:66:20:A5:64:F0:97:7B:EF:04:0C:4B:DE:0F:A7:83:62
a=setup:actpass
a=mid:3
a=sctp-port:5000
a=max-message-size:262144
`);
const FIREFOX_VIDEO_OFFER = crlf(`v=0
o=mozilla...THIS_IS_SDPARTA-99.0 9139111660044403370 0 IN IP4 0.0.0.0
s=-
t=0 0
a=extmap-allow-mixed
a=fingerprint:sha-256 63:B1:CC:83:99:E3:DD:08:7E:80:47:95:61:52:AA:C9:3B:8E:37:BE:9D:63:BB:91:D5:39:36:B4:21:6C:8A:6F
a=group:BUNDLE 0
a=ice-options:trickle
a=msid-semantic:WMS *
m=video 9 UDP/TLS/RTP/SAVPF 120 124 121 125 126 127 105 106 99 100 123 122 119
c=IN IP4 0.0.0.0
a=sendrecv
a=extmap:3 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:4 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:5 urn:ietf:params:rtp-hdrext:toffset
a=extmap:6/recvonly http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:7 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:8 urn:3gpp:video-orientation
a=extmap:9/recvonly https://aomediacodec.github.io/av1-rtp-spec/#dependency-descriptor-rtp-header-extension
a=fmtp:126 profile-level-id=42e01f;level-asymmetry-allowed=1;packetization-mode=1
a=fmtp:105 profile-level-id=42001f;level-asymmetry-allowed=1;packetization-mode=1
a=fmtp:99 profile=0;level-idx=9;tier=0
a=fmtp:120 max-fs=12288;max-fr=60
a=fmtp:124 apt=120
a=fmtp:121 max-fs=12288;max-fr=60
a=fmtp:125 apt=121
a=fmtp:127 apt=126
a=fmtp:106 apt=105
a=fmtp:100 apt=99
a=fmtp:119 apt=122
a=ice-pwd:93dc4ab0bb2c7c1f3f0a040980aff2ce
a=ice-ufrag:022e4d05
a=mid:0
a=msid:{895eea6a-226b-4537-89ec-fe324a8886f6} {34495aee-6576-4595-a722-6e3426b596e2}
a=rtcp-fb:120 nack
a=rtcp-fb:120 nack pli
a=rtcp-fb:120 ccm fir
a=rtcp-fb:120 goog-remb
a=rtcp-fb:120 transport-cc
a=rtcp-fb:121 nack
a=rtcp-fb:121 nack pli
a=rtcp-fb:121 ccm fir
a=rtcp-fb:121 goog-remb
a=rtcp-fb:121 transport-cc
a=rtcp-fb:126 nack
a=rtcp-fb:126 nack pli
a=rtcp-fb:126 ccm fir
a=rtcp-fb:126 goog-remb
a=rtcp-fb:126 transport-cc
a=rtcp-fb:105 nack
a=rtcp-fb:105 nack pli
a=rtcp-fb:105 ccm fir
a=rtcp-fb:105 goog-remb
a=rtcp-fb:105 transport-cc
a=rtcp-fb:99 nack
a=rtcp-fb:99 nack pli
a=rtcp-fb:99 ccm fir
a=rtcp-fb:99 goog-remb
a=rtcp-fb:99 transport-cc
a=rtcp-fb:123 nack
a=rtcp-fb:123 nack pli
a=rtcp-fb:123 ccm fir
a=rtcp-fb:123 goog-remb
a=rtcp-fb:123 transport-cc
a=rtcp-fb:122 nack
a=rtcp-fb:122 nack pli
a=rtcp-fb:122 ccm fir
a=rtcp-fb:122 goog-remb
a=rtcp-fb:122 transport-cc
a=rtcp-mux
a=rtcp-rsize
a=rtpmap:120 VP8/90000
a=rtpmap:124 rtx/90000
a=rtpmap:121 VP9/90000
a=rtpmap:125 rtx/90000
a=rtpmap:126 H264/90000
a=rtpmap:127 rtx/90000
a=rtpmap:105 H264/90000
a=rtpmap:106 rtx/90000
a=rtpmap:99 AV1/90000
a=rtpmap:100 rtx/90000
a=rtpmap:123 ulpfec/90000
a=rtpmap:122 red/90000
a=rtpmap:119 rtx/90000
a=setup:actpass
a=ssrc:93238814 cname:{882eeab2-71c0-401f-bdb2-728c7328aa7c}
a=ssrc:3873461239 cname:{882eeab2-71c0-401f-bdb2-728c7328aa7c}
a=ssrc-group:FID 93238814 3873461239
`);
const FIREFOX_AUDIO_OFFER = crlf(`v=0
o=mozilla...THIS_IS_SDPARTA-99.0 6026920326975276542 0 IN IP4 0.0.0.0
s=-
t=0 0
a=extmap-allow-mixed
a=fingerprint:sha-256 C7:F6:F2:5F:ED:53:27:53:52:82:36:BF:CC:78:7D:8F:83:0B:9A:5B:CF:45:06:FA:59:DB:B4:5F:0F:93:81:D0
a=group:BUNDLE 0
a=ice-options:trickle
a=msid-semantic:WMS *
m=audio 9 UDP/TLS/RTP/SAVPF 109 9 0 8 101
c=IN IP4 0.0.0.0
a=sendrecv
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2/recvonly urn:ietf:params:rtp-hdrext:csrc-audio-level
a=extmap:3 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:7 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=fmtp:109 maxplaybackrate=48000;stereo=1;useinbandfec=1
a=fmtp:101 0-15
a=ice-pwd:8107fb6591f48359300da34da6985b5d
a=ice-ufrag:720188a7
a=mid:0
a=msid:{b3ed4c1b-6c87-4e02-82c4-9b1c2ba9754e} {4471cad3-ff2a-45d4-8e29-1c8b8c3b560a}
a=rtcp-fb:109 transport-cc
a=rtcp-fb:9 transport-cc
a=rtcp-fb:0 transport-cc
a=rtcp-fb:8 transport-cc
a=rtcp-mux
a=rtpmap:109 opus/48000/2
a=rtpmap:9 G722/8000/1
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:101 telephone-event/8000/1
a=setup:actpass
a=ssrc:4156068339 cname:{ba02a754-01c9-4d57-99d5-aa46643fbbe1}
`);
const FIREFOX_AUDIO_ANSWER = crlf(`v=0
o=mozilla...THIS_IS_SDPARTA-99.0 8960253650474939298 0 IN IP4 0.0.0.0
s=-
t=0 0
a=extmap-allow-mixed
a=fingerprint:sha-256 5C:ED:8D:5B:C6:06:66:25:AD:2C:33:70:89:1D:F0:4D:9E:A2:F4:9F:0C:BE:18:CF:B5:9F:5C:DD:8A:CB:77:88
a=group:BUNDLE 0
a=ice-options:trickle
a=msid-semantic:WMS *
m=audio 9 UDP/TLS/RTP/SAVPF 109 9 0 8 101
c=IN IP4 0.0.0.0
a=recvonly
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:3 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:7 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap-allow-mixed
a=fmtp:109 maxplaybackrate=48000;stereo=1;useinbandfec=1
a=fmtp:101 0-15
a=ice-pwd:aaeca1d9936c8c14fe83e937f13d13af
a=ice-ufrag:23eee5c9
a=mid:0
a=rtcp-fb:109 transport-cc
a=rtcp-fb:9 transport-cc
a=rtcp-fb:0 transport-cc
a=rtcp-fb:8 transport-cc
a=rtcp-mux
a=rtpmap:109 opus/48000/2
a=rtpmap:9 G722/8000/1
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:101 telephone-event/8000/1
a=setup:active
a=ssrc:918354026 cname:{c2bff04f-115b-4216-91da-a8c4ed389a80}
`);

// Hand-written Safari 18 style offer (audio + video) - Safari cannot run headless here.
const SAFARI_OFFER = crlf(`v=0
o=- 7166483926113427349 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0 1
a=extmap-allow-mixed
a=msid-semantic: WMS 3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11
m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 102 0 8 105 13 110 113 126
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:Qf3d
a=ice-pwd:lW0mR9cX1zq0v7oB2fN8kE5s
a=ice-options:trickle
a=fingerprint:sha-256 5B:1C:7E:0A:9D:33:41:6F:2C:88:B4:10:E2:75:3A:C9:0F:64:D1:28:5E:93:A7:4B:16:CE:02:F8:39:6D:B0:71
a=setup:actpass
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=sendrecv
a=msid:3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11 9f0c2c1e-7b7a-4b3c-9a41-5c3b8f0e2a77
a=rtcp-mux
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=rtpmap:63 red/48000/2
a=fmtp:63 111/111
a=rtpmap:9 G722/8000
a=rtpmap:102 ILBC/8000
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:105 CN/16000
a=rtpmap:13 CN/8000
a=rtpmap:110 telephone-event/48000
a=rtpmap:113 telephone-event/16000
a=rtpmap:126 telephone-event/8000
a=ssrc:1393548011 cname:Lh2s8dYqQmZ1xv5E
a=ssrc:1393548011 msid:3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11 9f0c2c1e-7b7a-4b3c-9a41-5c3b8f0e2a77
m=video 9 UDP/TLS/RTP/SAVPF 96 97 98 99 100 101 102 125 104 124 106 107 108 109 127
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:Qf3d
a=ice-pwd:lW0mR9cX1zq0v7oB2fN8kE5s
a=ice-options:trickle
a=fingerprint:sha-256 5B:1C:7E:0A:9D:33:41:6F:2C:88:B4:10:E2:75:3A:C9:0F:64:D1:28:5E:93:A7:4B:16:CE:02:F8:39:6D:B0:71
a=setup:actpass
a=mid:1
a=extmap:14 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:13 urn:3gpp:video-orientation
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=sendrecv
a=msid:3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11 0c4b0a8e-2f61-4c83-a1d5-7e3f9b6c2d40
a=rtcp-mux
a=rtcp-rsize
a=rtpmap:96 H264/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=640c1f
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:98 H264/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 H265/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 level-id=93;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:102 VP8/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=rtpmap:125 rtx/90000
a=fmtp:125 apt=102
a=rtpmap:104 VP9/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 profile-id=0
a=rtpmap:124 rtx/90000
a=fmtp:124 apt=104
a=rtpmap:106 VP9/90000
a=rtcp-fb:106 goog-remb
a=rtcp-fb:106 transport-cc
a=rtcp-fb:106 ccm fir
a=rtcp-fb:106 nack
a=rtcp-fb:106 nack pli
a=fmtp:106 profile-id=2
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=106
a=rtpmap:108 red/90000
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:127 ulpfec/90000
a=ssrc-group:FID 2512712312 3920148840
a=ssrc:2512712312 cname:Lh2s8dYqQmZ1xv5E
a=ssrc:2512712312 msid:3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11 0c4b0a8e-2f61-4c83-a1d5-7e3f9b6c2d40
a=ssrc:3920148840 cname:Lh2s8dYqQmZ1xv5E
a=ssrc:3920148840 msid:3d5e6a0b-55f5-4b0a-a1f8-0e7c4a9b2d11 0c4b0a8e-2f61-4c83-a1d5-7e3f9b6c2d40
`);

// Minimal synthetic offers for the auto fallback order.
const NO_H264_OFFER = crlf(`v=0
o=- 1 2 IN IP4 127.0.0.1
s=-
t=0 0
m=video 9 UDP/TLS/RTP/SAVPF 45 46 98 99 96 97
a=mid:0
a=rtpmap:45 AV1/90000
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:98 VP9/90000
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:96 VP8/90000
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
`);

function sdpModel(sdp) {
  const eol = sdp.includes('\r\n') ? '\r\n' : '\n';
  const lines = sdp.split(eol);
  const secs = [];
  let cur = null;
  lines.forEach((l, i) => {
    if (l.startsWith('m=')) { cur = { kind: l.slice(2, l.indexOf(' ')), idx: i, lines: [], codec: {}, apt: {} }; secs.push(cur); } else if (cur) cur.lines.push(l);
  });
  for (const s of secs) {
    for (const l of s.lines) {
      let m = /^a=rtpmap:(\d+) ([^/]+)\//.exec(l);
      if (m) s.codec[m[1]] = m[2].toUpperCase();
      m = /^a=fmtp:(\d+) apt=(\d+)$/.exec(l);
      if (m) s.apt[m[1]] = m[2];
    }
  }
  return { eol, lines, secs };
}

const AUTO = ['H264', 'VP8', 'VP9', 'AV1'];
// Independent property check of sdpPreferVideoCodec output.
function checkPreferred(orig, out, codec) {
  const A = sdpModel(orig), B = sdpModel(out);
  assert.equal(B.eol, A.eol);
  if (A.eol === '\r\n') assert.ok(!/[^\r]\n/.test(out), 'only CRLF line endings');
  assert.equal(out.endsWith(A.eol), orig.endsWith(A.eol));
  assert.equal(B.lines.length, A.lines.length);
  for (let i = 0; i < A.lines.length; i++) if (!A.lines[i].startsWith('m=video ')) assert.equal(B.lines[i], A.lines[i]);
  A.secs.forEach((sa, k) => {
    const sb = B.secs[k];
    const pa = A.lines[sa.idx].split(' '), pb = B.lines[sb.idx].split(' ');
    assert.deepEqual(pb.slice(0, 3), pa.slice(0, 3));
    assert.deepEqual(pb.slice(3).sort(), pa.slice(3).sort(), 'no payload type dropped or added');
    if (sa.kind !== 'video') { assert.equal(B.lines[sb.idx], A.lines[sa.idx]); return; }
    const order = codec === 'auto' ? AUTO : [codec];
    const target = order.find((c) => pa.slice(3).some((pt) => sa.codec[pt] === c));
    if (!target) { assert.equal(B.lines[sb.idx], A.lines[sa.idx]); return; }
    const isT = (pt) => sa.codec[pt] === target || (sa.apt[pt] !== undefined && sa.codec[sa.apt[pt]] === target);
    const orig3 = pa.slice(3);
    const nT = orig3.filter(isT).length;
    assert.equal(sa.codec[pb[3]], target, 'first payload type is ' + target);
    assert.deepEqual(pb.slice(3, 3 + nT), orig3.filter(isT));
    assert.deepEqual(pb.slice(3 + nT), orig3.filter((pt) => !isT(pt)));
  });
}

const VIDEO_FIXTURES = () => ({ CHROME_VIDEO_OFFER, CHROME_VIDEO_ANSWER, CHROME_MULTI_OFFER, FIREFOX_VIDEO_OFFER, SAFARI_OFFER, NO_H264_OFFER, CHROME_AUDIO_OFFER, FIREFOX_AUDIO_OFFER });

test('sdpPreferVideoCodec: exact m=video lines for Chrome 158 / Firefox 161 / Safari offers', () => {
  const mv = (sdp) => sdp.split('\r\n').find((l) => l.startsWith('m=video'));
  const P = 'm=video 9 UDP/TLS/RTP/SAVPF ';
  const chromeOrig = '96 97 102 103 104 107 108 109 114 115 116 117 39 40 45 46 98 99 100 101 118 119 49 50 122 123 124';
  assert.equal(mv(CHROME_VIDEO_OFFER), P + chromeOrig);
  const chromeH264 = '102 103 104 107 108 109 114 115 116 117 39 40 118 119 96 97 45 46 98 99 100 101 49 50 122 123 124';
  assert.equal(mv(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H264')), P + chromeH264);
  assert.equal(mv(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'auto')), P + chromeH264);
  assert.equal(mv(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'VP9')), P + '98 99 100 101 96 97 102 103 104 107 108 109 114 115 116 117 39 40 45 46 118 119 49 50 122 123 124');
  assert.equal(mv(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'AV1')), P + '45 46 96 97 102 103 104 107 108 109 114 115 116 117 39 40 98 99 100 101 118 119 49 50 122 123 124');
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'VP8'), CHROME_VIDEO_OFFER); // already first

  assert.equal(mv(FIREFOX_VIDEO_OFFER), P + '120 124 121 125 126 127 105 106 99 100 123 122 119');
  assert.equal(mv(RD.sdpPreferVideoCodec(FIREFOX_VIDEO_OFFER, 'auto')), P + '126 127 105 106 120 124 121 125 99 100 123 122 119');
  assert.equal(mv(RD.sdpPreferVideoCodec(FIREFOX_VIDEO_OFFER, 'VP9')), P + '121 125 120 124 126 127 105 106 99 100 123 122 119');
  assert.equal(mv(RD.sdpPreferVideoCodec(FIREFOX_VIDEO_OFFER, 'AV1')), P + '99 100 120 124 121 125 126 127 105 106 123 122 119');
  assert.equal(RD.sdpPreferVideoCodec(FIREFOX_VIDEO_OFFER, 'VP8'), FIREFOX_VIDEO_OFFER);

  assert.equal(RD.sdpPreferVideoCodec(SAFARI_OFFER, 'auto'), SAFARI_OFFER); // H264 already first
  assert.equal(mv(RD.sdpPreferVideoCodec(SAFARI_OFFER, 'VP8')), P + '102 125 96 97 98 99 100 101 104 124 106 107 108 109 127');
  assert.equal(mv(RD.sdpPreferVideoCodec(SAFARI_OFFER, 'VP9')), P + '104 124 106 107 96 97 98 99 100 101 102 125 108 109 127');
  assert.equal(RD.sdpPreferVideoCodec(SAFARI_OFFER, 'AV1'), SAFARI_OFFER); // codec absent -> unchanged

  assert.equal(mv(RD.sdpPreferVideoCodec(NO_H264_OFFER, 'auto')), P + '96 97 45 46 98 99'); // VP8 next in auto order
  const onlyAv1Vp9 = NO_H264_OFFER.replace('45 46 98 99 96 97', '45 46 98 99');
  assert.equal(mv(RD.sdpPreferVideoCodec(onlyAv1Vp9, 'auto')), P + '98 99 45 46');
});

test('sdpPreferVideoCodec: invariants on every fixture x codec (reorder only, CRLF kept, idempotent, audio untouched)', () => {
  for (const [name, sdp] of Object.entries(VIDEO_FIXTURES())) {
    for (const codec of ['auto', 'H264', 'VP8', 'VP9', 'AV1']) {
      const out = RD.sdpPreferVideoCodec(sdp, codec);
      checkPreferred(sdp, out, codec);
      assert.equal(RD.sdpPreferVideoCodec(out, codec), out, name + ' ' + codec + ' idempotent');
      const lf = sdp.replace(/\r\n/g, '\n');
      const outLf = RD.sdpPreferVideoCodec(lf, codec);
      assert.ok(!outLf.includes('\r'), 'LF-only input stays LF-only');
      assert.equal(outLf, out.replace(/\r\n/g, '\n'));
    }
  }
  // both m=video sections of the multi offer are reordered independently
  const multi = RD.sdpPreferVideoCodec(CHROME_MULTI_OFFER, 'VP9').split('\r\n').filter((l) => l.startsWith('m=video'));
  assert.equal(multi.length, 2);
  for (const l of multi) assert.ok(l.startsWith('m=video 9 UDP/TLS/RTP/SAVPF 98 99 100 101'), l);
  assert.equal(RD.sdpPreferVideoCodec(CHROME_AUDIO_OFFER, 'H264'), CHROME_AUDIO_OFFER);
});

test('sdpPreferVideoCodec: codec names, odd inputs', () => {
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'h264'), RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H264'));
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'Auto'), RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H264'));
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, undefined), RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H264'));
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, ''), RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H264'));
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'H265'), CHROME_VIDEO_OFFER); // unsupported choice -> unchanged
  assert.equal(RD.sdpPreferVideoCodec(CHROME_VIDEO_OFFER, 'bogus'), CHROME_VIDEO_OFFER);
  assert.equal(RD.sdpPreferVideoCodec('', 'VP9'), '');
  assert.equal(RD.sdpPreferVideoCodec(undefined, 'VP9'), undefined);
  // payload types are matched per m-section (Safari audio PT 102 = ILBC, video PT 102 = VP8)
  const safariVp8 = RD.sdpPreferVideoCodec(SAFARI_OFFER, 'VP8');
  assert.equal(safariVp8.split('\r\n').find((l) => l.startsWith('m=audio')), 'm=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 102 0 8 105 13 110 113 126');
});

test('sdpTuneOpus: exact fmtp results for Chrome / Firefox / Safari', () => {
  const fm = (sdp, pt) => sdp.split(/\r?\n/).filter((l) => l.startsWith('a=fmtp:' + pt + ' '));
  assert.deepEqual(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER), 111), ['a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=128000']);
  assert.deepEqual(fm(RD.sdpTuneOpus(CHROME_AUDIO_ANSWER), 111), ['a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=128000']);
  assert.deepEqual(fm(RD.sdpTuneOpus(FIREFOX_AUDIO_OFFER), 109), ['a=fmtp:109 maxplaybackrate=48000;stereo=1;useinbandfec=1;sprop-stereo=1;maxaveragebitrate=128000']);
  assert.deepEqual(fm(RD.sdpTuneOpus(FIREFOX_AUDIO_ANSWER), 109), ['a=fmtp:109 maxplaybackrate=48000;stereo=1;useinbandfec=1;sprop-stereo=1;maxaveragebitrate=128000']);
  assert.deepEqual(fm(RD.sdpTuneOpus(SAFARI_OFFER), 111), ['a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=128000']);
  // everything except the opus fmtp line is untouched
  for (const [sdp, pt] of [[CHROME_AUDIO_OFFER, 111], [FIREFOX_AUDIO_OFFER, 109], [SAFARI_OFFER, 111], [CHROME_MULTI_OFFER, 111]]) {
    const a = sdp.split('\r\n'), b = RD.sdpTuneOpus(sdp).split('\r\n');
    assert.equal(b.length, a.length);
    for (let i = 0; i < a.length; i++) if (!a[i].startsWith('a=fmtp:' + pt + ' ')) assert.equal(b[i], a[i]);
    assert.ok(!/[^\r]\n/.test(RD.sdpTuneOpus(sdp)));
  }
});

test('sdpTuneOpus: creates a missing fmtp line after a=rtpmap, no duplicates, options, idempotent', () => {
  const noFmtp = crlf(`v=0
o=- 1 2 IN IP4 127.0.0.1
s=-
t=0 0
m=audio 9 UDP/TLS/RTP/SAVPF 111 0
a=mid:0
a=rtpmap:111 OPUS/48000/2
a=rtcp-fb:111 transport-cc
a=rtpmap:0 PCMU/8000
m=audio 9 UDP/TLS/RTP/SAVPF 109 101
a=mid:1
a=fmtp:109 Stereo=0;STEREO=0;usedtx=1;sprop-stereo=0;useinbandfec=0
a=rtpmap:109 opus/48000/2
a=rtpmap:101 telephone-event/8000
a=fmtp:101 0-15
m=video 9 UDP/TLS/RTP/SAVPF 96
a=mid:2
a=rtpmap:96 VP8/90000
`);
  const out = RD.sdpTuneOpus(noFmtp);
  const lines = out.split('\r\n');
  const i = lines.indexOf('a=rtpmap:111 OPUS/48000/2');
  assert.equal(lines[i + 1], 'a=fmtp:111 stereo=1;sprop-stereo=1;maxaveragebitrate=128000;useinbandfec=1');
  assert.ok(lines.includes('a=fmtp:109 stereo=1;usedtx=1;sprop-stereo=1;useinbandfec=1;maxaveragebitrate=128000'));
  assert.ok(lines.includes('a=fmtp:101 0-15'));
  assert.equal(lines.length, noFmtp.split('\r\n').length + 1);
  assert.equal(RD.sdpTuneOpus(out), out, 'idempotent');
  assert.equal(RD.sdpTuneOpus(noFmtp.replace(/\r\n/g, '\n')), out.replace(/\r\n/g, '\n'), 'LF input');

  const fm = (sdp) => sdp.split(/\r?\n/).find((l) => l.startsWith('a=fmtp:111 '));
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { stereo: false })), 'a=fmtp:111 minptime=10;useinbandfec=1;maxaveragebitrate=128000');
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { maxAverageBitrate: 64000 })), 'a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=64000');
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { maxAverageBitrate: 1e9 })), 'a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=510000');
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { maxAverageBitrate: 100 })), 'a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1;maxaveragebitrate=6000');
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { maxAverageBitrate: 0 })), 'a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1');
  assert.equal(fm(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { fec: false, stereo: false, maxAverageBitrate: null })), 'a=fmtp:111 minptime=10;useinbandfec=1');
  assert.equal(RD.sdpTuneOpus(CHROME_AUDIO_OFFER, { fec: false, stereo: false, maxAverageBitrate: 0 }), CHROME_AUDIO_OFFER);

  // no opus anywhere -> byte-identical
  for (const sdp of [CHROME_VIDEO_OFFER, CHROME_VIDEO_ANSWER, FIREFOX_VIDEO_OFFER, NO_H264_OFFER]) assert.equal(RD.sdpTuneOpus(sdp), sdp);
  assert.equal(RD.sdpTuneOpus(''), '');
  assert.equal(RD.sdpTuneOpus(null), null);
  // the two munging functions commute
  for (const sdp of [CHROME_MULTI_OFFER, SAFARI_OFFER]) {
    assert.equal(RD.sdpTuneOpus(RD.sdpPreferVideoCodec(sdp, 'VP9')), RD.sdpPreferVideoCodec(RD.sdpTuneOpus(sdp), 'VP9'));
  }
});

// ---- Real answers to an H264-first offer (RD.sdpPreferVideoCodec 'auto'), i.e. what the host applies: ----
// ---- headless Google Chrome 158 (recvonly, like PeerJS call.answer(undefined)) and Firefox 161, macOS (Dec 2026). ----
const CHROME_RECVONLY_ANSWER = crlf(`v=0
o=- 7621956864763943996 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=extmap-allow-mixed
a=msid-semantic: WMS
m=video 9 UDP/TLS/RTP/SAVPF 102 103 104 107 108 109 114 115 116 117 39 40 118 119 96 97 45 46 98 99 100 101 49 50 122 123 124
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:6aNI
a=ice-pwd:igBLDGyCrL0a4heXraUw8JRK
a=ice-options:trickle
a=fingerprint:sha-256 9D:CF:F3:1D:80:EE:27:23:FC:91:FF:2B:FE:BD:20:3F:39:E6:0C:A2:A5:0A:3A:04:27:1F:D2:A1:BE:04:E4:74
a=setup:active
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 urn:3gpp:video-orientation
a=extmap:4 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:9 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=recvonly
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:102 H264/90000
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f
a=rtpmap:103 rtx/90000
a=fmtp:103 apt=102
a=rtpmap:104 H264/90000
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=fmtp:104 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42001f
a=rtpmap:107 rtx/90000
a=fmtp:107 apt=104
a=rtpmap:108 H264/90000
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=fmtp:108 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f
a=rtpmap:109 rtx/90000
a=fmtp:109 apt=108
a=rtpmap:114 H264/90000
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=fmtp:114 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=42e01f
a=rtpmap:115 rtx/90000
a=fmtp:115 apt=114
a=rtpmap:116 H264/90000
a=rtcp-fb:116 goog-remb
a=rtcp-fb:116 transport-cc
a=rtcp-fb:116 ccm fir
a=rtcp-fb:116 nack
a=rtcp-fb:116 nack pli
a=fmtp:116 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f
a=rtpmap:117 rtx/90000
a=fmtp:117 apt=116
a=rtpmap:39 H264/90000
a=rtcp-fb:39 goog-remb
a=rtcp-fb:39 transport-cc
a=rtcp-fb:39 ccm fir
a=rtcp-fb:39 nack
a=rtcp-fb:39 nack pli
a=fmtp:39 level-asymmetry-allowed=1;packetization-mode=0;profile-level-id=4d001f
a=rtpmap:40 rtx/90000
a=fmtp:40 apt=39
a=rtpmap:118 H264/90000
a=rtcp-fb:118 goog-remb
a=rtcp-fb:118 transport-cc
a=rtcp-fb:118 ccm fir
a=rtcp-fb:118 nack
a=rtcp-fb:118 nack pli
a=fmtp:118 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f
a=rtpmap:119 rtx/90000
a=fmtp:119 apt=118
a=rtpmap:96 VP8/90000
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtpmap:97 rtx/90000
a=fmtp:97 apt=96
a=rtpmap:45 AV1/90000
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=fmtp:45 level-idx=5;profile=0;tier=0
a=rtpmap:46 rtx/90000
a=fmtp:46 apt=45
a=rtpmap:98 VP9/90000
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=fmtp:98 profile-id=0
a=rtpmap:99 rtx/90000
a=fmtp:99 apt=98
a=rtpmap:100 VP9/90000
a=rtcp-fb:100 goog-remb
a=rtcp-fb:100 transport-cc
a=rtcp-fb:100 ccm fir
a=rtcp-fb:100 nack
a=rtcp-fb:100 nack pli
a=fmtp:100 profile-id=2
a=rtpmap:101 rtx/90000
a=fmtp:101 apt=100
a=rtpmap:49 H265/90000
a=rtcp-fb:49 goog-remb
a=rtcp-fb:49 transport-cc
a=rtcp-fb:49 ccm fir
a=rtcp-fb:49 nack
a=rtcp-fb:49 nack pli
a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST
a=rtpmap:50 rtx/90000
a=fmtp:50 apt=49
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=fmtp:123 apt=122
a=rtpmap:124 ulpfec/90000
`);
const FIREFOX_VIDEO_ANSWER = crlf(`v=0
o=mozilla...THIS_IS_SDPARTA-99.0 5993031537357845846 0 IN IP4 0.0.0.0
s=-
t=0 0
a=extmap-allow-mixed
a=fingerprint:sha-256 57:E7:66:04:E1:CA:01:A8:AB:FE:32:F6:17:51:65:1C:58:5D:E1:3E:95:DD:1C:78:09:4D:86:9C:3E:07:AC:B1
a=group:BUNDLE 0
a=ice-options:trickle
a=msid-semantic:WMS *
m=video 9 UDP/TLS/RTP/SAVPF 102 103 104 107 108 109 114 115 96 97 45 46 98 99 122 123 124
c=IN IP4 0.0.0.0
a=recvonly
a=extmap:1 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 urn:3gpp:video-orientation
a=extmap:4 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5/recvonly http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:9 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap-allow-mixed
a=fmtp:102 profile-level-id=42001f;level-asymmetry-allowed=1;packetization-mode=1
a=fmtp:104 profile-level-id=42001f;level-asymmetry-allowed=1
a=fmtp:108 profile-level-id=42e01f;level-asymmetry-allowed=1;packetization-mode=1
a=fmtp:114 profile-level-id=42e01f;level-asymmetry-allowed=1
a=fmtp:45 profile=0;level-idx=9;tier=0
a=fmtp:103 apt=102
a=fmtp:107 apt=104
a=fmtp:109 apt=108
a=fmtp:115 apt=114
a=fmtp:96 max-fs=12288;max-fr=60
a=fmtp:97 apt=96
a=fmtp:46 apt=45
a=fmtp:98 max-fs=12288;max-fr=60
a=fmtp:99 apt=98
a=fmtp:123 apt=122
a=ice-pwd:a9e9210edeb8d3e81f6ba514374c58ab
a=ice-ufrag:50e527ee
a=mid:0
a=rtcp-fb:102 nack
a=rtcp-fb:102 nack pli
a=rtcp-fb:102 ccm fir
a=rtcp-fb:102 goog-remb
a=rtcp-fb:102 transport-cc
a=rtcp-fb:104 nack
a=rtcp-fb:104 nack pli
a=rtcp-fb:104 ccm fir
a=rtcp-fb:104 goog-remb
a=rtcp-fb:104 transport-cc
a=rtcp-fb:108 nack
a=rtcp-fb:108 nack pli
a=rtcp-fb:108 ccm fir
a=rtcp-fb:108 goog-remb
a=rtcp-fb:108 transport-cc
a=rtcp-fb:114 nack
a=rtcp-fb:114 nack pli
a=rtcp-fb:114 ccm fir
a=rtcp-fb:114 goog-remb
a=rtcp-fb:114 transport-cc
a=rtcp-fb:96 nack
a=rtcp-fb:96 nack pli
a=rtcp-fb:96 ccm fir
a=rtcp-fb:96 goog-remb
a=rtcp-fb:96 transport-cc
a=rtcp-fb:45 nack
a=rtcp-fb:45 nack pli
a=rtcp-fb:45 ccm fir
a=rtcp-fb:45 goog-remb
a=rtcp-fb:45 transport-cc
a=rtcp-fb:98 nack
a=rtcp-fb:98 nack pli
a=rtcp-fb:98 ccm fir
a=rtcp-fb:98 goog-remb
a=rtcp-fb:98 transport-cc
a=rtcp-mux
a=rtcp-rsize
a=rtpmap:102 H264/90000
a=rtpmap:103 rtx/90000
a=rtpmap:104 H264/90000
a=rtpmap:107 rtx/90000
a=rtpmap:108 H264/90000
a=rtpmap:109 rtx/90000
a=rtpmap:114 H264/90000
a=rtpmap:115 rtx/90000
a=rtpmap:96 VP8/90000
a=rtpmap:97 rtx/90000
a=rtpmap:45 AV1/90000
a=rtpmap:46 rtx/90000
a=rtpmap:98 VP9/90000
a=rtpmap:99 rtx/90000
a=rtpmap:122 red/90000
a=rtpmap:123 rtx/90000
a=rtpmap:124 ulpfec/90000
a=setup:active
a=ssrc:514285750 cname:{655d616b-8edd-474d-bfe3-97a1d1316883}
`);

// ---- sdpVideoBitrate / videoBitrateHints (SPEC section 10: bandwidth-estimate hints in the answer the host applies) ----
const XG = 'x-google-start-bitrate=6000;x-google-max-bitrate=50000';
const HINTS = { startKbps: 6000, maxKbps: 50000 };
const fmtpOf = (sdp, pt) => sdp.split(/\r?\n/).filter((l) => l.startsWith('a=fmtp:' + pt + ' '));
const PRIMARY_VIDEO = ['H264', 'H265', 'VP8', 'VP9', 'AV1'];

// Independent check of one sdpVideoBitrate result: per m= section, only the a=fmtp lines of the H264 / VP8 / VP9 / AV1
// payload types listed on an m=video line with a non-zero port get `;xg` appended (or a new `a=fmtp:<pt> xg` line
// right after their a=rtpmap); every other line is byte-identical and in place. Fixture fmtp lines carry no x-google item.
function checkBitrate(name, orig, out, xg) {
  const eol = orig.includes('\r\n') ? '\r\n' : '\n';
  if (eol === '\r\n') assert.ok(!/[^\r]\n/.test(out), name + ': only CRLF line endings');
  else assert.ok(!out.includes('\r'), name + ': LF stays LF');
  assert.equal(out.endsWith(eol), orig.endsWith(eol), name + ': trailing EOL kept');
  const split = (sdp) => {
    const secs = [{ head: '', lines: [] }];
    for (const l of sdp.split(eol)) {
      if (l.startsWith('m=')) secs.push({ head: l, lines: [] });
      secs[secs.length - 1].lines.push(l);
    }
    return secs;
  };
  const A = split(orig), B = split(out);
  assert.deepEqual(B.map((s) => s.head), A.map((s) => s.head), name + ': same m= lines');
  A.forEach((sa, k) => {
    const sb = B[k];
    const tok = sa.head.split(' ');
    if (!sa.head.startsWith('m=video ') || /^0(\/|$)/.test(tok[1])) { assert.deepEqual(sb.lines, sa.lines, name + ': untouched section ' + k); return; }
    const codec = {};
    for (const l of sa.lines) { const m = /^a=rtpmap:(\d+) ([^/]+)\//.exec(l); if (m) codec[m[1]] = m[2].toUpperCase(); }
    const primary = tok.slice(3).filter((pt) => PRIMARY_VIDEO.includes(codec[pt]));
    const created = primary.filter((pt) => !sa.lines.some((l) => l.startsWith('a=fmtp:' + pt + ' ')));
    for (const pt of created) {
      const line = 'a=fmtp:' + pt + ' ' + xg, at = sb.lines.indexOf(line);
      assert.ok(at > 0 && sb.lines.lastIndexOf(line) === at, name + ': one a=fmtp created for pt ' + pt);
      assert.ok(sb.lines[at - 1].startsWith('a=rtpmap:' + pt + ' '), name + ': created right after a=rtpmap:' + pt);
    }
    const madeLines = new Set(created.map((pt) => 'a=fmtp:' + pt + ' ' + xg));
    const rest = sb.lines.filter((l) => !madeLines.has(l));
    assert.equal(rest.length, sa.lines.length, name + ': only a=fmtp lines added in section ' + k);
    sa.lines.forEach((l, i) => {
      const m = /^a=fmtp:(\d+) /.exec(l);
      assert.equal(rest[i], m && primary.includes(m[1]) ? l + ';' + xg : l, name + ': section ' + k + ' line ' + i);
    });
  });
  // DTLS binding (SPEC section 3) and ICE are untouched
  assert.equal(RD.sdpFingerprint(out), RD.sdpFingerprint(orig), name + ': sdpFingerprint');
  const guard = (sdp) => sdp.split(/\r\n|\n/).filter((l) => /fingerprint|^a=setup|^a=ice-|^a=candidate/i.test(l));
  assert.deepEqual(guard(out), guard(orig), name + ': a=fingerprint / a=setup / a=ice-* lines');
}

test('sdpVideoBitrate: exact a=fmtp results for the Chrome 158 / Firefox 161 answers a host applies', () => {
  const out = RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, HINTS);
  const h264 = 'level-asymmetry-allowed=1;packetization-mode=';
  for (const [pt, params] of [[102, h264 + '1;profile-level-id=42001f'], [104, h264 + '0;profile-level-id=42001f'], [108, h264 + '1;profile-level-id=42e01f'],
    [114, h264 + '0;profile-level-id=42e01f'], [116, h264 + '1;profile-level-id=4d001f'], [39, h264 + '0;profile-level-id=4d001f'],
    [118, h264 + '1;profile-level-id=64001f'], [45, 'level-idx=5;profile=0;tier=0'], [98, 'profile-id=0'], [100, 'profile-id=2']]) {
    assert.deepEqual(fmtpOf(out, pt), ['a=fmtp:' + pt + ' ' + params + ';' + XG], 'pt ' + pt);
  }
  // VP8 has no a=fmtp line: one is created right after its a=rtpmap line
  const lines = out.split('\r\n');
  assert.equal(lines[lines.indexOf('a=rtpmap:96 VP8/90000') + 1], 'a=fmtp:96 ' + XG);
  assert.equal(lines.length, CHROME_RECVONLY_ANSWER.split('\r\n').length + 1);
  // rtx (apt=), red and ulpfec are untouched; nothing created for them
  for (const pt of [103, 107, 109, 115, 117, 40, 119, 97, 46, 99, 101, 50, 123]) assert.deepEqual(fmtpOf(out, pt), fmtpOf(CHROME_RECVONLY_ANSWER, pt), 'pt ' + pt);
  assert.deepEqual(fmtpOf(out, 49), ['a=fmtp:49 level-id=180;profile-id=1;tier-flag=0;tx-mode=SRST;' + XG]);
  for (const pt of [122, 124]) assert.deepEqual(fmtpOf(out, pt), []);
  // taking the additions away gives the input back, byte for byte
  assert.equal(out.split(';' + XG).join('').replace('\r\na=fmtp:96 ' + XG, ''), CHROME_RECVONLY_ANSWER);
  assert.equal(RD.sdpFingerprint(out), 'sha-256 9D:CF:F3:1D:80:EE:27:23:FC:91:FF:2B:FE:BD:20:3F:39:E6:0C:A2:A5:0A:3A:04:27:1F:D2:A1:BE:04:E4:74');

  // Firefox: session-level fingerprint, all a=fmtp lines before the a=rtpmap lines, VP8 has max-fs / max-fr
  const ff = RD.sdpVideoBitrate(FIREFOX_VIDEO_ANSWER, HINTS);
  assert.deepEqual(ff.split('\r\n').filter((l) => l.includes('x-google')), [
    'a=fmtp:102 profile-level-id=42001f;level-asymmetry-allowed=1;packetization-mode=1;' + XG,
    'a=fmtp:104 profile-level-id=42001f;level-asymmetry-allowed=1;' + XG,
    'a=fmtp:108 profile-level-id=42e01f;level-asymmetry-allowed=1;packetization-mode=1;' + XG,
    'a=fmtp:114 profile-level-id=42e01f;level-asymmetry-allowed=1;' + XG,
    'a=fmtp:45 profile=0;level-idx=9;tier=0;' + XG,
    'a=fmtp:96 max-fs=12288;max-fr=60;' + XG,
    'a=fmtp:98 max-fs=12288;max-fr=60;' + XG,
  ]);
  assert.equal(ff.split(';' + XG).join(''), FIREFOX_VIDEO_ANSWER);
  assert.equal(RD.sdpFingerprint(ff), 'sha-256 57:E7:66:04:E1:CA:01:A8:AB:FE:32:F6:17:51:65:1C:58:5D:E1:3E:95:DD:1C:78:09:4D:86:9C:3E:07:AC:B1');

  // min (when given) sits between start and max; values are integers in kbit/s
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, { startKbps: 4000, minKbps: 500, maxKbps: 8000 }), 96),
    ['a=fmtp:96 x-google-start-bitrate=4000;x-google-min-bitrate=500;x-google-max-bitrate=8000']);
  // both m=video sections of a multi-section SDP; flexfec-03 is not a primary codec
  const multi = RD.sdpVideoBitrate(CHROME_MULTI_OFFER, HINTS).split('\r\n');
  assert.equal(multi.filter((l) => l === 'a=fmtp:96 ' + XG).length, 2);
  assert.ok(multi.includes('a=fmtp:53 repair-window=10000000'));
  assert.ok(multi.includes('a=fmtp:111 minptime=10;useinbandfec=1'), 'audio fmtp untouched');
});

test('sdpVideoBitrate: hints (ranges, rounding, start <= max, min <= start, nothing usable -> unchanged)', () => {
  const vp8 = (h) => {
    const out = RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, h);
    return out === CHROME_RECVONLY_ANSWER ? null : fmtpOf(out, 96)[0].slice('a=fmtp:96 '.length);
  };
  const S = (v) => 'x-google-start-bitrate=' + v, N = (v) => 'x-google-min-bitrate=' + v, M = (v) => 'x-google-max-bitrate=' + v;
  assert.equal(vp8({ startKbps: 6000 }), S(6000));
  assert.equal(vp8({ maxKbps: 50000 }), M(50000));
  assert.equal(vp8({ minKbps: 1500 }), N(1500));
  // start 100..50000, max 300..100000, min 30..start; out-of-range values are left out (never clamped)
  for (const [h, want] of [
    [{ startKbps: 100 }, S(100)], [{ startKbps: 99 }, null], [{ startKbps: 50000 }, S(50000)], [{ startKbps: 50001 }, null],
    [{ maxKbps: 300 }, M(300)], [{ maxKbps: 299 }, null], [{ maxKbps: 100000 }, M(100000)], [{ maxKbps: 100001 }, null],
    [{ minKbps: 30 }, N(30)], [{ minKbps: 29 }, null], [{ minKbps: 50000 }, N(50000)], [{ minKbps: 50001 }, null],
    [{ startKbps: 99, maxKbps: 50000 }, M(50000)], [{ startKbps: 6000, maxKbps: 1e9 }, S(6000)],
    [{ startKbps: 6000, minKbps: 6000 }, S(6000) + ';' + N(6000)], [{ startKbps: 6000, minKbps: 6001 }, S(6000)],
    [{ minKbps: 2000, maxKbps: 1000 }, M(1000)], [{ minKbps: 1000, maxKbps: 1000 }, N(1000) + ';' + M(1000)],
    // max < start lowers start to max; min is then checked against the lowered start
    [{ startKbps: 6000, maxKbps: 4000 }, S(4000) + ';' + M(4000)], [{ startKbps: 6000, minKbps: 5000, maxKbps: 4000 }, S(4000) + ';' + M(4000)],
    [{ startKbps: 50000, maxKbps: 300 }, S(300) + ';' + M(300)],
    // finite numbers are rounded; anything else is unusable
    [{ startKbps: 6000.4, maxKbps: 49999.5 }, S(6000) + ';' + M(50000)], [{ startKbps: 99.5 }, S(100)], [{ startKbps: 99.4 }, null],
  ]) {
    assert.equal(vp8(h), want, JSON.stringify(h));
  }
  for (const bad of [undefined, null, NaN, Infinity, -Infinity, '6000', true, {}, [6000]]) {
    assert.equal(vp8({ startKbps: bad, maxKbps: bad, minKbps: bad }), null, String(bad));
    assert.equal(vp8({ startKbps: bad, maxKbps: 50000 }), M(50000), String(bad));
  }
  for (const h of [undefined, null, {}, [], 'x', 6000, true, { start: 6000, max: 50000 }, { startKbps: 0, maxKbps: 0, minKbps: 0 }]) {
    assert.equal(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, h), CHROME_RECVONLY_ANSWER, JSON.stringify(h));
  }
});

test('sdpVideoBitrate: replaces x-google values, never duplicates; scope (port 0, audio, unlisted / ambiguous payload types)', () => {
  const ORIG = 'a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f';
  const messy = CHROME_RECVONLY_ANSWER.replace(ORIG, 'a=fmtp:102 x-google-max-bitrate=1000;level-asymmetry-allowed=1; X-Google-Min-Bitrate = 50 ;' +
    'packetization-mode=1;;x-google-max-quantization=56;profile-level-id=42001f;x-google-start-bitrate;');
  assert.notEqual(messy, CHROME_RECVONLY_ANSWER);
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(messy, HINTS), 102),
    ['a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;x-google-max-quantization=56;profile-level-id=42001f;' + XG]);
  // an x-google-min-bitrate already there goes away even when no min is given (only the host's hints remain)
  const withMin = RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, { startKbps: 300, minKbps: 100, maxKbps: 2000 });
  assert.equal(RD.sdpVideoBitrate(withMin, HINTS), RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, HINTS));
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, HINTS), { maxKbps: 8000 }), 96), ['a=fmtp:96 x-google-max-bitrate=8000']);

  // port 0 (rejected / disabled) m=video sections are untouched; the other one is changed
  const i2 = CHROME_MULTI_OFFER.lastIndexOf('m=video 9 ');
  const port0 = CHROME_MULTI_OFFER.slice(0, i2) + 'm=video 0 ' + CHROME_MULTI_OFFER.slice(i2 + 'm=video 9 '.length);
  const p0 = RD.sdpVideoBitrate(port0, HINTS);
  assert.equal(p0.slice(p0.lastIndexOf('m=video 0 ')), port0.slice(port0.lastIndexOf('m=video 0 ')));
  assert.notEqual(p0.slice(0, p0.lastIndexOf('m=video 0 ')), port0.slice(0, port0.lastIndexOf('m=video 0 ')));
  const allPort0 = CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video 0 ');
  assert.equal(RD.sdpVideoBitrate(allPort0, HINTS), allPort0);
  assert.equal(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video 00 '), HINTS), CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video 00 '));
  const badPort = CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video x ');
  assert.equal(RD.sdpVideoBitrate(badPort, HINTS), badPort);
  assert.notEqual(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video 9/2 '), HINTS), CHROME_RECVONLY_ANSWER.replace('m=video 9 ', 'm=video 9/2 '));
  // audio-only SDPs and the audio sections of mixed SDPs are untouched
  for (const sdp of [CHROME_AUDIO_OFFER, CHROME_AUDIO_ANSWER, FIREFOX_AUDIO_OFFER, FIREFOX_AUDIO_ANSWER]) assert.equal(RD.sdpVideoBitrate(sdp, HINTS), sdp);
  // a payload type missing from the m= line, or with two a=rtpmap lines, is left alone
  const unlisted = CHROME_RECVONLY_ANSWER.replace('a=rtpmap:96 VP8/90000\r\n', 'a=rtpmap:96 VP8/90000\r\na=rtpmap:35 VP8/90000\r\n');
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(unlisted, HINTS), 35), []);
  const twice = CHROME_RECVONLY_ANSWER.replace('a=rtpmap:96 VP8/90000\r\n', 'a=rtpmap:96 VP8/90000\r\na=rtpmap:96 rtx/90000\r\n');
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(twice, HINTS), 96), []);
  assert.equal(fmtpOf(RD.sdpVideoBitrate(twice, HINTS), 102).length, 1);
  // codec names are case-insensitive
  const lower = CHROME_RECVONLY_ANSWER.replace('a=rtpmap:96 VP8/90000', 'a=rtpmap:96 vp8/90000');
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(lower, HINTS), 96), ['a=fmtp:96 ' + XG]);
});

test('sdpVideoBitrate: fail-safe (non-strings, mixed line endings, guarded lines, errors return the input)', () => {
  for (const v of [undefined, null, 5, true, '']) assert.equal(RD.sdpVideoBitrate(v, HINTS), v);
  const obj = { sdp: CHROME_RECVONLY_ANSWER }, arr = [CHROME_RECVONLY_ANSWER];
  assert.equal(RD.sdpVideoBitrate(obj, HINTS), obj);
  assert.equal(RD.sdpVideoBitrate(arr, HINTS), arr);
  assert.equal(RD.sdpVideoBitrate('not an sdp', HINTS), 'not an sdp');
  // mixed line endings: not browser output, left alone
  const mixed = CHROME_RECVONLY_ANSWER.replace('a=rtpmap:96 VP8/90000\r\n', 'a=rtpmap:96 VP8/90000\n');
  assert.equal(RD.sdpVideoBitrate(mixed, HINTS), mixed);
  const lfCr = CHROME_RECVONLY_ANSWER.replace(/\r\n/g, '\n').replace('a=mid:0\n', 'a=mid:0\r');
  assert.equal(RD.sdpVideoBitrate(lfCr, HINTS), lfCr);
  // a change that would touch a guarded line (anything mentioning "fingerprint", a=setup, a=ice-*, ...) returns the input
  const sneaky = CHROME_RECVONLY_ANSWER.replace('a=fmtp:102 level-asymmetry-allowed=1', 'a=fmtp:102 fingerprint=1;level-asymmetry-allowed=1');
  assert.equal(RD.sdpVideoBitrate(sneaky, HINTS), sneaky);
  const sneaky2 = CHROME_RECVONLY_ANSWER.replace('a=fmtp:45 level-idx=5', 'a=fmtp:45 x=a=fingerprint:sha-256 00;level-idx=5');
  assert.equal(RD.sdpVideoBitrate(sneaky2, HINTS), sneaky2);
  // any exception -> the input
  const throwing = { get startKbps() { throw new Error('boom'); }, maxKbps: 50000 };
  assert.equal(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, throwing), CHROME_RECVONLY_ANSWER);
  const proxy = new Proxy({}, { get() { throw new Error('boom'); } });
  assert.equal(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, proxy), CHROME_RECVONLY_ANSWER);
});

test('sdpVideoBitrate: invariants on every fixture x hints (only video a=fmtp changes, DTLS/ICE lines identical, EOL kept, idempotent)', () => {
  const FIXTURES = { ...VIDEO_FIXTURES(), CHROME_RECVONLY_ANSWER, FIREFOX_VIDEO_ANSWER, CHROME_AUDIO_ANSWER, FIREFOX_AUDIO_ANSWER };
  const CASES = [
    [HINTS, XG],
    [RD.videoBitrateHints(1500), 'x-google-start-bitrate=1500;x-google-max-bitrate=50000'],
    [{ startKbps: 300, minKbps: 100, maxKbps: 2000 }, 'x-google-start-bitrate=300;x-google-min-bitrate=100;x-google-max-bitrate=2000'],
    [{ maxKbps: 100000 }, 'x-google-max-bitrate=100000'],
    [{ minKbps: 30 }, 'x-google-min-bitrate=30'],
  ];
  let changed = 0;
  for (const [name, sdp] of Object.entries(FIXTURES)) {
    for (const [h, xg] of CASES) {
      const out = RD.sdpVideoBitrate(sdp, h);
      if (out !== sdp) changed++;
      checkBitrate(name, sdp, out, xg);
      assert.equal(RD.sdpVideoBitrate(out, h), out, name + ' idempotent');
      const lf = sdp.replace(/\r\n/g, '\n');
      const outLf = RD.sdpVideoBitrate(lf, h);
      checkBitrate(name + ' (LF)', lf, outLf, xg);
      assert.equal(outLf, out.replace(/\r\n/g, '\n'), name + ' LF == CRLF result');
      const noEol = sdp.slice(0, -2);
      assert.equal(RD.sdpVideoBitrate(noEol, h), out.slice(0, -2), name + ' without a trailing EOL');
      // commutes with the other munging steps
      assert.equal(RD.sdpVideoBitrate(RD.sdpPreferVideoCodec(sdp, 'auto'), h), RD.sdpPreferVideoCodec(out, 'auto'));
      assert.equal(RD.sdpVideoBitrate(RD.sdpTuneOpus(sdp), h), RD.sdpTuneOpus(out));
    }
  }
  assert.equal(changed, (Object.keys(FIXTURES).length - 4) * CASES.length, 'every fixture with a video section changes');
});

test('videoBitrateHints: host policy start = min(6000, br), max 50000, never a min', () => {
  assert.equal(RD.VIDEO_START_KBPS, 6000);
  assert.equal(RD.VIDEO_BWE_MAX_KBPS, 50000);
  for (const [br, start] of [[12000, 6000], [1500, 1500], [4000, 4000], [50000, 6000], [6000, 6000], [6001, 6000], [8000, 6000],
    [300, 300], [100, 300], [0, 300], [-5, 300], [1e9, 6000], [1499.6, 1500], [2999.4, 2999],
    [NaN, 6000], ['x', 6000], ['4000', 6000], [undefined, 6000], [null, 6000], [Infinity, 6000], [-Infinity, 6000], [{}, 6000], [[1500], 6000]]) {
    const h = RD.videoBitrateHints(br);
    assert.deepEqual(h, { startKbps: start, maxKbps: 50000 }, String(br));
    assert.deepEqual(Object.keys(h), ['startKbps', 'maxKbps']);
  }
  assert.equal(RD.videoBitrateHints(12000).minKbps, undefined);
  assert.notEqual(RD.videoBitrateHints(12000), RD.videoBitrateHints(12000), 'a fresh object every call');
  // the 'Data saver' (1500) and 'Low bandwidth' (4000) presets start at their own rate
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, RD.videoBitrateHints(1500)), 96), ['a=fmtp:96 x-google-start-bitrate=1500;x-google-max-bitrate=50000']);
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, RD.videoBitrateHints(4000)), 96), ['a=fmtp:96 x-google-start-bitrate=4000;x-google-max-bitrate=50000']);
  assert.deepEqual(fmtpOf(RD.sdpVideoBitrate(CHROME_RECVONLY_ANSWER, RD.videoBitrateHints()), 96), ['a=fmtp:96 ' + XG]);
});

// =============================================================================================
// DTLS binding (SPEC section 3, protocol v2): certificates, fingerprints, proofs
// =============================================================================================
const FPC = VECTORS.fingerprintCases;
const FP_RE = /^sha-256 [0-9A-F]{2}(?::[0-9A-F]{2}){31}$/;
const fpHex = (label, alg = 'sha256') => nodeCrypto.createHash(alg).update(label).digest('hex').toUpperCase().match(/../g).join(':');
const FP_V = 'sha-256 ' + fpHex('viewer'), FP_H = 'sha-256 ' + fpHex('host'), FP_R = 'sha-256 ' + fpHex('relay');
const fpLine = (fp) => 'a=fingerprint:' + fp;
const sdpWith = (...lines) => 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n' +
  lines.map((l) => l + '\r\n').join('') + 'a=setup:actpass\r\na=mid:0\r\n';
const flush = () => new Promise((r) => setImmediate(r));

// Minimal RTCPeerConnection stand-in: descriptions, signalingState, add/removeEventListener. Assigning
// any on* handler throws (SPEC section 2: PeerJS owns them).
function fakePc(init = {}) {
  const listeners = new Map();
  const pc = {
    signalingState: 'stable', connectionState: 'new', localDescription: null, remoteDescription: null,
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
    removeEventListener(type, fn) { if (listeners.has(type)) listeners.get(type).delete(fn); },
    fire(type) { for (const fn of [...(listeners.get(type) || [])]) fn({ type }); },
    count(type) { return listeners.has(type) ? listeners.get(type).size : 0; },
  };
  for (const h of ['onsignalingstatechange', 'onconnectionstatechange', 'onicecandidate', 'ontrack', 'ondatachannel']) {
    Object.defineProperty(pc, h, { get() { return null; }, set() { throw new Error('assigned ' + h); } });
  }
  return Object.assign(pc, init);
}
const desc = (type, fp) => ({ type, sdp: sdpWith(fpLine(fp)) });

test('snapVideoScale: within 10 % of 2 becomes exactly 2, everything else is unchanged', () => {
  for (const h of [1964, 2160, 2234, 2100, 2360]) assert.equal(RD.snapVideoScale(h / 1080), 2, h + ' lines at 1080p'); // Mac and 4K screens
  for (const sc of [1.8182, 1.9, 2, 2.1, 2.2]) assert.equal(RD.snapVideoScale(sc), 2, String(sc));
  for (const sc of [1, 1.25, 1.5, 1600 / 1080, 1.8, 2.25, 2.5, 3, 4, 8, 0.5]) assert.equal(RD.snapVideoScale(sc), sc, String(sc));
  for (const bad of [0, -2, NaN, Infinity, undefined, null, '2']) assert.ok(Object.is(RD.snapVideoScale(bad), bad), String(bad));
});

test('vectors.json: protocol v2 proof cases and fingerprintCases are complete', () => {
  assert.equal(VECTORS.channelBinding, undefined, 'the round-1 proposal is gone');
  assert.match(VECTORS.hostProof, /^HMAC-SHA256\(authKey, "rd2\|host\|" \+ vn/);
  assert.match(VECTORS.viewerProof, /^HMAC-SHA256\(authKey, "rd2\|viewer\|" \+ vn/);
  assert.ok(Array.isArray(FPC) && FPC.length >= 25);
  assert.ok(FPC.filter((c) => c.fp === null).length >= 10);
  assert.ok(FPC.filter((c) => typeof c.fp === 'string').length >= 8);
  for (const c of FPC) {
    assert.equal(typeof c.name, 'string');
    assert.equal(typeof c.sdp, 'string');
    assert.ok(c.fp === null || FP_RE.test(c.fp), c.name);
  }
  assert.equal(new Set(FPC.map((c) => c.name)).size, FPC.length, 'unique names');
});

test('sdpFingerprint: vectors (real Chrome 158 SDPs and edge cases)', () => {
  for (const c of FPC) assert.equal(RD.sdpFingerprint(c.sdp), c.fp, c.name);
});

const REAL_SDP_FPS = () => [
  // media level in every m-section (Chrome), session level (Firefox), repeated lines (Chrome multi, Safari-style)
  [CHROME_VIDEO_OFFER, 'A1:59:A7:96:98:AC:F7:EF:2B:AE:4C:2D:8B:DE:5A:93:F8:32:9F:C7:E8:E7:0C:F2:1D:49:B4:C5:45:EC:70:95'],
  [CHROME_VIDEO_ANSWER, 'A0:AD:C7:F4:6E:C3:B0:AF:39:97:13:DA:22:C0:42:47:DE:28:E2:90:70:90:84:37:DD:F2:5A:2E:62:27:BF:C3'],
  [CHROME_AUDIO_OFFER, 'A8:F2:F6:E7:A3:29:C2:0F:43:CF:DD:00:2B:59:93:D1:60:D3:93:44:97:49:7C:88:3B:C2:EB:36:B1:B7:56:6A'],
  [CHROME_AUDIO_ANSWER, '56:AA:DB:7D:5E:7E:74:94:EB:0C:09:77:79:D3:85:2C:79:76:DD:09:3F:B5:E8:6A:58:2E:DE:97:04:9D:39:E2'],
  [CHROME_MULTI_OFFER, 'F5:A0:D8:28:4F:86:A9:73:36:B8:15:30:A1:16:DE:9C:66:20:A5:64:F0:97:7B:EF:04:0C:4B:DE:0F:A7:83:62'],
  [FIREFOX_VIDEO_OFFER, '63:B1:CC:83:99:E3:DD:08:7E:80:47:95:61:52:AA:C9:3B:8E:37:BE:9D:63:BB:91:D5:39:36:B4:21:6C:8A:6F'],
  [FIREFOX_AUDIO_OFFER, 'C7:F6:F2:5F:ED:53:27:53:52:82:36:BF:CC:78:7D:8F:83:0B:9A:5B:CF:45:06:FA:59:DB:B4:5F:0F:93:81:D0'],
  [FIREFOX_AUDIO_ANSWER, '5C:ED:8D:5B:C6:06:66:25:AD:2C:33:70:89:1D:F0:4D:9E:A2:F4:9F:0C:BE:18:CF:B5:9F:5C:DD:8A:CB:77:88'],
  [SAFARI_OFFER, '5B:1C:7E:0A:9D:33:41:6F:2C:88:B4:10:E2:75:3A:C9:0F:64:D1:28:5E:93:A7:4B:16:CE:02:F8:39:6D:B0:71'],
].map(([sdp, hexFp]) => [sdp, 'sha-256 ' + hexFp]);

test('sdpFingerprint: browser SDP fixtures, any line ending, session or media level', () => {
  for (const [sdp, fp] of REAL_SDP_FPS()) {
    assert.equal(RD.sdpFingerprint(sdp), fp);
    assert.equal(RD.sdpFingerprint(sdp.replace(/\r\n/g, '\n')), fp, 'LF');
    assert.equal(RD.sdpFingerprint(sdp.replace(/\r\n/g, '\r')), fp, 'CR');
    assert.equal(RD.sdpFingerprint(sdp.replace(/\r\n/g, ' \r\n')), fp, 'trailing blanks');
  }
  assert.equal(RD.sdpFingerprint(NO_H264_OFFER), null, 'SDP without a fingerprint');
  for (const v of [undefined, null, 42, {}, [], true, '', 'v=0\r\n', new String(sdpWith(fpLine(FP_H)))]) {
    assert.equal(RD.sdpFingerprint(v), null, String(v));
  }
  assert.equal(RD.sdpFingerprint(sdpWith(fpLine(FP_H))), FP_H);
  assert.equal(RD.sdpFingerprint(fpLine(FP_H)), FP_H, 'a bare attribute line');
  assert.equal(RD.sdpFingerprint(sdpWith(...Array(50).fill(fpLine(FP_H)))), FP_H, 'many identical lines');
  const hex = FP_H.slice(8);
  for (const bad of ['a=fingerprint:', 'a=fingerprint:sha-256', 'a=fingerprint: ' + hex, 'a=fingerprint:sha-256 ' + hex + ':',
    'a=fingerprint:sha-256 :' + hex, 'a=fingerprint:sha-256 ' + hex.replace(/:/g, ' '), 'a=fingerprint:sha-256 ' + hex.replace(/:/, '::'),
    'a=fingerprint:sha-256 ' + hex.slice(1), 'a=fingerprint:sha 256 ' + hex, 'a=fingerprint:sha|256 ' + hex, 'a=fingerprint:sha-256|' + hex,
    'a=fingerprint:' + 'x'.repeat(33) + ' ' + hex, 'a=fingerprint:sha-256 ' + hex + ' extra', 'a=fingerprint:sha-256 ' + hex + ',' + hex,
    'a=fingerprint:sha-256 ' + hex.replace('A', 'А'), 'a=x-fingerprint:sha-256 ' + hex, 'a=fingerprints:sha-256 ' + hex,
    'x=fingerprint:sha-256 ' + hex, 'a=fingerprint:md5 ' + fpHex('x', 'md5'), 'a=fingerprint:sha-512 ' + fpHex('x', 'sha512')]) {
    assert.equal(RD.sdpFingerprint(sdpWith(bad)), null, bad);
    assert.equal(RD.sdpFingerprint(sdpWith(fpLine(FP_H), bad)), null, 'next to a good line: ' + bad);
  }
});

test('sdpFingerprint: one more fingerprint line anywhere (other value or other hash function) fails closed', () => {
  const sha1 = 'sha-1 ' + fpHex('relay', 'sha1'), sha384 = 'sha-384 ' + fpHex('relay', 'sha384');
  for (const [sdp, fp] of REAL_SDP_FPS().slice(0, 9)) {
    const lines = sdp.split('\r\n');
    const step = lines.length > 60 ? 7 : 1;
    for (let i = 1; i < lines.length; i += step) {
      const ins = (line) => lines.slice(0, i).concat(line, lines.slice(i)).join('\r\n');
      assert.equal(RD.sdpFingerprint(ins(fpLine(FP_R))), null, 'other sha-256 at line ' + i);
      assert.equal(RD.sdpFingerprint(ins(fpLine(sha1))), null, 'sha-1 at line ' + i);
      assert.equal(RD.sdpFingerprint(ins(fpLine(sha384))), null, 'sha-384 at line ' + i);
      assert.equal(RD.sdpFingerprint(ins('a=FINGERPRINT:' + FP_R)), null, 'upper-case attribute at line ' + i);
      assert.equal(RD.sdpFingerprint(ins('a=fingerprint:SHA-256 ' + fp.slice(8).toLowerCase())), fp, 'same value again at line ' + i);
    }
  }
});

test('pcFingerprints: local/remote descriptions, null-safe, current/pending/effective must agree', () => {
  const V = desc('offer', FP_V), H = desc('answer', FP_H);
  assert.deepEqual(RD.pcFingerprints({ localDescription: V, remoteDescription: H }), { local: FP_V, remote: FP_H });
  assert.deepEqual(RD.pcFingerprints({ localDescription: H, remoteDescription: V }), { local: FP_H, remote: FP_V });
  assert.deepEqual(RD.pcFingerprints({ currentLocalDescription: V, pendingLocalDescription: null, localDescription: V,
    currentRemoteDescription: H, pendingRemoteDescription: null, remoteDescription: H }), { local: FP_V, remote: FP_H });
  assert.deepEqual(RD.pcFingerprints({ localDescription: V, remoteDescription: null }), { local: FP_V, remote: null });
  assert.deepEqual(RD.pcFingerprints({ pendingLocalDescription: V, localDescription: V }), { local: FP_V, remote: null });
  // a renegotiation never changes a certificate: current vs pending disagreement -> null for that side
  assert.deepEqual(RD.pcFingerprints({ currentLocalDescription: V, localDescription: V,
    currentRemoteDescription: H, pendingRemoteDescription: desc('offer', FP_R), remoteDescription: desc('offer', FP_R) }), { local: FP_V, remote: null });
  assert.deepEqual(RD.pcFingerprints({ currentLocalDescription: desc('offer', FP_R), localDescription: V, remoteDescription: H }), { local: null, remote: FP_H });
  // the real Chrome 158 ctl pair (viewer = offerer)
  const offer = FPC[0], answer = FPC[1];
  assert.deepEqual(RD.pcFingerprints({ localDescription: { type: 'offer', sdp: offer.sdp }, remoteDescription: { type: 'answer', sdp: answer.sdp } }),
    { local: offer.fp, remote: answer.fp });
  // unusable descriptions
  const twoFps = { type: 'answer', sdp: sdpWith(fpLine(FP_H), fpLine(FP_R)) };
  assert.deepEqual(RD.pcFingerprints({ localDescription: V, remoteDescription: twoFps }), { local: FP_V, remote: null });
  assert.deepEqual(RD.pcFingerprints({ localDescription: { type: 'offer', sdp: '' }, remoteDescription: { sdp: 5 } }), { local: null, remote: null });
  assert.deepEqual(RD.pcFingerprints({ localDescription: 'v=0', remoteDescription: {} }), { local: null, remote: null });
  for (const pc of [null, undefined, 0, 'pc', {}, []]) assert.deepEqual(RD.pcFingerprints(pc), { local: null, remote: null });
  const throwing = { remoteDescription: H };
  Object.defineProperty(throwing, 'localDescription', { get() { throw new Error('closed'); } });
  Object.defineProperty(throwing, 'currentRemoteDescription', { get() { throw new Error('closed'); } });
  assert.deepEqual(RD.pcFingerprints(throwing), { local: null, remote: null });
});

test('fingerprintsMatch: only identical canonical fingerprints', () => {
  assert.equal(RD.fingerprintsMatch(FP_H, FP_H), true);
  assert.equal(RD.fingerprintsMatch(FP_H, 'sha-256 ' + FP_H.slice(8)), true);
  assert.equal(RD.fingerprintsMatch(FP_H, FP_V), false);
  assert.equal(RD.fingerprintsMatch(FP_H, FP_H.toLowerCase()), false);
  assert.equal(RD.fingerprintsMatch(FP_H.toLowerCase(), FP_H.toLowerCase()), false, 'only canonical values');
  assert.equal(RD.fingerprintsMatch(FP_H + ' ', FP_H + ' '), false);
  assert.equal(RD.fingerprintsMatch(FP_H + ',' + FP_V, FP_H + ',' + FP_V), false);
  assert.equal(RD.fingerprintsMatch('sha-1 ' + fpHex('x', 'sha1'), 'sha-1 ' + fpHex('x', 'sha1')), false);
  for (const v of [null, undefined, '', 0, {}, [FP_H], new String(FP_H)]) {
    assert.equal(RD.fingerprintsMatch(v, v), false, String(v));
    assert.equal(RD.fingerprintsMatch(FP_H, v), false);
    assert.equal(RD.fingerprintsMatch(v, FP_H), false);
  }
  const pc = RD.pcFingerprints({ localDescription: { sdp: FPC[0].sdp }, remoteDescription: { sdp: FPC[1].sdp } });
  assert.equal(RD.fingerprintsMatch(pc.local, FPC[0].fp), true);
  assert.equal(RD.fingerprintsMatch(pc.remote, null), false);
});

test('waitForFingerprints: resolves at once, on signalingstatechange, or by polling; cleans up', async () => {
  // already negotiated
  let pc = fakePc({ localDescription: desc('answer', FP_H), remoteDescription: desc('offer', FP_V) });
  assert.deepEqual(await RD.waitForFingerprints(pc, 1000), { local: FP_H, remote: FP_V });
  assert.equal(pc.count('signalingstatechange'), 0, 'listener removed');
  // caller side: local offer first, the answer arrives later (event-driven, well before the 100 ms poll)
  pc = fakePc({ signalingState: 'have-local-offer', localDescription: desc('offer', FP_V) });
  let result = null;
  const p = RD.waitForFingerprints(pc, 5000).then((r) => { result = r; });
  await flush();
  assert.equal(result, null);
  assert.equal(pc.count('signalingstatechange'), 1);
  pc.remoteDescription = desc('answer', FP_H);
  pc.signalingState = 'stable';
  pc.fire('signalingstatechange');
  await flush();
  assert.deepEqual(result, { local: FP_V, remote: FP_H });
  await p;
  assert.equal(pc.count('signalingstatechange'), 0);
  // answerer side (have-remote-offer -> stable), no event support at all: polling finds it
  pc = { signalingState: 'have-remote-offer', remoteDescription: desc('offer', FP_H), localDescription: null };
  const t0 = Date.now();
  const p2 = RD.waitForFingerprints(pc, 5000);
  setTimeout(() => { pc.localDescription = desc('answer', FP_V); pc.signalingState = 'stable'; }, 30);
  assert.deepEqual(await p2, { local: FP_V, remote: FP_H });
  assert.ok(Date.now() - t0 < 2000);
  // the real Chrome ctl SDP pair
  pc = fakePc({ localDescription: { type: 'offer', sdp: FPC[0].sdp }, remoteDescription: { type: 'answer', sdp: FPC[1].sdp } });
  assert.deepEqual(await RD.waitForFingerprints(pc), { local: FPC[0].fp, remote: FPC[1].fp });
  // a pending (have-remote-offer) remote description that disagrees with the current one is not accepted early
  pc = fakePc({ signalingState: 'have-remote-offer', localDescription: desc('answer', FP_H), currentLocalDescription: desc('answer', FP_H),
    currentRemoteDescription: desc('offer', FP_V), pendingRemoteDescription: desc('offer', FP_R), remoteDescription: desc('offer', FP_R) });
  await assert.rejects(RD.waitForFingerprints(pc, 250), /timed out/);
});

test('waitForFingerprints: only FINAL descriptions count (pranswer / pending states never resolve)', async () => {
  // Attack: the signalling server delivers the genuine peer's answer as a 'pranswer' (both descriptions
  // carry usable fingerprints) and later a different final answer. Nothing may resolve before 'stable',
  // and the value returned is the FINAL remote fingerprint.
  let pc = fakePc({ signalingState: 'have-remote-pranswer', localDescription: desc('offer', FP_V),
    pendingLocalDescription: desc('offer', FP_V), remoteDescription: desc('pranswer', FP_H), pendingRemoteDescription: desc('pranswer', FP_H) });
  let result = null;
  const p = RD.waitForFingerprints(pc, 5000).then((r) => { result = r; });
  await new Promise((r) => setTimeout(r, 250));
  assert.equal(result, null, 'a provisional answer must not satisfy the check');
  pc.pendingLocalDescription = null; pc.pendingRemoteDescription = null;
  pc.currentLocalDescription = desc('offer', FP_V);
  pc.remoteDescription = desc('answer', FP_R); pc.currentRemoteDescription = desc('answer', FP_R);
  pc.signalingState = 'stable';
  pc.fire('signalingstatechange');
  await p;
  assert.deepEqual(result, { local: FP_V, remote: FP_R }, 'the final answer decides');
  // every non-final state with readable fingerprints on both sides times out instead of resolving
  for (const state of ['have-local-offer', 'have-remote-offer', 'have-local-pranswer', 'have-remote-pranswer']) {
    pc = fakePc({ signalingState: state, localDescription: desc('offer', FP_V), remoteDescription: desc('answer', FP_H) });
    await assert.rejects(RD.waitForFingerprints(pc, 120), /timed out/, state);
  }
  // a fresh pc is 'stable' with no descriptions (e.g. right after peer.call()): keep waiting
  pc = fakePc({ signalingState: 'stable' });
  const p3 = RD.waitForFingerprints(pc, 5000);
  setTimeout(() => {
    pc.signalingState = 'have-local-offer'; pc.localDescription = desc('offer', FP_H); pc.fire('signalingstatechange');
    setTimeout(() => { pc.remoteDescription = desc('answer', FP_V); pc.signalingState = 'stable'; pc.fire('signalingstatechange'); }, 30);
  }, 30);
  assert.deepEqual(await p3, { local: FP_H, remote: FP_V });
});

test('waitForFingerprints: rejects on close, unusable fingerprints, timeout, bad input; never assigns pc.on*', async () => {
  // closed (pc.close() fires no event: found by polling)
  let pc = fakePc({ signalingState: 'have-local-offer', localDescription: desc('offer', FP_V) });
  const t0 = Date.now();
  const p = RD.waitForFingerprints(pc, 5000);
  setTimeout(() => { pc.signalingState = 'closed'; pc.connectionState = 'closed'; }, 20);
  await assert.rejects(p, /closed/);
  assert.ok(Date.now() - t0 < 2000);
  assert.equal(pc.count('signalingstatechange'), 0);
  pc = fakePc({ signalingState: 'closed', localDescription: desc('offer', FP_V), remoteDescription: desc('answer', FP_H) });
  await assert.rejects(RD.waitForFingerprints(pc, 1000), /closed/, 'closed wins even with fingerprints');
  pc = fakePc({ connectionState: 'closed', signalingState: 'have-local-offer', localDescription: desc('offer', FP_V) });
  await assert.rejects(RD.waitForFingerprints(pc, 1000), /closed/);
  // negotiation complete (stable, both descriptions) but a fingerprint is unusable: immediate rejection
  for (const remote of [{ type: 'answer', sdp: sdpWith(fpLine(FP_H), fpLine(FP_R)) }, { type: 'answer', sdp: sdpWith('a=setup:active') },
    { type: 'answer', sdp: sdpWith(fpLine('sha-1 ' + fpHex('h', 'sha1'))) }]) {
    pc = fakePc({ localDescription: desc('offer', FP_V), remoteDescription: remote });
    await assert.rejects(RD.waitForFingerprints(pc, 5000), /no usable DTLS fingerprint/);
  }
  // nothing happens: timeout
  pc = fakePc({ signalingState: 'have-local-offer', localDescription: desc('offer', FP_V) });
  const t1 = Date.now();
  await assert.rejects(RD.waitForFingerprints(pc, 120), /timed out/);
  assert.ok(Date.now() - t1 >= 100);
  assert.equal(pc.count('signalingstatechange'), 0);
  // the event fires after the promise settled: harmless
  pc.remoteDescription = desc('answer', FP_H);
  pc.fire('signalingstatechange');
  // not a peer connection
  for (const bad of [null, undefined, 42, 'pc']) await assert.rejects(RD.waitForFingerprints(bad, 100), /not an RTCPeerConnection/);
  // default timeout (10 s) when timeoutMs is missing or invalid; huge values are capped for setTimeout
  const savedSetTimeout = globalThis.setTimeout;
  const delays = [];
  globalThis.setTimeout = (fn, ms, ...rest) => { delays.push(ms); return savedSetTimeout(fn, 0, ...rest); };
  try {
    for (const ms of [undefined, null, 0, -5, NaN, '500', Infinity, 1e12]) {
      pc = fakePc({ signalingState: 'have-local-offer', localDescription: desc('offer', FP_V) });
      await assert.rejects(RD.waitForFingerprints(pc, ms), /timed out/);
    }
  } finally {
    globalThis.setTimeout = savedSetTimeout;
  }
  assert.deepEqual(delays, [10000, 10000, 10000, 10000, 10000, 10000, 10000, 0x7fffffff]);
});

test('hostProof / viewerProof: protocol v2 vectors, both crypto paths, exact message', async () => {
  for (const c of VECTORS.cases) {
    const key = RD.fromHex(c.authKeyHex);
    const tail = [c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp].join('|');
    assert.equal(RD._internal.proofMessage('host', c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp), 'rd2|host|' + tail);
    assert.equal(RD._internal.proofMessage('viewer', c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp), 'rd2|viewer|' + tail);
    assert.equal(nodeCrypto.createHmac('sha256', key).update('rd2|host|' + tail).digest('hex'), c.hostProof);
    assert.equal(nodeCrypto.createHmac('sha256', key).update('rd2|viewer|' + tail).digest('hex'), c.viewerProof);
    for (const opts of [undefined, PURE]) {
      assert.equal(await RD.hostProof(key, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp, opts), c.hostProof);
      assert.equal(await RD.viewerProof(key, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp, opts), c.viewerProof);
    }
    // key as ArrayBuffer / plain byte array
    assert.equal(await RD.hostProof(key.buffer.slice(0), c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp), c.hostProof);
    assert.equal(await RD.viewerProof(Array.from(key), c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp, PURE), c.viewerProof);
    assert.notEqual(c.hostProof, c.viewerProof);
  }
  // end to end with the real Chrome 158 ctl SDPs: viewer = offerer (local), host = answerer (local)
  const c0 = VECTORS.cases[0], key0 = RD.fromHex(c0.authKeyHex);
  const viewerSide = RD.pcFingerprints({ localDescription: { sdp: FPC[0].sdp }, remoteDescription: { sdp: FPC[1].sdp } });
  const hostSide = RD.pcFingerprints({ localDescription: { sdp: FPC[1].sdp }, remoteDescription: { sdp: FPC[0].sdp } });
  assert.deepEqual([viewerSide.local, viewerSide.remote], [c0.viewerFp, c0.hostFp]);
  assert.deepEqual([hostSide.remote, hostSide.local], [c0.viewerFp, c0.hostFp]);
  assert.equal(await RD.hostProof(key0, c0.vn, c0.hn, c0.viewerId, c0.hostId, hostSide.remote, hostSide.local), c0.hostProof);
  assert.equal(await RD.hostProof(key0, c0.vn, c0.hn, c0.viewerId, c0.hostId, viewerSide.local, viewerSide.remote), c0.hostProof);
  assert.equal(await RD.viewerProof(key0, c0.vn, c0.hn, c0.viewerId, c0.hostId, viewerSide.local, viewerSide.remote), c0.viewerProof);
});

test('hostProof / viewerProof: every input matters; a relay cannot make the proofs verify', async () => {
  const c = VECTORS.cases[0], key = RD.fromHex(c.authKeyHex);
  const args = [key, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp];
  const base = await RD.hostProof(...args);
  const variants = [
    [RD.fromHex(VECTORS.cases[1].authKeyHex)], [, RD.randomHex(16)], [, , RD.randomHex(16)], [, c.hn, c.vn], [, , , c.viewerId + 'x'],
    [, , , , c.hostId.replace(/.$/, '0')], [, , , , , c.hostFp, c.viewerFp], [, , , , , FP_R], [, , , , , , FP_R],
  ];
  const seen = new Set([base, await RD.viewerProof(...args)]);
  for (const v of variants) {
    const a = args.slice();
    v.forEach((x, i) => { if (x !== undefined) a[i] = x; });
    const p = await RD.hostProof(...a);
    assert.ok(!seen.has(p), JSON.stringify(v));
    seen.add(p);
  }
  // A signaling relay terminates DTLS on both legs with its own certificate R: the viewer binds (V, R) and the
  // host binds (R, H). With identical nonces and ids neither side's proof verifies on the other side.
  const sent = await RD.hostProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_R, FP_H);
  const expected = await RD.hostProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_V, FP_R);
  assert.equal(RD.safeEqual(sent, expected), false);
  const vpSent = await RD.viewerProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_V, FP_R);
  const vpExpected = await RD.viewerProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_R, FP_H);
  assert.equal(RD.safeEqual(vpSent, vpExpected), false);
  // the direct connection: both sides compute the same values
  assert.equal(await RD.viewerProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_V, FP_H),
    await RD.viewerProof(key, c.vn, c.hn, c.viewerId, c.hostId, FP_V, FP_H, PURE));
});

test('hostProof / viewerProof: exactly one (v2) form; invalid inputs reject', async () => {
  const c = VECTORS.cases[0], key = RD.fromHex(c.authKeyHex);
  const ok = [key, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp];
  for (const fn of [RD.hostProof, RD.viewerProof]) {
    assert.match(await fn(...ok), /^[0-9a-f]{64}$/);
    // round-1 forms are gone: (key, vn, hn, viewerId, hostId[, opts]) rejects
    await assert.rejects(fn(key, c.vn, c.hn, c.viewerId, c.hostId), /fingerprints/);
    await assert.rejects(fn(key, c.vn, c.hn, c.viewerId, c.hostId, PURE), /fingerprints/);
    await assert.rejects(fn(key, c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp), /fingerprints/);
    const bad = [
      [0, [undefined, null, '', c.authKeyHex, 'x'.repeat(32), key.slice(0, 16), new Uint8Array(33), new Uint8Array(0), {}, 42], /32-byte authKey/],
      [1, [undefined, null, '', c.vn.toUpperCase(), c.vn.slice(1), c.vn + '0', 'g'.repeat(32), 5], /nonces/],
      [2, [undefined, '', c.hn.toUpperCase(), c.hn + '|', ['x']], /nonces/],
      [3, [undefined, null, '', 'a|b', 'x'.repeat(257), 7, {}], /peer ids/],
      [4, [undefined, '', 'rdroid-x|y', 42], /peer ids/],
      [5, [undefined, null, '', c.viewerFp.toLowerCase(), c.viewerFp + '|', c.viewerFp + ',' + c.hostFp, 'sha-256', c.viewerFp.slice(0, -3),
        'sha-1 ' + fpHex('x', 'sha1'), ' ' + c.viewerFp, {}], /fingerprints/],
      [6, [undefined, null, '', c.hostFp.replace('sha-256', 'SHA-256'), c.hostFp + ' ', 42], /fingerprints/],
    ];
    for (const [i, values, re] of bad) {
      for (const v of values) {
        const a = ok.slice();
        a[i] = v;
        await assert.rejects(fn(...a), re, 'arg ' + i + ' = ' + String(v));
        await assert.rejects(fn(...a, PURE), re);
      }
    }
  }
  assert.throws(() => RD._internal.proofMessage('rt', c.vn, c.hn, c.viewerId, c.hostId, c.viewerFp, c.hostFp), /role/);
  assert.equal(RD._internal.proofMessage('viewer', c.vn, c.hn, 'x'.repeat(256), c.hostId, c.viewerFp, c.hostFp).length > 256, true);
  assert.equal(RD.proofMessage, undefined, 'no public proofMessage');
  assert.equal(RD.sdpFingerprints, undefined, 'no round-1 fingerprint lists');
});

test('peerOptions: with certificates the default ICE servers (or the custom ones)', () => {
  const ICE_DEFAULT = {
    iceServers: [
      { urls: 'stun:stun.l.google.com:19302' },
      { urls: ['turn:remotedesk.ctx.cl:3478?transport=udp', 'turn:remotedesk.ctx.cl:3478?transport=tcp'], username: 'remotedesk', credential: 'remotedesk-public-relay' },
    ],
    sdpSemantics: 'unified-plan',
  };
  const cert = { fake: 'RTCCertificate' };
  const certs = [cert];
  const o1 = RD.peerOptions({ certificates: certs });
  assert.deepEqual(o1, { debug: 0, config: Object.assign({}, ICE_DEFAULT, { certificates: [cert] }) });
  assert.equal(o1.config.certificates[0], cert, 'the very same RTCCertificate object');
  assert.notEqual(o1.config.certificates, certs, 'copied array');
  assert.deepEqual(RD.peerOptions({ iceServers: null, certificates: certs }), o1);
  assert.deepEqual(RD.peerOptions({ iceServers: undefined, certificates: certs, debug: 0 }), o1);
  // a fresh config every call (PeerJS keeps a reference; mutating one must not leak into the next)
  o1.config.iceServers.push({ urls: 'stun:evil.example' });
  o1.config.iceServers[0].urls = 'stun:changed.example';
  o1.config.iceServers[1].urls.push('turn:evil.example');
  assert.deepEqual(RD.peerOptions({ certificates: certs }).config.iceServers, ICE_DEFAULT.iceServers);
  const ice = [{ urls: 'stun:stun.example.org:3478' }];
  assert.deepEqual(RD.peerOptions({ iceServers: ice, certificates: certs }), { debug: 0, config: { iceServers: ice, certificates: [cert] } });
  assert.deepEqual(RD.peerOptions({ iceServers: [], certificates: certs }), { debug: 0, config: { iceServers: [], certificates: [cert] } });
  const ps = RD.parsePeerServer('http://127.0.0.1:9000/rd');
  assert.deepEqual(RD.peerOptions({ peerServer: ps, certificates: certs, debug: 1 }),
    { debug: 1, host: '127.0.0.1', port: 9000, path: '/rd', secure: false, key: 'peerjs', config: Object.assign({}, ICE_DEFAULT, { certificates: [cert] }) });
  // absent -> exactly the round-1 behaviour
  assert.deepEqual(RD.peerOptions({ certificates: null }), { debug: 0 });
  assert.deepEqual(RD.peerOptions({ certificates: undefined, iceServers: ice }), { debug: 0, config: { iceServers: ice } });
  for (const bad of [[], cert, 'x', 1, true, [null], [cert, undefined], ['cert'], [1]]) {
    assert.throws(() => RD.peerOptions({ certificates: bad }), TypeError, JSON.stringify(bad));
  }
});

test('generateCertificate: ECDSA P-256 only; null (never a rejection) when unsupported or failing', async () => {
  const had = Object.prototype.hasOwnProperty.call(globalThis, 'RTCPeerConnection');
  const saved = globalThis.RTCPeerConnection;
  const install = (impl) => {
    const calls = [];
    function FakePC() {}
    if (impl) FakePC.generateCertificate = (alg) => { calls.push(alg); return impl(alg); };
    globalThis.RTCPeerConnection = FakePC;
    return calls;
  };
  const ECDSA = { name: 'ECDSA', namedCurve: 'P-256' };
  try {
    delete globalThis.RTCPeerConnection;
    assert.equal(await RD.generateCertificate(), null, 'no WebRTC');
    globalThis.RTCPeerConnection = { generateCertificate: () => Promise.resolve({}) };
    assert.equal(await RD.generateCertificate(), null, 'not a constructor');
    install(null);
    assert.equal(await RD.generateCertificate(), null, 'no generateCertificate');
    const cert = { expires: Date.now() + 864e5, getFingerprints: () => [] };
    let calls = install(() => Promise.resolve(cert));
    assert.equal(await RD.generateCertificate(), cert);
    assert.deepEqual(calls, [ECDSA]);
    calls = install(() => cert);
    assert.equal(await RD.generateCertificate(), cert, 'a non-promise result is fine');
    for (const impl of [() => { throw new Error('NotSupportedError'); }, () => Promise.reject(new Error('NotSupportedError')),
      () => undefined, () => Promise.resolve(null), () => Promise.resolve('cert')]) {
      calls = install(impl);
      assert.equal(await RD.generateCertificate(), null);
      assert.deepEqual(calls, [ECDSA], 'no fallback algorithm');
    }
  } finally {
    if (had) globalThis.RTCPeerConnection = saved;
    else delete globalThis.RTCPeerConnection;
  }
});

// =============================================================================================
// Message validation (SPEC section 5)
// =============================================================================================
const VN = '0123456789abcdef0123456789abcdef';
const VP = 'a'.repeat(64);
const CID = 'fedcba98765432100123456789abcdef';
const HELLO = { t: 'hello', v: 2, vn: VN, cid: CID };
const V = (m, ch = 'ctl', authed = true) => RD.validateViewerMessage(m, ch, authed);

test('validateViewerMessage: handshake (pre-auth) rules, protocol v2 hello', () => {
  assert.deepEqual(V(HELLO, 'ctl', false), HELLO);
  assert.notEqual(V(HELLO, 'ctl', false), HELLO);
  assert.deepEqual(V({ ...HELLO, name: '  Bob\u0007 ', junk: 1 }, 'ctl', false), { ...HELLO, name: 'Bob' });
  assert.deepEqual(V({ ...HELLO, name: 'x'.repeat(50) }, 'ctl', false).name, 'x'.repeat(32));
  assert.deepEqual(V({ ...HELLO, name: 42 }, 'ctl', false), HELLO);
  assert.deepEqual(V({ ...HELLO, name: '‮​' }, 'ctl', false), HELLO);
  assert.deepEqual(Object.keys(V({ ...HELLO, name: 'Ann' }, 'ctl', false)), ['t', 'v', 'vn', 'cid', 'name']);
  // any other NUMERIC version: versionMismatch (the host answers denied{reason:'version'}); nothing else is checked
  for (const v of [1, 0, 3, -1, 2.5, 1e9]) {
    assert.deepEqual(V({ t: 'hello', v, vn: VN }, 'ctl', false), { t: 'hello', v, versionMismatch: true });
    assert.deepEqual(V({ t: 'hello', v }, 'ctl', false), { t: 'hello', v, versionMismatch: true });
  }
  assert.deepEqual(V({ t: 'hello', v: 1, vn: VN, name: 'old viewer' }, 'ctl', false), { t: 'hello', v: 1, versionMismatch: true });
  assert.deepEqual(V({ t: 'hello', v: 3, vn: 5, cid: {}, name: 'x'.repeat(99) }, 'ctl', false), { t: 'hello', v: 3, versionMismatch: true });
  for (const bad of [{ t: 'hello', v: '2', vn: VN, cid: CID }, { t: 'hello', vn: VN, cid: CID }, { t: 'hello', v: null, vn: VN, cid: CID },
    { ...HELLO, v: true }, { ...HELLO, v: [2] }, { ...HELLO, v: NaN }, { ...HELLO, v: Infinity }, { ...HELLO, v: '1' },
    { ...HELLO, cid: undefined }, { ...HELLO, cid: null }, { ...HELLO, cid: CID.toUpperCase() }, { ...HELLO, cid: CID.slice(1) },
    { ...HELLO, cid: CID + '0' }, { ...HELLO, cid: 5 }, { ...HELLO, cid: 'g'.repeat(32) },
    { ...HELLO, vn: undefined }, { ...HELLO, vn: VN.toUpperCase() }, { ...HELLO, vn: VN.slice(1) }, { ...HELLO, vn: VN + '0' }, { ...HELLO, vn: 5 }]) {
    assert.equal(V(bad, 'ctl', false), null, JSON.stringify(bad));
  }
  assert.deepEqual(V({ t: 'auth', vp: VP }, 'ctl', false), { t: 'auth', vp: VP });
  for (const vp of [VP.slice(1), VP + 'a', 'A'.repeat(64), 'g'.repeat(64), undefined, 1]) {
    assert.equal(V({ t: 'auth', vp }, 'ctl', false), null, String(vp));
  }
  // before auth: only hello/auth on ctl
  for (const m of [{ t: 'ping', id: 1, ts: 1 }, { t: 'rel' }, { t: 'k', c: 'KeyA', d: 1 }, { t: 'mm', x: 0, y: 0, s: 1 }]) {
    assert.equal(V(m, 'ctl', false), null);
    assert.equal(V(m, 'rt', false), null);
  }
  assert.equal(V(HELLO, 'rt', false), null);
  assert.equal(V({ t: 'hello', v: 1, vn: VN }, 'rt', false), null);
  // after auth: handshake messages are no longer valid (also not as a version mismatch)
  assert.equal(V(HELLO, 'ctl', true), null);
  assert.equal(V({ t: 'hello', v: 1, vn: VN }, 'ctl', true), null);
  assert.equal(V({ t: 'auth', vp: VP }, 'ctl', true), null);
});

test('validateViewerMessage: ctl messages', () => {
  assert.deepEqual(V({ t: 'ping', id: 7, ts: 1234.5 }), { t: 'ping', id: 7, ts: 1234.5 });
  assert.deepEqual(V({ t: 'ping', id: 'p-7', ts: 0 }), { t: 'ping', id: 'p-7', ts: 0 });
  for (const m of [{ t: 'ping', id: 7 }, { t: 'ping', ts: 1 }, { t: 'ping', id: {}, ts: 1 }, { t: 'ping', id: 'a b', ts: 1 }, { t: 'ping', id: 'x'.repeat(65), ts: 1 }, { t: 'ping', id: 1, ts: '1' }]) {
    assert.equal(V(m), null, JSON.stringify(m));
  }
  // mb
  for (let b = 0; b <= 4; b++) assert.deepEqual(V({ t: 'mb', b, d: 1 }), { t: 'mb', b, d: 1 });
  assert.deepEqual(V({ t: 'mb', b: 0, d: 0, x: 0.25, y: 0.75 }), { t: 'mb', b: 0, d: 0, x: 0.25, y: 0.75 });
  assert.deepEqual(V({ t: 'mb', b: 2, d: true, x: -0.5, y: 1.5 }), { t: 'mb', b: 2, d: 1, x: 0, y: 1 });
  assert.deepEqual(V({ t: 'mb', b: 0, d: false, x: 0.5 }), { t: 'mb', b: 0, d: 0 }); // incomplete x/y dropped, button kept
  assert.deepEqual(V({ t: 'mb', b: 0, d: 0, x: NaN, y: 0.5 }), { t: 'mb', b: 0, d: 0 });
  for (const m of [{ t: 'mb', b: 5, d: 1 }, { t: 'mb', b: -1, d: 1 }, { t: 'mb', b: 1.5, d: 1 }, { t: 'mb', b: '0', d: 1 }, { t: 'mb', b: 0, d: 2 }, { t: 'mb', b: 0 }, { t: 'mb', d: 1 }]) {
    assert.equal(V(m), null, JSON.stringify(m));
  }
  // k
  assert.deepEqual(V({ t: 'k', c: 'KeyA', d: 1 }), { t: 'k', c: 'KeyA', d: 1 });
  assert.deepEqual(V({ t: 'k', c: 'ShiftLeft', d: 0, r: 0 }), { t: 'k', c: 'ShiftLeft', d: 0 });
  assert.deepEqual(V({ t: 'k', c: 'KeyA', d: 1, r: 1 }), { t: 'k', c: 'KeyA', d: 1, r: 1 });
  assert.deepEqual(V({ t: 'k', c: 'KeyA', d: true, r: true }), { t: 'k', c: 'KeyA', d: 1, r: 1 });
  assert.deepEqual(V({ t: 'k', c: 'X'.repeat(32), d: 1 }), { t: 'k', c: 'X'.repeat(32), d: 1 });
  for (const c of ['', 'X'.repeat(33), 'Key-A', 'Key A', 'Ä', 5, null]) assert.equal(V({ t: 'k', c, d: 1 }), null, String(c));
  assert.equal(V({ t: 'k', c: 'KeyA', d: 'down' }), null);
  // txt
  assert.deepEqual(V({ t: 'txt', s: 'hello\nworld\té\u{1F600}' }), { t: 'txt', s: 'hello\nworld\té\u{1F600}' });
  assert.deepEqual(V({ t: 'txt', s: 'x'.repeat(1000) }), { t: 'txt', s: 'x'.repeat(1000) });
  assert.deepEqual(V({ t: 'txt', s: 'x'.repeat(998) + '\u{1F600}' }), { t: 'txt', s: 'x'.repeat(998) + '\u{1F600}' });
  for (const s of ['', 'x'.repeat(1001), 'x'.repeat(999) + '\u{1F600}', 'a\ud800', '\udc00b', 5, null]) assert.equal(V({ t: 'txt', s }), null);
  // ws (clamped)
  assert.deepEqual(V({ t: 'ws', dx: 0, dy: 120 }), { t: 'ws', dx: 0, dy: 120 });
  assert.deepEqual(V({ t: 'ws', dx: -3.5, dy: 33.333 }), { t: 'ws', dx: -3.5, dy: 33.333 });
  assert.deepEqual(V({ t: 'ws', dx: 1e9, dy: -1e9 }), { t: 'ws', dx: 10000, dy: -10000 });
  assert.deepEqual(V({ t: 'ws', dy: 5 }), { t: 'ws', dx: 0, dy: 5 });
  for (const m of [{ t: 'ws' }, { t: 'ws', dx: '1', dy: 0 }, { t: 'ws', dx: NaN, dy: 0 }, { t: 'ws', dx: 0, dy: Infinity }]) assert.equal(V(m), null);
  // ws.n (v2): 1 / true -> n:1 (discrete notches); 0 / false / absent and any other value -> omitted
  assert.deepEqual(V({ t: 'ws', dx: 0, dy: 100, n: 1 }), { t: 'ws', dx: 0, dy: 100, n: 1 });
  assert.deepEqual(V({ t: 'ws', dx: -3, dy: 1e6, n: true }), { t: 'ws', dx: -3, dy: 10000, n: 1 });
  assert.deepEqual(Object.keys(V({ t: 'ws', dx: 1, dy: 2, n: 1 })), ['t', 'dx', 'dy', 'n']);
  for (const n of [0, false, null, undefined, 2, -1, '1', 'true', {}, [1], 0.5]) {
    assert.deepEqual(V({ t: 'ws', dx: 0, dy: 33.333, n }), { t: 'ws', dx: 0, dy: 33.333 }, String(n));
  }
  assert.equal(V({ t: 'ws', n: 1 }), null);
  // rel / gpd
  assert.deepEqual(V({ t: 'rel', extra: 'x' }), { t: 'rel' });
  for (let i = 0; i <= 3; i++) assert.deepEqual(V({ t: 'gpd', i }), { t: 'gpd', i });
  for (const i of [4, -1, 0.5, '1', undefined]) assert.equal(V({ t: 'gpd', i }), null);
  // gpd.s (v2): last gp seq of that pad, integer 0..2^53-1; absent / null -> omitted; anything else -> invalid
  assert.deepEqual(V({ t: 'gpd', i: 2, s: 0 }), { t: 'gpd', i: 2, s: 0 });
  assert.deepEqual(V({ t: 'gpd', i: 3, s: 9007199254740991 }), { t: 'gpd', i: 3, s: 9007199254740991 });
  assert.deepEqual(V({ t: 'gpd', i: 1, s: 42, x: 1 }), { t: 'gpd', i: 1, s: 42 });
  assert.deepEqual(V({ t: 'gpd', i: 0, s: null }), { t: 'gpd', i: 0 });
  for (const sv of [-1, 1.5, '3', 2 ** 53, true, NaN, Infinity, [1], {}]) assert.equal(V({ t: 'gpd', i: 0, s: sv }), null, String(sv));
  assert.equal(V({ t: 'gpd', i: 9, s: 1 }), null);
  // vq (each optional, clamped)
  assert.deepEqual(V({ t: 'vq' }), { t: 'vq' });
  assert.deepEqual(V({ t: 'vq', br: 8000, fps: 60, sc: 1.5 }), { t: 'vq', br: 8000, fps: 60, sc: 1.5 });
  assert.deepEqual(V({ t: 'vq', br: 10, fps: 1000, sc: 0.1 }), { t: 'vq', br: 300, fps: 120, sc: 1 });
  assert.deepEqual(V({ t: 'vq', br: 1e9, fps: 1, sc: 99 }), { t: 'vq', br: 50000, fps: 5, sc: 8 });
  assert.deepEqual(V({ t: 'vq', br: 1234.6, fps: null }), { t: 'vq', br: 1235 });
  for (const m of [{ t: 'vq', br: '8000' }, { t: 'vq', fps: NaN }, { t: 'vq', sc: true }]) assert.equal(V(m), null);
});

test('validateViewerMessage: rt messages and channel rules', () => {
  assert.deepEqual(V({ t: 'mm', x: 0.5, y: 0.25, s: 1 }, 'rt'), { t: 'mm', x: 0.5, y: 0.25, s: 1 });
  assert.deepEqual(V({ t: 'mm', x: -1, y: 2, s: 0 }, 'rt'), { t: 'mm', x: 0, y: 1, s: 0 });
  assert.deepEqual(V({ t: 'mm', x: 1, y: 0, s: 9007199254740991 }, 'rt'), { t: 'mm', x: 1, y: 0, s: 9007199254740991 });
  for (const m of [{ t: 'mm', x: 0.5, y: 0.5 }, { t: 'mm', x: 0.5, y: 0.5, s: -1 }, { t: 'mm', x: 0.5, y: 0.5, s: 1.5 }, { t: 'mm', x: '0.5', y: 0.5, s: 1 },
    { t: 'mm', x: 0.5, s: 1 }, { t: 'mm', x: 0.5, y: NaN, s: 1 }, { t: 'mm', x: 0.5, y: 0.5, s: 2 ** 53 }]) {
    assert.equal(V(m, 'rt'), null, JSON.stringify(m));
  }
  assert.deepEqual(V({ t: 'mr', dx: 3, dy: -4 }, 'rt'), { t: 'mr', dx: 3, dy: -4 });
  assert.deepEqual(V({ t: 'mr', dx: 1e6, dy: -1e6 }, 'rt'), { t: 'mr', dx: 2000, dy: -2000 });
  assert.deepEqual(V({ t: 'mr', dx: 1.6, dy: -2.4 }, 'rt'), { t: 'mr', dx: 2, dy: -2 });
  assert.deepEqual(V({ t: 'mr', dx: 5 }, 'rt'), { t: 'mr', dx: 5, dy: 0 });
  for (const m of [{ t: 'mr' }, { t: 'mr', dx: '1', dy: 1 }, { t: 'mr', dx: Infinity, dy: 0 }]) assert.equal(V(m, 'rt'), null);
  const gp = { t: 'gp', i: 1, s: 42, b: (1 << 0) | (1 << 16), lt: 0.5, rt: 1, a: [-1, 1, 0.25, -0.25] };
  assert.deepEqual(V(gp, 'rt'), gp);
  assert.deepEqual(V({ ...gp, b: (1 << 17) | 3, lt: 2, rt: -1, a: [-5, 5, 0, 0] }, 'rt'), { ...gp, b: 3, lt: 1, rt: 0, a: [-1, 1, 0, 0] });
  assert.deepEqual(V({ t: 'gp', i: 0, s: 0, b: 0, a: [0, 0, 0, 0] }, 'rt'), { t: 'gp', i: 0, s: 0, b: 0, lt: 0, rt: 0, a: [0, 0, 0, 0] });
  for (const m of [{ ...gp, i: 4 }, { ...gp, s: -1 }, { ...gp, b: -1 }, { ...gp, b: 1.5 }, { ...gp, a: [0, 0, 0] }, { ...gp, a: [0, 0, 0, '0'] },
    { ...gp, a: undefined }, { ...gp, lt: 'x' }, { ...gp, rt: NaN }]) {
    assert.equal(V(m, 'rt'), null, JSON.stringify(m));
  }
  // rt carries only mm/mr/gp; mm/mr/gp are also accepted on the ordered ctl channel
  for (const m of [{ t: 'k', c: 'KeyA', d: 1 }, { t: 'mb', b: 0, d: 1 }, { t: 'rel' }, { t: 'ping', id: 1, ts: 1 }, { t: 'txt', s: 'x' }, { t: 'gpd', i: 0 }, { t: 'vq' }, { t: 'ws', dx: 0, dy: 1 }]) {
    assert.equal(V(m, 'rt'), null, JSON.stringify(m));
    assert.notEqual(V(m, 'ctl'), null, JSON.stringify(m));
  }
  assert.deepEqual(V({ t: 'mm', x: 0.5, y: 0.5, s: 3 }, 'ctl'), { t: 'mm', x: 0.5, y: 0.5, s: 3 });
});

test('validateViewerMessage: generic rejection (shape, unknown t, prototype keys, oversize, bad channel)', () => {
  for (const m of [null, undefined, 42, 'hello', [], [{ t: 'rel' }], { t: 5 }, {}, { t: 'unknown' }, { t: 'pong', id: 1, ts: 1 },
    { t: 'welcome' }, { t: 'constructor' }, { t: '__proto__' }, { t: 'toString' }, { t: 'hasOwnProperty' }, { t: 'valueOf' }]) {
    assert.equal(V(m), null, JSON.stringify(m));
    assert.equal(V(m, 'ctl', false), null);
  }
  const fromJson = JSON.parse('{"t":"__proto__","x":1}');
  assert.equal(V(fromJson), null);
  assert.equal(V({ t: 'rel' }, 'data'), null);
  assert.equal(RD.validateViewerMessage({ t: 'rel' }, undefined, true), null);
  assert.equal(RD.validateViewerMessage({ t: 'rel' }), null);
  // > 16 KiB of JSON is dropped even for otherwise valid messages
  const pad = 'x'.repeat(16384);
  assert.equal(V({ t: 'rel', pad }), null);
  assert.equal(V({ ...HELLO, pad }, 'ctl', false), null);
  assert.equal(V({ t: 'hello', v: 1, pad }, 'ctl', false), null, 'oversize even as a version mismatch');
  assert.equal(V({ t: 'mm', x: 0, y: 0, s: 1, pad }, 'rt'), null);
  const exact = { t: 'rel', p: '' };
  exact.p = 'x'.repeat(RD.MAX_MSG_BYTES - RD.jsonSize(exact));
  assert.equal(RD.jsonSize(exact), RD.MAX_MSG_BYTES);
  assert.deepEqual(V(exact), { t: 'rel' });
  exact.p += 'x';
  assert.equal(V(exact), null);
  // result is a fresh object (never the input)
  const m = { t: 'rel' };
  assert.notEqual(V(m), m);
});

test('validateHostMessage', () => {
  const H = RD.validateHostMessage;
  const HN = 'fedcba9876543210fedcba9876543210';
  assert.deepEqual(H({ t: 'challenge', hn: HN, hp: VP, x: 1 }), { t: 'challenge', hn: HN, hp: VP });
  for (const m of [{ t: 'challenge', hn: HN }, { t: 'challenge', hn: HN.toUpperCase(), hp: VP }, { t: 'challenge', hn: HN, hp: VP.slice(2) }]) assert.equal(H(m), null);

  const welcome = { t: 'welcome', v: 2, hostName: 'my-pc', platform: 'windows', features: { control: true, text: true, gamepad: false } };
  assert.deepEqual(H(welcome), welcome);
  for (const p of ['windows', 'macos', 'linux']) assert.equal(H({ ...welcome, platform: p }).platform, p);
  assert.equal(H({ ...welcome, platform: 'beos' }).platform, 'other');
  assert.equal(H({ ...welcome, platform: 'constructor' }).platform, 'other');
  assert.equal(H({ ...welcome, hostName: 'a‮b' + 'c'.repeat(100) }).hostName, 'ab' + 'c'.repeat(62));
  assert.deepEqual(H({ t: 'welcome', v: 2 }), { t: 'welcome', v: 2, hostName: '', platform: 'other', features: { control: false, text: false, gamepad: false } });
  assert.deepEqual(H({ ...welcome, features: { control: 1, text: 'yes', gamepad: true } }).features, { control: false, text: false, gamepad: true });
  for (const v of [1, 3, '2', undefined, null, 2.5]) assert.equal(H({ ...welcome, v }), null, 'welcome v ' + String(v));

  for (const reason of ['full', 'locked', 'bad-auth', 'timeout', 'protocol', 'kicked', 'version']) assert.deepEqual(H({ t: 'denied', reason }), { t: 'denied', reason });
  assert.deepEqual(H({ t: 'denied', reason: 'version', retryAfter: 5 }), { t: 'denied', reason: 'version', retryAfter: 5 });
  assert.deepEqual(H({ t: 'denied', reason: 'locked', retryAfter: 59.2 }), { t: 'denied', reason: 'locked', retryAfter: 60 });
  assert.deepEqual(H({ t: 'denied', reason: 'locked', retryAfter: -5 }), { t: 'denied', reason: 'locked' });
  assert.deepEqual(H({ t: 'denied', reason: 'locked', retryAfter: 1e12 }), { t: 'denied', reason: 'locked', retryAfter: 86400 });
  for (const reason of ['busy', '', undefined, 'constructor']) assert.equal(H({ t: 'denied', reason }), null);

  assert.deepEqual(H({ t: 'state', streaming: true, audio: false, control: true, gamepad: false, w: 1920, h: 1080 }),
    { t: 'state', streaming: true, audio: false, control: true, gamepad: false, w: 1920, h: 1080 });
  assert.deepEqual(H({ t: 'state', streaming: 'yes', w: -5, h: 1079.6 }), { t: 'state', streaming: false, audio: false, control: false, gamepad: false, w: 0, h: 1080 });

  assert.deepEqual(H({ t: 'pong', id: 3, ts: 99.5, py: true }), { t: 'pong', id: 3, ts: 99.5, py: true });
  assert.deepEqual(H({ t: 'pong', id: 'a1', ts: 0 }), { t: 'pong', id: 'a1', ts: 0, py: false });
  assert.equal(H({ t: 'pong', id: 3 }), null);

  // bye: the SPEC reasons pass unchanged; anything else is a cleaned display string ('' when missing / not a string)
  for (const reason of ['closing', 'kicked', 'stopped']) assert.deepEqual(H({ t: 'bye', reason, x: 1 }), { t: 'bye', reason });
  assert.deepEqual(H({ t: 'bye', reason: 'Broadcaster stopped\n' }), { t: 'bye', reason: 'Broadcaster stopped' });
  assert.deepEqual(H({ t: 'bye', reason: ' closing ' }), { t: 'bye', reason: 'closing' });
  assert.deepEqual(H({ t: 'bye', reason: 'x'.repeat(200) }), { t: 'bye', reason: 'x'.repeat(128) });
  assert.deepEqual(H({ t: 'bye' }), { t: 'bye', reason: '' });
  assert.deepEqual(H({ t: 'bye', reason: 7 }), { t: 'bye', reason: '' });

  for (const m of [null, [], 'x', HELLO, { t: 'hello', v: 1, vn: VN }, { t: 'auth', vp: VP }, { t: 'mm', x: 0, y: 0, s: 1 }, { t: 'gpd', i: 0, s: 1 },
    { t: 'nope' }, { t: 'toString' }, { t: '__proto__' }]) {
    assert.equal(H(m), null, JSON.stringify(m));
  }
  assert.equal(H({ t: 'bye', reason: 'x', pad: 'y'.repeat(17000) }), null);
});

test('validateViewerMessage: wake (ctl only, after auth, no fields)', () => {
  assert.deepEqual(V({ t: 'wake' }), { t: 'wake' });
  assert.deepEqual(V({ t: 'wake', v: 'someone-else', display: 'on' }), { t: 'wake' }, 'nothing is passed on');
  assert.equal(V({ t: 'wake' }, 'rt'), null, 'not on rt');
  assert.equal(V({ t: 'wake' }, 'ctl', false), null, 'not before auth');
  assert.equal(RD.validateHostMessage({ t: 'wake' }), null);
});

test('validateHostMessage: power (whitelisted display, strict booleans)', () => {
  const P = (m) => RD.validateHostMessage(Object.assign({ t: 'power' }, m));
  const none = { t: 'power', display: '', locked: false, wake: false };
  assert.deepEqual(P({ display: 'off', locked: true, wake: true, reason: 'x' }), { t: 'power', display: 'off', locked: true, wake: true });
  assert.deepEqual(P({ display: 'on', locked: false, wake: true }), { t: 'power', display: 'on', locked: false, wake: true });
  assert.deepEqual(P({}), none);
  for (const bad of ['ON', 'dim', '<b>', 1, null, true, {}, ['off']]) assert.deepEqual(P({ display: bad }), none, String(bad));
  for (const bad of [1, 'true', {}, [], null]) assert.deepEqual(P({ locked: bad, wake: bad }), none, String(bad));
  assert.equal(V({ t: 'power', display: 'on', locked: false, wake: true }), null, 'a viewer never sends it');
});

// Several monitors (SPEC section 17)
test('validateViewerMessage: screen, and the screen of a position', () => {
  assert.deepEqual(V({ t: 'screen', id: 3, sc: 1.5, x: 1 }), { t: 'screen', id: 3, sc: 1.5 });
  assert.deepEqual(V({ t: 'screen', id: 1 }), { t: 'screen', id: 1 });
  assert.deepEqual(V({ t: 'screen', id: 1, sc: 99 }), { t: 'screen', id: 1, sc: 8 });
  for (const id of [0, -1, 1.5, '1', null, undefined, NaN, 1e10, [1]]) assert.equal(V({ t: 'screen', id }), null, String(id));
  assert.equal(V({ t: 'screen', id: 1, sc: 'x' }), null);
  assert.equal(V({ t: 'screen', id: 1 }, 'rt'), null, 'not on rt');
  assert.equal(V({ t: 'screen', id: 1 }, 'ctl', false), null, 'not before auth');

  assert.deepEqual(V({ t: 'mm', x: 0.5, y: 2, s: 1, m: 4 }, 'rt'), { t: 'mm', x: 0.5, y: 1, s: 1, m: 4 });
  assert.deepEqual(V({ t: 'mb', b: 0, d: 1, x: 0.5, y: 0.5, m: 4 }), { t: 'mb', b: 0, d: 1, x: 0.5, y: 0.5, m: 4 });
  assert.deepEqual(V({ t: 'mb', b: 0, d: 0, m: 4 }), { t: 'mb', b: 0, d: 0 }, 'no position, no screen');
  for (const m of [0, -1, 1.5, '4', NaN, {}, true]) { // never guess where a click with a broken screen belongs
    assert.equal(V({ t: 'mm', x: 0.5, y: 0.5, s: 1, m }, 'rt'), null, String(m));
    assert.equal(V({ t: 'mb', b: 0, d: 1, x: 0.5, y: 0.5, m }), null, String(m));
  }
  assert.deepEqual(V({ t: 'mm', x: 0, y: 0, s: 1, m: null }, 'rt'), { t: 'mm', x: 0, y: 0, s: 1 });
});

test('validateHostMessage: screens', () => {
  const H = RD.validateHostMessage;
  const one = { id: 7, name: 'Display 2', w: 1920, h: 1080 };
  assert.deepEqual(H({ t: 'screens', list: [{ ...one, src: '0' }], cur: 7, more: 1, x: 1 }), { t: 'screens', list: [one], cur: 7, more: 1 });
  assert.deepEqual(H({ t: 'screens', list: [] }), { t: 'screens', list: [], cur: 0, more: 0 });
  for (const list of [undefined, null, {}, 'x', 5]) assert.equal(H({ t: 'screens', list }), null, String(list));
  // broken entries are left out, a second one with the same id too; cur is always one of the list (or 0)
  assert.deepEqual(H({ t: 'screens', list: [null, 5, { name: 'no id' }, { id: 0 }, { id: '1' }, one, { ...one, name: 'again' }, { id: 2, name: ' ', w: -1, h: 'x' }], cur: 3, more: -1 }),
    { t: 'screens', list: [one, { id: 2, name: 'Screen 2', w: 0, h: 0 }], cur: 0, more: 0 });
  assert.equal(H({ t: 'screens', list: [{ id: 1, name: 'a\u202eb\n' + 'c'.repeat(100) }] }).list[0].name, 'ab ' + 'c'.repeat(61));
  assert.equal(H({ t: 'screens', list: Array.from({ length: 50 }, (_, i) => ({ id: i + 1, name: 'n' })), cur: 9 }).list.length, RD.MAX_SCREENS);
  assert.equal(V({ t: 'screens', list: [] }), null, 'a viewer never sends it');
});

test('screenSource: the number of a captured screen, never the counter of the macOS dialog', () => {
  assert.equal(RD.screenSource('screen:0:0'), '0');
  assert.equal(RD.screenSource('screen:3:0'), '3');
  assert.equal(RD.screenSource('screen:-1:0'), '-1');
  assert.equal(RD.screenSource('screen:1234567:0'), '1234567');
  for (const label of ['screen:1:0:s', 'screen:2:0:p', 'window:123:0', 'web-contents-media-stream://1:2', 'Screen 1', 'screen:', 'screen:x:0',
    ' screen:1:0', 'screen:1:0\n', '', null, undefined, 5, {}]) {
    assert.equal(RD.screenSource(label), '', String(label));
  }
});

test('matchScreens: one share alone is matched like host.py does it (tests/vectors.json)', () => {
  assert.ok(VECTORS.monitorCases.length >= 10);
  for (const c of VECTORS.monitorCases) assert.equal(RD.matchScreens(c.monitors, [c.capture])[0].id, c.id, c.name);
});

test('matchScreens: several shares, and how certain each one is', () => {
  const M = (id, pxW, pxH, more) => ({ id, pxW, pxH, ...more });
  const S = (w, h, more) => ({ w, h, ...more });
  const match = (mons, shares) => RD.matchScreens(mons, shares).map((r) => r.id + (r.sure ? '!' : '?') + (r.taken ? 'taken' : ''));
  const FHD = [1920, 1080];
  const laptop = M('L', 3024, 1964, { primary: true }), a = M('A', ...FHD), b = M('B', ...FHD);

  assert.deepEqual(match([laptop, a], [S(3024, 1964), S(...FHD)]), ['L!', 'A!']);
  assert.deepEqual(match([laptop, a], [S(...FHD), S(3024, 1964)]), ['A!', 'L!'], 'in any order');
  assert.deepEqual(match([laptop, a], [S(...FHD), S(...FHD)]), ['A!', 'L?taken'], 'the same one twice');
  assert.deepEqual(match([laptop, a, b], [S(...FHD)]), ['A?'], 'two of that size: a guess');
  assert.deepEqual(match([laptop, a, b], [S(...FHD), S(...FHD)]), ['A?', 'B?'], '... but never the same guess twice');
  assert.deepEqual(match([laptop, a, b], [S(...FHD, { monitor: 'B' }), S(...FHD)]), ['B?', 'A?'], 'it stays where it was');
  assert.deepEqual(match([laptop, a, b], [S(...FHD), S(...FHD, { manual: 'A' })]), ['B!', 'A!'], 'one by hand settles the other');
  assert.deepEqual(match([laptop, a, b], [S(...FHD), S(...FHD), S(...FHD)]), ['A?', 'B?', 'L?'], 'a third one of that size: the monitor nobody has yet');
  assert.deepEqual(match([laptop, a, b], [S(...FHD, { manual: 'A' }), S(...FHD, { manual: 'B' }), S(...FHD)]), ['A!', 'B!', 'L?taken']);
  assert.deepEqual(match([laptop, a], [S(...FHD, { manual: 'gone' })]), ['A!'], 'a monitor chosen by hand that is gone');
  assert.deepEqual(match([laptop, a], [S(3024, 1964, { manual: 'A' }), S(...FHD)]), ['A!', 'L?'],
    'by hand counts more than the size, but what it says against the size does not make another share the same one twice');
  assert.deepEqual(match([laptop, a], [S(3024, 1964), S(0, 0)]), ['L!', 'A?'], 'no size known: a guess, and never "taken"');
  assert.deepEqual(match([laptop], [S(3024, 1964), S(...FHD)]), ['L!', 'L?'], 'more shares than monitors');

  // A running share stays on its monitor while its size is the same, whatever the list says now.
  const ran = (w, h, monitor, sure) => S(w, h, { monitor, sure, same: true });
  assert.deepEqual(match([a, M('B', 5120, 2880)], [ran(...FHD, 'B', false)]), ['B?'], 'its monitor has another resolution now');
  assert.deepEqual(match([a, M('B', 1920, 1200)], [ran(...FHD, 'A', true), ran(2560, 1440, 'B', true)]), ['A!', 'B!']);
  assert.deepEqual(match([laptop, a, b], [ran(...FHD, 'A', true)]), ['A!'], 'another one of that size was plugged in');
  assert.deepEqual(match([laptop, b], [ran(...FHD, 'A', true)]), ['B!'], 'its monitor is gone');
  assert.deepEqual(match([laptop, a], [ran(...FHD, 'A', false)]), ['A!'], 'the only one of that size that is left');
  assert.deepEqual(match([laptop, a, b], [S(...FHD), ran(...FHD, 'A', false)]), ['B?', 'A?'], 'a new share before it takes another one');
  assert.deepEqual(match([laptop, a, b], [ran(...FHD, 'A', false), S(...FHD, { manual: 'A' })]), ['B!', 'A!']);
  assert.deepEqual(match([laptop, a], [ran(1280, 800, 'L', false)]), ['L?'], 'a wild guess does not become certain');
  assert.deepEqual(match([laptop, a], [S(3024, 1964, { monitor: 'A', sure: true })]), ['L!'], 'another size: matched again');

  // The browser's own number (Windows, X11) decides between equal monitors, also without a list.
  const w0 = M('A', ...FHD, { src: '0' }), w1 = M('B', ...FHD, { src: '1' });
  assert.deepEqual(match([w0, w1], [S(...FHD, { src: '1' }), S(...FHD, { src: '0' })]), ['B!', 'A!']);
  assert.deepEqual(match([w0, w1], [S(...FHD, { src: '1' }), S(...FHD, { src: '1' })]), ['B!', 'B!taken']);
  assert.deepEqual(match([], [S(...FHD, { src: '1' }), S(...FHD, { src: '1' }), S(...FHD)]), ['?', '?taken', '?']);
  // A number that none of them has (Wayland, where host.py may also read scaled sizes): the size is no proof.
  const x = M('X', ...FHD, { src: '412' }), y = M('Y', 1536, 864, { src: '413', primary: true });
  assert.deepEqual(match([x, y], [S(...FHD, { src: '1' })]), ['X?']);
  assert.deepEqual(match([x, y], [S(...FHD, { src: '1' }), S(3840, 2160, { src: '2' })]), ['X?', 'Y?']);
  assert.deepEqual(match([laptop, a], [S(...FHD, { src: '1' })]), ['A!'], 'a list without numbers: by size');

  // A list that is only a stand-in proves nothing: no share is certain, none is called a second one of the same monitor.
  const whole = M('screen0', ...FHD, { primary: true, placeholder: true });
  assert.deepEqual(match([whole], [S(...FHD), S(...FHD)]), ['screen0?', 'screen0?']);
  assert.deepEqual(match([], [S(...FHD)]), ['?']);
  assert.deepEqual(match([laptop, a], []), []);
});

// What the broadcaster page does with it while screens are shared and stopped (matchCaps in host.html). A capture keeps its
// size when its monitor gets another resolution, as on a Mac. shows = the monitor it really is.
function screenSession(monitors) {
  const list = monitors.map((m) => ({ ...m, there: true, first: [m.pxW, m.pxH] }));
  const s = {
    shares: [], monitor: (id) => list.find((m) => m.id === id),
    match() {
      const found = RD.matchScreens(list.filter((m) => m.there), s.shares.map((c) => (
        { w: c.w, h: c.h, manual: c.manual, monitor: c.id, sure: c.sure, could: c.could, same: c.matched })));
      s.shares.forEach((c, i) => Object.assign(c, { id: found[i].id, sure: found[i].sure, could: found[i].could, matched: found[i].id !== '' }));
      return s.shares.map((c) => c.id + (c.sure ? '!' : '?')).join(' ');
    },
    share(id) { s.shares.push({ shows: id, w: s.monitor(id).pxW, h: s.monitor(id).pxH, manual: null, id: '', sure: false, could: [], matched: false }); return s.match(); },
    stop(i) { s.shares.splice(i, 1); return s.match(); },
    choose(i, id) { s.shares[i].manual = id; for (const c of s.shares) c.matched = false; return s.match(); },
    mode(id) { const m = s.monitor(id); [m.pxW, m.pxH] = m.pxW === 2560 ? m.first : [2560, 1440]; return s.match(); },
    plug(id) { const m = s.monitor(id); m.there = !m.there; s.shares = s.shares.filter((c) => s.monitor(c.shows).there); return s.match(); }
  };
  return s;
}

test('matchScreens: a wrong or uncertain match ends as soon as it can be known better, and not before', () => {
  const L = { id: 'L', pxW: 3024, pxH: 1964, primary: true }, A = { id: 'A', pxW: 1920, pxH: 1080 }, B = { ...A, id: 'B' };
  let s = screenSession([L, A]);
  assert.equal(s.share('L') + ' | ' + s.share('A'), 'L! | L! A!');
  assert.equal(s.choose(0, 'A'), 'A! L?', 'chosen by mistake: the other share has to take what is left');
  assert.equal(s.stop(0), 'A!', '... and is right again without that one');
  s = screenSession([L, A]);
  assert.equal(s.share('L') + ' | ' + s.share('L'), 'L! | L! A?', 'the same one twice');
  assert.equal(s.stop(0), 'L!');

  s = screenSession([L, A, B]);
  assert.equal(s.share('B'), 'A?', 'two of that size');
  assert.deepEqual(s.shares[0].could, ['A', 'B']);
  assert.equal(s.mode('B'), 'A?', 'the other one has another size now, but this can still be it');
  assert.equal(s.share('A'), 'B? A!', 'so the one of that size is not taken');
  s = screenSession([L, A, B]);
  s.share('B');
  assert.equal(s.mode('A') + ' | ' + s.plug('A'), 'A? | B!', 'it can only be the one that is left');

  const odd = { id: 'N', pxW: 1600, pxH: 900 };
  s = screenSession([L, A, odd]);
  s.plug('N');
  s.shares.push({ shows: 'L', w: 1600, h: 900, manual: null, id: '', sure: false, could: [], matched: false });
  assert.equal(s.match(), 'A?', 'a size that no monitor has');
  assert.equal(s.plug('N'), 'A?', 'a monitor of that size is plugged in: it is not that one');
});

test('matchScreens: whatever happens, a share that is called certain is right', () => {
  const monitors = [{ id: 'L', pxW: 3024, pxH: 1964, primary: true }, { id: 'A', pxW: 1920, pxH: 1080 }, { id: 'B', pxW: 1920, pxH: 1080 }];
  const actions = [];
  for (const id of ['L', 'A', 'B']) for (const what of ['share', 'mode', 'plug']) actions.push([what, id]);
  actions.push(['stop', 0], ['stop', 1]);
  let checked = 0;
  (function next(done) {
    const s = screenSession(monitors);
    for (const [what, arg] of done) {
      // (Two shares of one monitor are left out: nobody can tell two equal monitors from one that is shared twice.)
      if (what === 'stop' ? arg >= s.shares.length : what === 'share' && (!s.monitor(arg).there || s.shares.some((c) => c.shows === arg))) return;
      s[what](arg);
    }
    checked++;
    for (const c of s.shares) assert.ok(!c.sure || c.id === c.shows, JSON.stringify(done) + ': ' + c.shows + ' is called ' + c.id);
    if (done.length < 5) for (const a of actions) next(done.concat([a]));
  })([]);
  assert.ok(checked > 20000, String(checked));
});

test('validateViewerMessage: statreq (ctl only, after auth, boolean on)', () => {
  assert.deepEqual(V({ t: 'statreq', on: true }), { t: 'statreq', on: true });
  assert.deepEqual(V({ t: 'statreq', on: false, every: 1, x: 'y' }), { t: 'statreq', on: false });
  const m = { t: 'statreq', on: true };
  assert.notEqual(V(m), m);
  for (const on of [1, 0, 'true', 'false', null, undefined, {}, [true], NaN]) assert.equal(V({ t: 'statreq', on }), null, String(on));
  assert.equal(V({ t: 'statreq' }), null);
  assert.equal(V({ t: 'statreq', on: true }, 'rt'), null, 'not on rt');
  assert.equal(V({ t: 'statreq', on: true }, 'ctl', false), null, 'not before auth');
  assert.equal(V({ t: 'statreq', on: true }, 'rt', false), null);
  assert.equal(V({ t: 'statreq', on: true, pad: 'x'.repeat(16384) }), null, 'over 16 KB');
  // host -> viewer types are not viewer messages, and the other way round
  assert.equal(V({ t: 'hstats' }), null);
  assert.equal(RD.validateHostMessage({ t: 'statreq', on: true }), null);
});

// ----- clip: the shared clipboard (SPEC section 20) -----
test('clip: text of a sane length only, and only what fits into one message', () => {
  const H = (m) => RD.validateHostMessage(m);
  assert.equal(V({ t: 'clip', on: true }, 'ctl', false), null);
  assert.deepEqual({ ...V({ t: 'clip', on: true, s: 'x' }) }, { t: 'clip', on: true });
  assert.deepEqual({ ...V({ t: 'clip', s: 'a\nb' }) }, { t: 'clip', s: 'a\nb' });
  for (const s of ['', 5, null, 'a\u0000b', 'x'.repeat(16001)]) assert.equal(V({ t: 'clip', s }), null);
  assert.deepEqual({ ...H({ t: 'clip', ok: false, s: 'x', long: true }) }, { t: 'clip', ok: false });
  assert.deepEqual({ ...H({ t: 'clip', ok: true, s: 'x' }) }, { t: 'clip', ok: true, s: 'x' });
  assert.equal(RD.clipFits('x'.repeat(16000)), true);
  assert.equal(RD.clipFits('\u20ac'.repeat(5000)), true);
  assert.equal(RD.clipFits('\u20ac'.repeat(5430)), false); // PeerJS drops messages of 16300 bytes and more
});

// ----- files (SPEC section 21) -----
test('fileMessage: complete requests and answers only', () => {
  const F = (m, host = false) => { const r = RD.fileMessage(JSON.stringify(m), host); return r && { ...r }; };
  assert.deepEqual(F({ do: 'put', id: 1, name: 'a', size: 0, x: 1 }), { do: 'put', id: 1, name: 'a', size: 0 });
  assert.deepEqual(F({ do: 'get', id: 1, name: 'a', size: 5 }), { do: 'get', id: 1, name: 'a' });
  for (const m of [{ do: 'put', id: 1, name: 'a' }, { do: 'put', id: 1, name: '', size: 1 }, { do: 'put', id: -1, name: 'a', size: 1 },
    { do: 'put', id: 1, name: 'a', size: 1.5 }, { do: 'done', id: 1, name: 'a' }, { do: 'data', id: 1 }, [], null, 5]) assert.equal(F(m), null);
  assert.equal(RD.fileMessage('{', false), null);
  assert.equal(RD.fileMessage(new ArrayBuffer(4), false), null);
  assert.deepEqual(F({ do: 'got', id: 1, n: 3 }), { do: 'got', id: 1, n: 3 });
  assert.equal(F({ do: 'put', id: 1, name: 'a', size: 0 }, true), null);
  assert.deepEqual(F({ do: 'list', id: 2, files: [{ name: 'a', size: 1, time: 9 }, { name: 5, size: 1 }, null] }, true).files.map((f) => ({ ...f })), [{ name: 'a', size: 1 }]);
  assert.deepEqual({ ...RD.validateHostMessage({ t: 'files', ok: 1 }) }, { t: 'files', ok: false });
});

// ----- mic: a viewer's microphone (SPEC section 18) -----
test('mic: always a complete object; a reason only while the microphone is not taken', () => {
  const M = (m) => RD.validateHostMessage({ t: 'mic', ...m });
  assert.deepEqual(M({ ok: true, name: 'BlackHole 2ch', x: 1 }), { t: 'mic', ok: true, why: '', name: 'BlackHole 2ch' });
  for (const why of ['off', 'device']) assert.deepEqual(M({ ok: false, why }), { t: 'mic', ok: false, why, name: '' });
  assert.deepEqual(M({ ok: true, why: 'off' }), { t: 'mic', ok: true, why: '', name: '' });
  for (const why of ['OFF', 'constructor', '', 1, null, undefined, ['off']]) assert.equal(M({ ok: false, why }).why, '', String(why));
  for (const ok of [1, 'true', null, undefined, {}]) assert.equal(M({ ok }).ok, false, String(ok));
  assert.equal(M({ ok: true, name: ' a\u202e\n b ' + 'x'.repeat(200) }).name.length, 100);
  for (const name of [5, null, {}, ['a']]) assert.equal(M({ ok: true, name }).name, '');
  assert.equal(V({ t: 'mic', ok: true }), null, 'only the broadcaster sends it');
});

// ----- audio devices (SPEC section 18) -----
test('audioDevice: the name other programs show, and Bluetooth', () => {
  const D = (label) => { const d = RD.audioDevice(label); return [d.name, d.bluetooth]; };
  assert.deepEqual(D('AirPods (Bluetooth)'), ['AirPods', true]);
  assert.deepEqual(D('Default - Headphones (AirPods) (Bluetooth)'), ['Headphones (AirPods)', true]);
  assert.deepEqual(D('Earbuds (Bluetooth LE)'), ['Earbuds', true]);
  assert.deepEqual(D('MacBook Pro Speakers (Built-in)'), ['MacBook Pro Speakers', false]);
  assert.deepEqual(D('Communications - Speakers (Jabra Link 380) (0b0e:24c7)'), ['Speakers (Jabra Link 380)', false]);
  assert.deepEqual(D('Speakers (Realtek(R) Audio)'), ['Speakers (Realtek(R) Audio)', false]);
  assert.deepEqual(D('Bluetooth'), ['Bluetooth', false]);
  for (const x of ['', null, undefined, 5, {}]) assert.deepEqual(D(x), ['', false]);
});

test('audioCable: known virtual cables and the microphone at their other end, nothing else', () => {
  const known = { // output -> what its microphone is called where the list of inputs does not tell
    'RemoteDesk Mic Feed': 'RemoteDesk Microphone',
    'BlackHole 2ch (Virtual)': 'BlackHole 2ch', 'Default - BlackHole 16ch (Virtual)': 'BlackHole 16ch', 'BlackHole 64ch': 'BlackHole 64ch',
    'CABLE Input (VB-Audio Virtual Cable)': 'CABLE Output (VB-Audio Virtual Cable)',
    'Communications - CABLE Input (VB-Audio Virtual Cable)': 'CABLE Output (VB-Audio Virtual Cable)',
    'CABLE-A Input (VB-Audio Cable A)': 'CABLE-A Output (VB-Audio Cable A)',
    'Hi-Fi Cable Input (VB-Audio Hi-Fi Cable)': 'Hi-Fi Cable Output (VB-Audio Hi-Fi Cable)',
    'VB-Cable (Virtual)': 'VB-Cable', 'Loopback Audio 2 (Virtual)': 'Loopback Audio 2', 'Soundflower (2ch) (Virtual)': 'Soundflower (2ch)',
    'Line 1 (Virtual Audio Cable)': 'Line 1 (Virtual Audio Cable)',
    'VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)': 'VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)',
  };
  let last = 0;
  for (const [label, name] of Object.entries(known)) {
    const c = RD.audioCable(label, []);
    assert.deepEqual([c.name, c.id], [name, ''], label);
    if (!label.startsWith('VB-') && !label.startsWith('Line')) { assert.ok(c.rank >= last, 'the best kind first: ' + label); last = c.rank; }
  }
  const ins = [{ label: 'Default - Mic (Realtek(R) Audio)', deviceId: 'default' }, { label: 'Mikrofon (Steam Streaming Microphone)', deviceId: 's' },
    { label: 'Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)', deviceId: 'b1' }, { label: 'Voicemeeter Out B2 (VB-Audio Voicemeeter VAIO)', deviceId: 'b2' },
    { label: 'BlackHole 2ch (Virtual)', deviceId: 'bh' }, { label: 'CABLE Output (VB-Audio Virtual Cable)', deviceId: 'c' }];
  const found = (label) => { const c = RD.audioCable(label, ins); return [c.name, c.id]; };
  assert.deepEqual(found('Lautsprecher (Steam Streaming Microphone)'), ['Mikrofon (Steam Streaming Microphone)', 's']);
  assert.deepEqual(found('Voicemeeter Input (VB-Audio Voicemeeter VAIO)'), ['Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)', 'b1']);
  assert.deepEqual(found('BlackHole 2ch (Virtual)'), ['BlackHole 2ch', 'bh']);
  assert.deepEqual(found('CABLE Input (VB-Audio Virtual Cable)'), ['CABLE Output (VB-Audio Virtual Cable)', 'c']);
  for (const label of ['', 'Default', 'Speakers (Realtek(R) Audio)', 'MacBook Pro Speakers (Built-in)', 'AirPods Pro (Bluetooth)', 'LG ULTRAGEAR (HDMI)',
    'Microsoft Teams Audio (Virtual)', 'ZoomAudioDevice (Virtual)', 'Background Music (Virtual)', 'eqMac (Virtual)', 'Speakers (Steam Streaming Speakers)',
    'Speakers (NVIDIA Broadcast)', 'Speakers (Jabra Link 380) (0b0e:24c7)', 'CABLE Output (VB-Audio Virtual Cable)', 'CABLE In 16ch (VB-Audio Virtual Cable)',
    'Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)', 'Voicemeeter In 1 (VB-Audio Voicemeeter VAIO)', 'USB Audio Cable (1234:5678)',
    'USB-C to 3.5mm Cable Input (USB)', 'Multi-Output Device (Aggregate)', 'Built-in Audio Analog Stereo', 'RemoteDesk Microphone',
    'Monitor of RemoteDesk Mic Feed', 'Loopback Analog Stereo', 'BlackHoleX', 'Cable Input', 'SteelSeries Sonar - Gaming (SteelSeries Sonar Virtual Audio Device)']) {
    assert.equal(RD.audioCable(label, ins), null, label);
  }
});

// ----- sig: direct signaling -----
const H2 = (m) => RD.validateHostMessage(m);
const DATA_SDP = ['v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0', 'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'a=mid:0', ''].join('\r\n');
const sigOffer = (over = {}) => ({ t: 'sig', type: 'OFFER', payload: { sdp: { type: 'offer', sdp: CHROME_VIDEO_OFFER }, type: 'media',
  connectionId: 'mc_k3j5h2x9qp', metadata: { rd: 1, kind: 'video' }, ...over } });
const sigRt = (over = {}) => ({ t: 'sig', type: 'OFFER', payload: { sdp: { type: 'offer', sdp: DATA_SDP }, type: 'data', connectionId: 'dc_0a1b2c3d4e',
  metadata: { rd: 1, ch: 'rt' }, label: 'dc_0a1b2c3d4e', reliable: false, serialization: 'json', ...over } });
const sigAnswer = (media, over = {}) => ({ t: 'sig', type: 'ANSWER', payload: { sdp: { type: 'answer', sdp: media ? CHROME_VIDEO_ANSWER : DATA_SDP },
  type: media ? 'media' : 'data', connectionId: media ? 'mc_k3j5h2x9qp' : 'dc_0a1b2c3d4e', ...over } });
const ICE = { candidate: 'candidate:842163049 1 udp 1677729535 192.0.2.7 46154 typ srflx raddr 10.0.0.2 rport 46154 generation 0 ufrag a+/Z network-cost 10',
  sdpMid: '0', sdpMLineIndex: 0, usernameFragment: 'a+/Z' };
const sigIce = (over = {}, media = true) => ({ t: 'sig', type: 'CANDIDATE', payload: { candidate: { ...ICE, ...over }, type: media ? 'media' : 'data',
  connectionId: media ? 'mc_k3j5h2x9qp' : 'dc_0a1b2c3d4e' } });

test('hello / welcome: sig is announced with exactly 1', () => {
  const welcome = { t: 'welcome', v: 2, hostName: 'Mac', platform: 'macos', features: { control: true, text: true, gamepad: false } };
  assert.deepEqual(V({ ...HELLO, name: 'Ann', sig: 1 }, 'ctl', false), { ...HELLO, name: 'Ann', sig: 1 });
  assert.deepEqual(H2({ ...welcome, sig: 1 }), { ...welcome, sig: 1 });
  for (const sig of [0, 2, true, '1', null, undefined, {}, [1], NaN]) {
    assert.deepEqual(V({ ...HELLO, sig }, 'ctl', false), HELLO, String(sig));
    assert.deepEqual(H2({ ...welcome, sig }), welcome, String(sig));
  }
});

test('sig: valid messages are rebuilt from known fields only', () => {
  const junk = { originator: true, _stream: {}, extra: 1 };
  assert.deepEqual(H2({ ...sigOffer(junk), dst: 'x', src: 'y' }), sigOffer());
  assert.deepEqual(H2(sigOffer({ metadata: { rd: 1, kind: 'audio', x: 2 }, sdp: { type: 'offer', sdp: CHROME_AUDIO_OFFER, x: 1 } })),
    sigOffer({ metadata: { rd: 1, kind: 'audio' }, sdp: { type: 'offer', sdp: CHROME_AUDIO_OFFER } }));
  assert.deepEqual(V(sigRt(junk)), sigRt());
  assert.deepEqual(V(sigRt({ reliable: 'yes' })), sigRt(), 'reliable is a strict boolean');
  assert.deepEqual(V(sigRt({ reliable: true })), sigRt({ reliable: true }));
  assert.deepEqual(V(sigAnswer(true, junk)), sigAnswer(true));
  assert.deepEqual(H2(sigAnswer(false, junk)), sigAnswer(false));
  assert.equal('metadata' in V(sigAnswer(true, { metadata: { rd: 1, kind: 'video' } })).payload, false);
  for (const check of [V, H2]) {
    for (const media of [true, false]) {
      assert.deepEqual(check(sigIce({ foundation: '1', address: '192.0.2.7' }, media)), sigIce({}, media));
      const m = sigIce({}, media);
      m.payload.candidate = { candidate: ICE.candidate, sdpMid: 'audio', sdpMLineIndex: null };
      assert.deepEqual(check(m).payload.candidate, { candidate: ICE.candidate, sdpMid: 'audio' }, 'absent fields stay absent');
    }
  }
});

test('sig: direction rules (who sends the media calls, the viewer opens rt), ctl only, after auth only', () => {
  const mic = sigOffer({ metadata: { rd: 1, kind: 'mic' }, sdp: { type: 'offer', sdp: CHROME_AUDIO_OFFER } });
  assert.deepEqual(V(mic), mic, 'a viewer calls with its microphone');
  assert.deepEqual(H2(sigAnswer(true)), sigAnswer(true), 'and the broadcaster answers that');
  for (const kind of ['video', 'audio', 'MIC', 'mic ', '', null, undefined, ['mic']]) {
    assert.equal(V(sigOffer({ metadata: { rd: 1, kind } })), null, 'a viewer calls with nothing else: ' + kind);
  }
  assert.equal(H2(mic), null, 'the broadcaster never calls with a microphone');
  assert.equal(H2(sigRt()), null, 'the broadcaster never opens a data connection');
  assert.equal(V(sigAnswer(false)), null, 'a viewer answers calls only');
  for (const m of [sigRt(), mic, sigAnswer(true), sigIce(), sigIce({}, false)]) {
    assert.notEqual(V(m), null);
    assert.equal(V(m, 'rt'), null, 'not on rt');
    assert.equal(V(m, 'ctl', false), null, 'not before auth');
    assert.equal(V(m, 'rt', false), null);
  }
});

test('sig: malformed messages are refused', () => {
  const offer = (sdp) => ({ sdp });
  const long = 'v=0\r\n' + 'a=x\r\n'.repeat(3400); // over 16 KB
  const badHost = [
    { t: 'sig' }, { t: 'sig', type: 'OFFER' }, { t: 'sig', type: 'OFFER', payload: null }, { t: 'sig', type: 'OFFER', payload: [] },
    ...['LEAVE', 'EXPIRE', 'OPEN', 'ERROR', 'ID-TAKEN', 'HEARTBEAT', 'offer', '', 7, null, undefined, ['OFFER']].map((type) => ({ ...sigOffer(), type })),
    ...['mc_', 'mc_ABC', 'mc_a b', 'mc_a\n', 'k3j5h2x9qp', 'dc_k3j5h2x9qp', 'mc_' + 'a'.repeat(65), '__proto__', '', 5, null, undefined, {}].map((connectionId) => sigOffer({ connectionId })),
    ...['data', 'MEDIA', '', 1, null, undefined].map((type) => sigOffer({ type })),
    ...['pranswer', 'answer', 'rollback', 'OFFER', '', 1, null, undefined].map((type) => sigOffer(offer({ type, sdp: CHROME_VIDEO_OFFER }))),
    ...['', 'x', 'v=1\r\ns=-\r\n', ' v=0\r\ns=-', 'v=0', 'v=0\r\n', 'v=0\r\na=\u0000', 'v=0\r\na=\u00e9', long, 5, null, undefined, {}, ['v=0\r\n']].map((sdp) => sigOffer(offer({ type: 'offer', sdp }))),
    ...['v=0\r\ns=-', null, undefined, 7, []].map((sdp) => sigOffer(offer(sdp))),
    ...[null, undefined, {}, [], 'x', { rd: 1 }, { kind: 'video' }, { rd: '1', kind: 'video' }, { rd: 2, kind: 'video' }, { rd: 1, kind: 'screen' }, { rd: 1, ch: 'rt' }].map((metadata) => sigOffer({ metadata })),
  ];
  for (const m of badHost) assert.equal(H2(m), null, JSON.stringify(m).slice(0, 200));
  const badViewer = [
    ...[{ rd: 1, ch: 'ctl' }, { rd: 1 }, { ch: 'rt' }, { rd: 1, kind: 'video' }, null].map((metadata) => sigRt({ metadata })),
    ...['binary', 'raw', 'default', 'constructor', '__proto__', '', null, undefined, 1].map((serialization) => sigRt({ serialization })),
    ...['', 'a b', 'x\n', 'x'.repeat(257), 5, null, undefined].map((label) => sigRt({ label })),
    ...['pranswer', 'offer', '', undefined].map((type) => sigAnswer(true, offer({ type, sdp: CHROME_VIDEO_ANSWER }))),
  ];
  for (const m of badViewer) assert.equal(V(m), null, JSON.stringify(m).slice(0, 200));
  const badIce = [{ candidate: '' }, { candidate: 'a=candidate:1 1 udp 1 1.2.3.4 5 typ host' }, { candidate: 'candidate:' }, { candidate: 'candidate:1\r\na=fingerprint:sha-256 00' },
    { candidate: 'candidate:' + 'x'.repeat(1001) }, { candidate: 5 }, { candidate: null }, { sdpMid: null, sdpMLineIndex: null }, { sdpMid: undefined, sdpMLineIndex: undefined },
    { sdpMid: 5 }, { sdpMid: '' }, { sdpMid: 'a b' }, { sdpMid: 'x'.repeat(257) }, { sdpMLineIndex: -1 }, { sdpMLineIndex: 256 }, { sdpMLineIndex: 0.5 }, { sdpMLineIndex: '0' },
    { usernameFragment: '' }, { usernameFragment: 5 }, { usernameFragment: 'a\nb' }];
  for (const over of badIce) {
    assert.equal(V(sigIce(over)), null, JSON.stringify(over).slice(0, 200));
    assert.equal(H2(sigIce(over)), null, JSON.stringify(over).slice(0, 200));
  }
  for (const c of [null, undefined, 'candidate:1', []]) assert.equal(V({ ...sigIce(), payload: { ...sigIce().payload, candidate: c } }), null, String(c));
});

// A stand-in for a PeerJS 1.5.5 Peer: what it hands to the server, what it is given, and its known connections.
function fakePeer() {
  const p = {
    server: [], handled: [], known: new Map(),
    socket: { sep: 1, send(m) { p.server.push(m); return 'server'; } },
    getConnection: (peerId, id) => p.known.get(peerId + ' ' + id) || null,
    _handleMessage(m) { p.handled.push(m); },
    disconnected: false,
  };
  return p;
}
const toServer = (m, dst) => ({ type: m.type, payload: m.payload, dst }); // what PeerJS passes to socket.send()

test('directSignaling: routes a connection once, by ctl or by the server', () => {
  const peer = fakePeer();
  const sent = [];
  let open = true;
  const links = { v1: { ctlId: 'dc_ctl1', send: (m) => { if (open) sent.push(m); return open; } } };
  const d = RD.directSignaling(peer, true, (id) => links[id] || null);
  const go = (m, dst = 'v1') => peer.socket.send(toServer(m, dst));

  // by ctl: the message as the other side's validator wants it, whatever class PeerJS put into it
  class Ice { constructor() { this.priv = 1; } toJSON() { return ICE; } }
  assert.equal(d.route('mc_k3j5h2x9qp'), '');
  go(sigOffer());
  go({ type: 'CANDIDATE', payload: { ...sigIce().payload, candidate: new Ice() } });
  assert.deepEqual(sent, [sigOffer(), sigIce()]);
  assert.ok(sent.every((m) => H2(m)));
  assert.equal(d.route('mc_k3j5h2x9qp'), 'ctl');
  assert.equal(peer.server.length, 0);
  open = false;
  go(sigIce());
  assert.equal(peer.server.length, 0, 'a connection never changes its route');

  // by the server: ctl closed at the first message, and it stays there
  go(sigOffer({ connectionId: 'mc_two' }));
  open = true;
  const ice2 = { ...sigIce(), payload: { ...sigIce().payload, connectionId: 'mc_two' } };
  go(ice2);
  assert.deepEqual(peer.server.map((m) => [m.type, m.payload.connectionId, m.dst]), [['OFFER', 'mc_two', 'v1'], ['CANDIDATE', 'mc_two', 'v1']]);
  assert.equal(d.route('mc_two'), 'server');

  // by the server: the ctl connection itself, a peer without a link, a message that is too big or not a valid sig, others
  peer.server.length = 0;
  sent.length = 0;
  const big = 'v=0\r\n' + 'a=x\r\n'.repeat(2400); // JSON escapes the line ends: over the limit only as a message
  const ctlIce = { type: 'CANDIDATE', payload: { candidate: ICE, type: 'data', connectionId: 'dc_ctl1' } };
  go(ctlIce);
  go(sigAnswer(false, { connectionId: 'dc_other' }), 'v2');
  assert.ok(RD.jsonSize(sigOffer({ sdp: { type: 'offer', sdp: big } })) > 16299 && big.length < 16384);
  go(sigOffer({ connectionId: 'mc_big', sdp: { type: 'offer', sdp: big } }));
  go(sigRt({ connectionId: 'dc_wrongway' }));
  go(sigOffer({ connectionId: 'mc_other', metadata: { rd: 1, kind: 'screen' } }));
  assert.equal(peer.socket.send({ type: 'HEARTBEAT' }), 'server', 'arguments and result pass through');
  assert.deepEqual(peer.server.map((m) => m.payload && m.payload.connectionId), ['dc_ctl1', 'dc_other', 'mc_big', 'dc_wrongway', 'mc_other', undefined]);
  assert.equal(sent.length, 0);

  // by the server: another ctl of the same peer, which is about to replace the first one
  peer.known.set('v1 dc_ctl2', { metadata: { rd: 1, ch: 'ctl' } });
  go(sigAnswer(false, { connectionId: 'dc_ctl2' }));
  assert.equal(d.route('dc_ctl2'), 'server');
  assert.equal(sent.length, 0);
  links.v2 = links.v1;
  go(sigIce({}, false), 'v2'); // same id as nothing before: a new connection of a peer that has a link by now
  assert.equal(d.route('dc_0a1b2c3d4e'), 'ctl');
});

test('directSignaling: remembers a bounded number of routes', () => {
  const peer = fakePeer();
  const d = RD.directSignaling(peer, true, () => ({ ctlId: 'dc_c', send: () => true }));
  for (let i = 0; i < 300; i++) peer.socket.send(toServer(sigOffer({ connectionId: 'mc_' + i }), 'v'));
  assert.equal(d.route('mc_0'), '');
  assert.equal(d.route('mc_43'), '');
  assert.equal(d.route('mc_44'), 'ctl');
  assert.equal(d.route('mc_299'), 'ctl');
  assert.equal(d.route('toString'), '');
});

test('directSignaling: receive() hands PeerJS only what it can use', () => {
  const peer = fakePeer();
  const d = RD.directSignaling(peer, false, (id) => (id === 'host' ? { ctlId: 'dc_ctl1', send: () => true } : null));
  assert.equal(d.receive('host', H2(sigIce())), false, 'a candidate for an unknown connection would be kept forever');
  assert.equal(d.receive('host', H2(sigAnswer(false))), false);
  assert.equal(d.receive('other', H2(sigOffer())), false, 'no link to that peer');
  assert.equal(d.receive('host', H2(sigOffer())), true);
  assert.deepEqual(peer.handled, [{ type: 'OFFER', payload: sigOffer().payload, src: 'host' }]);
  peer.known.set('host mc_k3j5h2x9qp', {});
  assert.equal(d.receive('host', H2(sigOffer())), false, 'an offer for a known id would close that connection');
  assert.equal(d.receive('host', H2(sigIce())), true);
  peer.known.set('host dc_ctl1', {});
  const forCtl = (m) => ({ ...m, payload: { ...m.payload, connectionId: 'dc_ctl1' } });
  assert.equal(d.receive('host', H2(forCtl(sigIce({}, false)))), false, 'never the ctl connection');
  assert.equal(d.receive('host', H2(forCtl(sigAnswer(false)))), false);
  peer.known.set('host dc_ctl2', { metadata: { rd: 1, ch: 'ctl' } });
  assert.equal(d.receive('host', H2(sigAnswer(false, { connectionId: 'dc_ctl2' }))), false, 'nor another ctl of that peer');
  assert.equal(peer.handled.length, 2);
  peer._handleMessage = () => { throw new Error('boom'); };
  assert.equal(d.receive('host', H2(sigIce())), false, 'an error of PeerJS stays here');
});

test('directSignaling: null without the PeerJS internals; offline calls are not refused', () => {
  const link = () => null;
  for (const broken of [null, undefined, {}, { ...fakePeer(), socket: null }, { ...fakePeer(), socket: {} }, { ...fakePeer(), _handleMessage: undefined },
    { ...fakePeer(), getConnection: undefined }]) assert.equal(RD.directSignaling(broken, true, link), null);
  class Peer { // like PeerJS: disconnected is a getter, call() looks at it
    constructor() { const { disconnected, ...rest } = fakePeer(); Object.assign(this, rest, { _disconnected: !disconnected, calls: [] }); }
    get disconnected() { return this._disconnected; }
    call(id) { if (this.disconnected) return undefined; this.calls.push(id); return { id }; }
  }
  const peer = new Peer();
  const d = RD.directSignaling(peer, true, link);
  assert.equal(peer.call('v1'), undefined);
  assert.deepEqual(d.offline.call('v1'), { id: 'v1' });
  assert.deepEqual(peer.calls, ['v1'], 'it is the same Peer');
  assert.equal(peer.disconnected, true);
});

test('rateLimit: a burst, then a steady rate', () => {
  const allow = RD.rateLimit(3, 2);
  assert.deepEqual([0, 0, 0, 0].map(allow), [true, true, true, false]);
  assert.deepEqual([400, 500, 500, 999, 1000].map(allow), [false, true, false, false, true]);
  assert.equal(allow(900), false, 'a clock that goes back gives nothing');
  assert.deepEqual([60000, 60000, 60000, 60000].map(allow), [true, true, true, false], 'never more than the burst');
});

test('validateHostMessage: hstats (complete normalized object, whitelisted enums, ranges -> null)', () => {
  const H = RD.validateHostMessage;
  const KEYS = ['t', 'codec', 'enc', 'hw', 'w', 'h', 'fps', 'cfps', 'kbps', 'tgt', 'max', 'bwe', 'qp', 'encMs', 'pacerMs', 'rtt', 'lim', 'path', 'hint'];
  const full = {
    t: 'hstats', codec: 'H264', enc: 'ExternalEncoder (VideoToolbox)', hw: true, w: 1920, h: 1080, fps: 59.94, cfps: 60, kbps: 10234,
    tgt: 12000, max: 12000, bwe: 27125, qp: 20.46, encMs: 3.25, pacerMs: 1.04, rtt: 0.5, lim: 'none', path: 'host', hint: 'motion',
  };
  assert.deepEqual(H(full), { ...full, fps: 59.9, qp: 20.5, encMs: 3.3, pacerMs: 1 });
  assert.deepEqual(Object.keys(H(full)), KEYS);
  assert.notEqual(H(full), full);
  // unknown fields are dropped (never IPs, SDP, ...)
  assert.deepEqual(H({ ...full, ip: '192.168.1.20', sdp: 'v=0', candidate: 'x', extra: { a: 1 } }), H(full));
  // minimal message: every field present with its empty value
  assert.deepEqual(H({ t: 'hstats' }), {
    t: 'hstats', codec: '', enc: '', hw: null, w: 0, h: 0, fps: null, cfps: null, kbps: null, tgt: null, max: null, bwe: null,
    qp: null, encMs: null, pacerMs: null, rtt: null, lim: 'none', path: '', hint: '',
  });
  const one = (field, value) => H({ t: 'hstats', [field]: value })[field];
  // enumerations
  for (const c of ['H264', 'VP8', 'VP9', 'AV1']) assert.equal(one('codec', c), c);
  for (const c of ['h264', 'h265', 'VP8 ', 'AV1X', '', 5, null, 'constructor', '__proto__', ['H264']]) assert.equal(one('codec', c), '', String(c));
  for (const p of ['host', 'srflx', 'prflx', 'relay']) assert.equal(one('path', p), p);
  for (const p of ['HOST', 'tcp', 'relay ', '', 1, 'toString']) assert.equal(one('path', p), '', String(p));
  for (const v of ['motion', 'detail', 'text']) assert.equal(one('hint', v), v);
  for (const v of ['Motion', '', 'speech', true, 'hasOwnProperty']) assert.equal(one('hint', v), '', String(v));
  for (const v of ['none', 'cpu', 'bandwidth', 'other']) assert.equal(one('lim', v), v);
  for (const v of ['quality', 'CPU', '', 'constructor']) assert.equal(one('lim', v), 'other', String(v));
  for (const v of [undefined, null, 5, true, {}, ['cpu']]) assert.equal(one('lim', v), 'none', String(v));
  assert.equal(one('hw', true), true);
  assert.equal(one('hw', false), false);
  for (const v of [1, 0, 'true', null, undefined, {}]) assert.equal(one('hw', v), null, String(v));
  // enc: display string (cleanText, 64 UTF-16 units)
  assert.equal(one('enc', '  libvpx\n(SW)‮ '), 'libvpx (SW)');
  assert.equal(one('enc', 'x'.repeat(100)), 'x'.repeat(64));
  for (const v of [5, null, {}, ['OpenH264']]) assert.equal(one('enc', v), '', String(v));
  // w / h: integer 0..16384, else 0
  for (const [v, want] of [[1280, 1280], [0, 0], [16384, 16384], [1279.6, 1280], [16385, 0], [-1, 0], [NaN, 0], ['720', 0], [Infinity, 0], [null, 0]]) {
    assert.equal(one('w', v), want, 'w ' + String(v));
    assert.equal(one('h', v), want, 'h ' + String(v));
  }
  // numbers: in range -> rounded (integer or 0.1); out of range / not finite / not a number -> null
  const RANGES = { fps: [240, true], cfps: [240, true], kbps: [1000000, false], tgt: [1000000, false], max: [1000000, false],
    bwe: [10000000, false], qp: [255, true], encMs: [10000, true], pacerMs: [10000, true], rtt: [60000, true] };
  for (const [f, [hi, tenths]] of Object.entries(RANGES)) {
    assert.equal(one(f, 0), 0, f);
    assert.equal(one(f, hi), hi, f);
    assert.equal(one(f, 12.34), tenths ? 12.3 : 12, f);
    assert.equal(one(f, 12.36), tenths ? 12.4 : 12, f);
    assert.equal(one(f, 12.5), tenths ? 12.5 : 13, f);
    for (const bad of [-0.01, -1, hi + 1, hi * 10, NaN, Infinity, -Infinity, '5', true, null, undefined, [], {}]) assert.equal(one(f, bad), null, f + ' ' + String(bad));
  }
  assert.equal(one('fps', 240.01), null);
  // the 16 KB limit applies
  assert.equal(H({ ...full, pad: 'y'.repeat(17000) }), null);
  assert.equal(H({ ...full, enc: 'y'.repeat(17000) }), null);
});

test('videoVerdict: first matching rule wins (relay > cpu > swhint > network > ok), exact codes and texts', () => {
  const VV = RD.videoVerdict;
  const OK = { code: 'ok', text: '' };
  const RELAY = 'Video goes through a relay (TURN) server, which adds delay and limits bandwidth. On one network this usually means Wi-Fi client/AP isolation or a guest network.';
  const CPU = (enc) => "The broadcaster's video encoder can't keep up" + (enc ? ' (' + enc + ')' : '') +
    ': lower the resolution or frame rate, keep Content on Motion, and turn on graphics acceleration in Chrome/Edge.';
  const SW = 'Software video encoder with Content set to Detail/Text: the frame rate can collapse while windows move. Use Motion.';
  const NET = (x) => 'The network only carries about ' + x + ' Mbit/s now: use 5 GHz Wi-Fi or Ethernet, or pick a lower Quality preset.';
  for (const s of [undefined, null, 5, 'relay', [], [{ path: 'relay' }], {}, { path: 'host', lim: 'none', hint: 'motion', hw: true }]) assert.deepEqual(VV(s), OK, JSON.stringify(s));
  // each rule on its own
  assert.deepEqual(VV({ path: 'relay' }), { code: 'relay', text: RELAY });
  for (const path of ['host', 'srflx', 'prflx', '', 'RELAY']) assert.equal(VV({ path }).code, 'ok', path);
  assert.deepEqual(VV({ lim: 'cpu' }), { code: 'cpu', text: CPU('') });
  assert.deepEqual(VV({ lim: 'cpu', enc: 'OpenH264' }), { code: 'cpu', text: CPU('OpenH264') });
  assert.equal(VV({ lim: 'cpu', enc: 'Open‮H264\n x' }).text, CPU('OpenH264 x'), 'enc is cleaned');
  assert.equal(VV({ lim: 'cpu', enc: 42 }).text, CPU(''));
  assert.deepEqual(VV({ hint: 'detail', hw: false }), { code: 'swhint', text: SW });
  assert.deepEqual(VV({ hint: 'text', hw: false }), { code: 'swhint', text: SW });
  for (const enc of ['OpenH264', 'openh264', 'libvpx', 'SimulcastEncoderAdapter (libvpx, libvpx)', 'libaom', 'SVT-AV1']) {
    assert.equal(VV({ hint: 'detail', enc, hw: null }).code, 'swhint', enc);
    assert.equal(VV({ hint: 'text', enc }).code, 'swhint', enc);
    assert.equal(VV({ hint: 'motion', enc, hw: false }).code, 'ok', 'motion: ' + enc);
    assert.equal(VV({ hint: '', enc, hw: false }).code, 'ok', 'no hint: ' + enc);
  }
  for (const enc of ['ExternalEncoder (VideoToolbox)', 'MediaFoundationVideoEncodeAccelerator', '', undefined]) {
    assert.equal(VV({ hint: 'detail', enc, hw: null }).code, 'ok', String(enc));
    assert.equal(VV({ hint: 'detail', enc, hw: true }).code, 'ok', String(enc));
  }
  assert.deepEqual(VV({ lim: 'bandwidth', bwe: 2500, max: 12000 }), { code: 'network', text: NET('2.5') });
  assert.equal(VV({ lim: 'bandwidth', bwe: 8399, max: 12000 }).text, NET('8.4'));
  assert.equal(VV({ lim: 'bandwidth', bwe: 8400, max: 12000 }).code, 'ok', 'not below 70% of max');
  assert.equal(VV({ lim: 'bandwidth', bwe: 0, max: 12000 }).text, NET('0.0'));
  for (const s of [{ lim: 'bandwidth', bwe: null, max: 12000 }, { lim: 'bandwidth', bwe: 2500, max: null }, { lim: 'bandwidth', bwe: '2500', max: 12000 },
    { lim: 'bandwidth', bwe: 2500 }, { lim: 'bandwidth', bwe: NaN, max: 12000 }, { lim: 'none', bwe: 2500, max: 12000 }, { lim: 'other', bwe: 2500, max: 12000 }]) {
    assert.deepEqual(VV(s), OK, JSON.stringify(s));
  }
  // precedence
  const all = { path: 'relay', lim: 'cpu', hint: 'detail', hw: false, enc: 'OpenH264', bwe: 1000, max: 12000 };
  assert.equal(VV(all).code, 'relay');
  assert.equal(VV({ ...all, path: 'host' }).code, 'cpu');
  assert.equal(VV({ ...all, path: 'srflx', lim: 'bandwidth' }).code, 'swhint');
  assert.equal(VV({ ...all, path: 'prflx', lim: 'bandwidth', hint: 'motion' }).code, 'network');
  assert.equal(VV({ ...all, path: 'host', lim: 'none', hint: 'motion' }).code, 'ok');
  // a validated hstats message feeds straight in; a fresh result object every call
  const msg = RD.validateHostMessage({ t: 'hstats', codec: 'H264', enc: 'OpenH264', hw: false, hint: 'detail', lim: 'none', path: 'host', bwe: 900, max: 12000 });
  assert.equal(VV(msg).code, 'swhint');
  assert.equal(VV(RD.validateHostMessage({ t: 'hstats', path: 'relay' })).code, 'relay');
  assert.deepEqual(VV(RD.validateHostMessage({ t: 'hstats' })), OK);
  assert.notEqual(VV({}), VV({}));
});

// =============================================================================================
// tools/sync_common.py
// =============================================================================================
function findPython() {
  for (const cmd of [process.env.PYTHON, 'python3', 'python'].filter(Boolean)) {
    const r = spawnSync(cmd, ['-c', 'import sys; print(sys.version_info[0])'], { encoding: 'utf8' });
    if (r.status === 0 && r.stdout.trim() === '3') return cmd;
  }
  return null;
}
const PY = findPython();
const SYNC = path.join(ROOT, 'tools', 'sync_common.py');
const runSync = (root, ...args) => spawnSync(PY, [SYNC, '--root', root, ...args], { encoding: 'utf8' });

function makeProject(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rdsync-'));
  for (const [rel, content] of Object.entries(files)) {
    const p = path.join(dir, ...rel.split('/'));
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, content);
  }
  return dir;
}
const readP = (dir, rel) => fs.readFileSync(path.join(dir, ...rel.split('/')), 'utf8');
const VIEWER_HTML = '<!doctype html>\r\n<html><head>\r\n<script>/*RD-COMMON-BEGIN*/stale/*RD-COMMON-END*/</script>\r\n</head><body>\r\n<script>\r\n/*RD-VIEWER-INPUT-BEGIN*/\r\n/*RD-VIEWER-INPUT-END*/\r\n</script>\r\n<script>main();</script>\r\n</body></html>\r\n';
const HOST_HTML = '<html><script>\n/*RD-COMMON-BEGIN*/\n/*RD-COMMON-END*/\nstart();\n</script></html>\n';
const COMMON_JS = 'var RD = { x: "é" };\n';
const INPUT_JS = 'var RDInput = {};\r\n';

test('sync_common.py: inlines, is idempotent, --check, preserves everything outside the markers', { skip: !PY && 'python3 not found' }, () => {
  const dir = makeProject({ 'src/rdcommon.js': COMMON_JS, 'src/viewer-input.js': INPUT_JS, 'viewer.html': VIEWER_HTML, 'host/host.html': HOST_HTML });
  try {
    let r = runSync(dir, '--check');
    assert.equal(r.status, 1, r.stderr + r.stdout);
    assert.equal(readP(dir, 'viewer.html'), VIEWER_HTML, '--check writes nothing');
    r = runSync(dir);
    assert.equal(r.status, 0, r.stderr);
    const v = readP(dir, 'viewer.html');
    assert.equal(v, '<!doctype html>\r\n<html><head>\r\n<script>/*RD-COMMON-BEGIN*/\n' + COMMON_JS + '\n/*RD-COMMON-END*/</script>\r\n</head><body>\r\n<script>\r\n/*RD-VIEWER-INPUT-BEGIN*/\n' + INPUT_JS + '\n/*RD-VIEWER-INPUT-END*/\r\n</script>\r\n<script>main();</script>\r\n</body></html>\r\n');
    assert.equal(readP(dir, 'host/host.html'), '<html><script>\n/*RD-COMMON-BEGIN*/\n' + COMMON_JS + '\n/*RD-COMMON-END*/\nstart();\n</script></html>\n');
    r = runSync(dir);
    assert.equal(r.status, 0);
    assert.equal(readP(dir, 'viewer.html'), v, 'idempotent');
    assert.equal(runSync(dir, '--check').status, 0);
    assert.equal(runSync(dir, '--check', '--strict').status, 0);
    fs.writeFileSync(path.join(dir, 'src', 'rdcommon.js'), COMMON_JS + '// changed\n');
    r = runSync(dir, '--check');
    assert.equal(r.status, 1);
    assert.match(r.stdout, /OUT OF DATE: viewer\.html/);
    assert.match(r.stdout, /OUT OF DATE: host\/host\.html/);
    assert.equal(runSync(dir).status, 0);
    assert.ok(readP(dir, 'host/host.html').includes('// changed'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('sync_common.py: missing files warn and skip (exit 0) unless --strict (exit 2)', { skip: !PY && 'python3 not found' }, () => {
  const dir = makeProject({ 'src/rdcommon.js': COMMON_JS, 'viewer.html': VIEWER_HTML });
  try {
    let r = runSync(dir);
    assert.equal(r.status, 0, r.stderr);
    assert.match(r.stderr, /viewer-input\.js not found/);
    assert.match(r.stderr, /host\/host\.html not found/);
    assert.ok(readP(dir, 'viewer.html').includes(COMMON_JS));
    assert.ok(readP(dir, 'viewer.html').includes('/*RD-VIEWER-INPUT-BEGIN*/\r\n/*RD-VIEWER-INPUT-END*/'), 'skipped pair untouched');
    assert.equal(runSync(dir, '--strict').status, 2);
    assert.equal(runSync(dir, '--check').status, 0);
    assert.equal(runSync(dir, '--check', '--strict').status, 2);
    // a page without markers: warning (exit 0), --strict: exit 2
    fs.mkdirSync(path.join(dir, 'host'));
    fs.writeFileSync(path.join(dir, 'host', 'host.html'), '<html></html>\n');
    fs.writeFileSync(path.join(dir, 'src', 'viewer-input.js'), INPUT_JS);
    r = runSync(dir);
    assert.equal(r.status, 0);
    assert.match(r.stderr, /host\/host\.html has no/);
    assert.equal(readP(dir, 'host/host.html'), '<html></html>\n');
    assert.equal(runSync(dir, '--strict').status, 2);
    // nothing at all: fine (exit 0)
    const empty = makeProject({});
    try { assert.equal(runSync(empty).status, 0); } finally { fs.rmSync(empty, { recursive: true, force: true }); }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('sync_common.py: refuses unsafe sources and malformed markers (exit 2, nothing written)', { skip: !PY && 'python3 not found' }, () => {
  const unsafe = [
    'var s = "</script>";\n',
    'var s = "</SCRIPT >";\n',
    'var m = "/*RD-COMMON-END*/";\n',
    'var m = "/*RD-VIEWER-INPUT-BEGIN*/";\n',
    'var a = "<!--", b = "<script>";\n',
  ];
  for (const src of unsafe) {
    const dir = makeProject({ 'src/rdcommon.js': src, 'src/viewer-input.js': INPUT_JS, 'viewer.html': VIEWER_HTML, 'host/host.html': HOST_HTML });
    try {
      const r = runSync(dir);
      assert.equal(r.status, 2, src);
      assert.match(r.stderr, /refusing/);
      assert.equal(readP(dir, 'viewer.html'), VIEWER_HTML);
      assert.equal(readP(dir, 'host/host.html'), HOST_HTML);
      assert.equal(runSync(dir, '--check').status, 2);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
  const badPages = [
    '<script>/*RD-COMMON-BEGIN*//*RD-COMMON-BEGIN*//*RD-COMMON-END*/</script>',
    '<script>/*RD-COMMON-END*//*RD-COMMON-BEGIN*/</script>',
    '<script>/*RD-COMMON-BEGIN*/</script>',
    '<p>/*RD-COMMON-BEGIN*//*RD-COMMON-END*/</p>',
    '<script>/*RD-COMMON-BEGIN*/</script><script>/*RD-COMMON-END*/</script>',
    '<script></script>/*RD-COMMON-BEGIN*/x/*RD-COMMON-END*/',
    '<script>/*RD-COMMON-BEGIN*/x/*RD-COMMON-END*/',
  ];
  for (const page of badPages) {
    const dir = makeProject({ 'src/rdcommon.js': COMMON_JS, 'viewer.html': VIEWER_HTML, 'host/host.html': page });
    try {
      const r = runSync(dir);
      assert.equal(r.status, 2, page + '\n' + r.stderr);
      assert.equal(readP(dir, 'viewer.html'), VIEWER_HTML, 'other pages are not written either');
      assert.equal(readP(dir, 'host/host.html'), page);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
});

test('sync_common.py: the real rdcommon.js inlines cleanly and runs inside a page script', { skip: !PY && 'python3 not found' }, () => {
  const dir = makeProject({ 'src/rdcommon.js': SRC, 'host/host.html': HOST_HTML.replace('start();', 'window.ok = !!RD.sha256;') });
  try {
    assert.equal(runSync(dir).status, 0);
    const html = readP(dir, 'host/host.html');
    const js = /<script>([\s\S]*?)<\/script>/.exec(html)[1];
    const ctx = vm.createContext({ TextEncoder, URL, setTimeout, clearTimeout });
    ctx.window = ctx;
    vm.runInContext(js, ctx);
    assert.equal(ctx.ok, true);
    assert.equal(ctx.RD.formatCode('abcdefgh'), 'ABCD-EFGH');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('project pages (if present) are in sync with the sources', { skip: !PY && 'python3 not found' }, (t) => {
  const pages = ['viewer.html', 'host/host.html'].filter((p) => fs.existsSync(path.join(ROOT, ...p.split('/'))));
  if (pages.length === 0) { t.skip('no pages yet'); return; }
  const r = spawnSync(PY, [SYNC, '--check'], { encoding: 'utf8' });
  assert.equal(r.status, 0, 'run: python tools/sync_common.py\n' + r.stdout + r.stderr);
});

test('chat messages', () => {
  assert.deepEqual(RD.validateViewerMessage({ t: 'chat', s: ' hi\u0000 ', x: 1 }, 'ctl', true), { t: 'chat', s: 'hi' });
  assert.equal(RD.validateViewerMessage({ t: 'chat', s: 'hi' }, 'ctl', false), null, 'only after the login');
  assert.equal(RD.validateViewerMessage({ t: 'chat', s: 'hi' }, 'rt', true), null);
  for (const s of [undefined, 1, '', '  ', null]) assert.equal(RD.validateViewerMessage({ t: 'chat', s }, 'ctl', true), null);
  assert.equal(RD.validateViewerMessage({ t: 'chat', s: 'x'.repeat(2000) }, 'ctl', true).s.length, RD.CHAT_MAX);
  assert.deepEqual(RD.validateHostMessage({ t: 'chat', ok: true }), { t: 'chat', ok: true });
  assert.deepEqual(RD.validateHostMessage({ t: 'chat', s: 'yo', from: 'A' }), { t: 'chat', s: 'yo', from: 'A' });
  assert.equal(RD.validateHostMessage({ t: 'chat' }), null);
});

test('the quality follows the connection', () => {
  const a = RD.adaptStart();
  let t = 0;
  const run = (n, s, want = 12000) => { for (let i = 0; i < n; i++) { t += 1000; RD.adaptNext(a, Object.assign({ kbps: 2000, tgt: 2500, max: 12000, lim: 'none' }, s), t, want); } return a.step; };
  assert.equal(run(60, { bwe: 60000, tgt: 12000, kbps: 9000 }), 0, 'a fast connection keeps everything');
  assert.equal(run(60, { bwe: 3000, kbps: 20 }), 0, 'a still picture says nothing');
  assert.equal(run(3, { bwe: 6000, tgt: 6000, kbps: 5000 }), 0, 'not at once');
  assert.equal(run(1, { bwe: 6000, tgt: 6000, kbps: 5000 }), 1);
  const last = RD.ADAPT_STEPS.length - 1;
  assert.equal(run(4, { bwe: 300, lim: 'bandwidth' }), last, 'as far as needed in one go');
  assert.equal(run(6, { bwe: 60000, tgt: 450, max: 450, kbps: 300 }), 0, 'and back');
  // Stuck estimate: the next step is tried, and after a failure less and less often.
  run(4, { bwe: 6000, tgt: 6000, kbps: 5000 });
  const ok = { bwe: 6000, tgt: 3600, max: 3600, kbps: 3000 };
  assert.equal(run(9, ok), 1);
  assert.equal(run(1, ok), 0, 'tried after 10 s');
  const slow = { bwe: 6000, tgt: 6000, kbps: 5000 };
  assert.equal(run(10, slow), 0, 'the estimate gets time to grow');
  assert.equal(run(1, slow), 1, 'failed');
  assert.equal(run(19, ok), 1);
  assert.equal(run(1, ok), 0, 'the next try after 20 s');
  assert.equal(RD.adaptNext(RD.adaptStart(), { bwe: null, kbps: 1, max: 1 }, 1, 12000), false);
});

test('a hiccup of the Wi-Fi does not ruin the picture', () => {
  const at = (path, rtt) => {
    const a = RD.adaptStart();
    let t = 0;
    return (n, bwe, max) => { for (let i = 0; i < n; i++) { t += 1000; RD.adaptNext(a, { bwe, kbps: bwe * 0.9, tgt: bwe * 0.95, max, lim: 'bandwidth', path, rtt }, t, 12000); } return a.step; };
  };
  let go = at('srflx', 40);
  go(1, 200, 12000);
  assert.equal(go(3, 4000, 12000), 1, 'the best of the samples counts, not the worst');
  go = at('host', 5);
  assert.equal(go(60, 300, 12000), 1, 'in the same house: never below 720p');
  go = at('prflx', 3);
  assert.equal(go(60, 300, 12000), 1);
  go = at('relay', 3);
  assert.equal(go(60, 300, 12000), RD.ADAPT_STEPS.length - 1, 'a slow way outside still gets what it can carry');
});

test('hevc: on must be a boolean, only on ctl after the login', () => {
  const V = (m, ch = 'ctl', auth = true) => RD.validateViewerMessage(m, ch, auth);
  assert.deepEqual(V({ t: 'hevc', on: true, x: 1 }), { t: 'hevc', on: true });
  assert.deepEqual(V({ t: 'hevc', on: false }), { t: 'hevc', on: false });
  for (const on of [1, 'true', null, undefined, {}]) assert.equal(V({ t: 'hevc', on }), null);
  assert.equal(V({ t: 'hevc', on: true }, 'rt'), null);
  assert.equal(V({ t: 'hevc', on: true }, 'ctl', false), null);
});

test('hifps: on must be a boolean, only on ctl after the login', () => {
  const V = (m, ch = 'ctl', auth = true) => RD.validateViewerMessage(m, ch, auth);
  assert.deepEqual(V({ t: 'hifps', on: true, x: 1 }), { t: 'hifps', on: true });
  assert.deepEqual(V({ t: 'hifps', on: false }), { t: 'hifps', on: false });
  for (const on of [1, 'true', null, undefined, {}]) assert.equal(V({ t: 'hifps', on }), null);
  assert.equal(V({ t: 'hifps', on: true }, 'rt'), null);
  assert.equal(V({ t: 'hifps', on: true }, 'ctl', false), null);
});

test('qrCode: sizes, fixed patterns, too long', () => {
  for (const [len, v] of [[1, 1], [17, 1], [18, 2], [78, 4], [79, 5], [134, 6], [135, 7], [230, 9], [231, 10], [271, 10]]) {
    const q = RD.qrCode('x'.repeat(len));
    assert.equal(q.length, v * 4 + 17, len + ' bytes');
    assert.ok(q.every((r) => r.length === q.length && r.every((m) => typeof m === 'boolean')));
    for (const [x, y] of [[0, 0], [q.length - 7, 0], [0, q.length - 7]]) {
      assert.ok(q[y].slice(x, x + 7).every(Boolean) && q[y + 3][x + 3] && !q[y + 1][x + 1], 'finder pattern');
    }
    assert.equal(q[q.length - 8][8], true);
  }
  assert.equal(RD.qrCode('x'.repeat(272)), null);
  assert.equal(RD.qrCode('\u00e9'.repeat(136)), null, 'bytes count, not characters');
});

test('newerVersion', () => {
  for (const [a, b] of [['v1.6', '1.5.0'], ['1.10', '1.9.9'], ['v2', '1.6.0'], ['1.6.1', 'v1.6']]) {
    assert.equal(RD.newerVersion(a, b), true, a + ' > ' + b);
    assert.equal(RD.newerVersion(b, a), false, b + ' < ' + a);
  }
  for (const a of ['v1.6', '', 'undefined', null, 'v9-beta', '9 <b>']) assert.equal(RD.newerVersion(a, '1.6.0'), false, String(a));
});
