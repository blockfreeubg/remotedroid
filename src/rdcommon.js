/*
 * RemoteDesk shared library (canonical source: src/rdcommon.js). See SPEC.md sections 2, 3, 5, 10.
 *
 * UMD: in a browser page it defines globalThis.RD; under Node/CommonJS it is module.exports.
 * Zero dependencies. Written in conservative ES5 style (plus Promise / typed arrays / TextEncoder /
 * URL, all feature-checked where it matters) so it runs unchanged in Chrome, Edge, Firefox,
 * Safari (iOS 15+) and Xbox Edge.
 *
 * This file is inlined verbatim into viewer.html and host/host.html by tools/sync_common.py.
 * Never edit the inlined copies; edit this file and re-run the sync tool. This file must never
 * contain an HTML end-of-script tag or the sync marker comments.
 */
(function (root, factory) {
  'use strict';
  var RD = factory(root);
  if (typeof module === 'object' && module !== null && module.exports) {
    module.exports = RD;
  }
  if (typeof module !== 'object' || module === null || (root && root.document)) {
    root.RD = RD;
  }
}(typeof globalThis !== 'undefined' ? globalThis
  : typeof self !== 'undefined' ? self
    : typeof window !== 'undefined' ? window
      : this, function (root) {
  'use strict';

  var hasOwn = Object.prototype.hasOwnProperty;
  function has(obj, key) { return hasOwn.call(obj, key); }

  // ---------------------------------------------------------------------------------------------
  // Constants (SPEC section 2 and 3)
  // ---------------------------------------------------------------------------------------------
  var VERSION = '1.0.0';
  var PROTO = 2;
  // These two keep the name this project had until December 2026: with other ones, pages and host.py of different versions
  // would not find each other any more.
  var ID_PREFIX = 'rdroid-';
  var KDF_SALT = 'remotedroid.v1';
  var KDF_ITERATIONS = 20000;
  var CODE_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
  var CODE_LENGTH = 12;
  var MAX_MSG_BYTES = 16384;
  var PEERJS_URLS = [
    'https://cdn.jsdelivr.net/npm/peerjs@1.5.5/dist/peerjs.min.js',
    'https://unpkg.com/peerjs@1.5.5/dist/peerjs.min.js'
  ];
  var PEERJS_SRI = 'sha384-x0YgkOr/3UOZP2CRDxGW9e0Q+2Qjyr3uJrm4xU32Y7ZCNAo7Cc7bjhrZMi/dwczu';
  var PEERJS_TIMEOUT_MS = 15000;
  var VIDEO_CODECS = ['auto', 'H264', 'VP8', 'VP9', 'AV1'];
  var AUTO_CODEC_ORDER = ['H264', 'VP8', 'VP9', 'AV1'];
  var MAX_SAFE_INT = 9007199254740991;
  var MAX_SCREENS = 8;            // shared at the same time (SPEC section 17)
  var MAX_SCREEN_ID = 1000000000;

  // ---------------------------------------------------------------------------------------------
  // Small helpers
  // ---------------------------------------------------------------------------------------------
  function isNum(v) {
    return typeof v === 'number' && isFinite(v);
  }

  // Clamp v into [lo, hi]. Non-numeric / NaN input yields lo.
  function clamp(v, lo, hi) {
    v = Number(v);
    if (v !== v) return lo;
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function isObj(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
  }

  function isInt(v, lo, hi) {
    return typeof v === 'number' && isFinite(v) && Math.floor(v) === v && v >= lo && v <= hi;
  }

  function absent(v) {
    return v === undefined || v === null;
  }

  // 1 / true -> 1, 0 / false -> 0, anything else -> -1
  function flag01(v) {
    if (v === 1 || v === true) return 1;
    if (v === 0 || v === false) return 0;
    return -1;
  }

  function getCrypto() {
    var c = root && root.crypto;
    return (c && typeof c.getRandomValues === 'function') ? c : null;
  }

  function getSubtle() {
    var c = root && root.crypto;
    var s = c && c.subtle;
    return (s && typeof s.importKey === 'function' && typeof s.sign === 'function' &&
      typeof s.deriveBits === 'function') ? s : null;
  }

  // Cryptographically secure random bytes (crypto.getRandomValues works in insecure contexts too).
  function randomBytes(n) {
    if (!isInt(n, 0, 1 << 30)) throw new Error('randomBytes: invalid length');
    var c = getCrypto();
    if (!c) throw new Error('No secure random number generator (crypto.getRandomValues) is available');
    var out = new Uint8Array(n);
    for (var off = 0; off < n; off += 65536) {
      c.getRandomValues(out.subarray(off, Math.min(n, off + 65536)));
    }
    return out;
  }

  // ---------------------------------------------------------------------------------------------
  // Codes (SPEC section 3)
  // ---------------------------------------------------------------------------------------------
  var CODE_STRIP_RE = /[ \t\r\n\-_.]/g;

  // NFKC, drop ASCII space/tab/CR/LF/-/_/., then ASCII-only uppercase.
  function normalizeCode(s) {
    if (typeof s === 'number') s = String(s);
    if (typeof s !== 'string') return '';
    if (typeof s.normalize === 'function') {
      try { s = s.normalize('NFKC'); } catch (e) { /* keep the raw string */ }
    }
    s = s.replace(CODE_STRIP_RE, '');
    return s.replace(/[a-z]+/g, function (m) { return m.toUpperCase(); });
  }

  // Validates an already-normalized code.
  function validateCode(norm) {
    if (typeof norm !== 'string' || norm.length === 0) {
      return { ok: false, error: 'Enter the code shown on the broadcaster.' };
    }
    if (!/^[A-Z0-9]+$/.test(norm)) {
      return { ok: false, error: 'The code may only contain letters A-Z and digits 0-9 (spaces and dashes are ignored).' };
    }
    if (norm.length < 6) {
      return { ok: false, error: 'The code is too short (at least 6 letters/digits).' };
    }
    if (norm.length > 64) {
      return { ok: false, error: 'The code is too long (at most 64 letters/digits).' };
    }
    if (/^[0-9]+$/.test(norm) && norm.length < 10) {
      return { ok: false, error: 'A code made only of digits must be at least 10 digits long.' };
    }
    return { ok: true };
  }

  // Display only: groups of 4 joined by '-'. (Input is normalized first, so it is idempotent.)
  function formatCode(norm) {
    var s = normalizeCode(norm);
    var parts = [];
    for (var i = 0; i < s.length; i += 4) parts.push(s.slice(i, i + 4));
    return parts.join('-');
  }

  // 12 characters from CODE_ALPHABET, CSPRNG with rejection sampling (no modulo bias).
  function generateCode(length) {
    var len = isInt(length, 6, 64) ? length : CODE_LENGTH;
    var n = CODE_ALPHABET.length;
    var limit = 256 - (256 % n);
    var out = '';
    while (out.length < len) {
      var buf = randomBytes(32);
      for (var i = 0; i < buf.length && out.length < len; i++) {
        if (buf[i] < limit) out += CODE_ALPHABET.charAt(buf[i] % n);
      }
    }
    return out;
  }

  function codeStrength(norm) {
    return String(norm === undefined || norm === null ? '' : norm).length < 10 ? 'weak' : 'ok';
  }

  // ---------------------------------------------------------------------------------------------
  // Bytes / UTF-8 / hex
  // ---------------------------------------------------------------------------------------------
  // Pure-JS UTF-8 encoder (lone surrogates -> U+FFFD, exactly like TextEncoder).
  function utf8Js(s) {
    s = String(s);
    var out = [];
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c < 0x80) {
        out.push(c);
      } else if (c < 0x800) {
        out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      } else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length &&
        s.charCodeAt(i + 1) >= 0xdc00 && s.charCodeAt(i + 1) <= 0xdfff) {
        var cp = 0x10000 + ((c - 0xd800) << 10) + (s.charCodeAt(i + 1) - 0xdc00);
        i++;
        out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 63), 0x80 | ((cp >> 6) & 63), 0x80 | (cp & 63));
      } else {
        if (c >= 0xd800 && c <= 0xdfff) c = 0xfffd;
        out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      }
    }
    return new Uint8Array(out);
  }

  var textEncoder = null;
  function utf8(s) {
    s = String(s);
    if (typeof TextEncoder === 'function') {
      try {
        if (!textEncoder) textEncoder = new TextEncoder();
        return textEncoder.encode(s);
      } catch (e) { /* fall through */ }
    }
    return utf8Js(s);
  }

  // Number of UTF-8 bytes of a JS string (lone surrogates count as 3, like U+FFFD).
  function utf8Length(s) {
    var n = 0;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c < 0x80) n += 1;
      else if (c < 0x800) n += 2;
      else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length &&
        s.charCodeAt(i + 1) >= 0xdc00 && s.charCodeAt(i + 1) <= 0xdfff) { n += 4; i++; }
      else n += 3;
    }
    return n;
  }

  // Accepts Uint8Array (returned as is), ArrayBuffer, any ArrayBuffer view, array of byte values,
  // or a string (UTF-8 encoded).
  function toBytes(x) {
    if (x instanceof Uint8Array) return x;
    if (typeof x === 'string') return utf8(x);
    if (x && Object.prototype.toString.call(x) === '[object ArrayBuffer]') return new Uint8Array(x);
    if (x && typeof ArrayBuffer !== 'undefined' && ArrayBuffer.isView && ArrayBuffer.isView(x)) {
      return new Uint8Array(x.buffer, x.byteOffset, x.byteLength);
    }
    if (Array.isArray(x)) {
      var out = new Uint8Array(x.length);
      for (var i = 0; i < x.length; i++) out[i] = x[i] & 255;
      return out;
    }
    throw new TypeError('expected bytes (Uint8Array, ArrayBuffer, array or string)');
  }

  var HEX_CHARS = '0123456789abcdef';
  function toHex(bytes) {
    bytes = toBytes(bytes);
    var s = '';
    for (var i = 0; i < bytes.length; i++) {
      s += HEX_CHARS.charAt(bytes[i] >> 4) + HEX_CHARS.charAt(bytes[i] & 15);
    }
    return s;
  }

  function fromHex(hex) {
    if (typeof hex !== 'string' || hex.length % 2 !== 0 || !/^[0-9a-fA-F]*$/.test(hex)) {
      throw new Error('invalid hex string');
    }
    var out = new Uint8Array(hex.length / 2);
    for (var i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
    return out;
  }

  // ---------------------------------------------------------------------------------------------
  // Pure-JS SHA-256 / HMAC-SHA256 / PBKDF2-HMAC-SHA256 (FIPS 180-4, RFC 2104, RFC 8018)
  // ---------------------------------------------------------------------------------------------
  var SHA256_K = new Int32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ]);
  var SHA256_IV = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];

  // One compression round. H: Int32Array(8) state (updated in place); w: Int32Array(64) whose
  // first 16 entries hold the block as big-endian words (entries 16..63 are overwritten).
  function sha256Compress(H, w) {
    var i, x, y, t1, t2;
    for (i = 16; i < 64; i++) {
      x = w[i - 15];
      y = w[i - 2];
      w[i] = ((((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3)) +
        (((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10)) +
        w[i - 7] + w[i - 16]) | 0;
    }
    var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
    for (i = 0; i < 64; i++) {
      t1 = (h + (((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))) +
        ((e & f) ^ (~e & g)) + SHA256_K[i] + w[i]) | 0;
      t2 = ((((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))) +
        ((a & b) ^ (a & c) ^ (b & c))) | 0;
      h = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    H[0] = (H[0] + a) | 0; H[1] = (H[1] + b) | 0; H[2] = (H[2] + c) | 0; H[3] = (H[3] + d) | 0;
    H[4] = (H[4] + e) | 0; H[5] = (H[5] + f) | 0; H[6] = (H[6] + g) | 0; H[7] = (H[7] + h) | 0;
  }

  function loadBlock(w, bytes, off) {
    for (var j = 0; j < 16; j++, off += 4) {
      w[j] = (bytes[off] << 24) | (bytes[off + 1] << 16) | (bytes[off + 2] << 8) | bytes[off + 3];
    }
  }

  // Writes the first maxLen (<= 32) bytes of the big-endian words H[0..7] to out[off...].
  function wordsToBytes(H, out, off, maxLen) {
    for (var n = 0; n < maxLen && n < 32; n++) {
      out[off + n] = (H[n >> 2] >>> (24 - 8 * (n & 3))) & 255;
    }
  }

  // Incremental SHA-256 (single use: update()* then digest()).
  function Sha256() {
    this.H = new Int32Array(SHA256_IV);
    this.w = new Int32Array(64);
    this.buf = new Uint8Array(64);
    this.bufLen = 0;
    this.total = 0;
  }
  Sha256.prototype.update = function (data) {
    data = toBytes(data);
    var n = data.length, i = 0, buf = this.buf;
    this.total += n;
    while (i < n) {
      if (this.bufLen === 0 && n - i >= 64) {
        loadBlock(this.w, data, i);
        sha256Compress(this.H, this.w);
        i += 64;
      } else {
        buf[this.bufLen++] = data[i++];
        if (this.bufLen === 64) {
          loadBlock(this.w, buf, 0);
          sha256Compress(this.H, this.w);
          this.bufLen = 0;
        }
      }
    }
    return this;
  };
  Sha256.prototype.digest = function () {
    var buf = this.buf, len = this.bufLen;
    var bitsHi = Math.floor(this.total / 0x20000000);
    var bitsLo = (this.total * 8) >>> 0;
    buf[len++] = 0x80;
    if (len > 56) {
      while (len < 64) buf[len++] = 0;
      loadBlock(this.w, buf, 0);
      sha256Compress(this.H, this.w);
      len = 0;
    }
    while (len < 56) buf[len++] = 0;
    buf[56] = (bitsHi >>> 24) & 255; buf[57] = (bitsHi >>> 16) & 255;
    buf[58] = (bitsHi >>> 8) & 255; buf[59] = bitsHi & 255;
    buf[60] = (bitsLo >>> 24) & 255; buf[61] = (bitsLo >>> 16) & 255;
    buf[62] = (bitsLo >>> 8) & 255; buf[63] = bitsLo & 255;
    loadBlock(this.w, buf, 0);
    sha256Compress(this.H, this.w);
    var out = new Uint8Array(32);
    wordsToBytes(this.H, out, 0, 32);
    return out;
  };

  function sha256(data) {
    return new Sha256().update(data).digest();
  }

  // HMAC key block: keys longer than 64 bytes are hashed first, then zero-padded to 64 bytes.
  function hmacKeyBlock(key) {
    key = toBytes(key);
    if (key.length > 64) key = sha256(key);
    var k = new Uint8Array(64);
    k.set(key);
    return k;
  }

  function hmacSha256(key, msg) {
    var k = hmacKeyBlock(key);
    var ipad = new Uint8Array(64), opad = new Uint8Array(64);
    for (var i = 0; i < 64; i++) { ipad[i] = k[i] ^ 0x36; opad[i] = k[i] ^ 0x5c; }
    var inner = new Sha256().update(ipad).update(toBytes(msg)).digest();
    return new Sha256().update(opad).update(inner).digest();
  }

  // PBKDF2-HMAC-SHA256. The HMAC inner/outer states after the key block are computed once, so each
  // iteration costs exactly two compression rounds (20000 iterations take a few milliseconds).
  function pbkdf2Sha256(password, salt, iterations, dkLen) {
    password = toBytes(password);
    salt = toBytes(salt);
    if (!isInt(iterations, 1, 0xffffffff)) throw new Error('pbkdf2Sha256: iterations must be a positive integer');
    if (!isInt(dkLen, 1, 1 << 24)) throw new Error('pbkdf2Sha256: dkLen must be a positive integer');
    var k = hmacKeyBlock(password);
    var w = new Int32Array(64);
    var istate = new Int32Array(SHA256_IV), ostate = new Int32Array(SHA256_IV);
    var pad = new Uint8Array(64), j;
    for (j = 0; j < 64; j++) pad[j] = k[j] ^ 0x36;
    loadBlock(w, pad, 0);
    sha256Compress(istate, w);
    for (j = 0; j < 64; j++) pad[j] = k[j] ^ 0x5c;
    loadBlock(w, pad, 0);
    sha256Compress(ostate, w);

    var out = new Uint8Array(dkLen);
    var nBlocks = Math.ceil(dkLen / 32);
    var saltInt = new Uint8Array(salt.length + 4);
    saltInt.set(salt);
    var H = new Int32Array(8), U = new Int32Array(8), T = new Int32Array(8);
    for (var blk = 1; blk <= nBlocks; blk++) {
      saltInt[salt.length] = (blk >>> 24) & 255;
      saltInt[salt.length + 1] = (blk >>> 16) & 255;
      saltInt[salt.length + 2] = (blk >>> 8) & 255;
      saltInt[salt.length + 3] = blk & 255;
      var u1 = hmacSha256(k, saltInt);
      for (j = 0; j < 8; j++) {
        U[j] = (u1[j * 4] << 24) | (u1[j * 4 + 1] << 16) | (u1[j * 4 + 2] << 8) | u1[j * 4 + 3];
        T[j] = U[j];
      }
      // Fixed padding of a 32-byte message that follows one 64-byte key block: 96 bytes = 768 bits.
      w[8] = 0x80000000 | 0;
      for (j = 9; j < 15; j++) w[j] = 0;
      w[15] = 768;
      for (var it = 1; it < iterations; it++) {
        for (j = 0; j < 8; j++) { H[j] = istate[j]; w[j] = U[j]; }
        sha256Compress(H, w);
        for (j = 0; j < 8; j++) { U[j] = ostate[j]; w[j] = H[j]; }
        sha256Compress(U, w);
        for (j = 0; j < 8; j++) T[j] ^= U[j];
      }
      wordsToBytes(T, out, (blk - 1) * 32, Math.min(32, dkLen - (blk - 1) * 32));
    }
    return out;
  }

  // ---------------------------------------------------------------------------------------------
  // Async crypto: WebCrypto when available (secure contexts), otherwise the pure-JS code above.
  // Any WebCrypto failure also falls back to pure JS (both give identical bytes; tested).
  // ---------------------------------------------------------------------------------------------
  function withCrypto(opts, webFn, jsFn) {
    var subtle = (opts && opts.forcePureJs) ? null : getSubtle();
    if (!subtle) {
      return new Promise(function (resolve) { resolve(jsFn()); });
    }
    var p;
    try { p = webFn(subtle); } catch (e) { p = Promise.reject(e); }
    return Promise.resolve(p).then(null, function () { return jsFn(); });
  }

  function webHmac(subtle, keyBytes, msgBytes) {
    return subtle.importKey('raw', keyBytes, { name: 'HMAC', hash: { name: 'SHA-256' } }, false, ['sign'])
      .then(function (key) { return subtle.sign('HMAC', key, msgBytes); })
      .then(function (sig) {
        var out = new Uint8Array(sig);
        if (out.length !== 32) throw new Error('unexpected HMAC length');
        return out;
      });
  }

  function webPbkdf2(subtle, pwdBytes, saltBytes, iterations, dkLen) {
    return subtle.importKey('raw', pwdBytes, { name: 'PBKDF2' }, false, ['deriveBits'])
      .then(function (key) {
        return subtle.deriveBits({ name: 'PBKDF2', salt: saltBytes, iterations: iterations, hash: { name: 'SHA-256' } },
          key, dkLen * 8);
      })
      .then(function (bits) {
        var out = new Uint8Array(bits);
        if (out.length !== dkLen) throw new Error('unexpected PBKDF2 length');
        return out;
      });
  }

  // code -> { norm, peerId, authKey: Uint8Array(32) }   (rejects with Error(message) on an invalid code)
  function deriveKeys(code, opts) {
    return new Promise(function (resolve) {
      var norm = normalizeCode(code);
      var v = validateCode(norm);
      if (!v.ok) throw new Error(v.error);
      resolve(norm);
    }).then(function (norm) {
      var pwd = utf8(norm), salt = utf8(KDF_SALT);
      var peerLabel = utf8('peer-id'), authLabel = utf8('auth-key');
      return withCrypto(opts, function (subtle) {
        return webPbkdf2(subtle, pwd, salt, KDF_ITERATIONS, 32).then(function (master) {
          return Promise.all([webHmac(subtle, master, peerLabel), webHmac(subtle, master, authLabel)]);
        });
      }, function () {
        var master = pbkdf2Sha256(pwd, salt, KDF_ITERATIONS, 32);
        return [hmacSha256(master, peerLabel), hmacSha256(master, authLabel)];
      }).then(function (r) {
        return { norm: norm, peerId: ID_PREFIX + toHex(r[0]).slice(0, 32), authKey: r[1] };
      });
    });
  }

  // HMAC-SHA256(keyBytes, UTF8(msg)) as lowercase hex.
  function hmacHex(keyBytes, msg, opts) {
    return new Promise(function (resolve) {
      var key = toBytes(keyBytes);
      var data = typeof msg === 'string' ? utf8(msg) : toBytes(msg);
      resolve(withCrypto(opts, function (subtle) { return webHmac(subtle, key, data); },
        function () { return hmacSha256(key, data); }));
    }).then(toHex);
  }

  // ---------------------------------------------------------------------------------------------
  // DTLS binding of the auth proofs (SPEC section 3, protocol v2)
  //
  // Each page creates ONE RTCCertificate (generateCertificate) and passes it to every
  // RTCPeerConnection it creates (peerOptions({certificates: [cert]})). The proofs cover the DTLS
  // certificate fingerprints of both ends of the ctl connection as each side sees them in its own
  // RTCPeerConnection. A relay (e.g. a malicious signaling server) terminates DTLS with its own
  // certificate on each leg, so the two sides see different fingerprints and every proof fails. The
  // browser itself makes sure that the DTLS peer matches the remote SDP fingerprint.
  // ---------------------------------------------------------------------------------------------
  var FP_RE = /^sha-256 [0-9A-F]{2}(?::[0-9A-F]{2}){31}$/;
  // One a=fingerprint attribute: hash function, blanks, colon-separated hex bytes. The attribute name
  // is matched case-insensitively (as lenient SDP parsers do); surrounding whitespace is ignored.
  var FP_LINE_RE = /^a=fingerprint:[ \t]*([A-Za-z0-9-]{1,32})[ \t]+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2})*)$/i;
  var FP_WAIT_MS = 10000;
  var FP_POLL_MS = 100;

  // true for a canonical fingerprint as returned by sdpFingerprint().
  function isFingerprint(v) {
    return typeof v === 'string' && FP_RE.test(v);
  }

  // SDP text -> "sha-256 AA:BB:..." (32 bytes, uppercase hex, colons) or null.
  // Session- and media-level a=fingerprint lines are both accepted (Firefox uses the session level,
  // Chrome/Safari every m-section), with any line ending (CRLF, LF, CR). Fails closed (null) when
  // there is no fingerprint, when a line mentioning "fingerprint" (any case) is not a well-formed
  // attribute, and when two lines differ in value OR in hash function. Ignoring a second line is never
  // safe: Chrome/Safari verify DTLS against the last line of an m-section, Firefox accepts a peer that
  // matches ANY listed digest (sha-1, sha-384, ...), so the browser could accept a certificate other
  // than the one returned here. Real browsers emit exactly one sha-256 fingerprint per certificate.
  function sdpFingerprint(sdp) {
    if (typeof sdp !== 'string' || sdp === '') return null;
    var lines = sdp.split(/\r\n|\r|\n/), fp = null;
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (!/fingerprint/i.test(line)) continue;
      var m = FP_LINE_RE.exec(line);
      if (!m) return null;
      var v = m[1].toLowerCase() + ' ' + m[2].toUpperCase();
      if (!FP_RE.test(v) || (fp !== null && v !== fp)) return null;
      fp = v;
    }
    return fp;
  }

  // SDP of one description attribute of pc: '' when absent, null when unreadable / not a description.
  function descriptionSdp(pc, prop) {
    var d;
    try { d = pc[prop]; } catch (e) { return null; }
    if (absent(d)) return '';
    return (typeof d === 'object' && typeof d.sdp === 'string') ? d.sdp : null;
  }

  // Fingerprint of one side ('Local' / 'Remote') of pc. Every description of that side the browser
  // exposes (current, pending, effective) must yield the same fingerprint, else null.
  function sideFingerprint(pc, side) {
    var props = ['current' + side + 'Description', 'pending' + side + 'Description', side.toLowerCase() + 'Description'];
    var fp = null;
    for (var i = 0; i < props.length; i++) {
      var sdp = descriptionSdp(pc, props[i]);
      if (sdp === '') continue;
      var v = sdp === null ? null : sdpFingerprint(sdp);
      if (v === null || (fp !== null && v !== fp)) return null;
      fp = v;
    }
    return fp;
  }

  // {local, remote}: the DTLS fingerprints (sdpFingerprint) of an RTCPeerConnection's local and remote
  // descriptions; null where absent, unreadable or ambiguous. Never throws.
  function pcFingerprints(pc) {
    if (!pc || (typeof pc !== 'object' && typeof pc !== 'function')) return { local: null, remote: null };
    return { local: sideFingerprint(pc, 'Local'), remote: sideFingerprint(pc, 'Remote') };
  }

  // true only for two identical canonical fingerprints (null, '' and malformed values never match).
  function fingerprintsMatch(a, b) {
    return isFingerprint(a) && isFingerprint(b) && safeEqual(a, b);
  }

  // Promise<{local, remote}> (both non-null) that resolves once negotiation is FINAL: signalingState
  // 'stable' with both a local and a remote description, each carrying one usable fingerprint.
  // Checked now, on every 'signalingstatechange' (addEventListener; never assigns pc.on*) and every
  // 100 ms. Rejects with an Error when pc is closed, when negotiation is final but a fingerprint is
  // missing or ambiguous, or after timeoutMs (default 10000).
  // Only final descriptions count. Before 'stable' (have-local-offer, have-remote-pranswer, ...) the
  // remote side can still change: a signalling server can deliver an answer as type 'pranswer' and
  // then a different final answer, and Chrome then restarts DTLS with the new certificate while
  // already-open data channels carry on with the new peer. Once 'stable', browsers reject any further
  // answer/pranswer, and a later remote offer cannot move DTLS to another certificate.
  function waitForFingerprints(pc, timeoutMs) {
    return new Promise(function (resolve, reject) {
      if (!pc || typeof pc !== 'object') {
        reject(new Error('waitForFingerprints: not an RTCPeerConnection'));
        return;
      }
      var ms = (isNum(timeoutMs) && timeoutMs > 0) ? Math.min(timeoutMs, 0x7fffffff) : FP_WAIT_MS;
      var done = false, listening = false, poll = null, timer = null;
      function read(name) {
        try { return pc[name]; } catch (e) { return undefined; }
      }
      function finish(err, value) {
        if (done) return;
        done = true;
        if (poll !== null) clearInterval(poll);
        if (timer !== null) clearTimeout(timer);
        if (listening) {
          try { pc.removeEventListener('signalingstatechange', check); } catch (e) { /* ignore */ }
        }
        if (err) reject(err);
        else resolve(value);
      }
      function check() {
        if (done) return;
        var state = read('signalingState');
        if (state === 'closed' || read('connectionState') === 'closed') {
          finish(new Error('the connection was closed before its DTLS fingerprints were known'));
          return;
        }
        // A fresh pc is 'stable' before any negotiation (no descriptions yet): keep waiting.
        if (state !== 'stable') return;
        if (!descriptionSdp(pc, 'localDescription') || !descriptionSdp(pc, 'remoteDescription')) return;
        var f = pcFingerprints(pc);
        if (f.local !== null && f.remote !== null) finish(null, f);
        else finish(new Error('the connection has no usable DTLS fingerprint'));
      }
      if (typeof pc.addEventListener === 'function') {
        try {
          pc.addEventListener('signalingstatechange', check);
          listening = true;
        } catch (e) { /* polling still works */ }
      }
      timer = setTimeout(function () {
        finish(new Error('timed out waiting for the DTLS fingerprints of the connection'));
      }, ms);
      poll = setInterval(check, FP_POLL_MS);
      check();
    });
  }

  function isProofId(v) {
    return typeof v === 'string' && v.length >= 1 && v.length <= 256 && v.indexOf('|') < 0;
  }

  // The exact HMAC input of a protocol-v2 proof (SPEC section 3):
  //   "rd2|" + role + "|" + vn + "|" + hn + "|" + viewerPeerId + "|" + hostPeerId + "|" + viewerFp + "|" + hostFp
  // Throws unless: role 'host' / 'viewer'; vn, hn = 32 lowercase hex; peer ids = non-empty strings
  // (at most 256 UTF-16 units) without '|'; viewerFp, hostFp = sdpFingerprint() values.
  function proofMessage(role, vn, hn, viewerId, hostId, viewerFp, hostFp) {
    if (role !== 'host' && role !== 'viewer') throw new Error('proof role must be "host" or "viewer"');
    if (!isHex32(vn) || !isHex32(hn)) throw new Error('proof nonces must be 32 lowercase hex characters');
    if (!isProofId(viewerId) || !isProofId(hostId)) {
      throw new Error('proof peer ids must be non-empty strings without "|"');
    }
    if (!isFingerprint(viewerFp) || !isFingerprint(hostFp)) {
      throw new Error('proof fingerprints must be sdpFingerprint() values ("sha-256 AA:BB:...")');
    }
    return 'rd2|' + role + '|' + vn + '|' + hn + '|' + viewerId + '|' + hostId + '|' + viewerFp + '|' + hostFp;
  }

  // The authKey as bytes (Uint8Array, ArrayBuffer, view or byte array of length 32; never a string).
  function proofKey(authKey) {
    var key = null;
    if (typeof authKey !== 'string' && !absent(authKey)) {
      try { key = toBytes(authKey); } catch (e) { key = null; }
    }
    if (!key || key.length !== 32) throw new Error('proof key must be the 32-byte authKey');
    return key;
  }

  function proofFor(role, authKey, vn, hn, viewerId, hostId, viewerFp, hostFp, opts) {
    return new Promise(function (resolve) {
      var key = proofKey(authKey);
      resolve(hmacHex(key, proofMessage(role, vn, hn, viewerId, hostId, viewerFp, hostFp), opts));
    });
  }

  // Promise<lowercase hex HMAC-SHA256(authKey, proofMessage(...))>; rejects on any invalid input.
  // viewerFp / hostFp come from the ctl RTCPeerConnection: the host passes (remote, local), the viewer
  // (local, remote). opts: {forcePureJs: true} forces the pure-JS HMAC (tests).
  function hostProof(authKey, vn, hn, viewerId, hostId, viewerFp, hostFp, opts) {
    return proofFor('host', authKey, vn, hn, viewerId, hostId, viewerFp, hostFp, opts);
  }

  function viewerProof(authKey, vn, hn, viewerId, hostId, viewerFp, hostFp, opts) {
    return proofFor('viewer', authKey, vn, hn, viewerId, hostId, viewerFp, hostFp, opts);
  }

  function randomHex(nBytes) {
    return toHex(randomBytes(nBytes === undefined ? 16 : nBytes));
  }

  // Constant-time (for equal lengths) string comparison. Non-strings never compare equal.
  function safeEqual(a, b) {
    if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
    var diff = 0;
    for (var i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
    return diff === 0;
  }

  // ---------------------------------------------------------------------------------------------
  // PeerJS loading and options (SPEC section 2)
  // ---------------------------------------------------------------------------------------------
  function getPeerCtor() {
    var P = root && root.Peer;
    if (typeof P === 'function') return P;
    var ns = root && root.peerjs;
    if (ns && typeof ns.Peer === 'function') return ns.Peer;
    return null;
  }

  function hasScriptTag(doc, url) {
    if (typeof doc.getElementsByTagName !== 'function') return false;
    var list = doc.getElementsByTagName('script');
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      var src = typeof el.getAttribute === 'function' ? el.getAttribute('src') : null;
      if (src === url || el.src === url) return true;
    }
    return false;
  }

  function injectScript(doc, url, timeoutMs, done) {
    var el = doc.createElement('script');
    var finished = false;
    var timer = null;
    function finish(err) {
      if (finished) return;
      finished = true;
      if (timer !== null) clearTimeout(timer);
      el.onload = null;
      el.onerror = null;
      if (err && el.parentNode) {
        try { el.parentNode.removeChild(el); } catch (e) { /* ignore */ }
      }
      done(err);
    }
    el.onload = function () {
      finish(getPeerCtor() ? null : url + ': loaded but did not define Peer');
    };
    el.onerror = function () {
      finish(url + ': failed to load (offline, blocked, or integrity mismatch)');
    };
    timer = setTimeout(function () { finish(url + ': timed out'); }, timeoutMs);
    el.setAttribute('crossorigin', 'anonymous');
    el.setAttribute('integrity', PEERJS_SRI);
    el.async = true;
    el.setAttribute('src', url);
    (doc.head || doc.documentElement || doc.body).appendChild(el);
  }

  var peerLoadPromise = null;
  var peerLoadAttempts = 0;

  // Resolves the PeerJS constructor. If the page's own <script> tag did not define it, injects the
  // fallback CDN copies (same SRI) one after another; each attempt times out after 15 s.
  // opts (tests only): { timeoutMs, urls }
  function loadPeerJS(opts) {
    var P = getPeerCtor();
    if (P) return Promise.resolve(P);
    if (peerLoadPromise) return peerLoadPromise;
    var doc = root && root.document;
    if (!doc || typeof doc.createElement !== 'function') {
      return Promise.reject(new Error('PeerJS can only be loaded in a browser page'));
    }
    var timeoutMs = (opts && isNum(opts.timeoutMs) && opts.timeoutMs > 0) ? opts.timeoutMs : PEERJS_TIMEOUT_MS;
    var urls = (opts && Array.isArray(opts.urls)) ? opts.urls.slice() : PEERJS_URLS.slice();
    // First attempt: skip URLs the page already tried with its own static tag (that is why Peer is missing).
    // Later attempts (e.g. the user retries after the network came back) try every URL again.
    var firstAttempt = (peerLoadAttempts++ === 0);
    var errors = [];
    var idx = 0;
    var p = new Promise(function (resolve, reject) {
      function next() {
        var ctor = getPeerCtor();
        if (ctor) { resolve(ctor); return; }
        while (firstAttempt && idx < urls.length && hasScriptTag(doc, urls[idx])) {
          errors.push(urls[idx] + ': failed to load from the page');
          idx++;
        }
        if (idx >= urls.length) {
          reject(new Error('Could not load the PeerJS library (' + (errors.join('; ') || 'no source') +
            '). Check the internet connection and allow cdn.jsdelivr.net / unpkg.com in content blockers.'));
          return;
        }
        var url = urls[idx++];
        injectScript(doc, url, timeoutMs, function (err) {
          if (err) errors.push(err);
          next();
        });
      }
      next();
    });
    peerLoadPromise = p;
    p.then(null, function () { peerLoadPromise = null; });
    return p;
  }

  // '' / 'cloud' -> null (PeerJS cloud). Otherwise -> {host, port, path, secure, key}. Throws Error.
  function parsePeerServer(url, key) {
    var s = absent(url) ? '' : String(url).trim();
    if (s === '' || s.toLowerCase() === 'cloud') return null;
    if (typeof URL !== 'function') throw new Error('This browser cannot parse URLs');
    var u;
    try {
      u = new URL(s);
    } catch (e) {
      throw new Error('Invalid PeerJS server URL "' + s + '" (expected e.g. https://peer.example.com/myapp or http://192.168.1.10:9000/rd)');
    }
    var proto = String(u.protocol).toLowerCase();
    var secure;
    if (proto === 'https:' || proto === 'wss:') secure = true;
    else if (proto === 'http:' || proto === 'ws:') secure = false;
    else throw new Error('The PeerJS server URL must start with http:// or https://');
    if (!u.hostname) throw new Error('The PeerJS server URL has no host name');
    if (u.username || u.password) throw new Error('The PeerJS server URL must not contain a user name or password');
    var port = u.port ? parseInt(u.port, 10) : (secure ? 443 : 80);
    if (!isInt(port, 1, 65535)) throw new Error('The PeerJS server URL has an invalid port');
    var k = absent(key) ? '' : String(key).trim();
    if (k === '') k = 'peerjs';
    if (!/^[A-Za-z0-9._~-]{1,128}$/.test(k)) {
      throw new Error('Invalid PeerJS server key (use letters, digits and . _ ~ - only)');
    }
    return { host: u.hostname, port: port, path: u.pathname || '/', secure: secure, key: k };
  }

  // The ICE servers of everybody who has not set others: Google's STUN server and the project's own TURN relay (SPEC
  // section 22). Its password is no secret; the server limits what it is good for. PeerJS replaces its WHOLE default when
  // options.config is set, so its own relays (whose names no longer lead anywhere, December 2026) are never asked.
  function defaultConfig() {
    return {
      iceServers: [
        { urls: 'stun:stun.l.google.com:19302' },
        { urls: ['turn:remotedesk.ctx.cl:3478?transport=udp', 'turn:remotedesk.ctx.cl:3478?transport=tcp'], username: 'remotedesk', credential: 'remotedesk-public-relay' }
      ],
      sdpSemantics: 'unified-plan'
    };
  }

  // Options object for `new Peer(id?, options)`.
  // o: {debug, peerServer, iceServers, certificates}. certificates (SPEC section 3): non-empty array of
  // RTCCertificate that every RTCPeerConnection of this Peer uses (normally [the page's one cert]);
  // without iceServers the config then has the default ICE servers. Throws TypeError on a bad
  // certificates value. A fresh config object is built on every call.
  function peerOptions(o) {
    o = o || {};
    var out = {};
    var d = Number(o.debug);
    out.debug = (d >= 0 && d <= 3) ? Math.floor(d) : 0;
    var ps = o.peerServer;
    if (ps) {
      var secure = !!ps.secure;
      out.host = String(ps.host);
      out.port = isInt(Number(ps.port), 1, 65535) ? Number(ps.port) : (secure ? 443 : 80);
      out.path = ps.path ? String(ps.path) : '/';
      out.secure = secure;
      out.key = ps.key ? String(ps.key) : 'peerjs';
    }
    var config = absent(o.iceServers) ? null : { iceServers: o.iceServers };
    if (!absent(o.certificates)) {
      var certs = o.certificates;
      if (!Array.isArray(certs) || certs.length === 0) {
        throw new TypeError('peerOptions: certificates must be a non-empty array of RTCCertificate');
      }
      for (var i = 0; i < certs.length; i++) {
        if (!certs[i] || typeof certs[i] !== 'object') {
          throw new TypeError('peerOptions: certificates must be a non-empty array of RTCCertificate');
        }
      }
      if (!config) config = defaultConfig();
      config.certificates = o.certificates.slice();
    }
    if (config) out.config = config;
    return out;
  }

  // Promise<RTCCertificate | null>: the page's ONE certificate for all of its RTCPeerConnections
  // (SPEC section 3: RTCPeerConnection.generateCertificate({name:'ECDSA', namedCurve:'P-256'})).
  // Resolves null (never rejects) when the browser cannot make one; the caller must then stop with a
  // clear error instead of connecting without the DTLS binding. Browser certificates expire (Chrome:
  // 30 days, cert.expires = ms since epoch): a long-running page must make a new one in time.
  function generateCertificate() {
    var PC = root && root.RTCPeerConnection;
    if (typeof PC !== 'function' || typeof PC.generateCertificate !== 'function') return Promise.resolve(null);
    return new Promise(function (resolve) {
      resolve(PC.generateCertificate({ name: 'ECDSA', namedCurve: 'P-256' }));
    }).then(function (cert) {
      return (cert && typeof cert === 'object') ? cert : null;
    }, function () {
      return null;
    });
  }

  // ICE servers JSON text (or an already-parsed value) -> sanitized RTCIceServer[] | null. Throws Error.
  // Accepts [ {urls, username?, credential?}, ... ], a single server object, or {iceServers:[...]}.
  function parseIceServers(text) {
    var v = text;
    if (absent(v)) return null;
    if (typeof v === 'string') {
      if (v.trim() === '') return null;
      try {
        v = JSON.parse(v);
      } catch (e) {
        throw new Error('ICE servers: invalid JSON (' + (e && e.message ? e.message : 'parse error') + ')');
      }
      if (v === null) return null;
    }
    var list;
    if (Array.isArray(v)) list = v;
    else if (isObj(v) && Array.isArray(v.iceServers)) list = v.iceServers;
    else if (isObj(v) && (v.urls !== undefined || v.url !== undefined)) list = [v];
    else throw new Error('ICE servers: expected a JSON array such as [{"urls":"stun:stun.l.google.com:19302"}]');
    if (list.length > 20) throw new Error('ICE servers: too many entries (at most 20)');
    var result = [];
    for (var i = 0; i < list.length; i++) {
      var srv = list[i];
      var where = 'ICE server #' + (i + 1);
      if (!isObj(srv)) throw new Error(where + ': must be an object with "urls"');
      var urls = srv.urls !== undefined ? srv.urls : srv.url;
      var single = typeof urls === 'string';
      if (single) urls = [urls];
      if (!Array.isArray(urls) || urls.length === 0) {
        throw new Error(where + ': "urls" must be a string or a non-empty array of strings');
      }
      var needsCredential = false;
      var clean = [];
      for (var j = 0; j < urls.length; j++) {
        var u = urls[j];
        if (typeof u !== 'string') throw new Error(where + ': every URL must be a string');
        u = u.trim();
        var m = /^(stun|turn|turns):/i.exec(u);
        if (!m || u.length <= m[0].length || u.length > 512 || /\s/.test(u)) {
          throw new Error(where + ': unsupported URL "' + u + '" (must start with stun:, turn: or turns:)');
        }
        if (m[1].toLowerCase() !== 'stun') needsCredential = true;
        clean.push(u);
      }
      var out = { urls: single ? clean[0] : clean };
      if (!absent(srv.username)) {
        if (typeof srv.username !== 'string') throw new Error(where + ': "username" must be a string');
        out.username = srv.username;
      }
      if (!absent(srv.credential)) {
        if (typeof srv.credential !== 'string') throw new Error(where + ': "credential" must be a string');
        out.credential = srv.credential;
      }
      if (needsCredential && (out.username === undefined || out.credential === undefined)) {
        throw new Error(where + ': TURN servers need both "username" and "credential"');
      }
      result.push(out);
    }
    return result;
  }

  // ---------------------------------------------------------------------------------------------
  // SDP munging (SPEC sections 4 and 10). Only reorders / merges; never drops payload types.
  // ---------------------------------------------------------------------------------------------
  function sdpSplit(sdp) {
    var eol = sdp.indexOf('\r\n') >= 0 ? '\r\n' : '\n';
    return { eol: eol, lines: sdp.split(eol) };
  }

  // [{kind, start, end}] for every m= section (start = index of the m= line, end exclusive).
  function sdpSections(lines) {
    var secs = [], cur = null;
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].indexOf('m=') === 0) {
        if (cur) cur.end = i;
        var m = /^m=([^ ]+)/.exec(lines[i]);
        cur = { kind: m ? m[1].toLowerCase() : '', start: i, end: lines.length };
        secs.push(cur);
      }
    }
    return secs;
  }

  var RTPMAP_RE = /^a=rtpmap:(\d+)[ \t]+([^\/ \t]+)\//;
  var FMTP_RE = /^a=fmtp:(\d+)(?:[ \t]+(.*))?$/;

  function canonicalVideoCodec(name) {
    var n = String(name).toUpperCase();
    return n === 'AV1X' ? 'AV1' : n;
  }

  // Put the preferred codec's payload types (and their RTX payload types) first on every m=video line.
  // codec: 'auto' (H264 > VP8 > VP9 > AV1, first one present) | 'H264' | 'VP8' | 'VP9' | 'AV1'.
  function sdpPreferVideoCodec(sdp, codec) {
    if (typeof sdp !== 'string' || sdp === '') return sdp;
    var want = absent(codec) || codec === '' ? 'AUTO' : String(codec).toUpperCase();
    var prefs;
    if (want === 'AUTO') prefs = AUTO_CODEC_ORDER;
    else if (AUTO_CODEC_ORDER.indexOf(want) >= 0) prefs = [want];
    else return sdp;
    var sp = sdpSplit(sdp), lines = sp.lines, secs = sdpSections(lines), changed = false;
    for (var si = 0; si < secs.length; si++) {
      var sec = secs[si];
      if (sec.kind !== 'video') continue;
      var tokens = lines[sec.start].split(' ');
      if (tokens.length < 4) continue;
      var head = tokens.slice(0, 3);
      var pts = tokens.slice(3).filter(function (t) { return t !== ''; });
      var names = {}, apt = {}, i, m;
      for (i = sec.start + 1; i < sec.end; i++) {
        m = RTPMAP_RE.exec(lines[i]);
        if (m) { names['pt' + m[1]] = canonicalVideoCodec(m[2]); continue; }
        m = FMTP_RE.exec(lines[i]);
        if (m && m[2]) {
          var am = /(?:^|;)[ \t]*apt=(\d+)/i.exec(m[2]);
          if (am) apt['pt' + m[1]] = am[1];
        }
      }
      var target = null;
      for (var pi = 0; pi < prefs.length && target === null; pi++) {
        for (i = 0; i < pts.length; i++) {
          if (names['pt' + pts[i]] === prefs[pi]) { target = prefs[pi]; break; }
        }
      }
      if (target === null) continue;
      var first = [], rest = [];
      for (i = 0; i < pts.length; i++) {
        var pt = pts[i];
        var isPrimary = names['pt' + pt] === target;
        var isRtx = has(apt, 'pt' + pt) && names['pt' + apt['pt' + pt]] === target;
        if (isPrimary || isRtx) first.push(pt); else rest.push(pt);
      }
      var line = head.concat(first, rest).join(' ');
      if (line !== lines[sec.start]) { lines[sec.start] = line; changed = true; }
    }
    return changed ? lines.join(sp.eol) : sdp;
  }

  // Merge params ([[name, value], ...]) into an fmtp parameter string; names compared case-insensitively.
  function mergeFmtpParams(str, params) {
    var want = {}, done = {}, out = [], i;
    for (i = 0; i < params.length; i++) want[params[i][0]] = params[i][1];
    var parts = String(str || '').split(';');
    for (i = 0; i < parts.length; i++) {
      var p = parts[i].trim();
      if (p === '') continue;
      var eq = p.indexOf('=');
      var name = (eq < 0 ? p : p.slice(0, eq)).trim().toLowerCase();
      if (has(want, name)) {
        if (!has(done, name)) { out.push(name + '=' + want[name]); done[name] = true; }
      } else {
        out.push(p);
      }
    }
    for (i = 0; i < params.length; i++) {
      if (!has(done, params[i][0])) { out.push(params[i][0] + '=' + params[i][1]); done[params[i][0]] = true; }
    }
    return out.join(';');
  }

  // For every opus payload type of every m=audio section: merge stereo=1;sprop-stereo=1;
  // maxaveragebitrate=N;useinbandfec=1 into its a=fmtp line (created right after a=rtpmap if missing).
  // opts: {stereo=true, maxAverageBitrate=128000, fec=true}; false/0 leaves that parameter untouched.
  function sdpTuneOpus(sdp, opts) {
    if (typeof sdp !== 'string' || sdp === '') return sdp;
    var o = opts || {};
    var params = [];
    if (o.stereo !== false) { params.push(['stereo', '1']); params.push(['sprop-stereo', '1']); }
    var br = o.maxAverageBitrate === undefined ? 128000 : o.maxAverageBitrate;
    if (isNum(br) && br > 0) params.push(['maxaveragebitrate', String(Math.round(clamp(br, 6000, 510000)))]);
    if (o.fec !== false) params.push(['useinbandfec', '1']);
    if (params.length === 0) return sdp;
    var sp = sdpSplit(sdp), lines = sp.lines, secs = sdpSections(lines), changed = false;
    for (var si = secs.length - 1; si >= 0; si--) {
      var sec = secs[si];
      if (sec.kind !== 'audio') continue;
      var opus = [], rtpmapAt = {}, fmtpAt = {}, i, m;
      for (i = sec.start + 1; i < sec.end; i++) {
        m = RTPMAP_RE.exec(lines[i]);
        if (m) {
          if (m[2].toLowerCase() === 'opus' && !has(rtpmapAt, 'pt' + m[1])) {
            opus.push(m[1]);
            rtpmapAt['pt' + m[1]] = i;
          }
          continue;
        }
        m = FMTP_RE.exec(lines[i]);
        if (m) {
          if (!has(fmtpAt, 'pt' + m[1])) fmtpAt['pt' + m[1]] = [];
          fmtpAt['pt' + m[1]].push(i);
        }
      }
      var inserts = [];
      for (var k = 0; k < opus.length; k++) {
        var pt = opus[k];
        if (has(fmtpAt, 'pt' + pt)) {
          var idxs = fmtpAt['pt' + pt];
          for (var x = 0; x < idxs.length; x++) {
            var fm = FMTP_RE.exec(lines[idxs[x]]);
            var line = 'a=fmtp:' + pt + ' ' + mergeFmtpParams(fm[2], params);
            if (line !== lines[idxs[x]]) { lines[idxs[x]] = line; changed = true; }
          }
        } else {
          inserts.push({ at: rtpmapAt['pt' + pt], line: 'a=fmtp:' + pt + ' ' + mergeFmtpParams('', params) });
        }
      }
      inserts.sort(function (a, b) { return b.at - a.at; });
      for (i = 0; i < inserts.length; i++) {
        lines.splice(inserts[i].at + 1, 0, inserts[i].line);
        changed = true;
      }
    }
    return changed ? lines.join(sp.eol) : sdp;
  }

  // ---------------------------------------------------------------------------------------------
  // Video bandwidth-estimate hints (SPEC section 10). The host merges them into the video a=fmtp
  // lines of every viewer's ANSWER before it applies the answer (setRemoteDescription); Chrome/Edge
  // read x-google-*-bitrate of the remote description for their send side. start = the first
  // bandwidth estimate (else 300 kbit/s, and a still screen sends too little to raise it before a
  // window drag); max = the probing cap (unsignalled, Chrome probes at most 5 Mbit/s). The
  // sender's own cap stays encodings[0].maxBitrate. Never touches a=fingerprint (SPEC section 3).
  // ---------------------------------------------------------------------------------------------
  var VIDEO_START_KBPS = 6000;
  var VIDEO_BWE_MAX_KBPS = 50000;
  var BITRATE_CODECS = { H264: true, H265: true, VP8: true, VP9: true, AV1: true };
  var BITRATE_START = 'x-google-start-bitrate', BITRATE_MIN = 'x-google-min-bitrate', BITRATE_MAX = 'x-google-max-bitrate';
  // ----- what an Xbox reads on its channel `input` (SPEC section 27), little endian -----
  // Our button numbers (standard gamepad) -> bits of the Xbox. 6 and 7 are the triggers, which have values of their own.
  var XBOX_BITS = [16, 32, 64, 128, 4096, 8192, 0, 0, 8, 4, 16384, 32768, 256, 512, 1024, 2048, 2];
  // pads: [{n: player 0..3, b, lt, rt, a: [lx, ly, rx, ry]}]; without pads: the greeting. -> ArrayBuffer
  function xboxInput(seq, now, pads) {
    var d = new DataView(new ArrayBuffer(pads ? 15 + 23 * pads.length : 15));
    d.setUint16(0, pads ? 2 : 8, true);
    d.setUint32(2, seq, true);
    d.setFloat64(6, now, true);
    d.setUint8(14, pads ? pads.length : 1); // greeting: number of touch points
    (pads || []).forEach(function (p, i) {
      var o = 15 + 23 * i, bits = 0;
      XBOX_BITS.forEach(function (x, k) { if (p.b & (1 << k)) bits |= x; });
      var axis = function (v) { return Math.round(Math.max(-1, Math.min(1, v || 0)) * 32767); };
      var trigger = function (v, k) { return Math.round(Math.max(0, Math.min(1, Math.max(v || 0, p.b & (1 << k) ? 1 : 0))) * 65535); };
      d.setUint8(o, p.n);
      d.setUint16(o + 1, bits, true);
      d.setInt16(o + 3, axis(p.a[0]), true);
      d.setInt16(o + 5, axis(-p.a[1]), true); // up is positive there
      d.setInt16(o + 7, axis(p.a[2]), true);
      d.setInt16(o + 9, axis(-p.a[3]), true);
      d.setUint16(o + 11, trigger(p.lt, 6), true);
      d.setUint16(o + 13, trigger(p.rt, 7), true);
      d.setUint32(o + 15, 1, true);  // a real controller
      d.setUint32(o + 19, 1, false); // and a virtual one
    });
    return d.buffer;
  }

  // Lines sdpVideoBitrate must leave byte-identical and in order (else it returns its input):
  // DTLS fingerprints and role (SPEC section 3), ICE credentials and candidates, m= lines.
  var SDP_GUARD_RE = /fingerprint|^a=setup|^a=ice-|^a=candidate|^m=/i;

  // The host's policy for one viewer's video: brKbps = that viewer's bitrate cap (vq.br, else the
  // Quality setting), clamped to 300..50000; non-finite -> 12000 (the default).
  // -> {startKbps: min(6000, br), maxKbps: 50000}. Deliberately no minKbps: a floor above the real
  // link rate would make the sender overshoot a slow link.
  function videoBitrateHints(brKbps) {
    var b = isNum(brKbps) ? Math.round(clamp(brKbps, 300, 50000)) : 12000;
    return { startKbps: Math.min(VIDEO_START_KBPS, b), maxKbps: VIDEO_BWE_MAX_KBPS };
  }

  // One hint: a finite number, rounded, inside [lo, hi]; anything else -> null (left out).
  function bitrateHint(v, lo, hi) {
    if (!isNum(v)) return null;
    v = Math.round(v);
    return (v >= lo && v <= hi) ? v : null;
  }

  function sdpGuardLines(sdp) {
    var lines = sdp.split(/\r\n|\r|\n/), out = [];
    for (var i = 0; i < lines.length; i++) {
      if (SDP_GUARD_RE.test(lines[i])) out.push(lines[i]);
    }
    return out;
  }

  function sameStrings(a, b) {
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return false;
    }
    return true;
  }

  // fmtp parameter string minus every x-google-start/min/max-bitrate item (any case, with or
  // without a value) and empty items, plus `params`; items trimmed, joined with ';'.
  function withBitrateParams(str, params) {
    var parts = String(str || '').split(';'), out = [];
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i].trim();
      if (p === '') continue;
      var eq = p.indexOf('=');
      var name = (eq < 0 ? p : p.slice(0, eq)).trim().toLowerCase();
      if (name === BITRATE_START || name === BITRATE_MIN || name === BITRATE_MAX) continue;
      out.push(p);
    }
    return out.concat(params).join(';');
  }

  function sdpVideoBitrateLines(sdp, params) {
    var sp = sdpSplit(sdp);
    // Mixed line endings: not something a browser produced; leave it alone.
    var bare = sp.eol === '\r\n' ? sdp.split('\r\n').join('') : sdp;
    if (bare.indexOf('\r') >= 0 || (sp.eol === '\r\n' && bare.indexOf('\n') >= 0)) return sdp;
    var lines = sp.lines, secs = sdpSections(lines), changed = false;
    // Last section first, so lines inserted into a later section never move an earlier one.
    for (var si = secs.length - 1; si >= 0; si--) {
      var sec = secs[si];
      if (sec.kind !== 'video') continue;
      var tokens = lines[sec.start].split(' ');
      var port = tokens.length >= 4 ? /^(\d+)(?:\/\d+)?$/.exec(tokens[1]) : null;
      if (!port || Number(port[1]) === 0) continue; // port 0: rejected / disabled section
      var listed = {}, rtpmap = {}, order = [], fmtp = {}, i, m, key;
      for (i = 3; i < tokens.length; i++) {
        if (/^\d+$/.test(tokens[i])) listed['pt' + Number(tokens[i])] = true;
      }
      for (i = sec.start + 1; i < sec.end; i++) {
        m = RTPMAP_RE.exec(lines[i]);
        if (m) {
          key = 'pt' + Number(m[1]);
          if (has(rtpmap, key)) {
            rtpmap[key].dup = true; // ambiguous payload type: leave it alone
          } else {
            rtpmap[key] = { at: i, pt: m[1], primary: has(BITRATE_CODECS, m[2].toUpperCase()), dup: false };
            order.push(key);
          }
          continue;
        }
        m = FMTP_RE.exec(lines[i]);
        if (m) {
          key = 'pt' + Number(m[1]);
          if (!has(fmtp, key)) fmtp[key] = [];
          fmtp[key].push(i);
        }
      }
      var inserts = [];
      for (var k = 0; k < order.length; k++) {
        var r = rtpmap[order[k]];
        if (!r.primary || r.dup || !has(listed, order[k])) continue; // rtx / red / ulpfec / flexfec / others
        if (has(fmtp, order[k])) {
          var idxs = fmtp[order[k]];
          for (var x = 0; x < idxs.length; x++) {
            var fm = FMTP_RE.exec(lines[idxs[x]]);
            var line = 'a=fmtp:' + fm[1] + ' ' + withBitrateParams(fm[2], params);
            if (line !== lines[idxs[x]]) { lines[idxs[x]] = line; changed = true; }
          }
        } else {
          inserts.push({ at: r.at, line: 'a=fmtp:' + r.pt + ' ' + params.join(';') });
        }
      }
      inserts.sort(function (a, b) { return b.at - a.at; });
      for (i = 0; i < inserts.length; i++) {
        lines.splice(inserts[i].at + 1, 0, inserts[i].line);
        changed = true;
      }
    }
    return changed ? lines.join(sp.eol) : sdp;
  }

  // Merge x-google-start/min/max-bitrate (kbit/s) into the a=fmtp line of every H264 / H265 / VP8 / VP9 / AV1
  // payload type of every m=video section with a non-zero port (a missing a=fmtp line is created
  // right after its a=rtpmap line). Existing x-google-*-bitrate items are replaced. Nothing else
  // changes: session level, other sections, rtx / red / ulpfec / flexfec, EOL style.
  // hints: {startKbps?, maxKbps?, minKbps?}, integers start 100..50000, max 300..100000 (start is
  // lowered to max), min 30..start; anything else is left out; nothing usable -> sdp unchanged.
  // Idempotent. Fail-safe: a non-string is returned as is, any error returns the input, and so does
  // a result in which a line matching SDP_GUARD_RE (a=fingerprint, a=setup, a=ice-*, ...) changed.
  function sdpVideoBitrate(sdp, hints) {
    if (typeof sdp !== 'string' || sdp === '') return sdp;
    try {
      var h = isObj(hints) ? hints : {};
      var max = bitrateHint(h.maxKbps, 300, 100000);
      var start = bitrateHint(h.startKbps, 100, 50000);
      if (start !== null && max !== null && max < start) start = max;
      var min = bitrateHint(h.minKbps, 30, start !== null ? start : (max !== null ? Math.min(max, 50000) : 50000));
      var params = [];
      if (start !== null) params.push(BITRATE_START + '=' + start);
      if (min !== null) params.push(BITRATE_MIN + '=' + min);
      if (max !== null) params.push(BITRATE_MAX + '=' + max);
      if (params.length === 0) return sdp;
      var out = sdpVideoBitrateLines(sdp, params);
      if (typeof out !== 'string' || out === sdp) return sdp;
      return sameStrings(sdpGuardLines(sdp), sdpGuardLines(out)) ? out : sdp;
    } catch (e) {
      return sdp;
    }
  }

  // scaleResolutionDownBy for a video encoding: a factor within 10 % of 2 becomes exactly 2, anything else passes
  // unchanged (SPEC 16.5). Exactly half of a high-density ("Retina") capture is sharper and cheaper to encode than nearly half:
  // 3024x1964 divided by 2 instead of 1.82 measured QP 32 instead of 36, 60 instead of 55-57 fps, 7.3 instead of 9.4 ms.
  function snapVideoScale(sc) {
    return isNum(sc) && sc > 0 && Math.abs(2 / sc - 1) <= 0.1 ? 2 : sc;
  }

  // ---------------------------------------------------------------------------------------------
  // Message validation (SPEC section 5)
  // ---------------------------------------------------------------------------------------------
  // UTF-8 size of JSON.stringify(obj); Infinity if it cannot be serialized.
  function jsonSize(obj) {
    var s;
    try { s = JSON.stringify(obj); } catch (e) { return Infinity; }
    return typeof s === 'string' ? utf8Length(s) : 0;
  }

  function isSpaceLike(c) {
    return c === 0x09 || c === 0x0a || c === 0x0b || c === 0x0c || c === 0x0d || c === 0x20 ||
      c === 0x85 || c === 0xa0 || c === 0x1680 || (c >= 0x2000 && c <= 0x200a) ||
      c === 0x2028 || c === 0x2029 || c === 0x202f || c === 0x205f || c === 0x3000;
  }

  // Control, invisible-formatting and bidi-override characters (ZWNJ/ZWJ and variation selectors are kept
  // because emoji and some scripts need them).
  function isUnprintable(c) {
    return c < 0x20 || (c >= 0x7f && c <= 0x9f) || c === 0xad || c === 0x34f || c === 0x61c ||
      c === 0x115f || c === 0x1160 || c === 0x17b4 || c === 0x17b5 || c === 0x180e ||
      c === 0x200b || c === 0x200e || c === 0x200f || (c >= 0x202a && c <= 0x202e) ||
      (c >= 0x2060 && c <= 0x206f) || c === 0x3164 || c === 0xfeff || c === 0xffa0 ||
      (c >= 0xfff0 && c <= 0xfffb) || c === 0xfffe || c === 0xffff;
  }

  // Display-string sanitizer: drops control/format characters and lone surrogates, collapses
  // whitespace runs to one space, trims, and truncates to maxUnits UTF-16 units without splitting
  // a surrogate pair. Non-strings yield ''.
  function cleanText(s, maxUnits) {
    if (typeof s !== 'string') return '';
    var max = isInt(maxUnits, 0, MAX_SAFE_INT) ? maxUnits : 32;
    var out = '', units = 0, pendingSpace = false;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      var piece;
      if (c >= 0xd800 && c <= 0xdbff) {
        var c2 = i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
        if (c2 >= 0xdc00 && c2 <= 0xdfff) { piece = s.charAt(i) + s.charAt(i + 1); i++; }
        else continue;
      } else if (c >= 0xdc00 && c <= 0xdfff) {
        continue;
      } else if (isSpaceLike(c)) {
        if (out !== '') pendingSpace = true;
        continue;
      } else if (isUnprintable(c)) {
        continue;
      } else {
        piece = s.charAt(i);
      }
      var need = piece.length + (pendingSpace ? 1 : 0);
      if (units + need > max) break;
      if (pendingSpace) { out += ' '; pendingSpace = false; }
      out += piece;
      units += need;
    }
    return out;
  }

  function hasLoneSurrogate(s) {
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff) {
        var c2 = i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
        if (c2 >= 0xdc00 && c2 <= 0xdfff) { i++; continue; }
        return true;
      }
      if (c >= 0xdc00 && c <= 0xdfff) return true;
    }
    return false;
  }

  var HEX32_RE = /^[0-9a-f]{32}$/;
  var HEX64_RE = /^[0-9a-f]{64}$/;
  var KEY_CODE_RE = /^[A-Za-z0-9]{1,32}$/;
  var PING_ID_RE = /^[A-Za-z0-9_.:\-]{1,64}$/;

  function isPingId(v) {
    return isNum(v) || (typeof v === 'string' && PING_ID_RE.test(v));
  }

  function isHex32(v) { return typeof v === 'string' && HEX32_RE.test(v); }
  function isHex64(v) { return typeof v === 'string' && HEX64_RE.test(v); }

  // Optional numeric field: absent/null -> {skip}; non-finite -> {bad}; else clamped value.
  function optNum(v, lo, hi) {
    if (absent(v)) return { skip: true };
    if (!isNum(v)) return { bad: true };
    return { value: clamp(v, lo, hi) };
  }

  // PeerJS connection ids: prefix + Math.random() in base 36.
  var SIG_ID_RE = { data: /^dc_[0-9a-z]{1,64}$/, media: /^mc_[0-9a-z]{1,64}$/ };
  var SIG_SDP_RE = /^v=0\r?\n[\t\r\n\x20-\x7e]+$/;
  var SIG_CANDIDATE_RE = /^candidate:[\x20-\x7e]{1,1000}$/;
  var SIG_TOKEN_RE = /^[\x21-\x7e]{1,256}$/;

  // {t:'sig', type, payload}: one PeerJS signaling message of an rt or media connection (directSignaling below). The
  // viewer opens rt. A media call is placed by the side that sends the media: video and audio by the broadcaster, a
  // microphone (SPEC section 18) by the viewer. PeerJS gets the rebuilt payload: nothing but these fields (e.g. no
  // 'originator', no other serialization). What the SDP says is not judged here: the pages check its DTLS fingerprint
  // however it travelled (SPEC section 3).
  function sigMessage(m, fromHost) {
    var p = m.payload;
    if (!isObj(p) || (p.type !== 'data' && p.type !== 'media')) return null;
    if (typeof p.connectionId !== 'string' || !SIG_ID_RE[p.type].test(p.connectionId)) return null;
    var media = p.type === 'media', r;
    if (m.type === 'OFFER' || m.type === 'ANSWER') {
      var offer = m.type === 'OFFER', d = p.sdp;
      if (!media && offer === fromHost) return null;
      if (!isObj(d) || d.type !== (offer ? 'offer' : 'answer') || typeof d.sdp !== 'string' ||
          d.sdp.length > MAX_MSG_BYTES || !SIG_SDP_RE.test(d.sdp)) return null;
      r = { sdp: { type: d.type, sdp: d.sdp }, type: p.type, connectionId: p.connectionId };
      if (offer) {
        var md = p.metadata;
        if (!isObj(md) || md.rd !== 1) return null;
        if (media) {
          if (fromHost ? md.kind !== 'video' && md.kind !== 'audio' : md.kind !== 'mic') return null;
          r.metadata = { rd: 1, kind: md.kind };
        } else {
          if (md.ch !== 'rt' || p.serialization !== 'json' || typeof p.label !== 'string' || !SIG_TOKEN_RE.test(p.label)) return null;
          r.metadata = { rd: 1, ch: 'rt' };
          r.label = p.label;
          r.reliable = p.reliable === true;
          r.serialization = 'json';
        }
      }
    } else if (m.type === 'CANDIDATE') {
      var c = p.candidate, ice = {};
      if (!isObj(c) || typeof c.candidate !== 'string' || !SIG_CANDIDATE_RE.test(c.candidate)) return null;
      if (absent(c.sdpMid) && absent(c.sdpMLineIndex)) return null;
      ice.candidate = c.candidate;
      if (!absent(c.sdpMid)) {
        if (typeof c.sdpMid !== 'string' || !SIG_TOKEN_RE.test(c.sdpMid)) return null;
        ice.sdpMid = c.sdpMid;
      }
      if (!absent(c.sdpMLineIndex)) {
        if (!isInt(c.sdpMLineIndex, 0, 255)) return null;
        ice.sdpMLineIndex = c.sdpMLineIndex;
      }
      if (!absent(c.usernameFragment)) {
        if (typeof c.usernameFragment !== 'string' || !SIG_TOKEN_RE.test(c.usernameFragment)) return null;
        ice.usernameFragment = c.usernameFragment;
      }
      r = { candidate: ice, type: p.type, connectionId: p.connectionId };
    } else {
      return null;
    }
    return { t: 'sig', type: m.type, payload: r };
  }

  // m (optional) on a position: the shared screen it is on (SPEC section 17). Copies it to r; null if it is not an id.
  function onScreen(m, r) {
    if (absent(m.m)) return r;
    if (!isInt(m.m, 1, MAX_SCREEN_ID)) return null;
    r.m = m.m;
    return r;
  }

  var VIEWER_VALIDATORS = {
    // ---- ctl ----
    // v === PROTO: {t, v, vn, cid, name?, sig?}. Any other numeric v: {t, v, versionMismatch: true} (nothing
    // else is checked; the host answers denied{reason:'version'}). Non-numeric / missing v: null.
    // sig: 1 = this side takes sig messages (direct signaling); any other value is left out.
    hello: function (m) {
      if (!isNum(m.v)) return null;
      if (m.v !== PROTO) return { t: 'hello', v: m.v, versionMismatch: true };
      if (!isHex32(m.vn) || !isHex32(m.cid)) return null;
      var r = { t: 'hello', v: PROTO, vn: m.vn, cid: m.cid };
      var name = cleanText(m.name, 32);
      if (name !== '') r.name = name;
      if (m.sig === 1) r.sig = 1;
      return r;
    },
    auth: function (m) {
      return isHex64(m.vp) ? { t: 'auth', vp: m.vp } : null;
    },
    ping: function (m) {
      return (isPingId(m.id) && isNum(m.ts)) ? { t: 'ping', id: m.id, ts: m.ts } : null;
    },
    mb: function (m) {
      var d = flag01(m.d);
      if (!isInt(m.b, 0, 4) || d < 0) return null;
      var r = { t: 'mb', b: m.b, d: d };
      if (!isNum(m.x) || !isNum(m.y)) return r;
      r.x = clamp(m.x, 0, 1);
      r.y = clamp(m.y, 0, 1);
      return onScreen(m, r);
    },
    k: function (m) {
      var d = flag01(m.d);
      if (typeof m.c !== 'string' || !KEY_CODE_RE.test(m.c) || d < 0) return null;
      var r = { t: 'k', c: m.c, d: d };
      if (m.r === 1 || m.r === true) r.r = 1;
      return r;
    },
    txt: function (m) {
      var s = m.s;
      if (typeof s !== 'string' || s.length < 1 || s.length > 1000 || hasLoneSurrogate(s)) return null;
      return { t: 'txt', s: s };
    },
    // n: 1 / true -> n:1 (discrete wheel notches); any other value or absent -> omitted.
    ws: function (m) {
      var dx = optNum(m.dx, -10000, 10000), dy = optNum(m.dy, -10000, 10000);
      if (dx.bad || dy.bad || (dx.skip && dy.skip)) return null;
      var r = { t: 'ws', dx: dx.skip ? 0 : dx.value, dy: dy.skip ? 0 : dy.value };
      if (flag01(m.n) === 1) r.n = 1;
      return r;
    },
    rel: function () {
      return { t: 'rel' };
    },
    // s (optional): last gp seq sent for that pad, integer 0..2^53-1; absent/null -> omitted, else invalid.
    gpd: function (m) {
      if (!isInt(m.i, 0, 3)) return null;
      var r = { t: 'gpd', i: m.i };
      if (!absent(m.s)) {
        if (!isInt(m.s, 0, MAX_SAFE_INT)) return null;
        r.s = m.s;
      }
      return r;
    },
    vq: function (m) {
      var r = { t: 'vq' };
      var br = optNum(m.br, 300, 50000), fps = optNum(m.fps, 5, 120), sc = optNum(m.sc, 1, 8);
      if (br.bad || fps.bad || sc.bad) return null;
      if (!br.skip) r.br = Math.round(br.value);
      if (!fps.skip) r.fps = fps.value;
      if (!sc.skip) r.sc = sc.value;
      return r;
    },
    // Video diagnostics: on:true asks the host for hstats about THIS viewer's video, on:false stops them.
    statreq: function (m) {
      return (m.on === true || m.on === false) ? { t: 'statreq', on: m.on } : null;
    },
    // on:true = this viewer's decoder can take 120 fps where 60 are set (SPEC section 24).
    hifps: function (m) {
      return (m.on === true || m.on === false) ? { t: 'hifps', on: m.on } : null;
    },
    // on:true = this viewer decodes H.265 in hardware (SPEC section 25).
    hevc: function (m) {
      return (m.on === true || m.on === false) ? { t: 'hevc', on: m.on } : null;
    },
    // Show me another of the shared screens (SPEC section 17). sc as in vq, for that screen.
    screen: function (m) {
      var sc = optNum(m.sc, 1, 8);
      if (!isInt(m.id, 1, MAX_SCREEN_ID) || sc.bad) return null;
      var r = { t: 'screen', id: m.id };
      if (!sc.skip) r.sc = sc.value;
      return r;
    },
    // Turn the broadcaster computer's sleeping screen on (SPEC section 15). The host decides whether this viewer may.
    wake: function () {
      return { t: 'wake' };
    },
    // The clipboard (SPEC section 20): on = tell me what is copied there / no longer; s = this was copied here.
    clip: function (m) {
      if (typeof m.on === 'boolean') return { t: 'clip', on: m.on };
      return clipText(m.s) ? { t: 'clip', s: m.s } : null;
    },
    // A line of chat (SPEC section 23).
    chat: function (m) {
      var s = cleanText(m.s, CHAT_MAX);
      return s ? { t: 'chat', s: s } : null;
    },
    sig: function (m) {
      return sigMessage(m, false);
    },
    // ---- rt (also accepted on ctl) ----
    mm: function (m) {
      if (!isNum(m.x) || !isNum(m.y) || !isInt(m.s, 0, MAX_SAFE_INT)) return null;
      return onScreen(m, { t: 'mm', x: clamp(m.x, 0, 1), y: clamp(m.y, 0, 1), s: m.s });
    },
    mr: function (m) {
      var dx = optNum(m.dx, -2000, 2000), dy = optNum(m.dy, -2000, 2000);
      if (dx.bad || dy.bad || (dx.skip && dy.skip)) return null;
      return { t: 'mr', dx: dx.skip ? 0 : Math.round(dx.value), dy: dy.skip ? 0 : Math.round(dy.value) };
    },
    gp: function (m) {
      if (!isInt(m.i, 0, 3) || !isInt(m.s, 0, MAX_SAFE_INT) || !isInt(m.b, 0, 0x7fffffff)) return null;
      var lt = optNum(m.lt, 0, 1), rt = optNum(m.rt, 0, 1);
      if (lt.bad || rt.bad) return null;
      var a = m.a;
      if (!Array.isArray(a) || a.length !== 4) return null;
      var axes = [];
      for (var i = 0; i < 4; i++) {
        if (!isNum(a[i])) return null;
        axes.push(clamp(a[i], -1, 1));
      }
      return {
        t: 'gp', i: m.i, s: m.s, b: m.b & 0x1ffff,
        lt: lt.skip ? 0 : lt.value, rt: rt.skip ? 0 : rt.value, a: axes
      };
    }
  };

  // Text for a clipboard message. Longer ones are never sent: PeerJS would drop the message.
  function clipText(s) {
    return typeof s === 'string' && s.length > 0 && s.length <= 16000 && s.indexOf('\u0000') < 0;
  }
  function clipFits(s) {
    return clipText(s) && jsonSize({ t: 'clip', ok: true, s: s }) <= SIG_MAX_BYTES;
  }

  // ----- file transfer (SPEC section 21) -----
  // A channel of its own on the connection of ctl. `negotiated`: PeerJS must not see it, it would take it for ctl's.
  var FILE_CHANNEL = 100, FILE_CHUNK = 16384, FILE_WINDOW = 512 * 1024, FILE_MAX = 4 * 1024 * 1024 * 1024;
  function openFileChannel(pc) {
    try {
      var dc = pc.createDataChannel('rd-file', { negotiated: true, id: FILE_CHANNEL });
      dc.binaryType = 'arraybuffer';
      return dc;
    } catch (e) { return null; }
  }
  function whole(n) { return typeof n === 'number' && n >= 0 && n <= 9007199254740991 && Math.floor(n) === n; }
  function fileName(s) { return typeof s === 'string' && s.length > 0 && s.length <= 1000; }
  // One JSON text of that channel, or null. Every message has do and id (counted by the viewer).
  function fileMessage(text, fromHost) {
    var m;
    if (typeof text !== 'string' || text.length > 200000) return null;
    try { m = JSON.parse(text); } catch (e) { return null; }
    if (!isObj(m) || !whole(m.id)) return null;
    var r = { do: m.do, id: m.id };
    if (m.do === 'got') { r.n = m.n; return whole(m.n) ? r : null; }
    if (!fromHost) {
      if (m.do === 'list' || m.do === 'cancel') return r;
      if ((m.do !== 'put' && m.do !== 'get') || !fileName(m.name)) return null;
      r.name = m.name;
      if (m.do === 'get') return r;
      r.size = m.size;
      return whole(m.size) ? r : null;
    }
    if (m.do === 'ready') { r.size = m.size; return whole(m.size) ? r : null; }
    if (m.do === 'done') { r.name = m.name; return fileName(m.name) ? r : null; }
    if (m.do === 'error') { r.why = typeof m.why === 'string' ? m.why.slice(0, 20) : ''; return r; }
    if (m.do === 'list' && Array.isArray(m.files)) {
      r.files = m.files.slice(0, 300).filter(function (f) { return isObj(f) && fileName(f.name) && whole(f.size); })
        .map(function (f) { return { name: f.name, size: f.size }; });
      r.more = whole(m.more) ? m.more : 0;
      return r;
    }
    return null;
  }

  var PREAUTH_TYPES = { hello: true, auth: true };
  var RT_TYPES = { mm: true, mr: true, gp: true };

  // msg: parsed message received from a viewer; channel: 'ctl' | 'rt'; authed: this connection passed
  // mutual auth. Returns a sanitized copy (only known fields) or null (drop; before auth: close).
  // Before auth only hello/auth on ctl are valid; after auth hello/auth are null. rt carries only mm/mr/gp.
  function validateViewerMessage(msg, channel, authed) {
    if (!isObj(msg) || typeof msg.t !== 'string') return null;
    if (channel !== 'ctl' && channel !== 'rt') return null;
    var t = msg.t;
    if (!has(VIEWER_VALIDATORS, t)) return null;
    if (!authed) {
      if (channel !== 'ctl' || !has(PREAUTH_TYPES, t)) return null;
    } else if (has(PREAUTH_TYPES, t)) {
      return null;
    }
    if (channel === 'rt' && !has(RT_TYPES, t)) return null;
    if (jsonSize(msg) > MAX_MSG_BYTES) return null;
    return VIEWER_VALIDATORS[t](msg);
  }

  var PLATFORMS = { windows: true, macos: true, linux: true };
  var DENY_REASONS = { full: true, locked: true, 'bad-auth': true, timeout: true, protocol: true, kicked: true, version: true };

  function dimension(v) {
    return (isNum(v) && v > 0) ? Math.round(Math.min(v, 100000)) : 0;
  }

  var HSTATS_CODECS = { H264: true, H265: true, VP8: true, VP9: true, AV1: true };
  var HSTATS_LIMITS = { none: true, cpu: true, bandwidth: true, other: true };
  var HSTATS_PATHS = { host: true, srflx: true, prflx: true, relay: true };
  var HSTATS_HINTS = { motion: true, detail: true, text: true };
  var MIC_REASONS = { off: true, device: true };

  function oneOf(v, set, fallback) {
    return (typeof v === 'string' && has(set, v)) ? v : fallback;
  }

  // A statistic: finite and within [0, hi] -> rounded to an integer (or to 0.1 when tenths), else null.
  function statNum(v, hi, tenths) {
    if (!isNum(v) || v < 0 || v > hi) return null;
    return tenths ? Math.round(v * 10) / 10 : Math.round(v);
  }

  var HOST_VALIDATORS = {
    challenge: function (m) {
      return (isHex32(m.hn) && isHex64(m.hp)) ? { t: 'challenge', hn: m.hn, hp: m.hp } : null;
    },
    welcome: function (m) {
      if (m.v !== PROTO) return null;
      var f = isObj(m.features) ? m.features : {};
      var r = {
        t: 'welcome', v: PROTO,
        hostName: cleanText(m.hostName, 64),
        platform: (typeof m.platform === 'string' && has(PLATFORMS, m.platform)) ? m.platform : 'other',
        features: { control: f.control === true, text: f.text === true, gamepad: f.gamepad === true }
      };
      if (m.sig === 1) r.sig = 1; // as in hello
      return r;
    },
    denied: function (m) {
      if (typeof m.reason !== 'string' || !has(DENY_REASONS, m.reason)) return null;
      var r = { t: 'denied', reason: m.reason };
      if (isNum(m.retryAfter) && m.retryAfter >= 0) r.retryAfter = Math.ceil(Math.min(m.retryAfter, 86400));
      return r;
    },
    state: function (m) {
      var st = {
        t: 'state', streaming: m.streaming === true, audio: m.audio === true, control: m.control === true,
        gamepad: m.gamepad === true, w: dimension(m.w), h: dimension(m.h)
      };
      if (m.console === 'xbox' || m.console === 'ps') st.console = m.console; // SPEC section 27
      return st;
    },
    // The screens this viewer can choose from (SPEC section 17). Entries without a usable id are left out.
    screens: function (m) {
      if (!Array.isArray(m.list)) return null;
      var r = { t: 'screens', list: [], cur: 0, more: isInt(m.more, 0, 99) ? m.more : 0 }, ids = [];
      m.list.slice(0, MAX_SCREENS).forEach(function (s) {
        if (!isObj(s) || !isInt(s.id, 1, MAX_SCREEN_ID) || ids.indexOf(s.id) >= 0) return;
        ids.push(s.id);
        r.list.push({ id: s.id, name: cleanText(s.name, 64) || 'Screen ' + ids.length, w: dimension(s.w), h: dimension(s.h) });
      });
      if (ids.indexOf(m.cur) >= 0) r.cur = m.cur;
      return r;
    },
    pong: function (m) {
      return (isPingId(m.id) && isNum(m.ts)) ? { t: 'pong', id: m.id, ts: m.ts, py: m.py === true } : null;
    },
    // reason: 'closing' | 'kicked' | 'stopped' (SPEC section 5) pass unchanged; any other string is
    // passed through cleanText(reason, 128); missing / not a string -> ''.
    bye: function (m) {
      return { t: 'bye', reason: cleanText(m.reason, 128) };
    },
    // The broadcaster computer's screen (SPEC section 15). display: 'on' | 'off', anything else -> '' (unknown);
    // locked: known to be locked; wake: THIS viewer may turn the screen on.
    power: function (m) {
      return {
        t: 'power',
        display: (m.display === 'on' || m.display === 'off') ? m.display : '',
        locked: m.locked === true,
        wake: m.wake === true
      };
    },
    // This viewer's microphone (SPEC section 18). ok: it may send it now; else why not: 'off' = not allowed, 'device' =
    // that computer has no virtual microphone, '' = anything else. name: what other programs there call it ('' = it is
    // none of theirs, people at that computer hear it).
    mic: function (m) {
      var ok = m.ok === true;
      return { t: 'mic', ok: ok, why: ok ? '' : oneOf(m.why, MIC_REASONS, ''), name: cleanText(m.name, 100) };
    },
    // This viewer may send and get files now, on the channel of openFileChannel() (SPEC section 21).
    files: function (m) { return { t: 'files', ok: m.ok === true }; },
    // ok: this viewer may share the clipboard now. s: copied there; long: it was too long to be sent.
    clip: function (m) {
      var r = { t: 'clip', ok: m.ok === true };
      if (r.ok && clipText(m.s)) r.s = m.s;
      else if (r.ok && m.long === true) r.long = true;
      return r;
    },
    // ok: this broadcaster has a chat. s: a line of it, from: who wrote it ('' = the broadcaster).
    chat: function (m) {
      var s = cleanText(m.s, CHAT_MAX);
      if (s) return { t: 'chat', s: s, from: cleanText(m.from, 32) };
      return m.ok === true ? { t: 'chat', ok: true } : null;
    },
    sig: function (m) {
      return sigMessage(m, true);
    },
    // Video diagnostics about this viewer's video, sent to viewers that asked with statreq{on:true}.
    // Always a complete object of exactly these fields. Enumerations are whitelisted (else ''; lim:
    // missing / not a string -> 'none', an unknown string -> 'other'); w/h: integer 0..16384, else 0;
    // other numbers: within range -> rounded (integer or 0.1), out of range / not finite -> null.
    hstats: function (m) {
      var w = statNum(m.w, 16384, false), h = statNum(m.h, 16384, false);
      return {
        t: 'hstats',
        codec: oneOf(m.codec, HSTATS_CODECS, ''),
        enc: cleanText(m.enc, 64), // encoderImplementation
        hw: m.hw === true ? true : (m.hw === false ? false : null), // powerEfficientEncoder
        w: w === null ? 0 : w,
        h: h === null ? 0 : h,
        fps: statNum(m.fps, 240, true), // frames sent per second
        cfps: statNum(m.cfps, 240, true), // captured frames per second
        kbps: statNum(m.kbps, 1000000, false), // sent video bitrate
        tgt: statNum(m.tgt, 1000000, false), // encoder target bitrate
        max: statNum(m.max, 1000000, false), // the sender's maxBitrate
        bwe: statNum(m.bwe, 10000000, false), // availableOutgoingBitrate
        qp: statNum(m.qp, 255, true), // average QP
        encMs: statNum(m.encMs, 10000, true), // encode time per frame
        pacerMs: statNum(m.pacerMs, 10000, true), // packet send delay per packet
        rtt: statNum(m.rtt, 60000, true), // candidate-pair RTT, ms
        lim: typeof m.lim === 'string' ? oneOf(m.lim, HSTATS_LIMITS, 'other') : 'none', // qualityLimitationReason
        path: oneOf(m.path, HSTATS_PATHS, ''), // local candidate type of the selected pair
        hint: oneOf(m.hint, HSTATS_HINTS, '') // the capture's contentHint
      };
    }
  };

  // msg: parsed message received from the host page. Returns a sanitized copy or null (ignore).
  // It does not know about auth: until the welcome the viewer page must ignore everything but challenge, welcome,
  // denied and bye.
  function validateHostMessage(msg) {
    if (!isObj(msg) || typeof msg.t !== 'string' || !has(HOST_VALIDATORS, msg.t)) return null;
    if (jsonSize(msg) > MAX_MSG_BYTES) return null;
    return HOST_VALIDATORS[msg.t](msg);
  }

  // ---------------------------------------------------------------------------------------------
  // Direct signaling (SPEC section 16.2)
  // ---------------------------------------------------------------------------------------------
  var SIG_MAX_BYTES = 16299;  // PeerJS drops JSON data-channel messages of 16300 bytes and more
  var SIG_ROUTES_MAX = 256;   // connection ids whose route is remembered (oldest forgotten first)

  // Once a viewer is authenticated, PeerJS's own OFFER / ANSWER / CANDIDATE messages of its rt and media connections
  // can go over its ctl channel (peer to peer, encrypted, authenticated) instead of the signaling server:
  // two server round trips less per connection, and none of them needs the server any more.
  //   peer: a PeerJS 1.5.5 Peer (wraps send() of its one Socket object, which it also keeps across a reconnect);
  //   fromHost: this page is the broadcaster;
  //   link(peerId) -> {ctlId, send(msg) -> true if sent} for an authenticated peer that takes sig messages, else null.
  // The route is chosen once per connection id, with its first message, so nothing overtakes anything: the server if
  // there is no such link, the message is not a valid or too big a sig message, or ctl cannot send. The ctl
  // connection's own messages always use the server.
  // Returns null if this PeerJS lacks the internals (then sig must not be announced), else {
  //   route(connectionId) -> 'ctl' | 'server' | '' (nothing sent yet),
  //   receive(peerId, msg) -> hands a validated sig message from that peer's ctl channel to PeerJS (true) or drops it,
  //   offline: the same Peer for connect() / call() while the server connection is down (PeerJS refuses them then) }.
  function directSignaling(peer, fromHost, link) {
    var sock = peer ? peer.socket : null;
    if (!sock || typeof sock.send !== 'function' || typeof peer._handleMessage !== 'function' ||
        typeof peer.getConnection !== 'function') return null;
    var serverSend = sock.send;
    var routes = {}, order = [];

    function outgoing(data) {
      var m = null;
      try { m = sigMessage(JSON.parse(JSON.stringify({ type: data.type, payload: data.payload })), fromHost); } catch (e) { m = null; }
      return m && jsonSize(m) <= SIG_MAX_BYTES ? m : null;
    }
    // A second ctl of the same peer (it replaces the first) needs the server like the first did: that one can be dead.
    function isCtl(peerId, id) {
      var c = peer.getConnection(peerId, id);
      return !!c && isObj(c.metadata) && c.metadata.ch === 'ctl';
    }
    // true: dealt with here; false: this message goes to the server.
    function viaCtl(data) {
      var id = isObj(data) && isObj(data.payload) ? data.payload.connectionId : null;
      if (typeof id !== 'string' || (has(routes, id) && routes[id] === 'server')) return false;
      var l = link(data.dst);
      var m = l && l.ctlId !== id && !isCtl(data.dst, id) ? outgoing(data) : null;
      var sent = !!m && l.send(m) === true;
      if (has(routes, id)) return true; // on ctl: if that is gone, so is the session this connection belongs to
      routes[id] = sent ? 'ctl' : 'server';
      order.push(id);
      if (order.length > SIG_ROUTES_MAX) delete routes[order.shift()];
      return sent;
    }
    sock.send = function (data) {
      return viaCtl(data) ? undefined : serverSend.apply(sock, arguments);
    };

    return {
      route: function (id) { return has(routes, id) ? routes[id] : ''; },
      // PeerJS would close a connection when another OFFER names its id, and would keep an ANSWER or CANDIDATE for an
      // unknown id forever: both are dropped, like anything that names the ctl connection.
      receive: function (peerId, m) {
        var l = link(peerId), id = m.payload.connectionId;
        if (!l || l.ctlId === id || isCtl(peerId, id) || !!peer.getConnection(peerId, id) !== (m.type !== 'OFFER')) return false;
        try { peer._handleMessage({ type: m.type, payload: m.payload, src: peerId }); } catch (e) { return false; }
        return true;
      },
      offline: Object.create(peer, { disconnected: { value: false } })
    };
  }

  // ---------------------------------------------------------------------------------------------
  // Quality that follows the connection (SPEC section 23)
  // ---------------------------------------------------------------------------------------------
  var CHAT_MAX = 500;
  // What a viewer's video is limited to, step by step. from: the estimate of the network (kbit/s) that a step needs. The
  // bitrates leave a good part of a link unused: a full one is what makes the picture late. Fewer frames would not help.
  var ADAPT_STEPS = [
    null, // as set
    { res: 720, fps: 60, br: 3600, from: 3500 },
    { res: 540, fps: 60, br: 1800, from: 1200 },
    { res: 360, fps: 60, br: 900, from: 0 }
  ];
  var ADAPT_FULL = 8000;          // the most that "as set" can need
  var ADAPT_DOWN = 4, ADAPT_UP = 6; // samples in a row (about one a second)
  var ADAPT_TRY_MS = 10000;       // the estimate grows only with what is sent, so now and then the next step is just tried
  var ADAPT_TRY_MAX_MS = 90000;
  var ADAPT_RAMP_MS = 8000;       // after a try the estimate needs this long to grow: being behind is no failure yet
  var ADAPT_NEAR_MS = 6;          // a direct way this short is the same house: what looks slow there is a hiccup of the Wi-Fi
  var ADAPT_JUDGE_MS = 20000;     // a step down this soon after a try means that it failed

  function adaptStart() { return { step: 0, bad: 0, good: 0, triedAt: null, since: 0, wait: ADAPT_TRY_MS, top: 0, rtt: Infinity }; }
  function adaptStepFor(kbps, want) {
    if (kbps >= Math.min(ADAPT_FULL, want * 0.75)) return 0;
    for (var i = 1; i < ADAPT_STEPS.length - 1; i++) if (kbps >= ADAPT_STEPS[i].from) return i;
    return ADAPT_STEPS.length - 1;
  }
  // a: adaptStart()'s object, changed here. s: a sample of the video's statistics (fields of hstats). want: the bitrate
  // that was set, kbit/s. -> true if a.step changed.
  function adaptNext(a, s, nowMs, want) {
    if (!isNum(s.bwe) || !isNum(s.kbps) || !isNum(s.max) || s.bwe <= 0) { a.bad = a.good = 0; return false; }
    var tgt = isNum(s.tgt) ? s.tgt : s.max;
    var busy = s.kbps > 0.3 * tgt; // a still picture says nothing about the network
    var tight = busy && (s.lim === 'bandwidth' || tgt < 0.75 * s.max);
    if (s.path === 'relay') a.rtt = Infinity;
    else if (isNum(s.rtt) && s.rtt > 0) a.rtt = Math.min(a.rtt, s.rtt);
    a.top = a.bad ? Math.max(a.top, s.bwe) : s.bwe; // the best of the bad samples: one moment of nothing is no slow network
    var low = adaptStepFor(a.top, want), high = adaptStepFor(s.bwe / 1.2, want), old = a.step;
    if (s.path === 'host' || a.rtt <= ADAPT_NEAR_MS) low = Math.min(low, 1);
    var ramp = a.triedAt !== null && nowMs - a.triedAt < ADAPT_RAMP_MS;
    a.bad = tight && low > a.step && !ramp ? a.bad + 1 : 0;
    a.good = !tight && high < a.step ? a.good + 1 : 0;
    if (a.bad >= ADAPT_DOWN) {
      a.step = low;
      if (a.triedAt !== null && nowMs - a.triedAt < ADAPT_JUDGE_MS) a.wait = Math.min(ADAPT_TRY_MAX_MS, a.wait * 2);
      a.triedAt = null;
    } else if (a.good >= ADAPT_UP) {
      a.step = high;
    } else if (a.step > 0 && busy && !tight && nowMs - a.since >= a.wait) {
      a.step--;
      a.triedAt = nowMs;
    } else if (a.triedAt !== null && nowMs - a.triedAt >= ADAPT_JUDGE_MS) {
      a.triedAt = null;
      a.wait = ADAPT_TRY_MS;
    }
    if (a.step === old) return false;
    a.bad = a.good = 0;
    a.since = nowMs;
    return true;
  }

  // Token bucket: returns allow(nowMs) -> boolean, true for `burst` calls at once and `perSec` a second after that.
  function rateLimit(burst, perSec) {
    var tokens = burst, last = null;
    return function (nowMs) {
      if (last !== null && nowMs > last) tokens = Math.min(burst, tokens + (nowMs - last) * perSec / 1000);
      last = nowMs;
      if (tokens < 1) return false;
      tokens -= 1;
      return true;
    };
  }

  // ---------------------------------------------------------------------------------------------
  // Several monitors (SPEC section 17)

  // Chrome's number of a captured whole screen, from the label of its video track ('screen:<n>:<m>'); '' if there is
  // none that host.py's list could know: with Apple's share dialog (four parts) <n> only counts the dialogs.
  function screenSource(label) {
    var m = /^screen:(-?\d{1,20}):-?\d{1,20}$/.exec(typeof label === 'string' ? label : '');
    return m ? m[1] : '';
  }

  // Which monitor does each share show? monitors: host.py's list ({id, pxW, pxH, primary, src?, placeholder?});
  // shares: [{w, h, src?, manual?, monitor?, sure?, could?, same?}] (whole screens in the order they were shared; w x h =
  // native size, 0 = not known; manual = id of the monitor chosen by hand; monitor, sure and could = the last result;
  // same = the size has not changed since then).
  // -> for each share {id: monitor id or '', sure: certain or only a guess, could: ids of the monitors it can be, taken:
  // true = whichever monitor it can be is certainly another share's already}.
  function matchScreens(monitors, shares) {
    var certain = [], used = [], shown = []; // shown: certain, and no choice by hand that the size speaks against
    var known = monitors.length > 0 && !monitors.some(function (m) { return m.placeholder; }); // the list is complete
    var out = shares.map(function () { return { id: '', sure: false, taken: false }; });
    function which(test) {
      return monitors.map(function (m, k) { return k; }).filter(function (k) { return test(monitors[k]); });
    }
    function give(i, k, sure, doubt) {
      out[i].id = monitors[k].id;
      out[i].sure = sure;
      used[k] = true;
      if (sure) certain[k] = true;
      if (sure && !doubt) shown[k] = true;
    }
    function fits(m, s) { return s.w > 0 && s.h > 0 && Math.abs(m.pxW - s.w) <= 2 && Math.abs(m.pxH - s.h) <= 2; }
    function sameShape(m, s) {
      return s.w > 0 && s.h > 0 && m.pxH > 0 && Math.abs(m.pxW / m.pxH - s.w / s.h) <= 0.01 * s.w / s.h;
    }
    function before(s) { return which(function (m) { return !!s.same && m.id === s.monitor; }); }
    // Sizes prove nothing if the list is a stand-in, or if the browser's number is none of host.py's: then they look at the
    // screens in different ways (Wayland), sizes included.
    function sized(s) { return known && !(s.src && monitors.some(function (m) { return m.src; })); }
    // The monitors of its size, and those that a running share could be before: a capture may keep its size when its
    // monitor gets another resolution.
    function can(s) {
      return which(function (m) { return fits(m, s) || (!!s.same && (s.could || [s.monitor]).indexOf(m.id) >= 0); });
    }

    shares.forEach(function (s, i) {
      var k = s.manual ? which(function (m) { return m.id === s.manual; }) : [];
      if (k.length) give(i, k[0], true, !fits(monitors[k[0]], s));
    });
    // A running share stays on its monitor, whatever happens to the list: monitors come and go and change their resolution.
    shares.forEach(function (s, i) {
      var k = before(s);
      if (!out[i].id && s.sure && k.length && !certain[k[0]]) give(i, k[0], true);
    });
    shares.forEach(function (s, i) {
      if (!s.src) return;
      out[i].taken = shares.some(function (o, j) { return j < i && o.src === s.src; });
      var k = which(function (m) { return m.src === s.src; });
      if (k.length && !out[i].id) give(i, k[0], true);
    });
    // The size is certain when only one monitor of that size is left, which can settle the next share in turn.
    for (var again = true; again;) {
      again = false;
      shares.forEach(function (s, i) {
        if (out[i].id || out[i].taken || !sized(s)) return;
        var all = can(s), left = all.filter(function (k) { return !certain[k]; });
        if (all.length && all.every(function (k) { return shown[k]; })) out[i].taken = true;
        if (left.length !== 1 || !fits(monitors[left[0]], s)) return;
        give(i, left[0], true);
        again = true;
      });
    }
    // Guesses: the same one as before, else the monitor that is most like it, one that no other share has if possible.
    shares.forEach(function (s, i) {
      var k = before(s);
      if (!out[i].id && k.length && !used[k[0]]) give(i, k[0], false);
    });
    shares.forEach(function (s, i) {
      if (out[i].id || !monitors.length) return;
      var like = [which(function (m) { return fits(m, s); }), which(function (m) { return sameShape(m, s); }),
        which(function () { return true; })];
      var free = like.map(function (l) { return l.filter(function (k) { return !used[k]; }); });
      var all = free.concat(like).filter(function (l) { return l.length; })[0];
      var best = all.filter(function (k) { return monitors[k].id === s.monitor; })
        .concat(all.filter(function (k) { return monitors[k].primary; }), all);
      give(i, best[0], false);
    });
    shares.forEach(function (s, i) {
      var list = sized(s) ? can(s) : [];
      out[i].could = out[i].sure ? [out[i].id] : (list.length ? list : which(function () { return true; }))
        .map(function (k) { return monitors[k].id; });
    });
    return out;
  }

  var SW_ENCODER_RE = /openh264|libvpx|libaom|svt/i;

  // The most likely cause of laggy / blurry video, from hstats-shaped data s (the host's own figures
  // or a validated hstats message). -> {code, text}; code: 'relay' | 'cpu' | 'swhint' | 'network' |
  // 'ok' (text ''); the first matching rule wins. Pages show text only through textContent.
  function videoVerdict(s) {
    if (!isObj(s)) return { code: 'ok', text: '' };
    var enc = typeof s.enc === 'string' ? cleanText(s.enc, 64) : '';
    if (s.path === 'relay') {
      return {
        code: 'relay',
        text: 'Video goes through a relay (TURN) server, which adds delay and limits bandwidth. ' +
          'On one network this usually means Wi-Fi client/AP isolation or a guest network.'
      };
    }
    if (s.lim === 'cpu') {
      return {
        code: 'cpu',
        text: 'The broadcaster\'s video encoder can\'t keep up' + (enc ? ' (' + enc + ')' : '') +
          ': lower the resolution or frame rate, keep Content on Motion, and turn on graphics acceleration in Chrome/Edge.'
      };
    }
    if ((s.hint === 'detail' || s.hint === 'text') && (s.hw === false || SW_ENCODER_RE.test(enc))) {
      return {
        code: 'swhint',
        text: 'Software video encoder with Content set to Detail/Text: the frame rate can collapse while windows move. Use Motion.'
      };
    }
    if (s.lim === 'bandwidth' && isNum(s.bwe) && isNum(s.max) && s.bwe < 0.7 * s.max) {
      return {
        code: 'network',
        text: 'The network only carries about ' + (s.bwe / 1000).toFixed(1) +
          ' Mbit/s now: use 5 GHz Wi-Fi or Ethernet, or pick a lower Quality preset.'
      };
    }
    return { code: 'ok', text: '' };
  }

  // ---------------------------------------------------------------------------------------------
  // ===========================================================================================
  // Audio devices (SPEC section 18)
  // ===========================================================================================
  // Chrome and Edge add to the name of an audio device how it is connected ('Beats Studio (Bluetooth)', 'BlackHole 2ch
  // (Virtual)', 'Headset (046d:0a9c)') and list the system's default device once more ('Default - Beats Studio
  // (Bluetooth)'). -> {name: what other programs call it, bluetooth: it says so (false: it may still be)}
  function audioDevice(label) {
    var t = cleanText(label, 200).replace(/^(?:Default|Communications) - /, '');
    var m = /^(.*\S) \((?:(Bluetooth(?: LE)?)|Virtual|Aggregate|Built-in|HDMI|USB|DisplayPort|AirPlay|AVB|Thunderbolt|PCI|FireWire|Continuity[^()]*|[0-9a-f]{4}:[0-9a-f]{4})\)$/i.exec(t);
    return { name: m ? m[1] : t, bluetooth: !!(m && m[2]) };
  }

  // The outputs that are virtual audio cables: what is played into one comes out of a microphone that every program can
  // choose. The best kind first. (Not those of Teams and Zoom, they only look like it: the one of Teams drops sound.)
  var CABLES = [
    /^RemoteDesk Mic Feed$/, // made by host.py on Linux
    /^BlackHole ?\d+ ?ch\b/i,
    /^(?:Hi-?Fi )?CABLE(?:-[A-D])? Input \(VB-Audio /i,
    /^(?:VB-Cable(?: [A-D])?|Loopback Audio(?: \d+)?|Soundflower \(\d+ch\))$/i,
    / \((?:Steam Streaming Microphone|Virtual Audio Cable)\)$/i,
    /^Voicemeeter(?: AUX| VAIO3)? Input \(VB-Audio /i
  ];
  // The label of an output; inputs: the audioinput entries of enumerateDevices(). null = it is no such cable, else
  // {rank: 0 = the best kind, name: what other programs call its microphone, id: the deviceId of that, '' = not listed}
  function audioCable(label, inputs) {
    var name = audioDevice(label).name, rank = 0, mic = null;
    while (rank < CABLES.length && !CABLES[rank].test(name)) rank++;
    if (rank === CABLES.length) return null;
    // On macOS both ends have one name; on Windows only the text in brackets is the same in every language.
    var end = rank === 0 ? 'RemoteDesk Microphone' : name.replace(' Input (', ' Output ('), driver = /\([^()]+\)$/.exec(name);
    inputs.forEach(function (d) {
      var n = audioDevice(d.label).name;
      if (n === end || (!mic && driver && n.slice(-driver[0].length) === driver[0])) mic = d;
    });
    return { rank: rank, name: mic ? audioDevice(mic.label).name : end, id: mic ? mic.deviceId : '' };
  }

  // ---------------------------------------------------------------------------------------------
  // QR code (SPEC section 26): text -> rows of booleans (true = dark) without the quiet zone, or null if it is too long.
  // Bytes, error correction L, versions 1-10 (up to 271 bytes), ISO/IEC 18004.
  // ---------------------------------------------------------------------------------------------
  var QR_RAW = [0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346];  // codewords of a version
  var QR_ECC = [0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18];          // ... for error correction, per block
  var QR_BLOCKS = [0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4];
  var QR_ALIGN = [[], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]];

  function qrMul(a, b) { // in GF(256), polynomial 0x11D
    var r = 0;
    for (var i = 7; i >= 0; i--) { r = (r << 1) ^ ((r >>> 7) * 0x11D); r ^= ((b >>> i) & 1) * a; }
    return r;
  }
  function qrRemainder(data, n) {
    var gen = [], root = 1, i, j, rem = [];
    for (i = 0; i < n; i++) { gen.push(i === n - 1 ? 1 : 0); rem.push(0); }
    for (i = 0; i < n; i++) {
      for (j = 0; j < n; j++) gen[j] = qrMul(gen[j], root) ^ (j + 1 < n ? gen[j + 1] : 0);
      root = qrMul(root, 2);
    }
    data.forEach(function (b) {
      var f = b ^ rem.shift();
      rem.push(0);
      for (var k = 0; k < n; k++) rem[k] ^= qrMul(gen[k], f);
    });
    return rem;
  }
  function qrMask(m, x, y) {
    switch (m) {
      case 0: return (x + y) % 2 === 0;
      case 1: return y % 2 === 0;
      case 2: return x % 3 === 0;
      case 3: return (x + y) % 3 === 0;
      case 4: return (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0;
      case 5: return x * y % 2 + x * y % 3 === 0;
      case 6: return (x * y % 2 + x * y % 3) % 2 === 0;
      default: return ((x + y) % 2 + x * y % 3) % 2 === 0;
    }
  }
  function qrPenalty(g) { // long runs, 2x2 blocks, balance: enough to choose a mask, any of them can be read
    var n = g.length, p = 0, dark = 0;
    for (var a = 0; a < n; a++) {
      var rowRun = 0, colRun = 0;
      for (var b = 0; b < n; b++) {
        if (g[a][b]) dark++;
        rowRun = b && g[a][b] === g[a][b - 1] ? rowRun + 1 : 1;
        colRun = b && g[b][a] === g[b - 1][a] ? colRun + 1 : 1;
        p += (rowRun === 5 ? 3 : rowRun > 5 ? 1 : 0) + (colRun === 5 ? 3 : colRun > 5 ? 1 : 0);
        if (a && b && g[a][b] === g[a - 1][b] && g[a][b] === g[a][b - 1] && g[a][b] === g[a - 1][b - 1]) p += 3;
      }
    }
    return p + 10 * Math.floor(Math.abs(dark * 20 - n * n * 10) / (n * n));
  }

  function qrCode(text) {
    var bytes = unescape(encodeURIComponent(String(text))).split('').map(function (c) { return c.charCodeAt(0); });
    var v = 1, cap, i, j, x, y;
    for (; v <= 10; v++) {
      cap = QR_RAW[v] - QR_ECC[v] * QR_BLOCKS[v];
      if (bytes.length + (v < 10 ? 2 : 3) <= cap) break; // mode (4 bits), length, and room to end on a byte
    }
    if (v > 10) return null;
    // The data: mode, length, bytes, end, padding
    var bits = [];
    var put = function (val, len) { for (var k = len - 1; k >= 0; k--) bits.push((val >>> k) & 1); };
    put(4, 4);
    put(bytes.length, v < 10 ? 8 : 16);
    bytes.forEach(function (b) { put(b, 8); });
    put(0, 4);
    for (i = 0; bits.length < cap * 8; i++) put(i % 2 ? 0x11 : 0xEC, 8);
    var data = [];
    for (i = 0; i < cap; i++) data.push(parseInt(bits.slice(i * 8, i * 8 + 8).join(''), 2));
    // Blocks (the later ones may be one longer), interleaved
    var nb = QR_BLOCKS[v], small = Math.floor(cap / nb), blocks = [], at = 0, all = [];
    for (i = 0; i < nb; i++) {
      var len = small + (i >= nb - cap % nb ? 1 : 0), d = data.slice(at, at + len);
      at += len;
      blocks.push({ d: d, e: qrRemainder(d, QR_ECC[v]) });
    }
    for (i = 0; i <= small; i++) for (j = 0; j < nb; j++) if (i < blocks[j].d.length) all.push(blocks[j].d[i]);
    for (i = 0; i < QR_ECC[v]; i++) for (j = 0; j < nb; j++) all.push(blocks[j].e[i]);
    // The fixed patterns
    var n = v * 4 + 17, g = [], fixed = [];
    for (i = 0; i < n; i++) { g.push([]); fixed.push([]); for (j = 0; j < n; j++) { g[i].push(false); fixed[i].push(false); } }
    var set = function (cx, cy, on) { if (cx >= 0 && cy >= 0 && cx < n && cy < n) { g[cy][cx] = !!on; fixed[cy][cx] = true; } };
    for (i = 0; i < n; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    [[3, 3], [n - 4, 3], [3, n - 4]].forEach(function (c) {
      for (y = -4; y <= 4; y++) for (x = -4; x <= 4; x++) {
        var r = Math.max(Math.abs(x), Math.abs(y));
        set(c[0] + x, c[1] + y, r !== 2 && r !== 4);
      }
    });
    var al = QR_ALIGN[v], last = al.length - 1;
    for (i = 0; i <= last; i++) for (j = 0; j <= last; j++) {
      if ((i === 0 && j === 0) || (i === 0 && j === last) || (i === last && j === 0)) continue;
      for (y = -2; y <= 2; y++) for (x = -2; x <= 2; x++) set(al[i] + x, al[j] + y, Math.max(Math.abs(x), Math.abs(y)) !== 1);
    }
    if (v >= 7) {
      var vr = v;
      for (i = 0; i < 12; i++) vr = (vr << 1) ^ ((vr >>> 11) * 0x1F25);
      var vb = v << 12 | vr;
      for (i = 0; i < 18; i++) {
        set(n - 11 + i % 3, Math.floor(i / 3), (vb >>> i) & 1);
        set(Math.floor(i / 3), n - 11 + i % 3, (vb >>> i) & 1);
      }
    }
    var format = function (mask) {
      var f = 1 << 3 | mask, r = f; // 1 = level L
      for (var k = 0; k < 10; k++) r = (r << 1) ^ ((r >>> 9) * 0x537);
      var b = (f << 10 | r) ^ 0x5412, bit = function (k2) { return (b >>> k2) & 1; };
      for (k = 0; k < 6; k++) set(8, k, bit(k));
      set(8, 7, bit(6)); set(8, 8, bit(7)); set(7, 8, bit(8));
      for (k = 9; k < 15; k++) set(14 - k, 8, bit(k));
      for (k = 0; k < 8; k++) set(n - 1 - k, 8, bit(k));
      for (k = 8; k < 15; k++) set(8, n - 15 + k, bit(k));
      set(8, n - 8, true);
    };
    format(0);
    // The data in its zigzag: two columns at a time from the right
    i = 0;
    for (var right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (var k = 0; k < n; k++) for (j = 0; j < 2; j++) {
        x = right - j;
        y = ((right + 1) & 2) === 0 ? n - 1 - k : k;
        if (!fixed[y][x] && i < all.length * 8) { g[y][x] = ((all[i >>> 3] >>> (7 - (i & 7))) & 1) === 1; i++; }
      }
    }
    var flip = function (mask) {
      for (y = 0; y < n; y++) for (x = 0; x < n; x++) if (!fixed[y][x] && qrMask(mask, x, y)) g[y][x] = !g[y][x];
    };
    var best = 0, least = Infinity;
    for (var m = 0; m < 8; m++) {
      flip(m); format(m);
      var pen = qrPenalty(g);
      if (pen < least) { least = pen; best = m; }
      flip(m);
    }
    flip(best); format(best);
    return g;
  }

  // Is version a ("v1.6", "1.6.0") newer than b? Anything else than numbers and dots: no.
  function newerVersion(a, b) {
    var p = [a, b].map(function (s) { var m = /^v?(\d{1,5}(?:\.\d{1,5}){0,3})$/.exec(String(s)); return m && m[1].split('.').map(Number); });
    if (!p[0] || !p[1]) return false;
    for (var i = 0; i < 4; i++) { var d = (p[0][i] || 0) - (p[1][i] || 0); if (d) return d > 0; }
    return false;
  }

  return {
    VERSION: VERSION,
    PROTO: PROTO,
    ID_PREFIX: ID_PREFIX,
    KDF_SALT: KDF_SALT,
    KDF_ITERATIONS: KDF_ITERATIONS,
    CODE_ALPHABET: CODE_ALPHABET,
    CODE_LENGTH: CODE_LENGTH,
    MAX_MSG_BYTES: MAX_MSG_BYTES,
    PEERJS_URLS: PEERJS_URLS,
    PEERJS_SRI: PEERJS_SRI,
    VIDEO_CODECS: VIDEO_CODECS,
    VIDEO_START_KBPS: VIDEO_START_KBPS,
    VIDEO_BWE_MAX_KBPS: VIDEO_BWE_MAX_KBPS,
    // codes
    normalizeCode: normalizeCode,
    validateCode: validateCode,
    formatCode: formatCode,
    generateCode: generateCode,
    codeStrength: codeStrength,
    // bytes + pure-JS crypto
    utf8: utf8,
    toHex: toHex,
    fromHex: fromHex,
    sha256: sha256,
    hmacSha256: hmacSha256,
    pbkdf2Sha256: pbkdf2Sha256,
    // async crypto
    deriveKeys: deriveKeys,
    hmacHex: hmacHex,
    hostProof: hostProof,
    viewerProof: viewerProof,
    randomHex: randomHex,
    randomBytes: randomBytes,
    safeEqual: safeEqual,
    // DTLS binding (SPEC section 3)
    generateCertificate: generateCertificate,
    sdpFingerprint: sdpFingerprint,
    pcFingerprints: pcFingerprints,
    fingerprintsMatch: fingerprintsMatch,
    waitForFingerprints: waitForFingerprints,
    // PeerJS
    loadPeerJS: loadPeerJS,
    parsePeerServer: parsePeerServer,
    peerOptions: peerOptions,
    parseIceServers: parseIceServers,
    // SDP
    sdpPreferVideoCodec: sdpPreferVideoCodec,
    sdpTuneOpus: sdpTuneOpus,
    xboxInput: xboxInput,
    sdpVideoBitrate: sdpVideoBitrate,
    videoBitrateHints: videoBitrateHints,
    snapVideoScale: snapVideoScale,
    // messages
    jsonSize: jsonSize,
    clipFits: clipFits,
    CHAT_MAX: CHAT_MAX,
    ADAPT_STEPS: ADAPT_STEPS,
    adaptStart: adaptStart,
    adaptNext: adaptNext,
    openFileChannel: openFileChannel,
    fileMessage: fileMessage,
    FILE_CHUNK: FILE_CHUNK,
    FILE_WINDOW: FILE_WINDOW,
    FILE_MAX: FILE_MAX,
    validateViewerMessage: validateViewerMessage,
    validateHostMessage: validateHostMessage,
    directSignaling: directSignaling,
    rateLimit: rateLimit,
    MAX_SCREENS: MAX_SCREENS,
    screenSource: screenSource,
    matchScreens: matchScreens,
    videoVerdict: videoVerdict,
    audioDevice: audioDevice,
    audioCable: audioCable,
    qrCode: qrCode,
    newerVersion: newerVersion,
    cleanText: cleanText,
    clamp: clamp,
    isNum: isNum,
    // internals exposed for unit tests only
    _internal: {
      utf8Js: utf8Js,
      utf8Length: utf8Length,
      Sha256: Sha256,
      getPeerCtor: getPeerCtor,
      proofMessage: proofMessage,
      isFingerprint: isFingerprint,
      resetPeerLoader: function () { peerLoadPromise = null; peerLoadAttempts = 0; }
    }
  };
}));
