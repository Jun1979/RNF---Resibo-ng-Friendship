/* RNF browser demo shim.
 * Replaces the kiosk server and the printer with code that runs inside the page:
 *  - the booth state machine (same states and answers as app/booth.py public_state)
 *  - the humor picker and receipt layout (port of app/humor.py and app/receipt.py, short layout)
 *  - the camera (phone/tablet camera when the page is opened over HTTPS or localhost, else a test pattern)
 * Nothing is uploaded anywhere. The photo only lives in this page until the booth resets.
 */
"use strict";
const DEMO = (() => {
  const POOL = /*__POOL__*/null;
  const QR = /*__QR__*/null;
  const WEEKDAYS = ["Lunes", "Martes", "Miyerkules", "Huwebes", "Biyernes", "Sabado", "Linggo"];
  const NUMW = /*__NUMW__*/null;
  const MONTHS = ["ENE", "FEB", "MAR", "ABR", "MAY", "HUN", "HUL", "AGO", "SET", "OKT", "NOB", "DIS"];
  const el = id => document.getElementById(id);
  const IDLE_SECONDS = 45, RETAKES = 1, COUNTDOWN = 3, BUSINESS = "Demo Booth";

  /* ---------------- humor engine (port of humor.py Context / Picker / make_receipt) ---------------- */
  const timeTag = h => h >= 5 && h < 11 ? "umaga" : h >= 11 && h < 14 ? "tanghali" : h >= 14 && h < 18 ? "hapon" : "gabi";
  const ri = (a, b) => a + Math.floor(Math.random() * (b - a + 1));
  const KIND_N = {solo: 1, duo: 2, couple: 2, many: 3, group: 4, double: 4};
  const KIND_TAGS = {solo: ["solo"], duo: ["duo", "many"], couple: ["couple", "many"], many: ["trio", "many"], group: ["group", "many"], double: ["double", "group", "many"]};
  function ctxOf(when, people, kind) {
    const tags = new Set();
    if (kind && KIND_TAGS[kind]) KIND_TAGS[kind].forEach(t => tags.add(t));
    else if (people) { tags.add(people === 1 ? "solo" : people === 2 ? "duo" : people === 3 ? "trio" : "group"); if (people >= 2) tags.add("many"); }
    tags.add(timeTag(when.getHours()));
    const wd = (when.getDay() + 6) % 7;
    tags.add(wd >= 5 ? "weekend" : "weekday");
    const vals = {araw: WEEKDAYS[wd], oras: timeTag(when.getHours()), percent: ri(90, 100),
                  years: 5 * ri(1, 8)};
    if (people) vals.people = NUMW[people] || String(people);
    return {tags, people, vals};
  }
  const fits = (l, c) => l.g.every(t => c.tags.has(t)) && (!l.n.includes("people") || !!c.people);
  const fill = (l, c) => l.n.length ? l.t.replace(/\{(\w+)\}/g, (m, k) => (k in c.vals ? c.vals[k] : m)) : l.t;
  const SPECIFIC = new Set(["duo", "trio", "group", "couple", "double"]);
  const recent = {stores: [], items: [], closings: [], hulas: [], quotes: [], totals: []};
  function pick(kind, lines, c, k = 1, exclude = new Set()) {
    const ok = lines.filter(l => fits(l, c) && !exclude.has(l.t));
    const mem = new Set(recent[kind].slice(-Math.max(1, Math.min(40, Math.floor(lines.length / 3)))));
    const fresh = ok.filter(l => !mem.has(l.t));
    let pool = fresh.length >= Math.min(k, ok.length) ? fresh : ok;
    const out = [];
    for (let i = 0; i < Math.min(k, pool.length); i++) {
      const w = pool.map(l => (l.g.some(t => SPECIFIC.has(t)) ? 6 : l.g.length ? 3 : 1));
      let r = Math.random() * w.reduce((a, b) => a + b, 0), idx = 0;
      while (idx < w.length - 1 && (r -= w[idx]) >= 0) idx++;
      out.push(pool[idx]); pool = pool.filter((_, j) => j !== idx);
    }
    recent[kind] = recent[kind].concat(out.map(l => l.t)).slice(-60);
    return out;
  }
  function makeReceipt(number, people, kind) {
    const when = new Date(), c = ctxOf(when, people, kind), n = ri(3, 5);
    const chosen = pick("items", POOL.items, c, n);
    for (let i = chosen.length - 1; i > 0; i--) { const j = ri(0, i); [chosen[i], chosen[j]] = [chosen[j], chosen[i]]; }
    // An item that already names how many ("Ka-chika (isa)", "set of 2") prints as 1x (same rule as app/receipt.py).
    const COUNTED = /\b(isa|isang|iisa|dalawa|tatlo|one|two|three|set of \d+|\d+)\b/i;
    const items = chosen.map(l => { const q = [1, 1, 1, 1, 1, 1, 2, 2, 2, 3][ri(0, 9)]; return {qty: COUNTED.test(l.t) ? 1 : q, name: l.t, cents: l.c}; });
    const store = pick("stores", POOL.stores, c)[0].t;
    let cl = pick("closings", POOL.closings, c);
    const hl = pick("hulas", POOL.hulas, c);
    const ql = pick("quotes", POOL.quotes, c);
    const tl = pick("totals", POOL.totals || [], c);
    return {totalLabel: tl.length ? tl[0].t : "PRICELESS", store, number, when, items, closing: fill(cl[0], c), hula: hl.length ? fill(hl[0], c) : null, quote: ql.length ? fill(ql[0], c) : null};
  }

  /* ---------------- receipt drawing (port of receipt.py short layout) ---------------- */
  const FONT = '"DejaVu Sans Mono","Liberation Mono",ui-monospace,Menlo,Consolas,monospace';
  const money = c => "\u20b1" + (c / 100).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const priceText = c => money(c);
  function wrap(text, w) {
    const out = []; let cur = "";
    for (let word of text.split(/\s+/).filter(Boolean)) {
      while (word.length > w) { if (cur) { out.push(cur); cur = ""; } out.push(word.slice(0, w)); word = word.slice(w); }
      if (!cur) cur = word; else if ((cur + " " + word).length <= w) cur += " " + word; else { out.push(cur); cur = word; }
    }
    if (cur) out.push(cur);
    return out;
  }
  function wrapItem(text, firstW, restW) {
    const first = wrap(text, firstW)[0];
    if (!first) return [];
    const rest = text.startsWith(first) ? text.slice(first.length).trim() : "";
    return [first].concat(rest ? wrap(rest, restW) : []);
  }
  function wrapBalanced(text, cols) {
    const lines = wrap(text, cols);
    if (lines.length > 1) for (let w = Math.max(1, Math.ceil(text.length / lines.length)); w < cols; w++)
      if (wrap(text, w).length === lines.length) return wrap(text, w);
    return lines;
  }
  function ditherPhoto(src, w, h) {
    const t = document.createElement("canvas"); t.width = w; t.height = h;
    const g = t.getContext("2d", {willReadFrequently: true});
    const s = Math.max(w / src.width, h / src.height), dw = src.width * s, dh = src.height * s;
    g.drawImage(src, (w - dw) / 2, (h - dh) / 2, dw, dh);
    const im = g.getImageData(0, 0, w, h), d = im.data, L = new Float32Array(w * h), hist = new Array(256).fill(0);
    for (let i = 0; i < w * h; i++) { const v = Math.round(.299 * d[i*4] + .587 * d[i*4+1] + .114 * d[i*4+2]); L[i] = v; hist[v]++; }
    let acc = 0, lo = 0, hi = 255; const cut = w * h * 0.01;
    for (let v = 0; v < 256; v++) { acc += hist[v]; if (acc > cut) { lo = v; break; } }
    acc = 0; for (let v = 255; v >= 0; v--) { acc += hist[v]; if (acc > cut) { hi = v; break; } }
    const span = Math.max(1, hi - lo);
    for (let i = 0; i < w * h; i++) L[i] = Math.min(255, Math.max(0, (L[i] - lo) * 255 / span));
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {          // Floyd-Steinberg
      const i = y * w + x, old = L[i], nv = old < 128 ? 0 : 255, e = old - nv; L[i] = nv;
      if (x + 1 < w) L[i + 1] += e * 7 / 16;
      if (y + 1 < h) { if (x > 0) L[i + w - 1] += e * 3 / 16; L[i + w] += e * 5 / 16; if (x + 1 < w) L[i + w + 1] += e / 16; }
    }
    for (let i = 0; i < w * h; i++) { const v = L[i] < 128 ? 0 : 255; d[i*4] = d[i*4+1] = d[i*4+2] = v; d[i*4+3] = 255; }
    g.putImageData(im, 0, 0); return t;
  }
  function drawReceipt(r, photo) {
    const W = 576, pad = 24, avail = W - 2 * pad, size = 26;
    const cv = document.createElement("canvas"); cv.width = W; cv.height = 3000;
    const g = cv.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, W, 3000); g.fillStyle = "#000"; g.textBaseline = "top";
    const F = (px, style = "") => `${style} ${px}px ${FONT}`.trim();
    const cwOf = f => { g.font = f; return g.measureText("M").width; };
    const lh = f => Math.round(parseInt(f.match(/(\d+)px/)[1]) * 1.3);
    let y = pad;
    const center = (text, f, balance = true) => {
      g.font = f; const cols = Math.max(1, Math.floor(avail / cwOf(f)));
      for (const ln of (balance ? wrapBalanced(text, cols) : wrap(text, cols))) { g.fillText(ln, (W - g.measureText(ln).width) / 2, y); y += lh(f); }
    };
    const rule = () => { const cw = cwOf(F(size)), n = Math.floor(avail / cw); g.font = F(size);
      g.fillText("-".repeat(n), (W - n * cw) / 2, y); y += lh(F(size)); };
    const fh = F(Math.round(size * 1.5), "bold"), fb = F(size, "bold"), fi = F(size, "italic"), f0 = F(size), ft = F(Math.round(size * 1.7), "bold");
    const name = r.store.toUpperCase(), starred = `* ${name} *`;
    center(starred.length <= Math.floor(avail / cwOf(fh)) ? starred : name, fh);
    const d = r.when, when = `${String(d.getDate()).padStart(2, "0")} ${MONTHS[d.getMonth()]} ${d.getFullYear()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    const meta = `No. ${String(r.number).padStart(4, "0")}   ${when}`;
    if (meta.length <= Math.floor(avail / cwOf(f0))) center(meta, f0);
    else { center(`No. ${String(r.number).padStart(4, "0")}`, f0); center(when, f0); }
    rule(); y += 6;
    const pw = Math.floor(avail * 0.62 / 8) * 8, ph = Math.floor(pw * 3 / 4), tile = ditherPhoto(photo, pw, ph), px = (W - pw) / 2;
    g.drawImage(tile, px, y); g.lineWidth = 2; g.strokeStyle = "#000"; g.strokeRect(px - 1, y - 1, pw + 2, ph + 2); y += ph + 6;
    rule();
    g.font = f0; const cw = cwOf(f0), cols = Math.floor(avail / cw), nameW = Math.max(8, cols - 4 - 7 - 1);
    const priced = r.items.some(i => i.cents > 0);
    for (const it of r.items) {
      wrapItem(it.name, nameW, cols - 4).forEach((line, i) => {
        if (i === 0 && priced) { g.fillText(`${it.qty}x`, pad, y); const p = priceText(it.cents); g.fillText(p, W - pad - g.measureText(p).width, y); }
        g.fillText(line, pad + 4 * cw, y); y += lh(f0);
      });
    }
    rule();
    center(priced ? `TOTAL:  ${money(r.items.reduce((a, i) => a + i.qty * i.cents, 0))}` : (r.totalLabel || "PRICELESS"), ft); y += 6;
    if (r.hula) { center(`REMINDER: ${r.hula}`, fi); y += 6; }
    center(r.closing, fb);
    if (r.quote) { y += 6; center("Little Notes to Keep", fb); center(r.quote, fi); }
    const out = document.createElement("canvas"); out.width = W; out.height = Math.ceil(y + pad);
    const o = out.getContext("2d"); o.fillStyle = "#fff"; o.fillRect(0, 0, W, out.height); o.drawImage(cv, 0, 0);
    return out;
  }

  /* ---------------- camera ---------------- */
  const cam = {stream: null, video: null, raf: 0, msg: "", t0: 0};
  async function tryCamera() {
    if (cam.stream || cam.msg) return;
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("no api");
      cam.stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: "user", width: {ideal: 1280}, height: {ideal: 720}}, audio: false});
      cam.video = document.createElement("video"); cam.video.muted = true; cam.video.playsInline = true; cam.video.srcObject = cam.stream;
      await cam.video.play();
    } catch (e) {
      cam.stream = null; cam.video = null;
      cam.msg = window.isSecureContext ? "Walang camera na nagamit. Test pattern muna." :
        "Kailangan ng HTTPS para sa camera ng phone. Test pattern muna.";
      if (window.banner) window.banner(cam.msg);
    }
  }
  function pattern(g, w, h, t) {
    const gr = g.createLinearGradient(0, 0, w, h); gr.addColorStop(0, "#34c3a8"); gr.addColorStop(.5, "#4b6fb0"); gr.addColorStop(1, "#d06a7a");
    g.fillStyle = gr; g.fillRect(0, 0, w, h);
    for (const [cx, sh] of [[.36, "#e8b890"], [.64, "#f2c9a6"]]) {
      g.fillStyle = sh; g.beginPath(); g.ellipse(w * cx, h * .48, h * .2, h * .26, 0, 0, 7); g.fill();
      g.fillStyle = "#222"; for (const ex of [-.4, .4]) { g.beginPath(); g.arc(w * cx + ex * h * .2, h * .42, 8, 0, 7); g.fill(); }
      g.strokeStyle = "#8a2a2a"; g.lineWidth = 5; g.beginPath(); g.arc(w * cx, h * .52, h * .1, .2, Math.PI - .2); g.stroke();
    }
    g.fillStyle = "#fff"; g.font = "bold 22px sans-serif"; g.textAlign = "right"; g.fillText("TEST PATTERN  " + (t / 1000).toFixed(1) + "s", w - 14, 34); g.textAlign = "left";
  }
  function frame() {
    const c = el("cam"); if (!c) return; const g = c.getContext("2d"), w = c.width, h = c.height;
    if (cam.video && cam.video.videoWidth) {
      const vw = cam.video.videoWidth, vh = cam.video.videoHeight, s = Math.max(w / vw, h / vh);
      g.drawImage(cam.video, (w - vw * s) / 2, (h - vh * s) / 2, vw * s, vh * s);
    } else pattern(g, w, h, performance.now() - cam.t0);
    cam.raf = requestAnimationFrame(frame);
  }

  /* ---------------- booth state machine (same answers as Booth.public_state) ---------------- */
  const D = {state: "idle", people: null, photo: null, photoURL: "", used: 0, copyReady: false, last: Date.now(), receipt: null, receiptCanvas: null, timer: 0};
  let number = 0;
  try { number = parseInt(localStorage.getItem("rnf_demo_no") || "0", 10) || 0; } catch (e) { /* storage blocked */ }
  const touch = () => { D.last = Date.now(); };
  function reset() { clearTimeout(D.timer); D.state = "idle"; D.people = null; D.kind = null; D.photo = null; D.photoURL = ""; D.used = 0; D.copyReady = false; D.receipt = null; D.receiptCanvas = null; hideReceipt(); }
  function publicState() {
    if ((D.state === "people" || D.state === "review") && Date.now() - D.last > IDLE_SECONDS * 1000) reset();
    return {state: D.state, people: D.people, has_photo: !!D.photo, retakes_left: Math.max(0, RETAKES - D.used), countdown: COUNTDOWN,
      rotate: 0, mirror: true, business: BUSINESS, require_coin: false, price: 10, credit: 0, coin_error: "", copy_enabled: true,
      copy_ready: D.copyReady, ttl_minutes: 10, ssid: "RNF-Booth", error: "", idle_seconds: IDLE_SECONDS, last_print_ok: true, can_start: true};
  }
  const fail = m => { throw new Error(m); };
  const actions = {
    reframe() { /* the demo has no zoom: the picture stays as taken */ },
    start() { if (D.state !== "idle") fail("Busy pa po"); reset(); D.state = "people"; touch(); tryCamera(); },
    people(b) { if (D.state !== "people") fail("Not now"); let n = b && b.n; const k = b && b.kind; if (k) { if (!KIND_N[k]) fail("Pick who is in the photo"); n = KIND_N[k]; } else if (!Number.isInteger(n) || n < 1 || n > 20) fail("Pick how many"); D.people = n; D.kind = k || null; D.state = "shoot"; touch(); },
    capture() {
      if (D.state !== "shoot") fail("Not now");
      const c = el("cam"), p = document.createElement("canvas"); p.width = c.width; p.height = c.height;
      const g = p.getContext("2d"); g.translate(p.width, 0); g.scale(-1, 1); g.drawImage(c, 0, 0);   // mirrored like the preview
      D.photo = p; D.photoURL = p.toDataURL("image/jpeg", 0.9); D.state = "review"; touch();
    },
    retake() { if (D.state !== "review") fail("Not now"); if (D.used >= RETAKES) fail("Wala nang retake"); D.used++; D.photo = null; D.photoURL = ""; D.state = "shoot"; touch(); },
    print() {
      if (D.state !== "review" || !D.photo) fail("Not now");
      D.state = "printing"; number = number % 9999 + 1;
      try { localStorage.setItem("rnf_demo_no", String(number)); } catch (e) { /* storage blocked */ }
      D.receipt = makeReceipt(number, D.people, D.kind); D.receiptCanvas = drawReceipt(D.receipt, D.photo);
      D.timer = setTimeout(() => { if (D.state === "printing") { D.state = "done"; showReceipt(); } }, 2400);
    },
    copy() { if (D.state !== "done") fail("Not now"); D.copyReady = true; hideReceipt(); },
    end() { reset(); },
    ping() { touch(); },
  };

  /* ---------------- receipt viewer (stands in for the printer) ---------------- */
  function showReceipt() {
    const v = el("rcptView"); if (!v || !D.receiptCanvas) return;
    const c = el("rcptCanvas"); c.width = D.receiptCanvas.width; c.height = D.receiptCanvas.height;
    c.getContext("2d").drawImage(D.receiptCanvas, 0, 0); v.classList.add("on"); el("rcptScroll").scrollTop = 0;
  }
  function hideReceipt() { const v = el("rcptView"); if (v) v.classList.remove("on"); }
  function save(canvas, name) {
    const a = document.createElement("a"); a.href = canvas.toDataURL("image/png"); a.download = name; document.body.append(a); a.click(); a.remove();
  }

  return {
    async api(path, body) {
      const m = /^\/api\/kiosk\/(\w+)/.exec(path); if (!m) throw new Error("Not found");
      if (m[1] !== "state") { if (!actions[m[1]]) throw new Error("Not found"); actions[m[1]](body || {}); }
      return publicState();
    },
    camStart() { cancelAnimationFrame(cam.raf); cam.t0 = performance.now(); frame(); },
    camStop() { cancelAnimationFrame(cam.raf); },
    photoURL: () => D.photoURL,
    qr: which => QR[which],
    hideReceipt,
    saveReceipt: () => D.receiptCanvas && save(D.receiptCanvas, "resibo-demo.png"),
    about() { if (window.banner) window.banner("Demo ito: nasa browser mo lang ang lahat. Walang upload ng photo."); },
    poolCounts: () => ({stores: POOL.stores.length, items: POOL.items.length, closings: POOL.closings.length, hulas: POOL.hulas.length, quotes: POOL.quotes.length, totals: POOL.totals.length}),
  };
})();
