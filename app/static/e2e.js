// Шифрование на устройстве (E2E), этапы 1–2 — см. docs/E2E_PLAN.md, раздел 2.
// Только криптография и хранилище ключа, без интерфейса. Ключ данных (DEK) на сервер не уходит никогда;
// на сервер уходит только DEK, зашифрованный кодом восстановления (PBKDF2-SHA256 → AES-GCM).
(function () {
  "use strict";
  const C = crypto.subtle, te = new TextEncoder(), td = new TextDecoder();
  const CROCK = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"; // Crockford Base32: без I L O U
  const ITER = 600000, SS_KEY = "ad_dek_v2";

  const b64 = u => { let s = ""; const a = new Uint8Array(u); for (let i = 0; i < a.length; i++) s += String.fromCharCode(a[i]); return btoa(s) };
  const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const rnd = n => crypto.getRandomValues(new Uint8Array(n));
  const hex = u => Array.from(new Uint8Array(u), b => b.toString(16).padStart(2, "0")).join("");

  // --- код восстановления: 28 символов × 5 бит = 140 бит
  function codeGen() { return Array.from(rnd(28), b => CROCK[b & 31]).join("") }
  function codeNorm(s) {
    const t = String(s || "").toUpperCase().replace(/[\s-]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
    return t.length === 28 && [...t].every(c => CROCK.includes(c)) ? t : null;
  }
  const codeFmt = s => s.match(/.{1,4}/g).join("-");

  async function kek(code, salt, iter) {
    const base = await C.importKey("raw", te.encode(code), "PBKDF2", false, ["deriveKey"]);
    return C.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations: iter }, base, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  }
  // общее ядро: и для записей (JSON), и для звука (двоичный вид). Nonce всегда новый
  async function gcm(key, bytes, aad) {
    const n = rnd(12);
    return [n, await C.encrypt({ name: "AES-GCM", iv: n, additionalData: te.encode(aad) }, key, bytes)];
  }
  const ungcm = (key, n, c, aad) => C.decrypt({ name: "AES-GCM", iv: n, additionalData: te.encode(aad) }, key, c);
  // звук: 0x02 + nonce(12) + шифротекст — без base64, чтобы не раздувать файл
  async function encBin(key, bytes, aad) {
    const [n, c] = await gcm(key, bytes, aad), o = new Uint8Array(13 + c.byteLength);
    o[0] = 2; o.set(n, 1); o.set(new Uint8Array(c), 13); return o;
  }
  async function decBin(key, buf, aad) {
    const b = new Uint8Array(buf);
    if (b[0] !== 2) throw new Error("format");
    return new Uint8Array(await ungcm(key, b.subarray(1, 13), b.subarray(13), aad));
  }
  async function encRaw(key, bytes, aad) {
    const [n, c] = await gcm(key, bytes, aad);
    return JSON.stringify({ v: 2, n: b64(n), c: b64(c) });
  }
  async function decRaw(key, blob, aad) {
    const o = typeof blob === "string" ? JSON.parse(blob) : blob;
    if (!o || o.v !== 2) throw new Error("format");
    return new Uint8Array(await ungcm(key, unb64(o.n), unb64(o.c), aad));
  }

  class BadCode extends Error {}

  // DEK, обёрнутый кодом: {wrapped_dek, kdf}
  async function wrap(dekRaw, code, iter = ITER) {
    const salt = rnd(16);
    return { wrapped_dek: await encRaw(await kek(code, salt, iter), dekRaw, "ad2|wrap"), kdf: { alg: "PBKDF2-SHA256", iter, salt: b64(salt) } };
  }
  async function unwrap(wrapped, kdf, code) {
    if (!kdf || kdf.alg !== "PBKDF2-SHA256") throw new Error("kdf");
    try { return await decRaw(await kek(code, unb64(kdf.salt), kdf.iter), wrapped, "ad2|wrap") }
    catch (e) { throw new BadCode("bad code") }
  }
  // токен для сброса PIN: из него нельзя получить код (а значит и DEK)
  async function resetToken(code) {
    const k = await C.importKey("raw", te.encode(code), "HKDF", false, ["deriveBits"]);
    return hex(await C.deriveBits({ name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: te.encode("ad2-pin-reset") }, k, 256));
  }
  const importDek = raw => C.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]);
  const enc = (key, obj, aad) => encRaw(key, te.encode(JSON.stringify(obj)), aad);
  const dec = async (key, blob, aad) => JSON.parse(td.decode(await decRaw(key, blob, aad)));

  // «замок» для входящих из бота (этап 2): публичный — открыто, приватный — под DEK
  async function newLock(key) {
    const p = await C.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
    return { pubkey: b64(await C.exportKey("raw", p.publicKey)), priv_enc: await encRaw(key, new Uint8Array(await C.exportKey("pkcs8", p.privateKey)), "ad2|privkey") };
  }
  // открыть «запечатанное» сервером (этап 2): ECDH(приватный «замка», эфемерный) → HKDF → AES-GCM
  async function lockKey(key, priv_enc) {
    return C.importKey("pkcs8", await decRaw(key, priv_enc, "ad2|privkey"), { name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
  }
  async function openSealed(priv, blob, aad) {
    const o = typeof blob === "string" ? JSON.parse(blob) : blob;
    if (!o || o.v !== 2 || !o.e) throw new Error("format");
    const eph = unb64(o.e);
    const pub = await C.importKey("raw", eph, { name: "ECDH", namedCurve: "P-256" }, false, []);
    const shared = await C.deriveBits({ name: "ECDH", public: pub }, priv, 256);
    const hk = await C.importKey("raw", shared, "HKDF", false, ["deriveKey"]);
    const k = await C.deriveKey({ name: "HKDF", hash: "SHA-256", salt: eph, info: te.encode("ad2-inbox") }, hk, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
    return JSON.parse(td.decode(await C.decrypt({ name: "AES-GCM", iv: unb64(o.n), additionalData: te.encode(aad) }, k, unb64(o.c))));
  }
  // запечатать объект для чужого открытого ключа (владелец → психолог): то же, что делает сервер для «замка»
  async function seal(pubB64, obj, aad) {
    const pub = await C.importKey("raw", unb64(pubB64), { name: "ECDH", namedCurve: "P-256" }, false, []);
    const e = await C.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
    const eph = new Uint8Array(await C.exportKey("raw", e.publicKey));
    const shared = await C.deriveBits({ name: "ECDH", public: pub }, e.privateKey, 256);
    const hk = await C.importKey("raw", shared, "HKDF", false, ["deriveKey"]);
    const k = await C.deriveKey({ name: "HKDF", hash: "SHA-256", salt: eph, info: te.encode("ad2-inbox") }, hk, { name: "AES-GCM", length: 256 }, false, ["encrypt"]);
    const n = rnd(12);
    const c = await C.encrypt({ name: "AES-GCM", iv: n, additionalData: te.encode(aad) }, k, te.encode(JSON.stringify(obj)));
    return JSON.stringify({ v: 2, e: b64(eph), n: b64(n), c: b64(new Uint8Array(c)) });
  }
  // ключ психолога для одного доступа: приватный не извлекается и живёт только в IndexedDB его устройства
  async function viewerKey(id) {
    const open = () => new Promise((ok, no) => {
      const r = indexedDB.open("ad2-psy", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("k");
      r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error);
    });
    const tx = (db, mode, f) => new Promise((ok, no) => {
      const t = db.transaction("k", mode), q = f(t.objectStore("k"));
      t.oncomplete = () => ok(q && q.result); t.onerror = () => no(t.error);
    });
    const db = await open();
    let rec = await tx(db, "readonly", s => s.get(id));
    if (!rec) {
      const p = await C.generateKey({ name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
      rec = { priv: p.privateKey, pub: b64(new Uint8Array(await C.exportKey("raw", p.publicKey))) };
      await tx(db, "readwrite", s => s.put(rec, id));
    }
    return rec;
  }
  // проверка, что ключ подходит именно к этому аккаунту
  async function check(key, priv_enc) { await decRaw(key, priv_enc, "ad2|privkey"); return true }

  // --- хранилище ключа на устройстве: SecureStorage Telegram (Keychain/Keystore) → IndexedDB (по выбору) → только память
  const TG = window.Telegram && Telegram.WebApp;
  const SS = TG && TG.SecureStorage && (!TG.isVersionAtLeast || TG.isVersionAtLeast("9.0")) ? TG.SecureStorage : null;
  function ssCall(fn, ...a) {
    return new Promise((res, rej) => {
      const t = setTimeout(() => rej(new Error("timeout")), 5000);
      try { SS[fn](...a, (err, ...r) => { clearTimeout(t); err ? rej(new Error(String(err))) : res(r) }) } catch (e) { clearTimeout(t); rej(e) }
    });
  }
  function idb(mode, fn) {
    return new Promise((res, rej) => {
      const o = indexedDB.open("ad_e2e", 1);
      o.onupgradeneeded = () => o.result.createObjectStore("k");
      o.onerror = () => rej(o.error);
      o.onsuccess = () => { const tx = o.result.transaction("k", mode), r = fn(tx.objectStore("k")); tx.oncomplete = () => res(r && r.result); tx.onerror = () => rej(tx.error) };
    });
  }
  const store = {
    secure: !!SS,
    async get() {
      if (SS) {
        try {
          let [v, canRestore] = await ssCall("getItem", SS_KEY);
          if (!v && canRestore) [v] = await ssCall("restoreItem", SS_KEY);
          if (v) return importDek(unb64(v));
        } catch (e) { /* нет — пробуем дальше */ }
      }
      try { return (await idb("readonly", s => s.get("dek"))) || null } catch (e) { return null }
    },
    async raw() { if (!SS) return null; try { const [v] = await ssCall("getItem", SS_KEY); return v ? unb64(v) : null } catch (e) { return null } },
    // remember — запомнить на устройстве без SecureStorage (IndexedDB, неизвлекаемый ключ)
    async put(raw, remember) {
      if (SS) { try { await ssCall("setItem", SS_KEY, b64(raw)); return "secure" } catch (e) { /* дальше */ } }
      if (remember) { try { const k = await importDek(raw); await idb("readwrite", s => s.put(k, "dek")); return "idb" } catch (e) { /* дальше */ } }
      return "memory";
    },
    async clear() {
      if (SS) { try { await ssCall("removeItem", SS_KEY) } catch (e) { /* нет */ } }
      try { await idb("readwrite", s => s.delete("dek")) } catch (e) { /* нет */ }
    },
  };

  window.E2E = { ITER, CROCK, codeGen, codeNorm, codeFmt, wrap, unwrap, resetToken, importDek, enc, dec, newLock, lockKey, openSealed, seal, viewerKey, check, BadCode, store, b64, unb64, rnd, encBin, decBin, voiceAad: id => "ad2|voice|" + id,
    entryAad: id => "ad2|entry|" + id, inboxAad: id => "ad2|inbox|" + id, QUICK: "ad2|quick" };
})();
